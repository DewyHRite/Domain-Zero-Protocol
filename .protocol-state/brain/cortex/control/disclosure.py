"""Disclosure receipts: write-path scaffolding for governing spec §7.1's
`disclosure_receipts` table (v9.13.0 UI-10, engineering plan row UI-10,
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` line ~123).

**Scope is scaffolding only** (design §3.10 I5's disposition, restated in the
table's own DDL comment in `store.py`): "no persona ships to generate a
receipt" in v9.13.0, so this module's write path exists and is fully
functional, but nothing in this release calls it. That is a deliberate,
disclosed property of this task, not a gap -- the write path is proven by
this module's own tests, not by a live caller.

Governing spec §7.1: "`disclosure_receipts`: disclosure identifier, exact
version/hash, accepted or revoked state, local UTC instant, and applicable
pack identifier." The table's shape (owned by UI-05's `store.py`) is:

    disclosure_id  TEXT NOT NULL
    version_hash   TEXT NOT NULL
    state          TEXT NOT NULL
    occurred_at    TEXT NOT NULL
    pack_id        TEXT
    PRIMARY KEY (disclosure_id, version_hash)

RISK REGISTER ITEM 3 (inherited from `store.py`/`owner_identity.py`/
`profile.py`'s module docstrings, and directly applicable here): this module
never imports `store.py`'s `brain.db` engine, opens a `brain.db` connection,
or depends on the vector/embedding stack. Every function here operates
purely on the `sqlite3.Connection` its caller already opened against
`control.db` (e.g. via `cortex.control.store.connect()`).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone

from ..errors import DisclosureValidationError

# "accepted or revoked state" (governing §7.1) -- a closed two-value enum,
# not free text. A future disclosure lifecycle state (if ever needed) is a
# design change to this set, not a caller-supplied string.
RECEIPT_STATES = frozenset({"accepted", "revoked"})

# Disclosure/version/pack identifiers are opaque-but-structured tokens (the
# same "identifier, not free text" posture governing §7.1 describes for every
# `disclosure_receipts` column except the timestamp) -- bounded length,
# allowlist charset, no control characters, no path or free-text shapes.
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

_MAX_ID_LEN = 128


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    (governing spec §7.5; the same format `owner_identity.py`'s and
    `profile.py`'s `_utc_now_iso()` helpers already use)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_id(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise DisclosureValidationError(f"{field_name} must be a non-empty string")
    if len(value) > _MAX_ID_LEN:
        raise DisclosureValidationError(
            f"{field_name} exceeds max length {_MAX_ID_LEN} "
            f"(rejected, never truncated)"
        )
    if not _ID_RE.match(value):
        raise DisclosureValidationError(
            f"{field_name} must match {_ID_RE.pattern!r} (opaque identifier "
            f"shape, not free text)"
        )
    return value


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {
        "disclosure_id": row["disclosure_id"],
        "version_hash": row["version_hash"],
        "state": row["state"],
        "occurred_at": row["occurred_at"],
        "pack_id": row["pack_id"],
    }


def record_receipt(
    conn: sqlite3.Connection,
    *,
    disclosure_id: str,
    version_hash: str,
    state: str,
    pack_id: "str | None" = None,
    occurred_at: "str | None" = None,
) -> dict:
    """Write (or update) one disclosure receipt row, keyed by
    `(disclosure_id, version_hash)` -- the table's own primary key. Accepting
    a fresh `state` for an existing `(disclosure_id, version_hash)` pair is
    the accepted<->revoked transition governing §7.1 describes; this is an
    upsert, not an append-only ledger (unlike `siem_events`/`profile_revisions`,
    nothing in governing §7.1 requires `disclosure_receipts` to retain prior
    states -- the CURRENT state per exact disclosure version is what §6.3's
    "legal acceptance required" gate and §7.1's disclosure-state identifiers
    in the Cortex mirror actually need).

    Raises `DisclosureValidationError` on any malformed input. Never accepts
    an unknown keyword argument -- the signature above is the closed set of
    fields this table has, matching `store.py`'s DDL exactly.
    """
    disclosure_id = _validate_id(disclosure_id, "disclosure_id")
    version_hash = _validate_id(version_hash, "version_hash")
    if state not in RECEIPT_STATES:
        raise DisclosureValidationError(
            f"state must be one of {sorted(RECEIPT_STATES)!r}, got {state!r}"
        )
    if pack_id is not None:
        pack_id = _validate_id(pack_id, "pack_id")
    if occurred_at is not None:
        if not isinstance(occurred_at, str) or not occurred_at:
            raise DisclosureValidationError("occurred_at must be a non-empty string")
    else:
        occurred_at = _utc_now_iso()

    conn.execute(
        "INSERT INTO disclosure_receipts "
        "(disclosure_id, version_hash, state, occurred_at, pack_id) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(disclosure_id, version_hash) DO UPDATE SET "
        " state = excluded.state, "
        " occurred_at = excluded.occurred_at, "
        " pack_id = excluded.pack_id",
        (disclosure_id, version_hash, state, occurred_at, pack_id),
    )
    conn.commit()
    return {
        "disclosure_id": disclosure_id,
        "version_hash": version_hash,
        "state": state,
        "occurred_at": occurred_at,
        "pack_id": pack_id,
    }


def get_receipt(
    conn: sqlite3.Connection, disclosure_id: str, version_hash: str
) -> "dict | None":
    """Read one receipt by its exact `(disclosure_id, version_hash)` primary
    key. Returns `None` if absent -- an empty table (the v9.13.0 norm, since
    no persona ships) is a normal, non-error state, never raised."""
    row = conn.execute(
        "SELECT disclosure_id, version_hash, state, occurred_at, pack_id "
        "FROM disclosure_receipts WHERE disclosure_id = ? AND version_hash = ?",
        (disclosure_id, version_hash),
    ).fetchone()
    if row is None:
        return None
    return _row_to_dict(row)


def list_receipts(
    conn: sqlite3.Connection, *, disclosure_id: "str | None" = None
) -> "list[dict]":
    """All receipts, optionally filtered to one `disclosure_id` (across its
    various `version_hash` rows). Returns `[]` on an empty/unpopulated table
    -- the expected v9.13.0 shape, never an error."""
    if disclosure_id is not None:
        rows = conn.execute(
            "SELECT disclosure_id, version_hash, state, occurred_at, pack_id "
            "FROM disclosure_receipts WHERE disclosure_id = ? "
            "ORDER BY disclosure_id, version_hash",
            (disclosure_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT disclosure_id, version_hash, state, occurred_at, pack_id "
            "FROM disclosure_receipts ORDER BY disclosure_id, version_hash"
        ).fetchall()
    return [_row_to_dict(row) for row in rows]
