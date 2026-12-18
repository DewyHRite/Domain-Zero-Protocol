"""`siem_events` local hash-chain: canonical serialization, genesis anchor,
chain computation, break detection, and the authorized chain-reset marker.

v9.13.0 UI-80, engineering plan row UI-80 (size M): "Hash-chain (`prev_hash`)
implementation + chain-break detection + dashboard integrity indicator
hook." Carries `SEC-SIEM-9.13.0-006` (P2: tamper-EVIDENCE for the local
`siem_events` store, disclosed as evidence-not-prevention per the `secid`
D11 residual-disclosure standard) and the chain-reset-marker half of
Sukuna's condition C7 (governing spec §8.1: "an authorized purge writes a
chain-reset marker rather than silently restarting the chain").

Governing documents:
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §2.2 (Tampering: "prev_hash -- a hash of the previous row's canonical
    serialization... forming a local hash chain. Deletion, reordering, or
    in-place edit breaks the chain at the point of tampering"), §3.2
    (`prev_hash` in the common envelope; "Not exported -- this is a local
    store integrity mechanism, not part of the portable event"), §8.1/C7
    (the chain-reset-marker requirement this module's
    `write_chain_reset_marker()` implements).
  - `cortex/control/audit.py` (UI-10) -- the authoritative, structurally
    closed `siem_events` writer this module is called FROM (for the normal
    per-row chain-compute step) and calls INTO (for the reset-marker's own
    write, via a deferred import -- see that function's own docstring for
    why the import is deferred, not top-level).

===========================================================================
WHY THIS IS A SEPARATE MODULE FROM `audit.py`, NOT A NEW PARAMETER ON IT
===========================================================================
`audit.py`'s own module docstring, written at UI-10 scaffolding time,
disclosed the choice explicitly: "UI-80 will either add a chaining wrapper
around this writer or an internal chain-computing step inside it." This
module implements the INTERNAL-STEP option: `record_event()`'s own closed,
keyword-only signature is UNCHANGED (still no `prev_hash` parameter --
proven by `tests/brain/test_siem_hash_chain.py::
TestChainLinkage::test_record_event_no_prev_hash_parameter_exists`), but its
body now calls `next_prev_hash()` below, inside the same `BEGIN
IMMEDIATE`/`COMMIT` transaction as its own INSERT, before writing the row.

This was chosen over a wrapper for one concrete reason: EVERY existing
`siem_events` write path already funnels through `audit.record_event()` --
`telemetry_ingest.ingest()` (UI-79) calls `_audit.record_event(conn,
**kwargs)` directly, and `siem_direct.emit_direct()` (UI-75) does the same.
Neither module needed a single call-site change for this task. A wrapper
option would have required either (a) rewriting both of those already-
shipped, already-tested modules to call a NEW `audit_chain.record_chained_
event()` entry point instead of `audit.record_event()` directly, or (b)
leaving them calling the unchained function and silently NOT chaining two
of the three write paths -- which would violate this task's own dispatch
requirement to "chain ALL of these write paths uniformly." The internal-step
option chains every existing and future caller of `record_event()` for
free, with zero call-site changes anywhere in the codebase.

===========================================================================
CANONICAL SERIALIZATION -- exact, byte-level definition
===========================================================================
The canonical form of a `siem_events` row is:

    json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        .encode("utf-8")

where `payload` is a dict containing EXACTLY the 16 non-`prev_hash` columns
of `siem_events` (`_CANONICAL_FIELDS` below, deliberately enumerated rather
than "every key except prev_hash" -- so a future column added anywhere else
in the row dict can never silently join the canonical form without a
deliberate edit here), with any field the row does not carry represented as
JSON `null` (Python `None`).

`sort_keys=True` makes the INPUT dict's own key order irrelevant (verified
directly: `TestCanonicalSerialization::test_key_order_independence`).
`separators=(",", ":")` removes the default `json.dumps` whitespace, and
`ensure_ascii=True` guarantees every non-ASCII character (there should never
be one, given the closed-enum/allowlist-charset discipline every field
already passed through `audit.py`'s own validators, but this is a second,
independent layer of the same "structural, not just conventional" discipline
that discipline itself follows) is escaped identically regardless of the
platform's default encoding. Both choices exist so two different Python
processes/platforms/locales computing the SAME row's canonical form always
produce IDENTICAL bytes -- a hash chain is worthless if its own
serialization is not byte-reproducible.

===========================================================================
VERSIONING -- reuses `schema_version`, no new column needed
===========================================================================
The design brief asks for a canonical-serialization format that is
"versioned... a future serialization change must not silently break
historical chain verification." Rather than adding a NEW column (which the
dispatch explicitly forbids -- "audit.py's closed keyword-only signature and
the 17-column closed envelope MUST survive... do not touch store.py's
DDL"), this module reuses the `schema_version` column EVERY `siem_events`
row already carries (SIEM design §3.2: "A breaking schema change increments
this"). `_CANONICAL_SERIALIZERS`/`_GENESIS_ANCHOR_BY_VERSION` are dicts keyed
by `schema_version`; `canonical_serialize()`/`genesis_hash()` look up the
algorithm for a row's (or the writer's current) `schema_version` rather than
assuming one hard-coded format forever. A future `SCHEMA_VERSION` bump that
changes the envelope shape adds a NEW entry to both maps in the SAME change
(never edits the existing one) -- old rows keep verifying under the
algorithm that was actually used to write them, and `verify_chain()` picks
the right one per row automatically. `UnknownCanonicalSchemaVersionError`
(`cortex/errors.py`) is the fail-closed guard for a row (or write) whose
`schema_version` has no registered entry -- see that class's own docstring
for why it is unreachable via any real v9.13.0 call path today.

`audit_chain.py` deliberately does NOT import `audit.SCHEMA_VERSION` at
module level to derive its own maps' keys automatically -- `_audit.py`
imports THIS module (for `next_prev_hash()`), so a reverse top-level import
here would be circular. `1` is written as a literal key in both maps
instead, a disclosed value-level mirror of `audit.SCHEMA_VERSION` (the SAME
"mirror the shape, not the import" convention `audit.py`'s own module
docstring already establishes for `scripts/idgov/grammar.py`), pinned honest
by `TestCanonicalSerialization::
test_serializer_registry_is_in_lockstep_with_audit_schema_version`, which
DOES import both modules (a test file has no circularity constraint).

===========================================================================
GENESIS ANCHOR -- the first row's prev_hash
===========================================================================
The very first row ever written to a `siem_events` table has no real
predecessor. Rather than special-casing `prev_hash IS NULL` as "valid" for
row 1 (which would mean `verify_chain()` has to treat two different values
-- NULL and a real hash -- as both potentially "correct" depending on
position, weakening the invariant), this module gives row 1 a real,
deterministic, documented anchor: `prev_hash` = SHA-256 of a fixed genesis
constant (`_GENESIS_ANCHOR_BY_VERSION[schema_version]`, currently
`b"DZP-SIEM-CHAIN-GENESIS-v1"`). EVERY row's `prev_hash` is therefore always
a real 64-hex-char SHA-256 digest, never NULL, never a special case --
`next_prev_hash()` and `verify_chain()` share exactly one rule: "prev_hash
equals the hash of whatever came before, where 'whatever came before' is
either the last real row or, if there is none yet, the genesis anchor."

===========================================================================
EXISTING-ROWS DISPOSITION -- chaining starts fresh, no backfill (disclosed)
===========================================================================
`siem_events` is UI-10/UI-71 scaffolding: zero real emission points are
wired to it in v9.13.0 (`audit.py`'s own docstring: "no real emitter is
wired yet"), and `test_cortex_control_disclosure_audit.py`'s own
`TestEmptyStateReads` proves the table has zero rows on every fresh
`control.db`. There is therefore no live, shipped install anywhere with a
single real `siem_events` row to backfill a `prev_hash` for -- "backfill
existing NULL rows" is not a real migration this task needs to write,
because there is nothing to migrate. Chaining begins at the very first row
ever inserted into any real `control.db`, using the genesis anchor above.
This is the "simplest honest option" the dispatch asked for, stated here
explicitly rather than left to be inferred from the absence of migration
code.

===========================================================================
CHAIN-RESET MARKER (C7) -- authorized purge, not a silent restart
===========================================================================
`write_chain_reset_marker()` records a `system.chain_reset`-typed row
(added to BOTH `audit.TYPE_CATALOGUE` and its `scripts/siem_emit.py` D1/D2
mirror, per that pairing's own parity discipline) via the SAME single
authoritative writer every other row goes through -- `audit.record_event()`
-- so the marker itself is chained NORMALLY, exactly like any other row: its
own `prev_hash` is computed by the ordinary `next_prev_hash()` step, i.e. it
is the real hash of whatever the last surviving row was at the moment the
marker was written.

Caller contract for a future authorized purge (UI-88): call
`write_chain_reset_marker()` BEFORE physically deleting any `siem_events`
rows. The marker's `prev_hash` therefore captures the REAL cryptographic
hash of the last surviving row at the moment of the purge decision -- a
forensic reference an operator can be held to (e.g. against an external
backup taken before the purge), even though `verify_chain()` itself cannot
mechanically re-derive it once the referenced row is gone from the table.
This is precisely the `secid` D11 residual-disclosure standard applied to
the marker itself: EVIDENCE an operator committed to a specific chain state,
not a self-contained proof `verify_chain()` alone can re-verify after the
fact.

`verify_chain()`'s treatment of a `system.chain_reset` row, exactly: it does
NOT enforce the normal `row.prev_hash == expected` equality check for a
reset-marker row (the referenced predecessor may already be gone by the time
verification runs) -- it records the marker's `event_id` in the result's
`reset_marker_event_ids` tuple, then RESETS its own `expected` baseline to
`canonical_hash(marker_row)` for every row that follows, exactly as if the
marker were a fresh genesis. Every row after the marker is therefore
chained, and break-detected, completely normally -- only the marker's own
incoming link is exempted, and only because it cannot be independently
re-verified from surviving table data alone. A `system.chain_reset` row's
mere presence (a closed, deliberately-typed enum value nothing else in this
codebase writes) IS the authorization signal `verify_chain()` honors --
there is no separate flag or exception path.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Callable

from ..errors import UnknownCanonicalSchemaVersionError

# ---------------------------------------------------------------------------
# Canonical field set (SIEM design §3.2's 14 common-envelope fields + the 3
# §1.3 bounded-text shapes not already among them -- the same 16-of-17
# `siem_events` columns `store.py`'s own DDL comment enumerates, MINUS
# `prev_hash` itself, which is never part of its own predecessor's hash).
# ---------------------------------------------------------------------------

_CANONICAL_FIELDS = (
    "event_id",
    "schema_version",
    "occurred_at",
    "event_class",
    "type",
    "severity",
    "source_component",
    "install_id",
    "session_id",
    "correlation_id",
    "issue_id",
    "outcome",
    "error_detail_code",
    "path_scope",
    "override_reason",
    "git_ref",
)


def _canonicalize_v1(row: dict) -> bytes:
    payload = {field: row.get(field) for field in _CANONICAL_FIELDS}
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


# schema_version -> canonicalization function. See module docstring's
# "VERSIONING" section for why this is a value-level mirror of
# `audit.SCHEMA_VERSION` (currently `1`) rather than an imported constant.
_CANONICAL_SERIALIZERS: "dict[int, Callable[[dict], bytes]]" = {
    1: _canonicalize_v1,
}

# schema_version -> the fixed genesis constant hashed to anchor row 1.
# Versioned for the same reason as _CANONICAL_SERIALIZERS above: a future
# schema_version that changes the envelope shape may also want a distinct
# genesis constant, added as a NEW entry, never an edit to this one (an
# existing install's already-written row-1 hash must never change meaning
# retroactively).
_GENESIS_ANCHOR_BY_VERSION: "dict[int, bytes]" = {
    1: b"DZP-SIEM-CHAIN-GENESIS-v1",
}

# The default schema_version this module assumes when none is supplied
# (genesis_hash()'s default argument) -- a disclosed value-level mirror of
# `audit.SCHEMA_VERSION` today, per the module docstring's "VERSIONING"
# section (no top-level import of audit.py, to avoid circularity).
_DEFAULT_SCHEMA_VERSION = 1

_RESET_MARKER_TYPE = "system.chain_reset"


def canonical_serialize(row: dict) -> bytes:
    """The exact byte sequence hashed to produce `canonical_hash(row)`.

    Looks up the canonicalization algorithm by `row["schema_version"]` (see
    module docstring's "VERSIONING" section). Raises
    `UnknownCanonicalSchemaVersionError` if that version has no registered
    serializer -- fails closed rather than guessing (see that error class's
    own docstring for why this is unreachable via any real v9.13.0 call
    path today).
    """
    version = row.get("schema_version")
    fn = _CANONICAL_SERIALIZERS.get(version)
    if fn is None:
        raise UnknownCanonicalSchemaVersionError(
            f"no canonical serializer registered for schema_version={version!r}"
        )
    return fn(row)


def canonical_hash(row: dict) -> str:
    """SHA-256 hex digest of `canonical_serialize(row)`."""
    return hashlib.sha256(canonical_serialize(row)).hexdigest()


def genesis_hash(schema_version: int = _DEFAULT_SCHEMA_VERSION) -> str:
    """SHA-256 hex digest of the fixed genesis anchor for `schema_version`
    -- the documented `prev_hash` value for the very first row ever written
    to `siem_events` (see module docstring's "GENESIS ANCHOR" section).
    Deterministic across calls and across processes (a fixed module-level
    byte constant, not derived from any runtime state).
    """
    anchor = _GENESIS_ANCHOR_BY_VERSION.get(schema_version)
    if anchor is None:
        raise UnknownCanonicalSchemaVersionError(
            f"no genesis anchor registered for schema_version={schema_version!r}"
        )
    return hashlib.sha256(anchor).hexdigest()


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


def _last_event_row(conn: sqlite3.Connection) -> "dict | None":
    """The most recently inserted surviving `siem_events` row, or `None` if
    the table is empty. Ordered by `rowid` -- SQLite's own monotonic
    insertion-order column (this table has no `WITHOUT ROWID` clause; see
    `store.py`'s DDL) -- rather than `occurred_at`, which two events written
    within the same wall-clock second could share, or `event_id`, which is a
    random opaque UUID with no ordering meaning at all. `rowid` values are
    not guaranteed globally unique across the lifetime of a row that has
    since been deleted (SQLite may reissue a freed rowid), but that does not
    weaken this chain: what matters is only the RELATIVE order among rows
    currently present, which `rowid` gives correctly regardless of any past
    deletion.
    """
    row = conn.execute("SELECT * FROM siem_events ORDER BY rowid DESC LIMIT 1").fetchone()
    return _row_to_dict(row) if row is not None else None


def next_prev_hash(conn: sqlite3.Connection) -> str:
    """The `prev_hash` value the NEXT row written to `siem_events` must
    carry: `canonical_hash()` of the current last row, or `genesis_hash()`
    if the table is currently empty.

    CALLER CONTRACT (race-safety): must be called by `audit.record_event()`
    AFTER that function has already issued `BEGIN IMMEDIATE` on `conn` --
    the SELECT this function issues and the INSERT the caller issues
    immediately afterward must be part of the SAME exclusive-write
    transaction, or two concurrent writers could both read the same "last
    row" and both compute the same `prev_hash`, forking the chain. This
    function does not begin or commit a transaction itself -- it assumes
    one is already open, exactly the same division of responsibility
    `profile.py::update_preference()` uses between its own `BEGIN IMMEDIATE`
    and the helper logic inside it.
    """
    last = _last_event_row(conn)
    if last is None:
        return genesis_hash()
    return canonical_hash(last)


@dataclass(frozen=True)
class ChainVerificationResult:
    """The typed result `verify_chain()` returns -- the dashboard
    integrity-indicator hook (a pure function; no UI work in this task, per
    dispatch) a future UI-81 dashboard screen calls directly.

    `status`: one of the three closed outcomes this module's dispatch names
        literally -- `"intact"` (no reset markers, no divergence),
        `"broken"` (a divergence was found; `broken_at_*` are populated),
        or `"reset"` (no divergence, but at least one authorized
        chain-reset marker was seen -- `reset_marker_event_ids` is
        non-empty). `"broken"` always takes priority over `"reset"` if a
        chain contains both a marker and a genuine break elsewhere.
    `total_rows`: the number of `siem_events` rows examined (0 for an
        empty, freshly-created table -- a normal state, never an error).
    `reset_marker_event_ids`: every `system.chain_reset`-typed row's
        `event_id`, in the order encountered (oldest first). Empty tuple if
        none were seen.
    `broken_at_event_id` / `broken_at_position`: the FIRST row (by walk
        order; 1-based `broken_at_position`) whose stored `prev_hash` did
        not match the recomputed hash of its actual predecessor (or the
        genesis anchor, for row 1). Both `None` when `status != "broken"`.
    """

    status: str
    total_rows: int
    reset_marker_event_ids: "tuple[str, ...]"
    broken_at_event_id: "str | None" = None
    broken_at_position: "int | None" = None


def verify_chain(conn: sqlite3.Connection) -> ChainVerificationResult:
    """Walk every surviving `siem_events` row in insertion order and check
    that each row's `prev_hash` matches the recomputed canonical hash of its
    actual predecessor (or the genesis anchor, for the first row).

    Detects: any interior row's content silently mutated (UPDATE), or any
    row deleted out of the middle of the chain -- both break the link at the
    position of the immediately FOLLOWING surviving row (see module
    docstring's disclosure of this as an inherent hash-chain property, not a
    gap unique to this implementation: nothing stored inside a row proves
    what its own hash "should" be, only what the NEXT row expects it to be).

    Does NOT detect: tampering the current TAIL row alone, with no later row
    ever appended to notice the mismatch -- a purely local, self-contained
    verifier cannot see past the last surviving row. This is exactly the
    SIEM design §2.2 disclosure ("tamper-evidence, not tamper-prevention...
    evidence, not proof") applied to this specific boundary, and it is
    tested directly, not merely asserted in prose:
    `tests/brain/test_siem_hash_chain.py::
    TestVerifyChainBroken::test_tampering_the_current_tail_alone_is_not_yet_detectable`.

    Treats a `system.chain_reset`-typed row specially -- see module
    docstring's "CHAIN-RESET MARKER" section for the full rationale: its
    OWN incoming `prev_hash` is not checked (the row it references may
    already be gone), it is recorded in the result's
    `reset_marker_event_ids`, and every row after it is chained relative to
    the MARKER itself, exactly as if it were a fresh genesis.

    Never raises for an empty or well-formed table -- an empty `siem_events`
    table (the v9.13.0 norm; no real emitter is wired yet) returns
    `status="intact", total_rows=0`, the same "absence is a normal state,
    never an error" convention `audit.get_event()`/`list_events()` already
    establish for this table.
    """
    rows = conn.execute("SELECT * FROM siem_events ORDER BY rowid ASC").fetchall()
    ordered = [_row_to_dict(r) for r in rows]

    expected = genesis_hash()
    reset_marker_ids: "list[str]" = []

    for position, row in enumerate(ordered, start=1):
        if row.get("type") == _RESET_MARKER_TYPE:
            reset_marker_ids.append(row["event_id"])
            expected = canonical_hash(row)
            continue
        if row.get("prev_hash") != expected:
            return ChainVerificationResult(
                status="broken",
                total_rows=len(ordered),
                reset_marker_event_ids=tuple(reset_marker_ids),
                broken_at_event_id=row["event_id"],
                broken_at_position=position,
            )
        expected = canonical_hash(row)

    status = "reset" if reset_marker_ids else "intact"
    return ChainVerificationResult(
        status=status,
        total_rows=len(ordered),
        reset_marker_event_ids=tuple(reset_marker_ids),
    )


def write_chain_reset_marker(
    conn: sqlite3.Connection,
    *,
    install_id: str,
    override_reason: "str | None" = None,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
) -> dict:
    """Record an authorized chain-reset checkpoint (`SEC-SIEM-9.13.0-006` /
    governing §8.1 C7). See module docstring's "CHAIN-RESET MARKER" section
    for the full design rationale and the required caller contract (write
    the marker BEFORE physically deleting any `siem_events` rows).

    This is a thin, deliberately fixed-shape convenience over
    `audit.record_event()` -- NOT a second writer into `siem_events`. It
    pins `event_class`/`type`/`severity`/`source_component`/`outcome` to the
    one canonical chain-reset shape (so a future caller cannot invent an ad
    hoc "reset" via arbitrary `record_event()` kwargs and have
    `verify_chain()` silently honor it as authorized -- the marker's
    AUTHORIZATION is exactly its narrow, deliberate `type` value, not a
    caller-asserted flag) and forwards through the SAME single authoritative
    writer every other emission point uses, inheriting its full closed-
    envelope validation (undeclared-field `TypeError` boundary, closed
    enums, bounded-text stripping) and its normal chaining step -- proven by
    `tests/brain/test_siem_hash_chain.py::
    TestVerifyChainReset::test_write_chain_reset_marker_forwards_through_record_event`.

    The import of `audit` is DEFERRED (inside this function body, not at
    module level) because `audit.py` imports THIS module at ITS top level
    (for `next_prev_hash()`) -- a top-level import here would be circular.
    By the time any caller actually invokes this function, both modules are
    already fully loaded, so the deferred import always succeeds.
    """
    from . import audit as _audit  # deferred: see docstring above

    return _audit.record_event(
        conn,
        event_class="system",
        type=_RESET_MARKER_TYPE,
        severity="warning",
        source_component="siem_pipeline",
        install_id=install_id,
        outcome="allowed",
        override_reason=override_reason,
        session_id=session_id,
        correlation_id=correlation_id,
    )
