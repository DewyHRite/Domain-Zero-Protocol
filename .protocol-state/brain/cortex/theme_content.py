"""Theme package CONTENT persistence -- brain.db side (v9.13.0 dzp-train
`train_20260817T210601Z_cortex-ui-full-ship`, P3 wave P3-I dispatch group
I-B, row T3.27a).

Governing: `docs/superpowers/specs/2026-08-19-p3t-theme-package-
persistence.md` §1-§6 (storage-location split, schema, integrity property);
`.protocol-state/pending-appends/2026-08-19-megumi-p3t-theme-threat-
model.md` §10.7 (option 4, the closed typed-token-vocabulary REQUIRED
ruling). `cortex.control.themes` owns the CONTROL.DB side (identity,
provenance, activation state, ingestion-time validation, the closed
grammar) and hands this module already-validated, TYPED output --
`write_package_content()` never re-validates a value's shape, only its
membership in the closed vocabulary (defense in depth, per Megumi §1's
"even if an ingestion-layer bug somehow let it through").

This module lives at the TOP LEVEL of the `cortex` package (sibling to
`store.py`), never under `cortex/control/`, because it is a brain.db-side
module -- `cortex/control/themes.py`'s own module docstring states its
RISK REGISTER ITEM 3 invariant plainly: that module "never imports
store.py's brain.db engine, opens a brain.db connection, or depends on the
vector/embedding stack." Splitting the brain.db-side write/read functions
into this separate module (rather than folding them into
`cortex/control/themes.py`) is what keeps that invariant literally true
rather than merely aspirational.

SCHEMA v6 -> v7 (additive, explicit-invocation only -- mirrors `store.py`'s
own `migrate_v5_to_v6`/`rollback_v6` precedent for T3.34 exactly: backup
before write, one atomic `BEGIN IMMEDIATE` transaction, never auto-applied
by `Store.init_schema()` to an existing v6 DB -- "no silent shared-brain
schema bump on open"). The three tables/one trigger this migration adds
live in `store.py` itself (`Store._create_v7_schema`,
`migrate_v6_to_v7`/`rollback_v7`), matching this codebase's own established
"schema DDL lives in store.py; domain CRUD lives in its own module" split
(`cortex/control/store.py` owns `theme_installations`' DDL;
`cortex/control/themes.py` owns its CRUD -- the SAME split, one layer
removed here for the brain.db side).

THE INTEGRITY PROPERTY (Toji's requirement, T3.27a §6.1): preview and
activation both resolve renderable content through `resolve_package_content
()` below -- the ONE content-resolution function this module exposes.
There is no separate "preview renderer" and "activation renderer"; a
content change can only ever appear as a NEW row under a NEW hash
(`trg_theme_packages_immutable` makes an in-place update a hard
`sqlite3.IntegrityError` for any code path, present or future), so two
reads of the SAME hash at different times cannot observe different bytes.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Mapping, Sequence

from .errors import ThemeNotFoundError, ThemeValidationError
from .control.themes import TOKEN_VOCABULARY

_VALUE_KIND_TO_COLUMN = {
    "color_oklch": None,  # uses color_l/color_c/color_h, not a single column
    "length_px": "value_numeric",
    "length_rem": "value_numeric",
    "number": "value_numeric",
    "enum": "value_enum",
    "boolean": "value_boolean",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _package_exists(conn: sqlite3.Connection, package_content_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM theme_packages WHERE package_content_hash = ?",
        (package_content_hash,),
    ).fetchone()
    return row is not None


def write_package_content(
    conn: sqlite3.Connection,
    package_content_hash: str,
    *,
    tokens: Mapping[str, dict],
    assets: Sequence[str],
    risk_level: str,
) -> None:
    """Persists the validated, TYPED token map and the validated asset-name
    list under `package_content_hash`, inside one `BEGIN IMMEDIATE`
    transaction. IDEMPOTENT / content-addressed dedup: if a `theme_packages`
    row already exists under this exact hash, this function is a no-op
    (the SAME content was already durably persisted by an earlier install
    of a byte-identical package) -- it never re-inserts, never raises for
    "already exists". Defense-in-depth (Megumi §1): every `token_key` is
    re-checked against `TOKEN_VOCABULARY` here even though
    `cortex.control.themes.validate_manifest()` already enforced it,
    because this function's own caller contract must not silently trust an
    ingestion-layer bug.

    Raises `ThemeValidationError` if any `token_key` is outside the closed
    vocabulary or any typed value's own `kind` does not match that key's
    vocabulary entry (a caller-contract violation, not an expected
    condition -- by the time this function is called,
    `validate_manifest()` should have already guaranteed this)."""
    if _package_exists(conn, package_content_hash):
        return

    for token_key, typed_value in tokens.items():
        spec = TOKEN_VOCABULARY.get(token_key)
        if spec is None:
            raise ThemeValidationError(
                f"write_package_content: token key {token_key!r} is outside the closed "
                f"vocabulary -- this must never happen if validate_manifest() ran first"
            )
        if typed_value.get("kind") != spec.kind:
            raise ThemeValidationError(
                f"write_package_content: token {token_key!r} typed value kind "
                f"{typed_value.get('kind')!r} does not match its vocabulary kind {spec.kind!r}"
            )

    tokens_json = json.dumps(dict(sorted(tokens.items())), sort_keys=True, separators=(",", ":"))
    asset_names_json = json.dumps(sorted(assets), separators=(",", ":"))
    content_bytes = len(tokens_json.encode("utf-8")) + len(asset_names_json.encode("utf-8"))
    now = _utc_now_iso()

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO theme_packages "
            "(package_content_hash, package_schema_version, risk_level, "
            " token_count, asset_count, content_bytes, created_at) "
            "VALUES (?, 1, ?, ?, ?, ?, ?)",
            (package_content_hash, risk_level, len(tokens), len(assets), content_bytes, now),
        )
        for token_key, typed_value in tokens.items():
            kind = typed_value["kind"]
            value_numeric = None
            value_enum = None
            value_boolean = None
            color_l = color_c = color_h = None
            if kind == "color_oklch":
                color_l, color_c, color_h = typed_value["l"], typed_value["c"], typed_value["h"]
            elif kind == "enum":
                value_enum = typed_value["value"]
            elif kind == "boolean":
                value_boolean = 1 if typed_value["value"] else 0
            else:  # length_px, length_rem, number
                value_numeric = typed_value["value"]
            conn.execute(
                "INSERT INTO theme_package_token_values "
                "(package_content_hash, token_key, value_kind, value_numeric, "
                " value_enum, value_boolean, color_l, color_c, color_h) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    package_content_hash,
                    token_key,
                    kind,
                    value_numeric,
                    value_enum,
                    value_boolean,
                    color_l,
                    color_c,
                    color_h,
                ),
            )
        for asset_name in assets:
            conn.execute(
                "INSERT INTO theme_package_assets "
                "(package_content_hash, asset_name, storage_state, asset_content_ref) "
                "VALUES (?, ?, 'declared_only', NULL)",
                (package_content_hash, asset_name),
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def resolve_package_content(conn: sqlite3.Connection, package_content_hash: str) -> dict:
    """THE single content-resolution function (T3.27a §6.1) -- both preview
    and activation call this SAME function against the SAME
    `package_content_hash`, which is what makes "preview reads the exact
    bytes activation applies" a structural property rather than a caller-
    discipline promise (two calls against an immutable row cannot diverge).

    Returns `{"package_content_hash", "risk_level", "tokens": {key: typed
    dict}, "assets": [names]}`. Raises `ThemeNotFoundError` if no
    `theme_packages` row exists under this hash (this is the SAME
    exception family `cortex.control.themes` already raises for a missing
    `theme_installations` row -- a "no content for this reference" failure
    is the same class of thing regardless of which database was missing
    the row)."""
    package_row = conn.execute(
        "SELECT risk_level, token_count, asset_count FROM theme_packages "
        "WHERE package_content_hash = ?",
        (package_content_hash,),
    ).fetchone()
    if package_row is None:
        raise ThemeNotFoundError(
            f"no persisted theme package content for hash {package_content_hash!r}"
        )

    token_rows = conn.execute(
        "SELECT token_key, value_kind, value_numeric, value_enum, value_boolean, "
        "color_l, color_c, color_h FROM theme_package_token_values "
        "WHERE package_content_hash = ? ORDER BY token_key ASC",
        (package_content_hash,),
    ).fetchall()
    tokens: "dict[str, dict]" = {}
    for row in token_rows:
        kind = row["value_kind"]
        if kind == "color_oklch":
            typed = {"kind": kind, "l": row["color_l"], "c": row["color_c"], "h": row["color_h"]}
        elif kind == "enum":
            typed = {"kind": kind, "value": row["value_enum"]}
        elif kind == "boolean":
            typed = {"kind": kind, "value": bool(row["value_boolean"])}
        else:
            typed = {"kind": kind, "value": row["value_numeric"]}
        tokens[row["token_key"]] = typed

    asset_rows = conn.execute(
        "SELECT asset_name FROM theme_package_assets "
        "WHERE package_content_hash = ? ORDER BY asset_name ASC",
        (package_content_hash,),
    ).fetchall()
    assets = [row["asset_name"] for row in asset_rows]

    return {
        "package_content_hash": package_content_hash,
        "risk_level": package_row["risk_level"],
        "tokens": tokens,
        "assets": assets,
    }


def resolve_css_custom_properties(package_content: dict) -> "dict[str, str]":
    """T3.27c (render/application pipeline) -- render-time containment
    boundary. Converts a `resolve_package_content()` result into a flat map
    of FIXED custom-property names (`--theme-<token_key>`) to SAFE,
    server-generated CSS value strings, ready for
    `element.style.setProperty()`/a generated `:root{...}` block.

    This is the one place in the whole pipeline that emits CSS syntax --
    and every value it emits is built from typed, already-bounds-checked
    numbers/enum members, NEVER from attacker-supplied text (Megumi §3:
    "the server never emits attacker-influenced CSS syntax at all"). The
    custom-property NAME is always `--theme-<a fixed, closed-vocabulary
    key>` -- never theme-supplied, so a theme cannot introduce a new
    selector, a new property name, or CSS outside this fixed set."""
    out: "dict[str, str]" = {}
    for token_key, typed_value in package_content["tokens"].items():
        prop = f"--theme-{token_key}"
        kind = typed_value["kind"]
        if kind == "color_oklch":
            out[prop] = f"oklch({typed_value['l'] * 100:.4f}% {typed_value['c']:.6f} {typed_value['h']:.4f})"
        elif kind in ("length_px", "length_rem"):
            unit = "px" if kind == "length_px" else "rem"
            out[prop] = f"{typed_value['value']}{unit}"
        elif kind == "number":
            out[prop] = f"{typed_value['value']}"
        elif kind == "enum":
            # Enum members are themselves closed-vocabulary strings (e.g.
            # "system-ui", "compact") -- safe to emit literally, matching
            # this codebase's own `APPROVED_FONT_ALLOWLIST`/`DENSITY_
            # CHOICES` closed sets in cortex.control.themes.
            out[prop] = str(typed_value["value"])
        elif kind == "boolean":
            out[prop] = "1" if typed_value["value"] else "0"
    return out
