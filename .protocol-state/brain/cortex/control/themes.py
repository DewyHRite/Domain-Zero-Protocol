"""Theme installations CRUD + Level-1 manifest ingestion validation
(v9.13.0 dzp-train `train_20260817T210601Z_cortex-ui-full-ship`, P3 wave
P3-I dispatch group I-B, rows T3.27a-T3.27d: theme package persistence,
ingestion pipeline, render pipeline, atomic activation).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` §7.1 (`theme_installations`: manifest identity,
source, creator, license, content hash, validation result, activation
state), §8 ("Treat uploaded theme files as hostile archives..."), §12
(visual themes and persona packs).

Three parallel design documents govern this rewrite, all read in full
before any line below was written:
  - `docs/superpowers/specs/2026-08-19-p3t-theme-package-persistence.md`
    (Todo, T3.27a: storage split control.db/brain.db, content-addressing,
    the CSP-driven §6.3 token-vocabulary contingency).
  - `.protocol-state/pending-appends/2026-08-19-megumi-p3t-theme-threat-
    model.md` (Megumi, T3.27b/c: RULES option 4 -- the closed, typed token
    vocabulary -- is REQUIRED, not a preference; hard-fail (not outbox-
    retry) for install_theme()'s cross-database write; SEC-002's grammar
    IS the vocabulary's value-kind enum).
  - `docs/superpowers/specs/2026-08-19-p3t-theme-gallery-ux.md` (Nobara,
    T3.27e: honest-failure states this module's return shapes must support).

DECISIVE RULING ADOPTED HERE (Megumi §1/§2/§3/§10.7): a theme token's value
is NEVER persisted or consumed as CSS syntax. Every declared token name
must be a member of a small, closed, versioned vocabulary
(`TOKEN_VOCABULARY` below); every value is validated against a closed,
typed production (hex color, bounded px/rem length, bounded number, a
per-key closed enum, or boolean) and stored as a TYPED value -- never as a
string that could later be reinterpreted as CSS. This is what makes
`style-src 'self'` (no `'unsafe-inline'`) a REAL browser-enforced boundary
for theme content instead of a formality resting on server-side
serialization correctness (Megumi §3). It is also, per both Todo's and
Megumi's independent analyses, a real, disclosed NARROWING of the USER's
`IMPL-006` ruling (a) FULL: a theme may set VALUES for a fixed set of KEYS
this codebase's own stylesheet already anticipates, never introduce a new
visual concept or arbitrary CSS. That narrowing is Gojo's to carry back to
the USER (Megumi §10.7); this module implements the ruling, it does not
re-litigate it.

DISCLOSED NARROWING WITHIN OPTION 4 (this task's own scope decision, not
Megumi's): the `color_oklch` production accepts ONLY 3/4/6/8-digit hex
notation (`#rgb`/`#rgba`/`#rrggbb`/`#rrggbbaa`) at ingestion, converted
server-side into OKLCH components for storage. The full CSS `oklch(...)`
functional syntax and the curated named-color list Megumi's grammar sketch
(§1) also describes are NOT implemented this wave -- a hex-only surface is
sufficient to prove the "typed value, never CSS syntax" property while
keeping the ingestion grammar's implementation tractable, and is a strict
SUBSET of what was reviewed (every value this module rejects under the
full sketch is also rejected here; nothing this module accepts would have
been rejected under the full sketch). Forward-flagged, not silently
narrowed, for whichever task widens the accepted color-input surface.

INGESTION CHANNEL (disclosed narrowing, carried over from the pre-P3-I
module): a theme "package" here is a JSON manifest descriptor plus a list
of asset FILENAMES the manifest declares (no binary asset content is
accepted, decoded, or re-encoded by this module) -- see
`cortex.theme_content`'s own module docstring for the brain.db-side
content-addressed persistence this module hands validated output to.

RISK REGISTER ITEM 3 (inherited from `store.py`'s/`owner_identity.py`'s/
`profile.py`'s own module docstrings, directly applicable here): this
module never imports `store.py`'s `brain.db` engine, opens a `brain.db`
connection, or depends on the vector/embedding stack. Every function here
operates purely on the `sqlite3.Connection` its caller already opened
against `control.db`. `install_theme()` below is the one function that
ALSO requires a caller-supplied, already-opened `brain.db` connection
(`brain_conn`) -- passed in explicitly by the caller (the facade layer),
never opened by this module itself, preserving the "this module never
opens a brain.db connection" half of the invariant while still allowing
the caller to satisfy the OTHER half (brain.db must actually receive the
package content before any control.db row exists, per the hard-fail
ruling below).

HARD-FAIL, NOT OUTBOX-RETRY (Megumi ruling 10.1, adopting Todo's own
offered simplification): `install_theme()` requires a synchronously
successful brain.db content write before it EVER writes a `control.db`
row. There is no `theme_content_outbox`, no `'pending'` content state --
`content_state` is exactly `'ready'` (content durably persisted and
resolvable) or `'unavailable'` (a pre-P3-I row carried through migration,
which never had persisted content to begin with; see `store.py`'s
`_migrate_v4_add_theme_content_pointer`). Reasoning: a durable outbox would
store the untrusted, third-party payload bytes in `control.db` itself --
however transiently -- which is the exact coupling RISK REGISTER ITEM 3
exists to prevent for the file that must always work for login/recovery.
A synchronous, clearly-reported `ThemeError` is both a stronger security
posture and a better user experience than a theme stuck in an unresolved
limbo state a user cannot act on.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from ..errors import (
    ThemeAlreadyInstalledError,
    ThemeError,
    ThemeInUseError,
    ThemeNotFoundError,
    ThemeValidationError,
)

# SEC-CORTEXUI-9.13.0-P2-008 remediation (task AMD10-38): same pattern as
# `control/bootstrap.py`'s own `_logger` -- an opportunistic-cleanup failure
# must never raise, but it must not vanish silently either (this replaces
# the accepted-p3 SEC-CORTEXUI-9.13.0-P3-008 bare `except Exception: pass`
# this fix's own restructuring necessarily touches; see
# `_gc_orphaned_package_content_if_still_unreferenced()` below).
_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Ingestion-time validation bounds (T3.27b mandate: "schema validation, size
# enforcement, the rewritten no-remote-reference grammar (SEC-002), local-
# only asset validation"). Deliberately small, conservative constants -- a
# Level-1 visual theme is "color tokens, typography from bundled/local
# approved fonts, spacing, border and elevation tokens, icon mappings,
# static local imagery, density, and non-authoritative display labels"
# (governing §12.1), not an arbitrary-size payload.
# ---------------------------------------------------------------------------

MAX_MANIFEST_JSON_BYTES = 65536
MAX_ASSETS = 64
MAX_ASSET_NAME_LEN = 256
MAX_STRING_FIELD_LEN = 256
MAX_TOKENS = 128

# T3.27a §4.1 (Todo): bounds churn (install/remove/reinstall) independent
# of content-addressing's own distinct-content dedup. 32 is a judgment call
# sized for a personal-desktop gallery (Megumi §6/§10.4: endorsed, no
# stricter DoS-bounds number proposed).
MAX_INSTALLED_THEMES = 32

REQUIRED_MANIFEST_FIELDS: "tuple[str, ...]" = ("id", "version", "risk_level", "creator", "license")

# v9.13.0 ships Level-1 visual themes only -- see module docstring's SCOPE
# section. "persona" is a real, designed governing-spec value (§12.1 Level
# 2) that this release does not build; rejecting it is a scope boundary,
# not an unrecognized-value bug.
ALLOWED_RISK_LEVELS: "tuple[str, ...]" = ("visual",)

# Reserved against the Level-1 accent-hue derivation system (governing
# §7.2's accent_hue bullet). Checked BEFORE closed-vocabulary membership so
# a manifest declaring a reserved-but-unknown name gets the more specific
# "reserved" message, not a generic "unknown token" one.
RESERVED_TOKEN_PREFIXES: "tuple[str, ...]" = ("accent-ramp", "accent-", "on-accent", "focus-ring", "glow")

# Matches an absolute URL (any `scheme://`), a protocol-relative `//host`
# reference, or a bare `host.tld/...`-shaped string -- applied to every
# METADATA string field (id/version/creator/license/source/
# compatibility_range) and every declared asset filename. Token VALUES are
# no longer checked against this pattern -- they go through the closed
# grammar below instead, which is strictly stronger (a value that isn't a
# valid hex color / bounded length / bounded number / closed enum / bool is
# rejected outright, regardless of whether it happens to look like a URL).
_REMOTE_REFERENCE_PATTERN = re.compile(
    r"^[a-z][a-z0-9+.\-]*://|^//[a-z0-9.\-]+|^[a-z0-9.\-]+\.[a-z]{2,}/",
    re.IGNORECASE,
)

# Filesystem-escape guard for declared asset filenames -- absolute paths,
# `..` traversal segments, and backslashes.
_UNSAFE_ASSET_NAME_PATTERN = re.compile(r"^[/\\]|\.\.|\\")

# T3.27b extension (Megumi §4/§9 finding 2, closed NOW rather than deferred
# -- cheap string checks, no binary transport required): Windows reserved
# device names (case-insensitive, with or without an extension), NTFS
# Alternate Data Stream syntax (a literal `:`), and a trailing dot/space in
# any path segment (which Windows silently strips, letting two declared
# names collide on disk). None of these require binary asset bytes to
# check -- they are string-shape properties of the declared name itself.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
)


def _has_windows_reserved_segment(asset_name: str) -> bool:
    for segment in re.split(r"[/\\]", asset_name):
        stem = segment.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def _has_unsafe_trailing_segment(asset_name: str) -> bool:
    for segment in re.split(r"[/\\]", asset_name):
        if segment and (segment.endswith(".") or segment.endswith(" ")):
            return True
    return False


# ---------------------------------------------------------------------------
# T3.27b -- the closed, typed token-value grammar (SEC-002 concretely;
# Megumi §1/§10.7: this IS the vocabulary theme_content.py's brain.db
# CHECK/write-time enforcement anchors on -- same closed-world list, two
# independent enforcement layers, defense in depth).
# ---------------------------------------------------------------------------

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
# No exponent production anywhere -- `1e300px` / `1e300` are rejected
# outright because "e"/"E" never matches this pattern's digit class.
_LENGTH_RE = re.compile(r"^-?\d+(?:\.\d+)?(px|rem)$")
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
MAX_LENGTH_MAGNITUDE = 512.0

APPROVED_FONT_ALLOWLIST: "tuple[str, ...]" = ("system-ui", "serif", "monospace")
DENSITY_CHOICES: "tuple[str, ...]" = ("compact", "comfortable", "spacious")


@dataclass(frozen=True)
class _TokenSpec:
    kind: str  # "color_oklch" | "length_px" | "length_rem" | "number" | "enum" | "boolean"
    choices: "tuple[str, ...] | None" = None
    min_value: "float | None" = None
    max_value: "float | None" = None


# The closed, versioned theme-token vocabulary (Megumi §10.7 / Todo §6.3
# option 4). A token name NOT in this dict is rejected at ingestion --
# closed-world, never a fallback generic-string production. Deliberately
# small and does not include any "accent"-prefixed name (the derived
# accent-hue system already reserves that whole namespace via
# RESERVED_TOKEN_PREFIXES; this vocabulary lives in a visibly separate
# namespace so there is never a naming collision between the two systems).
TOKEN_VOCABULARY: "dict[str, _TokenSpec]" = {
    "surface": _TokenSpec(kind="color_oklch"),
    "surface-alt": _TokenSpec(kind="color_oklch"),
    "text-primary": _TokenSpec(kind="color_oklch"),
    "text-secondary": _TokenSpec(kind="color_oklch"),
    "border-color": _TokenSpec(kind="color_oklch"),
    "radius": _TokenSpec(kind="length_px", min_value=0.0, max_value=64.0),
    "spacing-unit": _TokenSpec(kind="length_px", min_value=0.0, max_value=64.0),
    "elevation": _TokenSpec(kind="number", min_value=0.0, max_value=24.0),
    "font-family-base": _TokenSpec(kind="enum", choices=APPROVED_FONT_ALLOWLIST),
    "density": _TokenSpec(kind="enum", choices=DENSITY_CHOICES),
}

TOKEN_VOCABULARY_VERSION = 1


def _srgb_channel_to_linear(c: float) -> float:
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _hex_to_oklch(hex_value: str) -> "tuple[float, float, float]":
    """Converts a validated `#rgb`/`#rgba`/`#rrggbb`/`#rrggbbaa` hex string
    into `(l, c, h)` OKLCH components. Alpha (if present) is intentionally
    dropped -- this vocabulary has no alpha-kind token this wave (disclosed
    narrowing, module docstring). Standard sRGB -> linear -> OKLab -> OKLCH
    pipeline (Bjorn Ottosson's published OKLab matrices); no third-party
    color library dependency is introduced."""
    body = hex_value.lstrip("#")
    if len(body) in (3, 4):
        body = "".join(ch * 2 for ch in body[:3])
    else:
        body = body[:6]
    r = int(body[0:2], 16) / 255.0
    g = int(body[2:4], 16) / 255.0
    b = int(body[4:6], 16) / 255.0
    r_lin, g_lin, b_lin = (_srgb_channel_to_linear(x) for x in (r, g, b))

    l_ = 0.4122214708 * r_lin + 0.5363325363 * g_lin + 0.0514459929 * b_lin
    m_ = 0.2119034982 * r_lin + 0.6806995451 * g_lin + 0.1073969566 * b_lin
    s_ = 0.0883024619 * r_lin + 0.2817188376 * g_lin + 0.6299787005 * b_lin

    l_, m_, s_ = (x ** (1.0 / 3.0) if x >= 0 else -((-x) ** (1.0 / 3.0)) for x in (l_, m_, s_))

    ok_l = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    ok_a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    ok_b = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_

    chroma = (ok_a * ok_a + ok_b * ok_b) ** 0.5
    hue = 0.0
    if chroma > 1e-9:
        import math

        hue = math.degrees(math.atan2(ok_b, ok_a)) % 360.0
    return (max(0.0, min(1.0, ok_l)), max(0.0, chroma), hue)


def _normalize_token_string(value: str) -> str:
    """Unicode-NFC-normalized, control/format-character-stripped form,
    applied BEFORE grammar matching (Megumi §1's normative rule) -- the
    TYPED PARSED RESULT, never this normalized string, is what ultimately
    gets persisted, so there is no later point where a string form of the
    value exists to diverge from."""
    normalized = unicodedata.normalize("NFC", value)
    return "".join(ch for ch in normalized if unicodedata.category(ch) not in ("Cc", "Cf"))


def _parse_token_value(token_name: str, spec: "_TokenSpec", raw_value: object) -> dict:
    """Validates `raw_value` against `spec`'s closed production and returns
    a small, JSON-serializable TYPED dict -- never the original string.
    Raises `ThemeValidationError` on any mismatch (closed-world: a value
    that does not match its kind's production is rejected, never coerced
    or sanitized -- T3.27b's own mandate: "reject rather than sanitize-and-
    accept where the two differ")."""
    if spec.kind == "boolean":
        if not isinstance(raw_value, bool):
            raise ThemeValidationError(f"token {token_name!r} must be a boolean")
        return {"kind": "boolean", "value": raw_value}

    if isinstance(raw_value, bool):
        # bool is a subclass of int in Python -- reject explicitly before
        # any numeric/string branch below could silently accept it.
        raise ThemeValidationError(f"token {token_name!r} does not accept a boolean value")

    if spec.kind == "enum":
        if not isinstance(raw_value, str):
            raise ThemeValidationError(f"token {token_name!r} must be a string")
        normalized = _normalize_token_string(raw_value)
        if normalized not in (spec.choices or ()):
            raise ThemeValidationError(
                f"token {token_name!r} must be one of {spec.choices!r}, got {raw_value!r}"
            )
        return {"kind": "enum", "value": normalized}

    if not isinstance(raw_value, str):
        raise ThemeValidationError(
            f"token {token_name!r} (kind {spec.kind!r}) must be a string in this grammar's own "
            f"closed textual production, not {type(raw_value).__name__}"
        )
    if len(raw_value) > MAX_STRING_FIELD_LEN:
        raise ThemeValidationError(f"token {token_name!r} value exceeds max length {MAX_STRING_FIELD_LEN}")
    normalized = _normalize_token_string(raw_value.strip())

    if spec.kind == "color_oklch":
        if not _HEX_COLOR_RE.match(normalized):
            raise ThemeValidationError(
                f"token {token_name!r} must be a #rgb/#rgba/#rrggbb/#rrggbbaa hex color; "
                f"no other CSS color syntax (including oklch(), url(), var(), or a named "
                f"color) is accepted by this closed grammar"
            )
        l_, c_, h_ = _hex_to_oklch(normalized)
        return {"kind": "color_oklch", "l": l_, "c": c_, "h": h_}

    if spec.kind in ("length_px", "length_rem"):
        expected_unit = "px" if spec.kind == "length_px" else "rem"
        match = _LENGTH_RE.match(normalized)
        if not match or match.group(1) != expected_unit:
            raise ThemeValidationError(
                f"token {token_name!r} must be a bare {expected_unit!r} length (e.g. '8{expected_unit}'), "
                f"with no exponent, function, or other unit"
            )
        magnitude = float(normalized[: -len(expected_unit)])
        if abs(magnitude) > MAX_LENGTH_MAGNITUDE:
            raise ThemeValidationError(f"token {token_name!r} magnitude exceeds {MAX_LENGTH_MAGNITUDE}")
        if spec.min_value is not None and magnitude < spec.min_value:
            raise ThemeValidationError(f"token {token_name!r} is below minimum {spec.min_value}")
        if spec.max_value is not None and magnitude > spec.max_value:
            raise ThemeValidationError(f"token {token_name!r} is above maximum {spec.max_value}")
        return {"kind": spec.kind, "value": magnitude}

    if spec.kind == "number":
        if not _NUMBER_RE.match(normalized):
            raise ThemeValidationError(f"token {token_name!r} must be a bare number (no exponent notation)")
        numeric = float(normalized)
        if spec.min_value is not None and numeric < spec.min_value:
            raise ThemeValidationError(f"token {token_name!r} is below minimum {spec.min_value}")
        if spec.max_value is not None and numeric > spec.max_value:
            raise ThemeValidationError(f"token {token_name!r} is above maximum {spec.max_value}")
        return {"kind": "number", "value": numeric}

    raise AssertionError(f"unhandled token spec kind: {spec.kind!r}")  # pragma: no cover


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching this package's established time-
    authority convention."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_no_remote_reference(value: str, field_name: str) -> None:
    if _REMOTE_REFERENCE_PATTERN.search(value.strip()):
        raise ThemeValidationError(
            f"manifest field {field_name!r} references a remote origin, which is never "
            f"permitted under this service's CSP (no remote sources): {value!r}"
        )


def _check_string_field(value: object, field_name: str, *, max_len: int = MAX_STRING_FIELD_LEN) -> str:
    if not isinstance(value, str) or not value:
        raise ThemeValidationError(f"manifest field {field_name!r} must be a non-empty string")
    if len(value) > max_len:
        raise ThemeValidationError(f"manifest field {field_name!r} exceeds max length {max_len}")
    if "\x00" in value or any(ord(ch) < 0x20 and ch not in ("\t",) for ch in value):
        raise ThemeValidationError(f"manifest field {field_name!r} contains a control character")
    _check_no_remote_reference(value, field_name)
    return value


def _check_asset_name(asset_name: str) -> None:
    if not isinstance(asset_name, str) or not asset_name:
        raise ThemeValidationError("every declared asset name must be a non-empty string")
    if len(asset_name) > MAX_ASSET_NAME_LEN:
        raise ThemeValidationError(f"asset name exceeds max length {MAX_ASSET_NAME_LEN}: {asset_name!r}")
    # SEC-CORTEXUI-9.13.0-078 (CWE-158): reject NUL and every other control
    # character (including tab, unlike _check_string_field: a filename never
    # legitimately contains one) BEFORE the name can reach Path.resolve(),
    # which raises an uncontrolled ValueError on an embedded NUL.
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in asset_name):
        raise ThemeValidationError("asset name contains a control character")
    # Megumi AMD10-109a N1: a lone surrogate (e.g. from JSON "\ud800") is not a
    # control character but cannot be encoded as a filesystem path; on POSIX
    # Path.resolve() may raise UnicodeEncodeError (a ValueError).
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in asset_name):
        raise ThemeValidationError("asset name contains a surrogate code point")
    if _UNSAFE_ASSET_NAME_PATTERN.search(asset_name):
        raise ThemeValidationError(
            f"asset name is an absolute path or contains a traversal/backslash "
            f"segment (governing §8: reject traversal, links, device paths): {asset_name!r}"
        )
    if ":" in asset_name:
        raise ThemeValidationError(
            f"asset name contains ':' (NTFS Alternate Data Stream syntax is rejected "
            f"outright, not merely dereferenced safely): {asset_name!r}"
        )
    if _has_windows_reserved_segment(asset_name):
        raise ThemeValidationError(f"asset name uses a Windows reserved device name: {asset_name!r}")
    if _has_unsafe_trailing_segment(asset_name):
        raise ThemeValidationError(
            f"asset name has a trailing dot or space in a path segment, which Windows "
            f"silently strips and which could collide with a differently-named asset: {asset_name!r}"
        )
    _check_no_remote_reference(asset_name, "assets[]")


# ---------------------------------------------------------------------------
# SEC-CORTEXUI-9.13.0-038 (v9.13.0 dzp-train Amendment 10, row AMD10-10):
# dereference-time canonicalize-and-contain. Governing security review
# `.protocol-state/security-review.md` Sec4 ("Asset handling"), Megumi P3-T
# theme threat model finding 2: "_UNSAFE_ASSET_NAME_PATTERN... catches
# leading slash/backslash and literal '..', but misses: Windows reserved
# device names..., NTFS Alternate Data Stream syntax..., trailing dots/
# spaces..., and percent-encoded traversal if any downstream code path
# URL-decodes the stored name... The load-bearing control, forward-
# specified: canonicalize-and-contain (Path.resolve(), assert strict
# subpath of the intended asset directory) applied at the ACTUAL
# filesystem-access moment whenever that moment arrives -- filename
# pattern-matching today is a first-pass filter for a reference that isn't
# dereferenced yet, not the final control."
#
# No caller in this release actually dereferences a theme asset to real
# filesystem bytes yet (this module's own INGESTION CHANNEL docstring note:
# "no binary asset content is accepted, decoded, or re-encoded by this
# module"). `resolve_asset_path()` below IS that forward-specified control,
# built and comprehensively tested NOW so it is ready the moment a binary
# asset transport lands -- per the registry note's own "must close in the
# SAME wave that adds binary storage" condition, this function must be the
# ONE seam any future dereference goes through, never a second hand-rolled
# path-join.
# ---------------------------------------------------------------------------


class ThemeAssetContainmentError(ThemeValidationError):
    """A theme asset filename/reference was rejected AT DEREFERENCE TIME by
    `resolve_asset_path()` -- either its string shape is unsafe (re-running
    the SAME `_check_asset_name()` ingestion-time check, on both the raw
    and the NFKC-normalized form, so this function never simply trusts that
    a caller already validated), it carries a percent-encoded sequence
    (rejected outright -- a declared asset name is a literal filename,
    never a URL a downstream reader might decode), or its canonicalized
    (`Path.resolve(strict=False)`) form is not a strict descendant of the
    theme package root (containment failure -- this is what actually stops
    a symlink escape too: `Path.resolve()` follows symlinks by definition,
    so a symlinked path segment that escapes the root fails the SAME
    containment check an unresolved `..` would fail, with no separate
    symlink-specific branch needed).

    A subclass of `ThemeValidationError` on purpose: `cortex_ui.service.
    api.themes._map_theme_exception`'s existing `isinstance(exc,
    ThemeValidationError)` branch already maps this to the SAME stable
    `theme_rejected` API taxonomy code ingestion-time rejections use --
    callers see ONE error family, not two, with no change needed at the API
    layer for this class to be handled correctly.

    Deliberately never includes the raw asset name or any resolved
    filesystem path in its own message -- only a short, closed reason
    category -- per the governing security review's "no path text echoed
    back to the client beyond a safe identifier" requirement. A caller that
    wants a diagnostic trail (e.g. a server-side log, never a response
    body) must capture the raw values itself, deliberately, at its own call
    site; this exception will not do it for them."""


def _asset_dereference_rejection_reason(asset_name: str) -> "str | None":
    """Returns a short, CLOSED reason category if `asset_name` must be
    rejected before it is ever joined onto a real filesystem path, or
    `None` if the string-shape checks pass (containment against the theme
    root is still checked separately by the caller). Deliberately returns
    a category, never the offending substring or the input itself --
    callers must not echo raw path text (governing security review Sec4).
    """
    if not isinstance(asset_name, str) or not asset_name:
        return "empty or non-string asset reference"
    if "%" in asset_name:
        # A declared asset name is a literal filename, never a URL --
        # percent-encoding has no legitimate use here and is exactly the
        # mechanism a single-encoded ("%2e%2e/"), double-encoded
        # ("%252e%252e/"), or mixed ("..%2f") traversal payload relies on.
        # Rejecting ANY '%' is simpler and strictly stronger than
        # decode-then-recheck, which is itself decode-ambiguity-prone
        # (single vs. double vs. triple encoding, which layer decodes
        # first) -- the exact "denylist over an unbounded string space can
        # only enumerate the attacks its author thought of" trap the
        # governing review's Sec1 already rejected for token values.
        return "percent-encoded sequence"
    # Re-run the SAME closed shape check `_check_asset_name()` applies at
    # ingestion -- against BOTH the raw string and its NFKC-normalized
    # form. NFKC compatibility-decomposes Unicode traversal lookalikes
    # (TWO DOT LEADER U+2025 -> "..", HORIZONTAL ELLIPSIS U+2026 -> "...",
    # FULLWIDTH FULL STOP U+FF0E -> ".", FULLWIDTH REVERSE SOLIDUS U+FF3C
    # -> "\\", etc.) DOWN to the plain ASCII forms `_check_asset_name()`
    # already recognizes as unsafe -- one canonicalization step closes the
    # whole lookalike class through the SAME existing, reviewed check,
    # rather than a second bespoke lookalike-character denylist.
    for candidate in (asset_name, unicodedata.normalize("NFKC", asset_name)):
        try:
            _check_asset_name(candidate)
        except ThemeValidationError:
            return "unsafe filename shape (traversal, reserved name, ADS, or trailing dot/space)"
    return None


def resolve_asset_path(theme_root: "str | Path", asset_name: str) -> Path:
    """Canonicalize-and-contain: turns a declared theme asset filename/
    reference into a real, contained filesystem `Path` scoped to
    `theme_root` -- the dereference-time control `SEC-CORTEXUI-9.13.0-038`
    requires (see module section header above for the full governing-
    finding text). This is the ONE seam any future binary-asset-serving
    code path must call; it must never be reimplemented ad hoc at a new
    call site.

    Two layers, in order:

    1. String-shape rejection (`_asset_dereference_rejection_reason()`):
       empty/non-string, ANY percent-encoded sequence, or an unsafe shape
       (traversal, Windows reserved device name, NTFS ADS `:`, trailing
       dot/space) on either the raw or the NFKC-normalized form. This
       layer NEVER trusts that a caller already ran `validate_manifest()`/
       `_check_asset_name()` -- it re-validates unconditionally.
    2. Filesystem containment: `theme_root` and the joined candidate are
       both canonicalized with `Path.resolve(strict=False)` (works whether
       or not the target file actually exists yet -- this function is a
       PATH-COMPUTATION control, not an existence check); the candidate
       MUST be a strict descendant of the resolved root
       (`Path.relative_to()`), or containment is asserted to have failed.
       Because `Path.resolve()` follows symlinks, a symlink planted at any
       intermediate path segment that points outside `theme_root` is
       caught by this SAME check -- there is no separate symlink-specific
       branch to bypass.

    Raises `ThemeAssetContainmentError` on either layer's failure. Never
    raises any other exception type for a hostile/malformed `asset_name`
    (a caller catching `ThemeAssetContainmentError`, or its
    `ThemeValidationError` base, sees every rejection this function can
    produce)."""
    reason = _asset_dereference_rejection_reason(asset_name)
    if reason is not None:
        raise ThemeAssetContainmentError(f"asset reference rejected at dereference time: {reason}")

    try:
        root = Path(theme_root).resolve(strict=False)
        candidate = (root / asset_name).resolve(strict=False)
    except (ValueError, OSError):
        # Megumi AMD10-109a N1: honour the docstring's "never raises any other
        # exception type for a hostile asset_name" even for a shape the string
        # checks above did not anticipate.
        raise ThemeAssetContainmentError(
            "asset reference rejected at dereference time: path could not be canonicalized"
        ) from None
    try:
        candidate.relative_to(root)
    except ValueError:
        raise ThemeAssetContainmentError(
            "asset reference rejected at dereference time: resolved path escapes the theme package root"
        ) from None
    return candidate


@dataclass(frozen=True)
class ThemeValidationReport:
    """The result of `validate_manifest()`. `as_dict()` is the plain,
    JSON-serializable summary actually stored in `theme_installations.
    validation_result` (governing §7.1, unchanged shape from the pre-P3-I
    module). `tokens`/`assets` carry the TYPED, validated payload this
    report's caller (`install_theme()`) hands to `cortex.theme_content` for
    brain.db persistence -- deliberately NOT included in `as_dict()`, so
    the control.db-stored summary blob does not duplicate the renderable
    content that now lives, once, in brain.db (T3.27a §1.3)."""

    manifest_id: str
    version: str
    risk_level: str
    creator: str
    license: str
    asset_count: int
    token_count: int
    warnings: "tuple[str, ...]"
    tokens: "Mapping[str, dict]" = field(default_factory=dict)
    assets: "tuple[str, ...]" = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "manifest_id": self.manifest_id,
            "version": self.version,
            "risk_level": self.risk_level,
            "creator": self.creator,
            "license": self.license,
            "asset_count": self.asset_count,
            "token_count": self.token_count,
            "warnings": list(self.warnings),
            "valid": True,
        }


def validate_manifest(manifest: Mapping[str, object]) -> ThemeValidationReport:
    """Ingestion-time validation of a theme manifest descriptor (T3.27b
    mandate: "schema validation, size enforcement, the rewritten no-remote-
    reference grammar (SEC-002), local-only asset validation, rejection
    taxonomy and honest failure reporting"). Raises `ThemeValidationError`
    with a specific, actionable message on ANY failure. REJECTS rather than
    sanitizes-and-accepts wherever the two would differ -- there is no
    intermediate "installed with a mangled value" state anywhere in this
    function. Never mutates `manifest`; never touches any database."""
    if not isinstance(manifest, Mapping):
        raise ThemeValidationError("manifest must be a JSON object")

    try:
        encoded = json.dumps(dict(manifest), sort_keys=True)
    except TypeError as exc:
        raise ThemeValidationError(f"manifest is not JSON-serializable: {exc}") from None
    if len(encoded.encode("utf-8")) > MAX_MANIFEST_JSON_BYTES:
        raise ThemeValidationError(f"manifest exceeds max size {MAX_MANIFEST_JSON_BYTES} bytes")

    for req_field in REQUIRED_MANIFEST_FIELDS:
        if req_field not in manifest:
            raise ThemeValidationError(f"manifest is missing required field {req_field!r}")

    manifest_id = _check_string_field(manifest["id"], "id", max_len=128)
    version = _check_string_field(manifest["version"], "version", max_len=32)
    creator = _check_string_field(manifest["creator"], "creator")
    license_field = _check_string_field(manifest["license"], "license")

    risk_level = manifest["risk_level"]
    if not isinstance(risk_level, str) or risk_level not in ALLOWED_RISK_LEVELS:
        raise ThemeValidationError(
            f"manifest field 'risk_level' must be one of {ALLOWED_RISK_LEVELS!r} "
            f"(v9.13.0 ships Level-1 visual themes only), got {risk_level!r}"
        )

    source = manifest.get("source")
    if source is not None:
        _check_string_field(source, "source")
    compatibility_range = manifest.get("compatibility_range")
    if compatibility_range is not None:
        _check_string_field(compatibility_range, "compatibility_range", max_len=64)

    assets_raw = manifest.get("assets", [])
    if not isinstance(assets_raw, Sequence) or isinstance(assets_raw, (str, bytes)):
        raise ThemeValidationError("manifest field 'assets' must be a list of filenames")
    if len(assets_raw) > MAX_ASSETS:
        raise ThemeValidationError(f"manifest declares more than {MAX_ASSETS} assets")
    for asset_name in assets_raw:
        _check_asset_name(asset_name)
    assets = tuple(assets_raw)

    tokens_raw = manifest.get("tokens", {})
    if not isinstance(tokens_raw, Mapping):
        raise ThemeValidationError("manifest field 'tokens' must be an object")
    if len(tokens_raw) > MAX_TOKENS:
        raise ThemeValidationError(f"manifest declares more than {MAX_TOKENS} tokens")
    typed_tokens: "dict[str, dict]" = {}
    for token_name, token_value in tokens_raw.items():
        if not isinstance(token_name, str) or not token_name:
            raise ThemeValidationError("every token name must be a non-empty string")
        lowered = token_name.lower()
        if any(lowered.startswith(prefix) or lowered == prefix for prefix in RESERVED_TOKEN_PREFIXES):
            raise ThemeValidationError(
                f"token {token_name!r} is RESERVED against the Level-1 accent-hue "
                f"derivation system and cannot be declared by a theme manifest"
            )
        spec = TOKEN_VOCABULARY.get(lowered)
        if spec is None:
            raise ThemeValidationError(
                f"token {token_name!r} is not part of the closed theme-token vocabulary "
                f"(version {TOKEN_VOCABULARY_VERSION}); known keys: "
                f"{sorted(TOKEN_VOCABULARY)!r}"
            )
        typed_tokens[lowered] = _parse_token_value(token_name, spec, token_value)

    warnings: "list[str]" = []
    if not assets:
        warnings.append("manifest declares no local assets")

    return ThemeValidationReport(
        manifest_id=manifest_id,
        version=version,
        risk_level=risk_level,
        creator=creator,
        license=license_field,
        asset_count=len(assets),
        token_count=len(tokens_raw),
        warnings=tuple(warnings),
        tokens=typed_tokens,
        assets=assets,
    )


def compute_manifest_hash(manifest: Mapping[str, object]) -> str:
    """Deterministic sha256 hex digest of the manifest's canonical
    (sort_keys) JSON encoding -- `theme_installations.content_hash`
    (governing §7.1, unchanged, T3.27a §2: an audit/provenance hash of
    "exactly what was submitted", distinct in kind from
    `package_content_hash` below)."""
    encoded = json.dumps(dict(manifest), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def compute_package_content_hash(tokens: Mapping[str, dict], assets: Sequence[str]) -> str:
    """sha256 over the canonical JSON of `{"tokens": <typed>, "assets":
    <sorted names>}` -- the content-addressing key into
    `cortex.theme_content`'s brain.db tables (T3.27a §2). A function of the
    RENDERABLE content alone, never manifest identity/creator/license, so
    two installs with byte-identical typed tokens/assets but different
    `id`/`creator` share one brain.db package row (real dedup) while still
    getting two distinct `theme_installations` rows and two distinct
    `content_hash` values (correct: different installations of the same
    content)."""
    payload = {"tokens": dict(sorted(tokens.items())), "assets": sorted(assets)}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _row_to_dict(row) -> dict:
    return dict(row)


_LIST_COLUMNS = (
    "manifest_id, source, creator, license, content_hash, "
    "validation_result, activation_state, installed_at, "
    "package_content_hash, content_state"
)


def list_themes(conn) -> "list[dict]":
    """Every `theme_installations` row, most-recently-installed first --
    the gallery's own read (T3.27a/e mandate: "gallery contract")."""
    rows = conn.execute(
        f"SELECT {_LIST_COLUMNS} FROM theme_installations "
        "ORDER BY installed_at DESC, manifest_id ASC"
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_theme(conn, manifest_id: str) -> dict:
    row = conn.execute(
        f"SELECT {_LIST_COLUMNS} FROM theme_installations WHERE manifest_id = ?",
        (manifest_id,),
    ).fetchone()
    if row is None:
        raise ThemeNotFoundError(f"no installed theme with id {manifest_id!r}")
    return _row_to_dict(row)


def _installed_theme_count(conn) -> int:
    row = conn.execute("SELECT COUNT(*) FROM theme_installations").fetchone()
    return int(row[0])


def install_theme(conn, manifest: Mapping[str, object], *, source: str = "local", brain_conn) -> dict:
    """Validates `manifest`, writes its renderable content to brain.db
    (via `cortex.theme_content.write_package_content`, HARD-FAIL -- module
    docstring), and ONLY THEN inserts one `theme_installations` row with
    `activation_state="installed"` (not yet active) and
    `content_state="ready"`. `brain_conn` is a REQUIRED keyword-only
    argument (an already-open `sqlite3.Connection` against brain.db, opened
    by the caller -- this module never opens one itself, preserving RISK
    REGISTER ITEM 3's "never opens a brain.db connection" half while still
    letting the caller satisfy the hard-fail write-order requirement).

    Raises `ThemeValidationError` on any ingestion failure (no row of any
    kind is ever written). Raises `ThemeAlreadyInstalledError` if
    `manifest["id"]` already has a row. Raises `ThemeError` (or lets a
    `cortex.theme_content` exception propagate) if the brain.db content
    write fails -- in that case NO `control.db` row is ever written
    either, so `install_theme()` never leaves a `theme_installations` row
    pointing at content that does not exist.

    SEC-CORTEXUI-9.13.0-041 remediation (Megumi, 2026-08-19 P3-I review):
    the duplicate-manifest-id check, the installed-theme cap check, and the
    final INSERT below all run inside ONE `BEGIN IMMEDIATE` transaction, so
    no other connection can interleave a write between the checks and the
    insert. A bare SQLite `SELECT` (the pre-fix shape) takes no lock at
    all -- only a write statement does, and only when it executes -- so N
    concurrent callers (the real service opens one connection per request)
    could all read "room under the cap" before any of them committed,
    defeating the cap by however many callers raced rather than by one.
    The `write_package_content` brain.db call is deliberately kept INSIDE
    this same lock rather than only around the final INSERT: Megumi's own
    remediation note says either placement "preserves the hard-fail
    ordering," and keeping it inside closes the race entirely instead of
    merely narrowing its window -- for a small, local-disk write on a
    single-owner desktop install, the extra lock-hold time is negligible.
    `sqlite3.IntegrityError` on the `manifest_id` PRIMARY KEY is also mapped
    to `ThemeAlreadyInstalledError` as defense-in-depth (Megumi's
    remediation note): it can no longer actually fire given the lock above
    closes the duplicate-id race too, but a second, independent layer costs
    nothing and protects against a future caller that bypasses this
    function's own existence check by some other path.
    """
    report = validate_manifest(manifest)
    content_hash = compute_manifest_hash(manifest)
    package_content_hash = compute_package_content_hash(report.tokens, report.assets)

    # HARD-FAIL ORDERING (module docstring / Megumi ruling 10.1): brain.db
    # MUST durably persist the package content BEFORE any control.db row
    # exists. `write_package_content` is imported lazily to avoid this
    # control.db-scoped module importing brain.db machinery at module load
    # time (only this one function needs it).
    from .. import theme_content as _theme_content

    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT 1 FROM theme_installations WHERE manifest_id = ?", (report.manifest_id,)
        ).fetchone()
        if existing is not None:
            raise ThemeAlreadyInstalledError(
                f"a theme with id {report.manifest_id!r} is already installed"
            )
        if _installed_theme_count(conn) >= MAX_INSTALLED_THEMES:
            raise ThemeValidationError(
                f"cannot install {report.manifest_id!r}: {MAX_INSTALLED_THEMES} theme "
                f"installation limit reached -- remove an installed theme first"
            )

        try:
            _theme_content.write_package_content(
                brain_conn,
                package_content_hash,
                tokens=report.tokens,
                assets=report.assets,
                risk_level=report.risk_level,
            )
        except ThemeError:
            raise
        except Exception as exc:  # noqa: BLE001 - wrapped, never left as a raw brain.db exception
            raise ThemeError(
                f"failed to persist theme package content for {report.manifest_id!r}: {exc}"
            ) from exc

        now = _utc_now_iso()
        conn.execute(
            "INSERT INTO theme_installations "
            "(manifest_id, source, creator, license, content_hash, validation_result, "
            " activation_state, installed_at, package_content_hash, content_state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report.manifest_id,
                source,
                report.creator,
                report.license,
                content_hash,
                json.dumps(report.as_dict()),
                "installed",
                now,
                package_content_hash,
                "ready",
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.execute("ROLLBACK")
        raise ThemeAlreadyInstalledError(
            f"a theme with id {report.manifest_id!r} is already installed"
        ) from exc
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.commit()
    return get_theme(conn, report.manifest_id)


def set_activation_state(conn, manifest_id: str, state: str) -> dict:
    """Raw `theme_installations.activation_state` write.

    T3.27d / `DESIGN-002` (BREAKING CHANGE from the pre-P3-I module): this
    function NO LONGER calls `conn.commit()`. The theme row and
    `effective_preferences.active_theme` must move together, inside ONE
    transaction owned by the CALLER (the facade layer's `activate_theme`/
    `deactivate_theme`/`revert_to_professional`) -- this function only ever
    issues the one `UPDATE` it owns; every caller is responsible for its
    own `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK` around this call."""
    get_theme(conn, manifest_id)  # raises ThemeNotFoundError if absent
    conn.execute(
        "UPDATE theme_installations SET activation_state = ? WHERE manifest_id = ?",
        (state, manifest_id),
    )
    return get_theme(conn, manifest_id)


def deactivate_all(conn) -> None:
    """Sets every currently-`active` row back to `installed`.

    T3.27d / `DESIGN-002`: NO LONGER calls `conn.commit()` -- see
    `set_activation_state()`'s docstring above for the single-transaction-
    owner contract this function now participates in rather than owns."""
    conn.execute(
        "UPDATE theme_installations SET activation_state = 'installed' "
        "WHERE activation_state = 'active'"
    )


def _count_installations_referencing_content_hash(conn, package_content_hash: str) -> int:
    """How many `theme_installations` rows (control.db) still reference
    `package_content_hash`. Used by `remove_theme()`'s orphan-GC check
    (SEC-CORTEXUI-9.13.0-039) -- a live `COUNT(*)` JOIN-equivalent against
    control.db, matching the design doc's own "compute orphan status by
    live JOIN against control.db, never an incrementally-maintained
    counter" guidance (§9.2), applied here at the single-row scale
    `remove_theme()` needs rather than a full-table sweep."""
    row = conn.execute(
        "SELECT COUNT(*) FROM theme_installations WHERE package_content_hash = ?",
        (package_content_hash,),
    ).fetchone()
    return int(row[0])


def _gc_orphaned_package_content(brain_conn, package_content_hash: str) -> None:
    """Deletes the brain.db `theme_packages` row (and its child
    `theme_package_token_values`/`theme_package_assets` rows) for
    `package_content_hash`. Caller MUST have already verified (via
    `_count_installations_referencing_content_hash() == 0`) that no
    control.db `theme_installations` row references this hash before
    calling -- this function performs the delete unconditionally, it does
    not itself re-check.

    Deliberately its OWN, separately-committed `BEGIN IMMEDIATE`/`COMMIT`
    transaction on `brain_conn` -- NOT coupled into one atomic
    cross-database operation with the control.db removal that has already
    committed by the time this runs. The design doc (§6.2) is explicit that
    eagerly deleting brain.db content inline with the control.db delete
    reintroduces the same cross-database atomicity problem
    `install_theme()`'s own hard-fail write-BEFORE-control-row ordering
    exists to avoid, just in the opposite direction. If this delete fails,
    is skipped (`brain_conn` omitted), or the process exits before it runs,
    the row is simply left orphaned -- exactly the pre-existing, disclosed,
    SEC-CORTEXUI-9.13.0-039 deferred state, bounded by the 32-installation
    cap (`MAX_INSTALLED_THEMES`) per Megumi's own threat-model note -- to
    be reclaimed by a LATER removal's own check or a future
    classify-then-reap sweep (design doc §9.2); never a correctness
    regression, only a missed opportunistic cleanup."""
    brain_conn.execute("BEGIN IMMEDIATE")
    try:
        brain_conn.execute(
            "DELETE FROM theme_package_token_values WHERE package_content_hash = ?",
            (package_content_hash,),
        )
        brain_conn.execute(
            "DELETE FROM theme_package_assets WHERE package_content_hash = ?",
            (package_content_hash,),
        )
        brain_conn.execute(
            "DELETE FROM theme_packages WHERE package_content_hash = ?",
            (package_content_hash,),
        )
        brain_conn.execute("COMMIT")
    except Exception:
        brain_conn.execute("ROLLBACK")
        raise


def _end_gc_transaction(conn, statement: str, package_content_hash: str) -> bool:
    """Terminates the orphan-GC's control.db transaction with `statement`
    (`"COMMIT"` or `"ROLLBACK"`), guaranteeing the two things the raw
    `conn.execute(statement)` calls this replaces guaranteed NEITHER of
    (`BUG-THEMEGCCOMMIT-9.13.0-001`):

    1. NOTHING ESCAPES. A terminating statement can itself fail -- the case
       AMD10-38's own structure missed by putting `COMMIT` in an `else:`
       clause the surrounding `except` does not cover. control.db runs under
       a rollback journal (`control/store.py` never sets WAL), so `COMMIT`
       must upgrade RESERVED -> EXCLUSIVE, and any concurrent SHARED reader
       blocks that upgrade until `busy_timeout` expires and SQLite returns
       SQLITE_BUSY (`sqlite3.OperationalError: database is locked`).
       control.db also carries `siem_events`, `notification_events` and
       `effective_preferences`, so entirely unrelated Cortex UI reads contend
       on the SAME file. `remove_theme()`'s caller-visible `DELETE` has
       ALREADY committed by the time this runs, so letting such an error out
       reports a FAILURE for an uninstall that genuinely SUCCEEDED (and the
       caller's retry then hits `ThemeNotFoundError`, the row being gone) --
       precisely the "opportunistic cleanup must never turn a successful
       `remove_theme()` into a reported error" contract AMD10-30-R
       established and this module's own docstrings promise.

    2. `conn` IS LEFT OUT OF A TRANSACTION. SQLITE_BUSY on `COMMIT` does NOT
       end the transaction (measured: `conn.in_transaction` is still `True`
       afterwards), so merely swallowing the error would hand the caller back
       a connection still holding a RESERVED lock and block every subsequent
       writer on it. A failed terminating statement is therefore followed by
       a best-effort `ROLLBACK` to force the transaction closed. Only if THAT
       also fails is the connection left as SQLite left it -- logged (the
       wording follows `conn.in_transaction`: an already-ended transaction
       holds no lock, an open one may; CODE-THEMEGCLOGWRONG-9.13.0-P3-001),
       and bounded by the caller's own connection teardown.

    INVARIANT this function's ROLLBACK fallback relies on, and which the
    guarded block in `_gc_orphaned_package_content_if_still_unreferenced()`
    states at its source: that transaction never WRITES control.db, so
    COMMIT and ROLLBACK are semantically interchangeable terminators here
    (CODE-THEMEGCREADONLY-9.13.0-P3-001).

    Returns `True` if `statement` itself succeeded, `False` otherwise. Never
    raises: this is the whole point of the function."""
    try:
        conn.execute(statement)
        return True
    except Exception:
        _logger.warning(
            "remove_theme: could not %s the control.db transaction of the "
            "opportunistic orphan-content GC (package_content_hash=%r); the "
            "uninstall itself already committed and still stands "
            "(BUG-THEMEGCCOMMIT-9.13.0-001)",
            statement.lower(),
            package_content_hash,
            exc_info=True,
        )
        if statement != "ROLLBACK":
            try:
                conn.execute("ROLLBACK")
            except Exception:
                # CODE-THEMEGCLOGWRONG-9.13.0-P3-001: the wording MUST follow
                # the connection's actual state. When SQLite has ALREADY
                # auto-rolled-back (the SQLITE_FULL / SQLITE_IOERR path, the
                # likeliest real way a ROLLBACK then fails) `in_transaction`
                # is False and no lock is stranded; the previous fixed wording
                # ("could not be closed at all / left as SQLite left it")
                # was false there and sent an incident responder hunting a
                # lock that does not exist.
                try:
                    still_open = bool(conn.in_transaction)
                except Exception:
                    still_open = None
                if still_open is None:
                    state = (
                        "whether the transaction is still open could not be "
                        "determined, so a write lock may still be held"
                    )
                elif still_open:
                    state = (
                        "the transaction is still open, so the connection may "
                        "still hold its control.db write lock until the "
                        "caller's own teardown releases it"
                    )
                else:
                    state = (
                        "SQLite had already ended the transaction, so no "
                        "write lock is stranded"
                    )
                _logger.warning(
                    "remove_theme: the opportunistic orphan-content GC's "
                    "terminating statement and its fallback ROLLBACK both "
                    "failed (package_content_hash=%r); %s "
                    "(BUG-THEMEGCCOMMIT-9.13.0-001)",
                    package_content_hash,
                    state,
                    exc_info=True,
                )
    return False


def _gc_orphaned_package_content_if_still_unreferenced(conn, brain_conn, package_content_hash: str) -> None:
    """SEC-CORTEXUI-9.13.0-P2-008 remediation (task AMD10-38, Toji
    2026-09-06 CODE-003 -- supersedes/corrects Megumi's own prior
    `accepted-p3` disposition on `SEC-CORTEXUI-9.13.0-P3-005`): closes the
    window between `remove_theme()`'s reference recount and its brain.db
    reclaim, WITHOUT coupling the two databases into one atomic
    cross-database transaction (the governing spec's §6.2 objection to that
    shape, named in `_gc_orphaned_package_content()`'s own docstring, still
    applies and is still honoured here).

    The pre-fix shape ran the recount and the reclaim under NO lock at all
    (a bare `SELECT`, then a separately-committed `brain_conn` transaction).
    `install_theme()` already takes a `conn.execute("BEGIN IMMEDIATE")`
    write lock on control.db around its own duplicate-id check, cap check,
    and INSERT (SEC-CORTEXUI-9.13.0-041). This function takes that SAME
    lock, on the SAME `conn` (i.e. the same control.db file another
    connection's `install_theme()` call also locks) around its own
    recount + reclaim decision, so a concurrent `install_theme()` call for
    the SAME `package_content_hash` can never commit strictly between the
    two: its own `BEGIN IMMEDIATE` blocks on this function's write lock
    (real SQLite file-level RESERVED-lock contention) for as long as this
    transaction is open.

    This closes the window in both possible resulting orders:
      - If a racing `install_theme()` commits its new reference BEFORE this
        function's `BEGIN IMMEDIATE` succeeds, the recount below correctly
        observes it and this function skips the reclaim.
      - If this function's `BEGIN IMMEDIATE` succeeds first and the recount
        observes zero references, any racing `install_theme()` call is
        blocked until this transaction commits (or rolls back) and releases
        the lock. Even though the reclaim below may still legitimately
        proceed, the racing install's own `write_package_content()` call
        (which `install_theme()` always makes BEFORE its INSERT, per the
        HARD-FAIL ordering) is idempotent and content-addressed
        (`theme_content.write_package_content`: a no-op if the row already
        exists, a fresh INSERT if it does not) -- so if that install then
        proceeds against a hash whose content was just reclaimed, its own
        write re-materializes exactly the content it needs. Every
        interleaving therefore ends with the still-referenced theme's
        content present.

    Any exception -- from acquiring the lock, the recount, the reclaim
    itself, or (`BUG-THEMEGCCOMMIT-9.13.0-001`) from the statement that
    TERMINATES this function's own transaction, `_end_gc_transaction()`'s
    concern; the enumeration here originally stopped one item short, and a
    terminating statement failing is exactly what then escaped -- is caught,
    logged (never a silent swallow: this restructuring
    is what SEC-CORTEXUI-9.13.0-P3-008's accepted-p3 finding names as the
    place to fix its bare `except Exception: pass`), and never raised: this
    remains, exactly as before this fix, an OPPORTUNISTIC cleanup that must
    never turn a successful `remove_theme()` call into a reported error
    (AMD10-30-R). A lock-acquisition failure or a reclaim failure both
    leave the row orphaned for a later removal's own check or a future
    classify-then-reap sweep (design doc §9.2) -- never a correctness
    regression on the uninstall itself."""
    try:
        conn.execute("BEGIN IMMEDIATE")
    except Exception:
        _logger.warning(
            "remove_theme: could not acquire the control.db write lock for "
            "the opportunistic orphan-content GC (package_content_hash=%r); "
            "leaving the row orphaned for a later removal's own check "
            "(SEC-CORTEXUI-9.13.0-P2-008)",
            package_content_hash,
            exc_info=True,
        )
        return

    # CODE-THEMEGCREADONLY-9.13.0-P3-001 -- LOAD-BEARING INVARIANT: this
    # `BEGIN IMMEDIATE` transaction on control.db NEVER WRITES control.db.
    # The recount is a SELECT; the reclaim runs on `brain_conn`, in its own
    # brain.db transaction. The transaction exists only to HOLD control.db's
    # write lock so a racing `install_theme()` cannot commit between the
    # recount and the reclaim. That is exactly why the ROLLBACK fallback in
    # `_end_gc_transaction()` survives the contention that broke the COMMIT
    # (rolling back a transaction with no dirty pages only releases locks),
    # and why COMMIT and ROLLBACK are semantically interchangeable as
    # terminators here. DO NOT add a control.db write (INSERT / UPDATE /
    # DELETE) inside this block: it would silently make that ROLLBACK capable
    # of failing under the very contention it exists to survive, and would
    # make the two terminators mean different things.
    try:
        if _count_installations_referencing_content_hash(conn, package_content_hash) == 0:
            _gc_orphaned_package_content(brain_conn, package_content_hash)
    except Exception:
        # Logged BEFORE the transaction is terminated, so the ORIGINAL cause
        # is on the record even if the termination itself then misbehaves.
        _logger.warning(
            "remove_theme: opportunistic orphan-content GC failed for "
            "package_content_hash=%r; leaving the row orphaned for a later "
            "removal's own check (SEC-CORTEXUI-9.13.0-P2-008)",
            package_content_hash,
            exc_info=True,
        )
        _end_gc_transaction(conn, "ROLLBACK", package_content_hash)
    else:
        _end_gc_transaction(conn, "COMMIT", package_content_hash)


def remove_theme(conn, manifest_id: str, *, brain_conn=None) -> None:
    """Deletes the `theme_installations` row. Raises `ThemeInUseError` if
    the theme is currently `active`. Deliberately UNCHANGED from the pre-
    P3-I module for the control.db delete itself (still its own
    single-statement commit) -- removal never participates in the
    `DESIGN-002` activation invariant (it never touches
    `effective_preferences`), so it has no cross-write atomicity concern to
    fix there.

    SEC-CORTEXUI-9.13.0-039 remediation (task AMD10-30 item b): `brain_conn`
    is now an OPTIONAL keyword-only argument (an already-open
    `sqlite3.Connection` against brain.db, opened by the caller -- this
    module still never opens one itself, preserving the same RISK REGISTER
    ITEM 3 invariant `install_theme()`'s own docstring names). When
    provided, AFTER the control.db row is deleted and committed, this
    function checks whether any OTHER `theme_installations` row still
    references the removed row's `package_content_hash`; if none does, the
    now-orphaned brain.db `theme_packages` row (and its child rows) is
    garbage-collected. When `brain_conn` is omitted (the pre-existing call
    shape, still fully supported and unchanged in behavior), the brain.db
    content row is left in place exactly as before this fix -- a strictly
    additive, backward-compatible capability, never a required-parameter
    breaking change. A pre-migration row with no `package_content_hash`
    (`content_state == 'unavailable'`) has nothing to garbage-collect and
    is silently skipped either way.

    SEC-CORTEXUI-9.13.0-P2-008 remediation (task AMD10-38): the recount and
    reclaim below are delegated to
    `_gc_orphaned_package_content_if_still_unreferenced()`, which
    coordinates them against `install_theme()`'s own control.db write lock
    -- see that function's own docstring for why this closes the
    Toji-2026-09-06-CODE-003 concurrent-install data-loss window without
    reintroducing the cross-database atomicity problem the governing spec
    §6.2 already rules out."""
    row = get_theme(conn, manifest_id)  # raises ThemeNotFoundError if absent
    if row["activation_state"] == "active":
        raise ThemeInUseError(
            f"theme {manifest_id!r} is currently active -- deactivate it first"
        )
    package_content_hash = row.get("package_content_hash")
    conn.execute("DELETE FROM theme_installations WHERE manifest_id = ?", (manifest_id,))
    conn.commit()

    # AMD10-30-R (Megumi remediation review, MF-AMD10-30-01 follow-up): the
    # control.db removal above has ALREADY committed by this point -- it is
    # the action the caller asked for and it already succeeded. Everything
    # from here on is purely OPPORTUNISTIC cleanup of a separate database;
    # a failure must never surface as a failure of the removal itself.
    if brain_conn is not None and package_content_hash:
        _gc_orphaned_package_content_if_still_unreferenced(conn, brain_conn, package_content_hash)
