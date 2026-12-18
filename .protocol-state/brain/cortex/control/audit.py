"""siem_events: write-path scaffolding for governing spec §7.1 /
SIEM design §3-4's metadata-only local security-telemetry table (v9.13.0
UI-10, engineering plan row UI-10,
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` line ~123).

**Scope is scaffolding only** (design §3.10 I5's disposition): "audit events
start accumulating from UI-06 onward" is the plan row's framing, but UI-06
(`owner_identity.py`) does not itself call this module -- wiring real
emission points (git hooks, gates, crypto operations, agent watchers, host
integrity) into this writer is future work (the SIEM design's own §3.4 note:
"no `UI-7x` exists yet"). This task's job is the write path itself: a
function that can turn a validated, closed-envelope event into a
`siem_events` row and CANNOT be made to write anything else -- proven by this
module's own tests, not by a live caller.

Governing documents:
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §7.1 (siem_events declaration), §11.2 (stable API error taxonomy, the
    base set `error_detail_code` extends).
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §1.3 (the four bounded-text field-shape exceptions and their exact
    containment rules), §3.2 (common envelope), §3.3 (field-shape rules),
    §3.4 (type/source_component catalogue), §3.5 (exclusion list).

METADATA-ONLY ENFORCEMENT, structurally, not just by convention:
`record_event()` below takes ONLY the 16 caller-settable fields the
`siem_events` DDL declares (every column except `prev_hash`, which this
module never sets -- see the prev_hash note below). The function signature
uses keyword-only parameters with NO `**kwargs` catch-all: passing a field
this table does not have (`password=`, `content=`, `body=`, `message=`, ...)
raises `TypeError` at the call boundary, before any validation code even
runs. This is the SAME closed-schema discipline `store.py`'s
`SIEM_EVENTS_BANNED_COLUMNS` enforces at the DDL level, restated here at the
Python call-boundary level -- one schema, enforced twice, never a second
looser path (the `TrustedContentRenderer` "one schema, two renderers"
pattern SIEM design §2.3 cites, applied here to writing instead of
rendering).

`prev_hash` disposition (UI-80 IMPLEMENTED, superseding the UI-10
scaffolding note this paragraph used to carry -- preserved history, not
current behavior): governing SIEM design §2.2 ("Tampering") and §3.2
describe `prev_hash` as the local hash-chain anchor -- "a hash of the
previous row's canonical serialization." `record_event()` now computes and
writes a REAL chain link on every row, via `audit_chain.next_prev_hash()`,
called inside the SAME `BEGIN IMMEDIATE`/`COMMIT` transaction as this
function's own INSERT (race-safety: two concurrent callers cannot both read
the same "last row" and fork the chain -- see `audit_chain.py`'s own
`next_prev_hash()` docstring for the exact caller contract). This function's
signature is UNCHANGED by that addition -- still no `prev_hash` parameter,
still keyword-only, still no way for a caller to set the chain link directly
through this function (proven by
`tests/brain/test_siem_hash_chain.py::
TestChainLinkage::test_record_event_no_prev_hash_parameter_exists`); the
chain is computed internally, exactly the "internal-step-inside-
record_event" option this docstring's UI-10-era text disclosed as one of
two choices UI-80 would make -- see `cortex/control/audit_chain.py`'s own
module docstring for the full rationale (including why that option was
chosen over a chaining wrapper: every existing write path -- `telemetry_
ingest.ingest()`, `siem_direct.emit_direct()` -- already funnels through
THIS function, so chaining here chains all of them with zero call-site
changes anywhere else in the codebase).

`record_event()` NESTED-TRANSACTION SUPPORT (v9.13.0 UI-88, self-detecting,
added -- history preserved, not silently rewritten): governing spec §8.1/C7
requires an authorized ledger purge to write the chain-reset marker, delete
the purged rows, AND record a purge-fact audit event as ONE atomic unit --
"failure mid-purge must leave nothing deleted and no marker" (this task's own
dispatch). Because `write_chain_reset_marker()` (and the purge-fact event
itself) both go through THIS function, and this function used to issue its
own unconditional `BEGIN IMMEDIATE`/`COMMIT`, a caller that had already
opened its own transaction (`siem_purge.py`'s `purge_before()`/`purge_all()`)
would hit `sqlite3.OperationalError: cannot start a transaction within a
transaction` -- SQLite has no nested-transaction primitive. Rather than
inventing a second entry point (which would violate the single-authoritative-
writer invariant this docstring already establishes) or duplicating the
INSERT logic in `siem_purge.py` (a second writer into `siem_events`, exactly
what the "one schema, enforced twice, never a second looser path" discipline
above forbids), this function now detects whether it is ALREADY inside an
open transaction via `conn.in_transaction` and, if so, skips its own
`BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK` -- letting the outer caller own the
atomicity boundary instead. Fully backward-compatible: no existing caller in
this codebase opens a transaction before calling `record_event()`, so every
existing call site sees `conn.in_transaction is False` and gets EXACTLY the
prior behavior. No new parameter was added --
`test_record_event_no_prev_hash_parameter_exists` (UI-80) stays true
unmodified; see `tests/brain/test_siem_purge.py::
TestRecordEventNestedTransactionSupport` for the direct proof of both the
unchanged standalone behavior and the new nested behavior.

RISK REGISTER ITEM 3 (inherited from `store.py`/`owner_identity.py`/
`profile.py`/`disclosure.py`'s module docstrings, and directly applicable
here): this module never imports `store.py`'s `brain.db` engine, opens a
`brain.db` connection, or depends on the vector/embedding stack. Every
function here operates purely on the `sqlite3.Connection` its caller already
opened against `control.db` (e.g. via `cortex.control.store.connect()`).

`issue_id` design decision (deviation from a literal reading of the SIEM
design's "inherits the notification design's C-M5 discipline VERBATIM: bind
to `scripts/idgov/grammar.py::ISSUE_ID_RE`"): this module validates
`issue_id` against a LOCAL regex that mirrors `ISSUE_ID_RE`'s grammar shape
(same three productions, same 64-char bound, same drop-not-truncate-on-
mismatch behavior) rather than importing `scripts/idgov/grammar` directly.
`cortex/control/*.py` is a shipped library package with no existing
dependency on the `scripts/` tree, and every existing call site that imports
`idgov.grammar` today is TEST-ONLY code that manually inserts
`scripts/` onto `sys.path` first (see `tests/test_bug_idgovseq_001_legacy_seq_derivation.py`)
-- that pattern is appropriate for a test file, not for a module a consumer's
`brain` CLI imports at runtime, where `scripts/` is not guaranteed to be
resolvable the same way. Duplicating the grammar's SHAPE (not reimplementing
its semantics) keeps this module's dependency surface exactly what
`store.py`'s own module docstring already establishes as this package's
norm. Flagged here explicitly as a scaffolding-stage judgment call, not a
silent substitution, for the next reviewer.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timezone

from ..errors import AuditValidationError
from . import audit_chain as _audit_chain

# ---------------------------------------------------------------------------
# Closed enums (SIEM design §3.2, §3.4)
# ---------------------------------------------------------------------------

# "The four USER-mandated source classes" (SIEM design §3.2).
EVENT_CLASSES = frozenset({"gate", "crypto", "agent", "system"})

# Maps to the UI's existing --sem-* four-level model (SIEM design §3.2).
SEVERITIES = frozenset({"info", "warning", "error", "critical"})

# "Generic result, reused across gate/crypto/system types" (SIEM design §3.2).
OUTCOMES = frozenset({"pass", "fail", "blocked", "overridden", "allowed", "denied"})

# The v9.13.0 type catalogue (SIEM design §3.4's worked-example table, all 16
# entries across the four classes). Extending this set is a deliberate code
# change made by whichever future task wires a new real emission point --
# never a caller-supplied bypass -- matching the same "writers reject any key
# not in the active allowlist" discipline `profile.py`'s
# `PREFERENCE_ALLOWLIST` already establishes for this project.
#
# "system.export_gap" (v9.13.0 UI-83, `cortex/control/siem_export.py`,
# governing spec §8.1/§24 condition C4): extends the §4.3 `system.
# telemetry_gap` honesty mechanism to the second, downstream place the
# identical failure shape can recur -- a still-enabled export destination's
# delivery cursor pointing at an event that local retention (or an
# authorized `system.ledger_purged` purge, UI-88) has since evicted. A
# DECLARED SIBLING type, not a reuse of `system.telemetry_gap` itself, so the
# two distinct failure sites (staging-buffer eviction before ingestion vs.
# `siem_events` retention eviction ahead of an export cursor) stay
# independently distinguishable in the dashboard/export stream rather than
# conflated under one type. See `siem_export.py`'s own module docstring for
# the full "resume from earliest surviving row" disposition this event
# precedes.
TYPE_CATALOGUE = frozenset(
    {
        "gate.result",
        "gate.override_used",
        "gate.validation_failed",
        "crypto.key_operation",
        "crypto.encryption_state_changed",
        "crypto.decrypt_failed",
        "crypto.index_job",
        "crypto.recovery_operation",
        "agent.entry_filed",
        "agent.status_tag",
        "agent.session_lifecycle",
        "system.integrity_drift",
        "system.hook_state_changed",
        "system.killswitch_activated",
        "system.killswitch_recovered",
        "system.telemetry_gap",
        "system.chain_reset",
        "system.ledger_purged",
        "system.export_gap",
        "gate.rotation_accepted",   # FEAT-RECORDROTATION-9.13.0-001: hash-proven rotation commit accepted, no override
        "system.record_rotated",    # FEAT-RECORDROTATION-9.13.0-001: engine rotated a protected record
        "system.rotation_forced",   # FEAT-RECORDROTATION-9.13.0-001: --force --confirm-irreversible used
        # v9.13.0 train row A6.2, SEC-CORTEXUI-9.13.0-066: the owner's
        # password verifier was written WITHOUT the OS-keyring pepper because
        # `crypto._keyring_set` was unavailable at enroll time
        # (`cortex/control/owner_identity.py::_generate_pepper()`'s documented
        # degraded fallback, governing spec §6.2). A DECLARED SIBLING of the
        # existing crypto types, not a reuse of any of them, for the same
        # reason `system.export_gap` is a sibling of `system.telemetry_gap`
        # above: `crypto.key_operation` denotes a ROUTINE key operation and
        # `crypto.encryption_state_changed` denotes `brain.db` encryption
        # state, so folding a permanent VERIFIER-STRENGTH degradation into
        # either would make it undiscoverable in the dashboard/export stream.
        # Severity is `warning` at the single emission point: the enrollment
        # COMPLETED (the owner is not locked out) but the resulting posture is
        # weaker than the design promises.
        "crypto.keyring_pepper_fallback",
        # ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 1 (v9.13.0 terminal-only
        # owner login password reset ceremony, `python dzp.py cortex-ui
        # --reset-owner-password`, `cortex_ui/launcher.py::
        # _run_reset_owner_password_cli()`). A DECLARED SIBLING, not a reuse
        # of `crypto.recovery_operation` above: that type already carries two
        # established, narrower meanings -- `brain.py::_recover_cmd`'s CLOSED
        # 4-value `operation` vocabulary (diagnose|stale_lock_repair|
        # schema_marker_repair|finalize, source_component=cortex_recovery,
        # per `docs/superpowers/specs/2026-08-10-siem-integration-design-
        # megumi.md` §5.1's table) and `cortex_ui/facade/reset.py`'s Cortex
        # DATA factory-reset break-glass event (source_component=
        # cortex_recovery). This event denotes an OWNER LOGIN CREDENTIAL
        # reset -- a wholly different subsystem (`control.db::owner_identity`,
        # never Cortex data/brain.db, see owner_identity.py's own module
        # docstring) -- and folding it into either existing use would make it
        # indistinguishable from a Cortex-data recovery operation in the
        # dashboard/export stream, exactly the reasoning `system.export_gap`
        # is already a declared sibling of `system.telemetry_gap` for.
        "crypto.owner_password_reset",
        # AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`, Megumi
        # `SEC-ENROLLLEDGER-9.13.0-P2-002`, USER ruling (b) 2026-09-29): a
        # first-run owner enrollment was REFUSED because the install ledger
        # records a previous owner (or cannot be read, so "never enrolled"
        # cannot be proven) while `control.db` holds no owner row -- i.e. the
        # shape of a takeover attempt after `control.db` was deleted. Emitted by
        # `owner_identity.enroll()`, severity `error`, outcome `denied`,
        # `error_detail_code` `operation_conflict` (the code the browser
        # receives), deduplicated to one row per install per five minutes. A
        # DECLARED SIBLING of `crypto.owner_password_reset`, not a reuse: that
        # event means a credential WAS reset by the owner's terminal ceremony;
        # this one means a credential write was DENIED, and folding the two
        # would make a takeover attempt indistinguishable from a recovery.
        "crypto.owner_enroll_refused",
    }
)

# The v9.13.0 source_component catalogue (SIEM design §3.4), same extension
# discipline as TYPE_CATALOGUE above.
SOURCE_COMPONENTS = frozenset(
    {
        "precommit_guard",
        "release_gate",
        "idgov_gate",
        "secret_scan",
        "notice_gate",
        "protocol_validation",
        "cortex_crypto",
        "cortex_index",
        "cortex_recovery",
        "agent_watcher",
        "session_monitor",
        "host_integrity",
        "killswitch",
        "siem_pipeline",
        "rotation_engine",
        # v9.13.0 train row A6.2, SEC-CORTEXUI-9.13.0-066: the owner-identity
        # enrollment path (`cortex/control/owner_identity.py`). Names the
        # COMPONENT that owns the emission point, matching `rotation_engine`/
        # `session_monitor`/`siem_pipeline` above. `cortex_crypto` was
        # considered and rejected as a reuse: it denotes `cortex/crypto.py`'s
        # OWN key/encryption operations, and attributing an owner-enrollment
        # degradation to it would make that event indistinguishable from a
        # `brain.db` encryption-key event in every downstream filter.
        "owner_identity",
    }
)

# governing §11.2's stable API error taxonomy -- the base set
# `error_detail_code` extends (SIEM design §3.2: "Extension of governing
# §11.2's stable taxonomy plus a small crypto-specific sub-enum").
_API_ERROR_TAXONOMY = frozenset(
    {
        "authentication_required",
        "authentication_failed",
        "session_expired",
        "csrf_rejected",
        "capability_denied",
        "step_up_required",
        "validation_failed",
        "resource_not_found",
        "revision_conflict",
        "operation_conflict",
        "cortex_unavailable",
        "cortex_locked",
        "cortex_degraded",
        "mirror_pending",
        "job_not_cancellable",
        "backup_required",
        "legal_acceptance_required",
        "theme_rejected",
        "rate_limited",
        "internal_failure",
    }
)

# The crypto-specific sub-enum SIEM design §3.4's worked example names
# literally ("error_detail_code: DECRYPT_HMAC_MISMATCH"). A future crypto/
# gate emission-point task extends this set the same deliberate-code-change
# way as TYPE_CATALOGUE/SOURCE_COMPONENTS above -- never free text, ever
# (SIEM design §3.2: "Never raw exception text").
#
# "BACKUP_ACL_HARDENING_DEGRADED" (MEGUMI-P2-1 remediation,
# SEC-OWNERPWRESET-9.13.0-P2-001, 2026-09-19): the owner-password-reset
# ceremony's pre-mutation `control.db` backup succeeded, but the OS-level
# permission-hardening step on that backup file failed (e.g. Windows ACL
# API unavailable). Set on the `crypto.owner_password_reset` event's
# `error_detail_code` ONLY when this happened -- `None` on the ordinary
# path -- since `record_event()`'s schema has no free-form/integer payload
# field for this boolean/enum-shaped fact (see `cortex_ui/launcher.py::
# _emit_owner_password_reset_event()`'s own docstring for the full
# reasoning). Mirrored in `scripts/siem_emit.py`'s identical set --
# parity enforced by `tests/brain/test_siem_emit.py::
# test_error_detail_codes_match`.
_CRYPTO_ERROR_SUBSET = frozenset({"DECRYPT_HMAC_MISMATCH", "BACKUP_ACL_HARDENING_DEGRADED"})

ERROR_DETAIL_CODES = frozenset(_API_ERROR_TAXONOMY | _CRYPTO_ERROR_SUBSET)

SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# Field-shape validation (SIEM design §1.3, §3.3)
# ---------------------------------------------------------------------------

# override_reason / git_ref allowlist charset (SIEM design §3.3, verbatim):
# "ASCII letters, digits, space, and .,;:()'\"-_/". Stripped, not
# escaped-and-kept -- "stripping is the injection-safe default."
_BOUNDED_TEXT_ALLOWED_RE = re.compile(r"[A-Za-z0-9 .,;:()'\"\-_/]")
_BOUNDED_TEXT_MAX_LEN = 200  # SIEM design §1.3 table: override_reason/git_ref bound

# path_scope: "≤512 chars, repo-relative only" (SIEM design §1.3). Path-safe
# charset only (letters, digits, common path punctuation); absolute-path
# shapes are REJECTED outright (defense in depth -- SIEM design §3.3 says
# stripping happens at the EMITTER before an event object is even assembled;
# this writer is the last chokepoint before persistence and refuses to
# silently accept what should already have been stripped upstream, per
# `SEC-SIEM-9.13.0-011`'s "no absolute path... ever appears in an emitted
# event" invariant).
_PATH_SCOPE_ALLOWED_RE = re.compile(r"^[A-Za-z0-9 ._/\-]+$")
_PATH_SCOPE_MAX_LEN = 512
_PATH_SCOPE_BANNED_SEGMENTS = ("users", "home")


def _reject_if_absolute_path(value: str) -> None:
    if value.startswith("/") or value.startswith("\\"):
        raise AuditValidationError(
            "path_scope must be repo-relative; absolute paths are rejected "
            "(SEC-SIEM-9.13.0-011)"
        )
    if re.match(r"^[A-Za-z]:[\\/]", value):
        raise AuditValidationError(
            "path_scope must be repo-relative; a drive-letter path is rejected "
            "(SEC-SIEM-9.13.0-011)"
        )
    if "~" in value:
        raise AuditValidationError(
            "path_scope must not contain '~' (home-directory shorthand is "
            "rejected, SEC-SIEM-9.13.0-011)"
        )
    lowered_segments = re.split(r"[\\/]", value.lower())
    if any(seg in _PATH_SCOPE_BANNED_SEGMENTS for seg in lowered_segments):
        raise AuditValidationError(
            "path_scope must not contain a 'Users'/'home' segment "
            "(SEC-SIEM-9.13.0-011)"
        )


def _validate_path_scope(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise AuditValidationError("path_scope must be a non-empty string")
    if len(value) > _PATH_SCOPE_MAX_LEN:
        raise AuditValidationError(
            f"path_scope exceeds max length {_PATH_SCOPE_MAX_LEN} "
            f"(rejected, never truncated)"
        )
    _reject_if_absolute_path(value)
    if not _PATH_SCOPE_ALLOWED_RE.match(value):
        raise AuditValidationError(
            "path_scope contains characters outside the path-safe allowlist"
        )
    return value


def _validate_bounded_text(value: str, field_name: str) -> str:
    """override_reason / git_ref: strip disallowed characters (SIEM design
    §3.3's "stripped, not escaped-and-kept"), then reject (never silently
    truncate) if the RESULT still exceeds the bound -- oversized input is a
    validation failure, not something this writer quietly shortens."""
    if not isinstance(value, str) or not value:
        raise AuditValidationError(f"{field_name} must be a non-empty string")
    stripped = "".join(_BOUNDED_TEXT_ALLOWED_RE.findall(value))
    if len(stripped) > _BOUNDED_TEXT_MAX_LEN:
        raise AuditValidationError(
            f"{field_name} exceeds max length {_BOUNDED_TEXT_MAX_LEN} after "
            f"charset stripping (rejected, never truncated)"
        )
    return stripped


# issue_id: local mirror of scripts/idgov/grammar.py::ISSUE_ID_RE's grammar
# shape -- see this module's docstring "issue_id design decision" note for
# why this is a value-level mirror rather than a cross-package import.
_ISSUE_ID_FAMILIES = (
    "SEC", "BUG", "FEAT", "IMPL", "CODE", "ISS", "TEST", "MF", "LL", "SF",
)
_ISSUE_ID_FAM = r"(?:" + "|".join(sorted(_ISSUE_ID_FAMILIES)) + r")"
_ISSUE_ID_SUB = r"[A-Z][A-Z0-9]{1,23}"
_ISSUE_ID_VER = r"\d+\.\d+\.\d+"
_ISSUE_ID_TAG = r"[A-Z][A-Z0-9]{0,23}"
_ISSUE_ID_SEQ = r"\d{3,}"
_ISSUE_ID_RE = re.compile(
    rf"^{_ISSUE_ID_FAM}-{_ISSUE_ID_SUB}"
    rf"(?:-{_ISSUE_ID_VER}(?:-{_ISSUE_ID_TAG}(?:-{_ISSUE_ID_TAG})*)?)?"
    rf"-{_ISSUE_ID_SEQ}\Z"
)
_ISSUE_ID_MAX_LEN = 64


def _normalize_issue_id(value: "str | None") -> "str | None":
    """Drop-not-truncate on mismatch (inherited discipline, C-M5): a
    provided `issue_id` that is oversized or does not match the grammar is
    silently DROPPED (returned as `None`), never truncated and never fatal
    to the whole event write -- an event is still worth recording even if
    its optional cross-reference is malformed."""
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    if len(value) > _ISSUE_ID_MAX_LEN:
        return None
    if not _ISSUE_ID_RE.match(value):
        return None
    return value


def _validate_opaque(value: str, field_name: str, *, max_len: int = 256) -> str:
    """`event_id`/`install_id`/`session_id`/`correlation_id` are documented
    as OPAQUE identifiers (SIEM design §3.2) -- not free text. Bounded length
    and control-character rejection keep "opaque" from becoming a smuggling
    channel for content that belongs nowhere in this table."""
    if not isinstance(value, str) or not value:
        raise AuditValidationError(f"{field_name} must be a non-empty string")
    if len(value) > max_len:
        raise AuditValidationError(f"{field_name} exceeds max length {max_len}")
    if any(ord(ch) < 0x20 for ch in value):
        raise AuditValidationError(
            f"{field_name} must not contain control characters"
        )
    return value


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant (governing §7.5; SIEM design §3.2 `occurred_at`
    is "Emission instant" -- generated here, at write time, matching the
    project's existing `_utc_now_iso()` convention in `owner_identity.py`/
    `profile.py`/`disclosure.py`)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


def _next_insert_seq(conn: sqlite3.Connection) -> int:
    """`BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001` (DESIGN-001, 2026-08-12 Toji
    audit, HIGH) remediation: the next durable, monotonic, never-reused
    `siem_events.insert_seq` value -- read, incremented, and written back to
    the persistent `schema_meta` counter row (`siem_events_insert_seq`)
    INSIDE the caller's own already-open exclusive transaction. Two
    concurrent callers can never both read the same counter value, for the
    identical reason `audit_chain.next_prev_hash()` already documents for
    `prev_hash` (both are computed inside the SAME `BEGIN IMMEDIATE`/`COMMIT`
    transaction as the row's own INSERT -- see `record_event()`'s call site
    below). See `store._migrate_v3_add_siem_insert_seq()`'s own docstring
    for the full "why a persistent counter, not `MAX()`/`rowid`" rationale
    (short version: `siem_purge.py::purge_all()` can delete every row, so
    any value derived from currently-surviving rows can restart from a low
    number and collide with -- or fall behind -- a still-valid cursor)."""
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = 'siem_events_insert_seq'"
    ).fetchone()
    current = int(row[0]) if row is not None else 0
    nxt = current + 1
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES ('siem_events_insert_seq', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(nxt),),
    )
    return nxt


def record_event(
    conn: sqlite3.Connection,
    *,
    event_class: str,
    type: str,
    severity: str,
    source_component: str,
    install_id: str,
    event_id: "str | None" = None,
    occurred_at: "str | None" = None,
    session_id: "str | None" = None,
    correlation_id: "str | None" = None,
    issue_id: "str | None" = None,
    outcome: "str | None" = None,
    error_detail_code: "str | None" = None,
    path_scope: "str | None" = None,
    override_reason: "str | None" = None,
    git_ref: "str | None" = None,
) -> dict:
    """Write one metadata-only `siem_events` row.

    Every parameter above maps 1:1 to one of the table's 17 declared envelope
    columns, except `schema_version` (always `SCHEMA_VERSION`, not
    caller-settable in scaffolding) and `prev_hash` (computed internally --
    see module docstring's "prev_hash disposition" note; UI-80's scope, not
    this function's). The table's 18th column, `insert_seq`
    (`BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001`, schema v3), is likewise computed
    internally and is NOT one of this function's parameters -- see
    `_next_insert_seq()`'s own docstring.

    Raises `AuditValidationError` on any malformed field. Raises `TypeError`
    (Python's own, from the keyword-only signature above) if the caller
    passes ANY field this table does not have -- `password=`, `content=`,
    `body=`, `message=`, or any other free-text-shaped kwarg is structurally
    impossible to pass, not merely validated-and-rejected. This is the
    direct enforcement mechanism for governing §7.1's "never passwords,
    keys, retrieved content, prompts, or memory bodies" rule, at the
    Python call-boundary layer (the DDL-level enforcement is
    `store.SIEM_EVENTS_BANNED_COLUMNS` + its accompanying store.py test).
    """
    if event_class not in EVENT_CLASSES:
        raise AuditValidationError(
            f"event_class must be one of {sorted(EVENT_CLASSES)!r}, got {event_class!r}"
        )
    if type not in TYPE_CATALOGUE:
        raise AuditValidationError(
            f"type {type!r} is not in the v9.13.0 TYPE_CATALOGUE; extending "
            f"this set is a deliberate code change for the emission-point "
            f"task that needs it, not a caller-supplied bypass"
        )
    if severity not in SEVERITIES:
        raise AuditValidationError(
            f"severity must be one of {sorted(SEVERITIES)!r}, got {severity!r}"
        )
    if source_component not in SOURCE_COMPONENTS:
        raise AuditValidationError(
            f"source_component {source_component!r} is not in the v9.13.0 "
            f"SOURCE_COMPONENTS catalogue"
        )

    install_id = _validate_opaque(install_id, "install_id")

    if event_id is None:
        event_id = str(uuid.uuid4())
    else:
        event_id = _validate_opaque(event_id, "event_id")

    if occurred_at is not None:
        if not isinstance(occurred_at, str) or not occurred_at:
            raise AuditValidationError("occurred_at must be a non-empty string")
    else:
        occurred_at = _utc_now_iso()

    if session_id is not None:
        session_id = _validate_opaque(session_id, "session_id")
    if correlation_id is not None:
        correlation_id = _validate_opaque(correlation_id, "correlation_id")

    issue_id = _normalize_issue_id(issue_id)

    if outcome is not None and outcome not in OUTCOMES:
        raise AuditValidationError(
            f"outcome must be one of {sorted(OUTCOMES)!r} or None, got {outcome!r}"
        )
    if error_detail_code is not None and error_detail_code not in ERROR_DETAIL_CODES:
        raise AuditValidationError(
            f"error_detail_code {error_detail_code!r} is not in the closed "
            f"ERROR_DETAIL_CODES taxonomy -- never raw exception text "
            f"(SIEM design §3.2)"
        )

    if path_scope is not None:
        path_scope = _validate_path_scope(path_scope)
    if override_reason is not None:
        override_reason = _validate_bounded_text(override_reason, "override_reason")
    if git_ref is not None:
        git_ref = _validate_bounded_text(git_ref, "git_ref")

    # UI-80: prev_hash is computed and the row is inserted inside ONE
    # exclusive-write transaction, so two concurrent callers can never both
    # read the same "last row" and fork the chain -- see
    # audit_chain.next_prev_hash()'s own docstring for the exact contract
    # this BEGIN IMMEDIATE/COMMIT pairing satisfies (the same pattern
    # profile.py::update_preference() already established for control.db).
    #
    # UI-88: self-detecting nested-transaction support (see module
    # docstring's "NESTED-TRANSACTION SUPPORT" section) -- if the caller has
    # ALREADY opened a transaction (conn.in_transaction is True), this
    # function skips its own BEGIN IMMEDIATE/COMMIT/ROLLBACK and lets the
    # outer caller own the atomicity boundary. Ordinary top-level callers
    # (conn.in_transaction is False on entry) get exactly the prior
    # behavior.
    _owns_transaction = not conn.in_transaction
    if _owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        prev_hash = _audit_chain.next_prev_hash(conn)
        # BUG-SIEMEXPORT-9.13.0-SIEMCURSOR-001 (DESIGN-001 remediation): a
        # durable, monotonic, never-reused insertion-order value, computed
        # inside this SAME transaction for the identical race-safety reason
        # prev_hash already is (see _next_insert_seq()'s own docstring).
        # Internal bookkeeping only -- never caller-settable (no parameter
        # accepts it, matching prev_hash's own treatment) and never exported
        # by siem_serialize.py's explicit per-format field tuples.
        insert_seq = _next_insert_seq(conn)
        conn.execute(
            "INSERT INTO siem_events "
            "(event_id, schema_version, occurred_at, event_class, type, severity, "
            " source_component, install_id, session_id, correlation_id, issue_id, "
            " outcome, error_detail_code, path_scope, override_reason, git_ref, "
            " prev_hash, insert_seq) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                SCHEMA_VERSION,
                occurred_at,
                event_class,
                type,
                severity,
                source_component,
                install_id,
                session_id,
                correlation_id,
                issue_id,
                outcome,
                error_detail_code,
                path_scope,
                override_reason,
                git_ref,
                prev_hash,
                insert_seq,
            ),
        )
        if _owns_transaction:
            conn.execute("COMMIT")
    except Exception:
        if _owns_transaction:
            conn.execute("ROLLBACK")
        raise
    return {
        "event_id": event_id,
        "schema_version": SCHEMA_VERSION,
        "occurred_at": occurred_at,
        "event_class": event_class,
        "type": type,
        "severity": severity,
        "source_component": source_component,
        "install_id": install_id,
        "session_id": session_id,
        "correlation_id": correlation_id,
        "issue_id": issue_id,
        "outcome": outcome,
        "error_detail_code": error_detail_code,
        "path_scope": path_scope,
        "override_reason": override_reason,
        "git_ref": git_ref,
        "prev_hash": prev_hash,
        "insert_seq": insert_seq,
    }


def get_event(conn: sqlite3.Connection, event_id: str) -> "dict | None":
    """Read one event by its opaque `event_id` primary key. Returns `None`
    if absent -- an empty table (the v9.13.0 norm, since no real emitter is
    wired yet) is a normal, non-error state, never raised."""
    row = conn.execute(
        "SELECT * FROM siem_events WHERE event_id = ?", (event_id,)
    ).fetchone()
    if row is None:
        return None
    return _row_to_dict(row)


def list_events(conn: sqlite3.Connection) -> "list[dict]":
    """All events, oldest first. Returns `[]` on an empty/unpopulated table
    -- the expected v9.13.0 shape, never an error."""
    rows = conn.execute(
        "SELECT * FROM siem_events ORDER BY occurred_at, event_id"
    ).fetchall()
    return [_row_to_dict(row) for row in rows]


def list_events_recent_first(conn: sqlite3.Connection) -> "list[dict]":
    """All events, newest first -- a DECLARED SIBLING read primitive to
    `list_events()` above, never a modification of it (v9.13.0 T3.28,
    `IMPL-008`, 2026-08-19 Toji delta audit, MEDIUM: "SIEM timeline returns
    oldest-first despite its newest-first contract").

    WHY A SIBLING FUNCTION, NOT A REORDERED `list_events()`: `list_events()`
    is depended on by 30+ existing call sites across
    `tests/brain/test_siem_purge.py`, `test_siem_export.py`,
    `test_siem_hash_chain.py`, `test_cortex_control_telemetry_ingest.py`, and
    `siem_direct.py`'s own tests, several of which assert on this table's
    read order directly (e.g. `test_siem_purge.py`'s post-purge ordering
    checks). Reusing `list_events()` for a UI read surface that needs the
    OPPOSITE order and mutating its own `ORDER BY` in place would silently
    flip the read contract every existing forensic-replay caller already
    relies on. `notifications.list_events()`'s own docstring already
    establishes this exact sibling-function precedent for the identical
    shape of problem: "deliberately the OPPOSITE convention from
    `audit.list_events()`'s own oldest-first order... the two ledgers serve
    different reading directions on purpose." This function is that same
    precedent applied a second time, within THIS module, for a caller
    (the SIEM dashboard timeline/gate-audit views, UI-81) that reads
    top-down from most-recent -- ordinary UI reading direction, not
    forensic replay.

    ORDERING KEY CHOICE: `insert_seq` (schema v3, `BUG-SIEMEXPORT-9.13.0-
    SIEMCURSOR-001`'s durable, monotonic, never-reused row-insertion-order
    counter), NOT `occurred_at`. This is a REAL query-boundary `ORDER BY
    ... DESC`, not a Python-side reversal of a possibly-truncated page (this
    function has no `LIMIT`, so a full-list reversal would in fact be
    equivalent here, but the query-level approach is the one the finding's
    own remediation explicitly prefers, and is also the more ROBUST choice
    independent of any future pagination: `occurred_at` is caller-supplied
    EVENT time, not insertion order, and `siem_export.py`'s own module
    docstring documents that the telemetry ingester deliberately backfills
    OLDER `occurred_at` values as a normal startup condition -- an
    `occurred_at`-ordered "newest first" view would then intersperse
    backfilled old-timestamped rows out of their true insertion order,
    exactly the failure mode `_fetch_events_after()`'s own `insert_seq`
    migration already fixed for the EXPORT cursor. `insert_seq DESC` is
    immune to that: a later-inserted row is never "before" an
    earlier-inserted one regardless of its own `occurred_at` value, so
    ties/out-of-order timestamps can never produce a non-deterministic or
    surprising sort -- `insert_seq` is a strictly monotonic, unique-per-row
    integer, so no secondary tie-breaker is needed (unlike `notifications.
    list_events()`'s own `occurred_at DESC, rowid DESC`, which needs one
    because the notification table has no equivalent durable counter)."""
    rows = conn.execute(
        "SELECT * FROM siem_events ORDER BY insert_seq DESC"
    ).fetchall()
    return [_row_to_dict(row) for row in rows]
