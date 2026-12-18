"""notification_events / notification_read_state: envelope + taxonomy +
ledger/read-state CRUD + evict-on-insert (v9.13.0 UI-63, engineering plan row
UI-63, `docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` line
~179).

Governing documents:
  - `docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara-addendum-notifications.md`
    (rev 2, `@conditions` folded in, Megumi `SEC-UINOTIF-9.13.0-001`) --
    A§3.3 (read-state persistence / `control.db` table design / retention /
    reset dispositions / mirror exclusion), A§4.2 (normalized event
    taxonomy), A§4.3 (the explicit NEVER-INCLUDED exclusion list and its
    governing rule), A8 M6 (the ruling this module implements).
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §6.4 (the four reset kinds), §7.1 (control.db schema conventions),
    §7.3 (the Cortex mirror -- this module's tables are siblings of that
    schema, deliberately OUTSIDE it).

**Scope discipline (explicitly out of scope for this task, per the plan
row):** this module owns the envelope schema, the closed taxonomy, and the
ledger/read-state CRUD -- NOT emission. Nothing in this file is wired to the
job manager, the SSE channel, or the protocol-events watcher; those are
`UI-64` (`cortex_ui/service/events.py`/`notification_buffer.py`) and `UI-65`
(`cortex_ui/service/watcher.py`), which call `record_event()` below as their
own write path. `record_event()`'s `issue_id` handling performs the same
length/grammar-SHAPE validation `cortex/control/audit.py`'s own
`_normalize_issue_id()` establishes (drop-not-truncate on mismatch) as a
storage-layer backstop -- the FULL C-M5.1 obligation ("bind the validator to
`scripts/idgov/grammar.py::ISSUE_ID_RE`... test required: assert the
service's validator and `grammar.py::is_wellformed` agree over a shared
corpus") is explicitly `UI-65`'s acceptance criterion (A§7 item 19), not
this module's -- this module cannot import `scripts/idgov/grammar` for the
same reason `audit.py`'s own docstring already gives (`cortex/control/*.py`
is a shipped library package with no `scripts/` dependency).

METADATA-ONLY ENFORCEMENT, structurally, not just by convention (matching
`audit.py`'s own established discipline for `siem_events`):
`record_event()` takes ONLY the columns `notification_events` declares, as
keyword-only parameters with NO `**kwargs` catch-all. Passing a field this
table does not have (`message=`, `body=`, `details=`, `title=`, `path=`, or
anything else free-string-shaped) raises `TypeError` at the call boundary,
before any validation code even runs -- addendum A§3.3's own words: "No body
column exists in this schema. The absence is structural." enforced twice,
once at the DDL level (`store.NOTIFICATION_EVENTS_BANNED_COLUMNS` + its
test) and once at this Python call-boundary level.

**Per-type closed field sets (a STRICTER contract than `audit.record_event()`
uses for `siem_events`, deliberately):** `TYPE_ALLOWED_FIELDS` maps each of
the 13 A§4.2 event types to the exact subset of type-specific columns that
type may populate. Supplying a field outside that type's own set (e.g.
`job_id=` on an `agent.entry_filed` event) is rejected -- addendum A§4.2's
own governing rule: "If a value cannot be expressed as [a fixed enum
member / a UTC instant / an opaque identifier / a grammar-bound identifier
/ a bounded integer] -- it is not eligible to be in an event," read here to
also mean a field is not eligible on an event `type` that never declared it.
This module deliberately does NOT enforce presence (which fields a type
`type` MUST supply) -- only shape and cross-type field leakage; presence
enforcement belongs to the real emission-point tasks (`UI-64`/`UI-65`) that
know, per call site, which fields are actually always available.

**`outcome` is auto-derived, never caller-supplied.** A§4.2's own type
catalogue writes it as a literal constant per job type ("outcome:
succeeded", "outcome: failed", "outcome: cancelled" -- not a variable), so
`record_event()` has no `outcome` parameter at all; the value is filled in
internally from `type` via `_JOB_TYPE_OUTCOME`. One less caller-controlled
value that could ever disagree with its own `type`.

**Read-state storage (A§3.3 M6a/M6b, ruled):** `notification_read_state`
holds exactly the three columns the addendum declares (`event_id`,
`read_at_utc`, `dismissed`). The single-row `notifications_seen_through`
high-water mark is stored as a row in the ALREADY-EXISTING `schema_meta`
key/value table (see `store.py`'s own DDL comment for that table, and the
`_migrate_v2_add_notifications` docstring for why a bespoke third table was
rejected) -- `mark_all_read()` writes it in true O(1), never touching a
single `notification_events`/`notification_read_state` row.

**Retention / eviction (C-M6.2, C-M6.3):** `_evict_over_cap()` runs
UNCONDITIONALLY inside `record_event()`'s own write transaction (its own,
or an outer caller's -- see NESTED-TRANSACTION SUPPORT below), every
single call -- there is no periodic sweeper, no scheduler, no background
thread anywhere in this module. The 200-event/30-day cap (whichever is hit
first) is therefore enforced even in a process that starts, inserts one
event, and exits immediately. The cap is not raisable or disableable from
this module's public API (C-M6.3) -- no parameter anywhere here widens it.

**`record_event()` NESTED-TRANSACTION SUPPORT** (`SEC-CORTEXUI-9.13.0-018`,
Megumi T2 UI-63 review, 2026-08-12, remediated same day): mirrors
`audit.record_event()`'s UI-88 self-detecting fix (`cortex/control/audit.py`
lines 494-531) verbatim, carried forward into this structurally identical
sibling writer in the same package. This function used to issue an
unconditional `BEGIN IMMEDIATE`/`COMMIT` -- the exact pre-UI-88 shape that
raised `sqlite3.OperationalError: cannot start a transaction within a
transaction` the first time a caller already owned an open transaction
(SQLite has no nested-transaction primitive). No real caller in this
codebase hit this yet (UI-64/UI-65 do not exist), but it was a foreseeable,
deterministic crash trap for whichever of them first needs to write a
notification event atomically alongside another `control.db` write. The
function now detects whether it is ALREADY inside an open transaction via
`conn.in_transaction` and, if so, skips its own `BEGIN IMMEDIATE`/`COMMIT`/
`ROLLBACK` -- letting the outer caller own the atomicity boundary instead.
Fully backward-compatible: every existing call site has
`conn.in_transaction is False` on entry and sees EXACTLY the prior
behavior; see `tests/brain/test_cortex_control_notifications.py::
TestRecordEventNestedTransactionSupport` for the direct proof of both the
unchanged standalone behavior and the new nested behavior.

**Reset dispositions (C-M6(e), G§6.4's four-way table):**
`RESET_DISPOSITIONS` is the declared four-way mapping; `purge_for_
factory_reset()` is the ONLY purge function this module exposes. Normal/
appearance/login resets retain this ledger by ABSENCE -- there is
deliberately no `purge_for_normal_reset()`/etc. for a future reset
orchestrator to accidentally wire up wrong.

**Mirror exclusion (C-M6.1, A§7 item 17):** `MIRROR_EXCLUDED_KEYS` is this
module's own declared column-name surface. `cortex/control/mirror.py`'s
`build_mirror_payload()` can only ever project keys present in
`profile.PREFERENCE_ALLOWLIST` (via `profile.resolve_effective_profile()`'s
`SAFE_DEFAULTS` construction) -- these tables live entirely outside
`effective_preferences`, so no ledger/read-state value can reach the mirror
by construction. `tests/brain/test_cortex_control_notifications.py`'s
`TestMirrorExclusion` proves this as a DECLARED-vs-EFFECTIVE assertion
against the REAL, live `profile.PREFERENCE_ALLOWLIST` and a REAL resolved
profile/mirror payload -- not a hand-copied mirror of either.

RISK REGISTER ITEM 3 (inherited from `store.py`/`profile.py`/`mirror.py`'s
module docstrings, and directly applicable here): this module never imports
`store.py`'s `brain.db` engine (the OTHER `store.py`, `cortex/store.py`),
opens a `brain.db` connection, or depends on the vector/embedding stack.
Every function here operates purely on the `sqlite3.Connection` its caller
already opened against `control.db`.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Callable

from ..errors import NotificationValidationError

# ---------------------------------------------------------------------------
# Closed enums (addendum A§4.2)
# ---------------------------------------------------------------------------

SEVERITIES = frozenset({"info", "warning", "critical"})

SOURCES = frozenset({"job_manager", "protocol_watcher", "service"})

JOB_KINDS = frozenset(
    {
        "index",
        "export",
        "encrypt",
        "backup",
        "restore",
        "compact",
        "recover",
        "reset",
        "verify",
    }
)

# A§4.2's type catalogue writes `outcome` as a literal constant per job
# type, not a caller-supplied value -- see module docstring's "outcome is
# auto-derived" note. OUTCOMES is derived FROM this mapping (never a
# separately hand-copied set) so the two can never drift apart.
_JOB_TYPE_OUTCOME = MappingProxyType(
    {
        "job.completed": "succeeded",
        "job.failed": "failed",
        "job.cancelled": "cancelled",
    }
)
OUTCOMES = frozenset(_JOB_TYPE_OUTCOME.values())

# The ten protocol agents (CLAUDE.md "Nine Resident Agents + External
# Auditor" -- Toji is non-resident but still a valid `agent` value here
# since A§4.2's `agent.status_tag` example cites Megumi filing status tags
# authored by any of the ten identities that can append to the two watched
# records).
AGENTS = frozenset(
    {
        "gojo",
        "yuuji",
        "megumi",
        "nobara",
        "todo",
        "maki",
        "panda",
        "inumaki",
        "sukuna",
        "toji",
    }
)

# A§4.1.8's two watched protocol records, by their `record` enum name (the
# enum exists specifically so a path never has to travel -- A§4.3 item 3).
RECORDS = frozenset({"dev_notes", "security_review"})

STATUS_TAGS = frozenset(
    {"user_review", "approved", "remediation_required", "re_review", "design_approved"}
)

# CLAUDE.md Work Session Monitoring thresholds (§7 Rec #6).
THRESHOLDS = frozenset({"4h", "6h", "8h"})

CORTEX_STATES = frozenset({"available", "unavailable", "locked", "degraded"})

STALENESS_BANDS = frozenset({"hours", "days", "weeks"})

# G§11.2's stable API error taxonomy (`job.failed`'s `error_code` field,
# A§4.2: "from G§11.2's stable error taxonomy enum, never an error
# message"). Duplicated here rather than imported from `audit.py`'s private
# `_API_ERROR_TAXONOMY` -- matching this package's own established
# "duplicate the SHAPE, not a private cross-module import" convention
# (`audit.py`'s own `issue_id` design-decision note explains the same
# choice for a different field).
ERROR_CODES = frozenset(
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

# A§4.2's type catalogue: each event `type` -> the exact subset of
# type-specific columns it may populate. EVENT_TYPES is derived from this
# mapping's keys (never a separately hand-copied set) so the two can never
# drift apart -- the same discipline OUTCOMES/_JOB_TYPE_OUTCOME already use
# above.
TYPE_ALLOWED_FIELDS: "MappingProxyType[str, frozenset[str]]" = MappingProxyType(
    {
        "job.completed": frozenset({"job_id", "job_kind", "item_count"}),
        "job.failed": frozenset({"job_id", "job_kind", "error_code"}),
        "job.cancelled": frozenset({"job_id", "job_kind"}),
        "agent.entry_filed": frozenset({"agent", "record", "issue_id"}),
        "agent.status_tag": frozenset({"agent", "record", "status_tag", "issue_id"}),
        "session.started": frozenset({"session_id"}),
        "session.ended": frozenset({"session_id"}),
        "session.alert": frozenset({"threshold"}),
        "system.cortex_state_changed": frozenset({"state"}),
        "system.mirror_pending": frozenset({"profile_revision"}),
        "system.mirror_resolved": frozenset({"profile_revision"}),
        "system.index_stale": frozenset({"staleness_band"}),
        "system.watcher_resync": frozenset({"record"}),
    }
)
EVENT_TYPES = frozenset(TYPE_ALLOWED_FIELDS.keys())

# The four event `type`s A§4.2 marks as job-manager-sourced -- used only to
# decide whether `outcome` is auto-derived; not a caller-facing constant.
_JOB_TYPES = frozenset(_JOB_TYPE_OUTCOME.keys())

# A§4.2: "correlation_id | Present on failures only (G§11.1)." The only
# genuine "failure" type in the v9.13.0 catalogue is `job.failed`.
_TYPES_ALLOWING_CORRELATION_ID = frozenset({"job.failed"})

# ---------------------------------------------------------------------------
# issue_id: local mirror of scripts/idgov/grammar.py::ISSUE_ID_RE's grammar
# shape -- see module docstring for why this is a value-level mirror rather
# than a cross-package import (identical reasoning to audit.py's own
# documented "issue_id design decision").
# ---------------------------------------------------------------------------

_ISSUE_ID_FAMILIES = ("SEC", "BUG", "FEAT", "IMPL", "CODE", "ISS", "TEST", "MF", "LL", "SF")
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
_ISSUE_ID_MAX_LEN = 64  # C-M5.3


def _normalize_issue_id(value: "str | None") -> "str | None":
    """Drop-not-truncate on mismatch (C-M5.4): a provided `issue_id` that is
    oversized or does not match the grammar is silently DROPPED (returned as
    `None`), never truncated and never fatal to the whole event write -- an
    event is still worth recording even if its optional cross-reference is
    malformed."""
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
    """`event_id`/`job_id`/`session_id`/`correlation_id` are documented as
    OPAQUE identifiers (A§4.2) -- not free text. Bounded length and
    control-character rejection keep "opaque" from becoming a smuggling
    channel (same discipline `audit.py`'s own `_validate_opaque()` uses)."""
    if not isinstance(value, str) or not value:
        raise NotificationValidationError(f"{field_name} must be a non-empty string")
    if len(value) > max_len:
        raise NotificationValidationError(f"{field_name} exceeds max length {max_len}")
    if any(ord(ch) < 0x20 for ch in value):
        raise NotificationValidationError(f"{field_name} must not contain control characters")
    return value


def _validate_bounded_int(value: int, field_name: str, *, max_value: int = 10**9) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise NotificationValidationError(f"{field_name} must be an int")
    if value < 0 or value > max_value:
        raise NotificationValidationError(
            f"{field_name} must be between 0 and {max_value}, got {value}"
        )
    return value


def _utc_now_iso(instant: "datetime | None" = None) -> str:
    """RFC 3339 UTC instant, matching the project's time-authority
    convention (the exact strftime shape `profile.py`/`mirror.py`/
    `audit.py`'s own `_utc_now_iso()` helpers already use)."""
    moment = instant if instant is not None else datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_occurred_at(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise NotificationValidationError("occurred_at must be a non-empty string")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise NotificationValidationError(
            f"occurred_at must be an RFC 3339 UTC instant "
            f"(YYYY-MM-DDTHH:MM:SSZ), got {value!r}"
        ) from exc
    return value


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in row.keys()}


# ---------------------------------------------------------------------------
# notification_events: schema constants (A§7 item 2's declared closed set)
# ---------------------------------------------------------------------------

NOTIFICATION_EVENTS_COLUMNS = frozenset(
    {
        "event_id",
        "type",
        "severity",
        "occurred_at",
        "source",
        "correlation_id",
        "job_id",
        "job_kind",
        "outcome",
        "item_count",
        "error_code",
        "agent",
        "record",
        "issue_id",
        "status_tag",
        "session_id",
        "threshold",
        "state",
        "profile_revision",
        "staleness_band",
    }
)

NOTIFICATION_READ_STATE_COLUMNS = frozenset({"event_id", "read_at_utc", "dismissed"})

_SEEN_THROUGH_KEY = "notifications_seen_through"

# C-M6.1 / A§7 item 17: the declared surface a mirror-projection naming
# collision could ever occur on -- see `TestMirrorExclusion` in the sibling
# test module for the DECLARED-vs-EFFECTIVE assertion against the REAL
# `profile.PREFERENCE_ALLOWLIST`.
MIRROR_EXCLUDED_KEYS = frozenset(
    NOTIFICATION_EVENTS_COLUMNS | NOTIFICATION_READ_STATE_COLUMNS | {_SEEN_THROUGH_KEY}
)

# ---------------------------------------------------------------------------
# Retention (C-M6.2, C-M6.3)
# ---------------------------------------------------------------------------

RETENTION_MAX_EVENTS = 200
RETENTION_MAX_AGE_DAYS = 30


def _evict_over_cap(conn: sqlite3.Connection, *, now: datetime) -> None:
    """C-M6.2: enforced AT WRITE TIME, never by a periodic sweeper. Called
    unconditionally inside `record_event()`'s own write transaction on
    EVERY call, so the 200-event/30-day cap (whichever is hit first) holds
    even in a process with no scheduler, background thread, or service
    loop running at all -- see
    `tests/brain/test_cortex_control_notifications.py::TestEvictOnInsert`
    for the direct proof (including a single-insert self-eviction case).

    Age-based eviction first, then count-based -- order does not affect the
    end state (both are simple DELETEs against the same predicate space),
    but age-first keeps the count-based DELETE's candidate set smaller on
    the common path. `occurred_at` string comparison is safe because
    `_utc_now_iso()` always produces the same fixed-width, zero-padded,
    UTC-anchored format -- lexicographic order equals chronological order
    (the same convention `audit.list_events()`'s own `ORDER BY occurred_at`
    already relies on).
    """
    cutoff = _utc_now_iso(now - timedelta(days=RETENTION_MAX_AGE_DAYS))
    conn.execute("DELETE FROM notification_events WHERE occurred_at < ?", (cutoff,))
    conn.execute(
        "DELETE FROM notification_events WHERE event_id NOT IN ("
        "  SELECT event_id FROM notification_events "
        "  ORDER BY occurred_at DESC, rowid DESC LIMIT ?"
        ")",
        (RETENTION_MAX_EVENTS,),
    )
    # Cascade: an evicted event's read-state row would otherwise become a
    # permanent orphan (no FK exists between these two tables -- store.py's
    # own "no foreign keys between these tables" convention), silently
    # defeating the whole point of a BOUNDED ledger. Keeping read-state
    # bounded by the same cap is a deliberate extension of C-M6.2/C-M6.3,
    # not merely a side effect.
    conn.execute(
        "DELETE FROM notification_read_state WHERE event_id NOT IN "
        "(SELECT event_id FROM notification_events)"
    )


# ---------------------------------------------------------------------------
# notification_events: ledger write path
# ---------------------------------------------------------------------------


def record_event(
    conn: sqlite3.Connection,
    *,
    type: str,
    severity: str,
    source: str,
    event_id: "str | None" = None,
    occurred_at: "str | None" = None,
    correlation_id: "str | None" = None,
    job_id: "str | None" = None,
    job_kind: "str | None" = None,
    item_count: "int | None" = None,
    error_code: "str | None" = None,
    agent: "str | None" = None,
    record: "str | None" = None,
    issue_id: "str | None" = None,
    status_tag: "str | None" = None,
    session_id: "str | None" = None,
    threshold: "str | None" = None,
    state: "str | None" = None,
    profile_revision: "int | None" = None,
    staleness_band: "str | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> dict:
    """Write one metadata-only `notification_events` row and enforce the
    C-M6.2 retention cap in the SAME transaction.

    Every parameter above maps 1:1 to one of the table's 20 declared
    columns, except `outcome` (auto-derived from `type` for job events --
    see module docstring) and `schema`-level bookkeeping columns this table
    does not have. Raises `NotificationValidationError` on any malformed or
    out-of-type-scope field. Raises `TypeError` (Python's own, from the
    keyword-only signature) if the caller passes ANY field this table does
    not have -- `message=`, `body=`, `details=`, `title=`, `path=` are
    structurally impossible to pass, not merely validated-and-rejected.
    """
    if type not in EVENT_TYPES:
        raise NotificationValidationError(
            f"type {type!r} is not in the v9.13.0 EVENT_TYPES catalogue"
        )
    if severity not in SEVERITIES:
        raise NotificationValidationError(
            f"severity must be one of {sorted(SEVERITIES)!r}, got {severity!r}"
        )
    if source not in SOURCES:
        raise NotificationValidationError(
            f"source must be one of {sorted(SOURCES)!r}, got {source!r}"
        )

    allowed = TYPE_ALLOWED_FIELDS[type]
    candidates = {
        "job_id": job_id,
        "job_kind": job_kind,
        "item_count": item_count,
        "error_code": error_code,
        "agent": agent,
        "record": record,
        "issue_id": issue_id,
        "status_tag": status_tag,
        "session_id": session_id,
        "threshold": threshold,
        "state": state,
        "profile_revision": profile_revision,
        "staleness_band": staleness_band,
    }
    for field_name, value in candidates.items():
        if value is not None and field_name not in allowed:
            raise NotificationValidationError(
                f"{field_name!r} is not a valid field for event type {type!r} "
                f"(A§4.2 declares only {sorted(allowed)!r} for this type)"
            )

    clock_fn = clock or _default_clock
    now_dt = clock_fn()

    if event_id is None:
        event_id = uuid.uuid4().hex
    else:
        event_id = _validate_opaque(event_id, "event_id")

    if occurred_at is not None:
        occurred_at = _validate_occurred_at(occurred_at)
    else:
        occurred_at = _utc_now_iso(now_dt)

    if correlation_id is not None:
        if type not in _TYPES_ALLOWING_CORRELATION_ID:
            raise NotificationValidationError(
                f"correlation_id is only valid on {sorted(_TYPES_ALLOWING_CORRELATION_ID)!r} "
                f"events (A§4.2: present on failures only), not {type!r}"
            )
        correlation_id = _validate_opaque(correlation_id, "correlation_id")

    if job_id is not None:
        job_id = _validate_opaque(job_id, "job_id")
    if job_kind is not None and job_kind not in JOB_KINDS:
        raise NotificationValidationError(
            f"job_kind must be one of {sorted(JOB_KINDS)!r}, got {job_kind!r}"
        )
    outcome = _JOB_TYPE_OUTCOME.get(type)

    if item_count is not None:
        item_count = _validate_bounded_int(item_count, "item_count")
    if error_code is not None and error_code not in ERROR_CODES:
        raise NotificationValidationError(
            f"error_code {error_code!r} is not in the closed ERROR_CODES taxonomy "
            f"-- never raw exception text (A§4.2)"
        )
    if agent is not None and agent not in AGENTS:
        raise NotificationValidationError(f"agent must be one of {sorted(AGENTS)!r}, got {agent!r}")
    if record is not None and record not in RECORDS:
        raise NotificationValidationError(f"record must be one of {sorted(RECORDS)!r}, got {record!r}")

    issue_id = _normalize_issue_id(issue_id)

    if status_tag is not None and status_tag not in STATUS_TAGS:
        raise NotificationValidationError(
            f"status_tag must be one of {sorted(STATUS_TAGS)!r}, got {status_tag!r}"
        )
    if session_id is not None:
        session_id = _validate_opaque(session_id, "session_id")
    if threshold is not None and threshold not in THRESHOLDS:
        raise NotificationValidationError(
            f"threshold must be one of {sorted(THRESHOLDS)!r}, got {threshold!r}"
        )
    if state is not None and state not in CORTEX_STATES:
        raise NotificationValidationError(
            f"state must be one of {sorted(CORTEX_STATES)!r}, got {state!r}"
        )
    if profile_revision is not None:
        profile_revision = _validate_bounded_int(profile_revision, "profile_revision")
    if staleness_band is not None and staleness_band not in STALENESS_BANDS:
        raise NotificationValidationError(
            f"staleness_band must be one of {sorted(STALENESS_BANDS)!r}, got {staleness_band!r}"
        )

    # SEC-CORTEXUI-9.13.0-018: self-detecting nested-transaction support,
    # mirroring `audit.record_event()`'s UI-88 fix (`cortex/control/
    # audit.py` lines 494-531) verbatim. If the caller has ALREADY opened a
    # transaction (conn.in_transaction is True), this function skips its
    # own BEGIN IMMEDIATE/COMMIT/ROLLBACK and lets the outer caller own the
    # atomicity boundary -- required for a future caller (UI-64/UI-65) that
    # needs to write a notification event atomically alongside another
    # control.db write. Ordinary top-level callers (conn.in_transaction is
    # False on entry) get exactly the prior behavior.
    _owns_transaction = not conn.in_transaction
    if _owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO notification_events "
            "(event_id, type, severity, occurred_at, source, correlation_id, "
            " job_id, job_kind, outcome, item_count, error_code, agent, record, "
            " issue_id, status_tag, session_id, threshold, state, profile_revision, "
            " staleness_band) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                type,
                severity,
                occurred_at,
                source,
                correlation_id,
                job_id,
                job_kind,
                outcome,
                item_count,
                error_code,
                agent,
                record,
                issue_id,
                status_tag,
                session_id,
                threshold,
                state,
                profile_revision,
                staleness_band,
            ),
        )
        _evict_over_cap(conn, now=now_dt)
        if _owns_transaction:
            conn.execute("COMMIT")
    except Exception:
        if _owns_transaction:
            conn.execute("ROLLBACK")
        raise

    # The row itself may have been evicted by its own write (e.g. a
    # deliberately backfilled `occurred_at` older than the 30-day cutoff --
    # see TestEvictOnInsert's self-eviction test). get_event() returning
    # None in that case is the correct, honest signal.
    return get_event(conn, event_id) or {
        "event_id": event_id,
        "type": type,
        "severity": severity,
        "occurred_at": occurred_at,
        "source": source,
        "correlation_id": correlation_id,
        "job_id": job_id,
        "job_kind": job_kind,
        "outcome": outcome,
        "item_count": item_count,
        "error_code": error_code,
        "agent": agent,
        "record": record,
        "issue_id": issue_id,
        "status_tag": status_tag,
        "session_id": session_id,
        "threshold": threshold,
        "state": state,
        "profile_revision": profile_revision,
        "staleness_band": staleness_band,
    }


def get_event(conn: sqlite3.Connection, event_id: str) -> "dict | None":
    """Read one event by its opaque `event_id` primary key. Returns `None`
    if absent (never evicted, never inserted, or evicted since) -- an empty
    or partially-evicted table is a normal state, never raised."""
    row = conn.execute(
        "SELECT * FROM notification_events WHERE event_id = ?", (event_id,)
    ).fetchone()
    return _row_to_dict(row) if row is not None else None


def list_events(conn: sqlite3.Connection, *, limit: "int | None" = None) -> "list[dict]":
    """Newest-first (A§3.2's NotificationCenter row list reads
    top-down from "most recent") -- deliberately the OPPOSITE convention
    from `audit.list_events()`'s own oldest-first order (an append-only
    security ledger read for forensic replay); the two ledgers serve
    different reading directions on purpose."""
    sql = "SELECT * FROM notification_events ORDER BY occurred_at DESC, rowid DESC"
    params: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


# ---------------------------------------------------------------------------
# notification_read_state: read-state CRUD (A§3.3)
# ---------------------------------------------------------------------------


def mark_read(
    conn: sqlite3.Connection,
    event_id: str,
    *,
    clock: "Callable[[], datetime] | None" = None,
) -> dict:
    """Upsert a per-event read-state row with `read_at_utc` set to now
    (or the injected `clock`'s value). Raises `NotificationValidationError`
    for an unknown `event_id` -- the caller-contract check prevents
    unbounded orphan-row accumulation for `event_id`s that never existed or
    were already evicted (matching this module's own bounded-ledger
    guarantee for the ledger's sibling table)."""
    if get_event(conn, event_id) is None:
        raise NotificationValidationError(f"unknown event_id: {event_id!r}")
    now_dt = (clock or _default_clock)()
    conn.execute(
        "INSERT INTO notification_read_state(event_id, read_at_utc, dismissed) "
        "VALUES (?, ?, 0) "
        "ON CONFLICT(event_id) DO UPDATE SET read_at_utc = excluded.read_at_utc",
        (event_id, _utc_now_iso(now_dt)),
    )
    conn.commit()
    return get_read_state(conn, event_id)


def set_dismissed(conn: sqlite3.Connection, event_id: str, dismissed: bool) -> dict:
    """Upsert a per-event `dismissed` flag. Same unknown-`event_id` guard as
    `mark_read()`, for the same bounded-orphan reason."""
    if get_event(conn, event_id) is None:
        raise NotificationValidationError(f"unknown event_id: {event_id!r}")
    conn.execute(
        "INSERT INTO notification_read_state(event_id, read_at_utc, dismissed) "
        "VALUES (?, NULL, ?) "
        "ON CONFLICT(event_id) DO UPDATE SET dismissed = excluded.dismissed",
        (event_id, int(bool(dismissed))),
    )
    conn.commit()
    return get_read_state(conn, event_id)


def get_read_state(conn: sqlite3.Connection, event_id: str) -> "dict | None":
    row = conn.execute(
        "SELECT event_id, read_at_utc, dismissed FROM notification_read_state "
        "WHERE event_id = ?",
        (event_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "event_id": row["event_id"],
        "read_at_utc": row["read_at_utc"],
        "dismissed": bool(row["dismissed"]),
    }


def mark_all_read(conn: sqlite3.Connection, *, through: str) -> None:
    """O(1) high-water mark write (A§3.3: "...which is what 'Mark all as
    read' writes in O(1) instead of N row updates.") -- a single upsert into
    `schema_meta`, never one write per `notification_events` row. `through`
    is the newest `occurred_at` instant the owner has opened the panel
    past; validated as a non-empty RFC 3339 UTC instant, the same shape
    `record_event()`'s own `occurred_at` accepts."""
    through = _validate_occurred_at(through)
    conn.execute(
        "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_SEEN_THROUGH_KEY, through),
    )
    conn.commit()


def get_seen_through(conn: sqlite3.Connection) -> "str | None":
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = ?", (_SEEN_THROUGH_KEY,)
    ).fetchone()
    return row[0] if row is not None else None


# ---------------------------------------------------------------------------
# Reset dispositions (C-M6(e), governing G§6.4's four-way table)
# ---------------------------------------------------------------------------

RESET_DISPOSITIONS: "MappingProxyType[str, str]" = MappingProxyType(
    {
        "normal": "retain",
        "appearance": "retain",
        "login": "retain",
        "factory": "purge",
    }
)


def purge_for_factory_reset(conn: sqlite3.Connection) -> dict:
    """The ONLY purge path this module exposes -- see `RESET_DISPOSITIONS`
    and the module docstring's "Reset dispositions" note for why normal/
    appearance/login resets have no corresponding function here at all
    (retention by absence, not by a passthrough no-op). Purges BOTH tables
    and the `notifications_seen_through` high-water mark, atomically."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        events_purged = conn.execute(
            "SELECT COUNT(*) FROM notification_events"
        ).fetchone()[0]
        read_state_purged = conn.execute(
            "SELECT COUNT(*) FROM notification_read_state"
        ).fetchone()[0]
        conn.execute("DELETE FROM notification_events")
        conn.execute("DELETE FROM notification_read_state")
        conn.execute("DELETE FROM schema_meta WHERE key = ?", (_SEEN_THROUGH_KEY,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"events_purged": int(events_purged), "read_state_purged": int(read_state_purged)}
