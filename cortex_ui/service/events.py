"""cortex_ui.service.events -- Authenticated SSE event stream for the Cortex
Browser UI (task UI-23, v9.13.0 Phase 3).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec8 ("Browser security model"), verbatim bullet:
"Authenticate the event stream and close it when the session expires." Plan
row UI-23 (Phase 3, Tier 2): "Authenticated SSE event stream, closed on
session expiry." Depends on UI-18 (`cortex_ui/service/auth.py`, sessions)
and UI-22 (`cortex_ui/service/jobs.py`, job manager). UPDATED by task
AMD10-22 (v9.13.0): the job manager is no longer merely a FUTURE event
source named here -- `create_app()` now wires a live `JobManager`'s
`on_transition` hook to a real `NotificationGateway` when one is
configured as `event_source=`; see `NotificationGateway`'s own docstring
below for the full, corrected description (this module's UI-64 addition,
below the original UI-23 scope this opening paragraph describes).

NO PARALLEL AUTH PATH (task hard rule): this module authenticates a
connecting request by calling `cortex_ui.service.auth.
require_authenticated_session()` verbatim -- the SAME shared helper
`auth.py`'s own `/auth/status` route uses, and the one that module's
docstring names UI-23 as an intended future caller of. This module never
reads `request.cookies`, the session cookie name, or any credential
material itself -- there is no second, independently-implemented session
lookup anywhere in this file.

SESSION-EXPIRY-CLOSES-THE-STREAM MECHANISM: the connection's `session_id`
is captured ONCE, at connect time, from the authenticated session
`require_authenticated_session()` returns. From then on, the stream's
generator loop re-checks `AuthService.get_session(session_id) is None`
before every heartbeat/event write. `get_session()` already returns `None`
for a session that no longer exists for ANY reason -- explicit logout
(`invalidate_session`), inactivity timeout, absolute timeout, OR every
session being cleared at once (`invalidate_all_sessions()`, which
`auth.py`'s own module docstring documents as wired to Starlette's
`on_shutdown` event by `cortex_ui.service.app.create_app()`). Governing
Sec8's "close it when the session expires" and Sec6.1's "Sessions expire
... at service shutdown" are therefore satisfied by the SAME single check --
no separate shutdown-detection code path exists in this module, matching
this codebase's established precedent (`auth.py`'s own SESSION STORE
section) of treating shutdown as a structural session-invalidation event
rather than something each consumer must separately detect.

DELIBERATELY NOT "TOUCHED" BY HEARTBEATS: `require_authenticated_session()`
slides (touches) the session's inactivity window once, at connect time --
same as any other authenticated route. Nothing in this module's generator
loop calls `AuthService.touch()` again while the connection stays open.
Merely holding an SSE connection open is NOT treated as user activity: if
it were, a forgotten background tab would keep a session alive forever,
which would directly undermine "close it when the session expires."
Flagged here explicitly as a Megumi review point (a judgment call, not the
only possible one).

STREAM ENVELOPE SHAPE + PLUGGABLE SOURCE (UI-23 foundation, extended by
UI-64 below): this module is structured so notification delivery bolts on
WITHOUT reopening the transport/auth/close-on-expiry logic above:

  - `EventEnvelope` is the one wire shape every event on this channel uses
    (`event_id`, `event_type`, `data`, `occurred_at`) -- UI-64 extends WHAT
    populates an envelope's `data`, never the envelope shape itself.
  - `EventSource` is a narrow `Protocol` (one method, `subscribe(session_id)
    -> AsyncIterator[EventEnvelope]`) this module depends on ONLY through
    that interface. `NullEventSource` remains `create_app()`'s DEFAULT
    (no real business events are wired into any live route yet -- see
    UI-64 EXTENSION below for why this default is deliberately unchanged);
    `NotificationGateway` (this task) is a second, real, independently
    testable `EventSource` implementation, installable via
    `create_app(event_source=NotificationGateway(...))`.
  - This module hard-codes NO event type, job-specific or otherwise --
    "no hard-coding of job events into the transport" (task brief,
    verbatim). `_generate()` forwards whatever `EventSource.subscribe()`
    yields, unexamined, plus its own heartbeat comments; it does not
    branch on `event_type` anywhere.

UI-64 EXTENSION (v9.13.0 Phase 3, notification addendum rev 2 A§4.5 /
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` row
UI-64): adds three independent capabilities, each documented at its own
definition site below --

  1. **Push replay on reconnect** (`_generate()`'s new `last_event_id`
     parameter, `EventStreamService.replay_buffers`): a reconnecting
     client's `Last-Event-ID` header is resolved ONLY against the
     session-scoped ring buffer this task adds
     (`cortex_ui.service.notification_buffer`). On ANY doubt (unknown
     session, foreign/prior-session id, evicted id) the buffer returns
     `partial` and this module does EXACTLY what it already does when no
     `Last-Event-ID` is presented at all -- proceeds straight to a fresh
     live stream, with NO special error, NO distinguishing signal
     (`SEC-UINOTIF-9.13.0-009`: "never an error that discloses whether the
     id was valid elsewhere"). Every envelope actually delivered over a
     live stream is also recorded into the buffer, so a LATER reconnect
     can replay it -- this recording happens here, at the transport layer,
     for ANY `EventSource`, not only `NotificationGateway`.
  2. **Server-side coalescing + rate limiting** (`NotificationGateway`,
     `JobNotificationCoalescer`, `NotificationRateLimiter`, below): a real
     `EventSource` a future task can wire a live `JobManager` transition
     hook into (see `NotificationGateway`'s own docstring for why it is
     NOT installed as `create_app()`'s default by this task).
  3. **Per-session concurrent-stream cap** (`MAX_CONCURRENT_STREAMS_PER_
     SESSION`, `EventStreamService.active_stream_counts`,
     `SEC-CORTEXUI-9.13.0-017`): an authenticated session may no longer
     open unbounded concurrent `/api/v1/events` connections.

Also closes `SEC-CORTEXUI-9.13.0-016` (`EventEnvelope.__post_init__`,
below): `event_id`/`event_type` are now rejected at construction time if
they contain CRLF/control characters, before either value could ever reach
`format_sse_event()`'s raw `id:`/`event:` interpolation.

UI-64 RE-DISPATCH (2026-08-12): a prior UI-64 pass left this module's
working tree UNCOMMITTED and UNREVIEWED; the same-day Toji full audit
(`audits/2026-08-12-toji-v9-13-0-recent-work.md`) reviewed that draft and
found three additional defects, all fixed in this pass:

  - **SEC-002** (MEDIUM, CWE-770): both `NotificationGateway`'s
    per-subscriber queue and `_generate()`'s own bridge queue were
    constructed `asyncio.Queue()` -- unbounded. Fixed: both now share
    `NOTIFICATION_QUEUE_MAXSIZE` (see that constant's own note for the two
    different, layer-appropriate overflow policies).
  - **IMPL-001** (MEDIUM): a session with more than one concurrently open
    stream (e.g. multiple browser tabs) had EACH stream independently
    record the SAME broadcast envelope into the shared session buffer,
    producing duplicates that `replay_since()`'s strictly-after contract
    then replayed. Fixed in `notification_buffer.py`'s
    `SessionReplayBuffer.append()` -- see that module's docstring's
    RECORD-ONCE-PER-BROADCAST section.
  - **IMPL-002** (MEDIUM): `notification_buffer.py`'s docstring claimed
    `create_app()` wired `clear_all` to shutdown; it did not. Fixed with
    one line in `app.py`, plus a new opportunistic prune
    (`NotificationBufferRegistry.prune_dead()`) called from `_event_stream()`
    below on every authenticated connect, covering a session invalidated
    with no stream ever open to observe its death. See
    `notification_buffer.py`'s revised LIFECYCLE CLEARING section for the
    full, honestly-scoped disclosure (including what is still NOT
    wall-clock-guaranteed).

NO SECRET MATERIAL / RAW EXCEPTION TEXT IN ANY EVENT PAYLOAD (task hard
rule): `_bridge_source_to_queue()` is the ONLY place an exception from a
(future, UI-64-supplied) `EventSource.subscribe()` implementation is
observed. On any exception other than `asyncio.CancelledError`, it pushes
exactly ONE `EventEnvelope` whose `data` is `{"code": <ErrorCode value>}`
-- never `str(exc)`, `repr(exc)`, or a traceback -- matching `errors.py`'s
own "detail ... never shown to the browser verbatim" discipline and
`jobs.py`'s identical RESULT SUMMARIES posture, extended here to the
streaming transport. `NullEventSource` (this task's only real source)
never raises, so this path is exercised only by a test double standing in
for a future real source.

PURE-ASGI MIDDLEWARE COMPATIBILITY: `cortex_ui.service.http_security.
HTTPSecurityMiddleware`'s own docstring already names this module's
streaming response as the reason it is a raw ASGI class rather than
Starlette's body-buffering `BaseHTTPMiddleware` -- see that module. No
change to `http_security.py` is needed by this task; the existing
middleware wraps `send` per-message and passes body chunks through
untouched, so the SSE response's `text/event-stream` content-type and
per-chunk delivery reach the client exactly as this module emits them,
with the same static security response headers as every other route.

Governing contract: docs/superpowers/specs/2026-08-03-cortex-browser-
control-plane-v9-12-design.md Sec6.1 (session expiry/shutdown language,
reused), Sec8 (event-stream authentication + close-on-expiry, quoted
above), Sec11.2 (stable error taxonomy, reused verbatim for the one error
envelope this module can emit). UI-64 additionally governed by
docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara-addendum-
notifications.md A§4.2 (event taxonomy), A§4.5 (delivery/replay), A§4.10
(fail-silent posture); `.protocol-state/security-review.md`
SEC-CORTEXUI-9.13.0-016/-017 (this task's gated closures).
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, AsyncIterator, Callable, Protocol

from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from cortex.control import notifications as _notifications
from cortex_ui.service.auth import AuthService, require_authenticated_session
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.jobs import JobRecord, JobState, TERMINAL_JOB_STATES
from cortex_ui.service.notification_buffer import NotificationBufferRegistry

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS",
    "MAX_CONCURRENT_STREAMS_PER_SESSION",
    "NOTIFICATION_RATE_LIMIT_PER_MINUTE",
    "NOTIFICATION_QUEUE_MAXSIZE",
    "EventEnvelope",
    "EventSource",
    "NullEventSource",
    "EventStreamService",
    "NotificationRateLimiter",
    "JobNotificationCoalescer",
    "NotificationGateway",
    "job_record_to_notification_envelope",
    "format_sse_event",
    "format_sse_comment",
    "event_routes",
]

# Production default -- a real browser EventSource tolerates long gaps
# between messages; this is chosen small enough to reliably detect session
# expiry/shutdown promptly without chatty, wasteful traffic. Tests inject a
# much smaller value via `create_app(event_stream_heartbeat_seconds=...)`
# (same injectable-seam convention as `control_conn_factory=`/
# `security_policy=`) so they never sleep real production-scale intervals.
DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS = 15.0


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant -- duplicated per-module self-contained-helper
    convention already established by `jobs.py`'s own `_utc_now_iso()`
    (see that module's docstring for the precedent this follows)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Envelope + pluggable source (see module docstring's UI-64 EXTENSION note)
# ---------------------------------------------------------------------------


def _reject_control_characters(value: str, field_name: str) -> str:
    """SEC-CORTEXUI-9.13.0-016 remediation: `format_sse_event()` interpolates
    `event_id`/`event_type` directly into raw SSE `id:`/`event:` header
    lines. A value containing `\\r`/`\\n` (or any other control character)
    could inject fabricated, attacker-shaped SSE records into the stream a
    browser's `EventSource` parser sees -- CWE-93 CRLF injection. Enforced
    HERE, at `EventEnvelope` construction (via `__post_init__` below), so
    every construction site is covered structurally rather than trusting
    each call site (or `format_sse_event()` alone) to remember the
    invariant. Same `ord(ch) < 0x20` control-character discipline
    `cortex.control.notifications._validate_opaque()` already uses for its
    own opaque identifiers -- reused here rather than reinvented."""
    if any(ord(ch) < 0x20 for ch in value):
        raise ValueError(
            f"{field_name} must not contain control characters (CR/LF/etc.) -- "
            "SEC-CORTEXUI-9.13.0-016 SSE frame-injection guard"
        )
    return value


@dataclass(frozen=True)
class EventEnvelope:
    """The one wire shape every event on this channel uses. `data` MUST be
    a plain, JSON-serializable `dict` containing no secret material -- this
    module trusts its `EventSource` on this point the same way `jobs.py`
    trusts a job's `run` callable's `result_summary` return value; neither
    module can structurally prevent a caller from putting something
    sensitive in a free-form dict, but neither module itself ever adds
    anything beyond what the caller supplied.

    `event_id`/`event_type` are validated at construction time (see
    `_reject_control_characters()`) -- SEC-CORTEXUI-9.13.0-016. `data` is
    NOT validated here (it travels JSON-encoded via `json.dumps` inside
    `format_sse_event()`, which already escapes embedded control characters
    safely; only the RAW `id:`/`event:` header lines are at risk)."""

    event_id: str
    event_type: str
    data: dict
    occurred_at: str

    def __post_init__(self) -> None:
        _reject_control_characters(self.event_id, "event_id")
        _reject_control_characters(self.event_type, "event_type")


class EventSource(Protocol):
    """The pluggable seam `NotificationGateway` (UI-64) and any future
    source implement against. A single method, deliberately -- this module
    asks a source for nothing else."""

    def subscribe(self, session_id: str) -> "AsyncIterator[EventEnvelope]":
        """Returns an async iterator of `EventEnvelope`s for the given
        AUTHENTICATED session. Implementations that never have anything to
        say may simply never yield (see `NullEventSource`) -- the caller
        (`_generate()`) treats "no envelope within one heartbeat interval"
        and "a real envelope arrived" identically well."""
        ...


class NullEventSource:
    """This task's only real `EventSource`: no business events exist yet.
    `subscribe()` never yields and never raises; the connection is
    heartbeat-only until UI-64 supplies a real source (`NotificationGateway`,
    below). UPDATED by task AMD10-22: `JobManager` IS now constructed and
    wired into `create_app()` (stored at `app.state.jobs`) -- this class
    remains `create_app()`'s DEFAULT `event_source=` regardless (`cortex_ui.
    launcher._build_default_server()` never passes an explicit
    `event_source=`), so a shipped default server still has nothing to
    observe through THIS source; a caller must explicitly pass
    `event_source=NotificationGateway(...)` for job transitions to reach
    the browser at all."""

    async def subscribe(self, session_id: str) -> "AsyncIterator[EventEnvelope]":
        never = asyncio.Event()
        await never.wait()
        yield  # pragma: no cover - unreachable; makes this an async generator


# ---------------------------------------------------------------------------
# UI-64: server-side coalescing + rate limiting (notification addendum rev 2
# A§4.5 "Volume discipline") + a real, pluggable `EventSource`.
# ---------------------------------------------------------------------------

# Per-type minimum emission interval + a hard global events-per-minute
# ceiling (A§4.5: "a per-type minimum emission interval, and a hard
# events-per-minute ceiling. The center is a ledger, not a firehose.").
# Disclosed judgment calls (numbers not literally specified by the
# governing spec), flagged for Megumi review per this codebase's own
# convention -- see `events.py`'s pre-existing "DELIBERATELY NOT TOUCHED BY
# HEARTBEATS" note for the precedent this follows. A drop under either
# bound is silent and non-fatal: the durable record is the future
# `notification_events` ledger write (out of this task's scope -- see
# `NotificationGateway`'s docstring), never this live push channel alone,
# so a rate-limited push costs the owner a bell nudge, never the event
# itself (matches addendum §7 Rec #13's "toasts can be suppressed without
# loss, because the durable record is here").
_DEFAULT_MIN_INTERVAL_SECONDS_BY_TYPE: "dict[str, float]" = {
    "job.completed": 1.0,
    "job.failed": 1.0,
    "job.cancelled": 1.0,
}
_DEFAULT_MIN_INTERVAL_SECONDS_FALLBACK = 2.0
NOTIFICATION_RATE_LIMIT_PER_MINUTE = 30

# Toji finding SEC-002 (MEDIUM, CWE-770) remediation, UI-64 re-dispatch
# 2026-08-12: BOTH `NotificationGateway`'s per-subscriber `asyncio.Queue`
# (one per open stream) AND `_generate()`'s own bridge queue (one per
# connection, pumped from whatever `EventSource.subscribe()` yields) were
# constructed with `asyncio.Queue()` -- Python's documented default,
# `maxsize=0`, is UNBOUNDED. A subscriber whose underlying network write is
# stalled (a slow/stuck browser tab) never drains its queue; `_publish()`'s
# `put_nowait()` had no depth limit, no drop policy, and no coalescing, so a
# sufficiently long-lived stalled stream could accumulate process memory for
# its entire lifetime -- CWE-770, allocation of resources without limits or
# throttling. Both queues now share this one documented bound. The overflow
# policy differs per layer because of WHERE each queue sits:
#
#   - `NotificationGateway._publish()` (see below) is a plain SYNCHRONOUS
#     method -- the module docstring's own note that a future `JobManager`
#     hook "must marshal onto the event loop before calling `allow()`" means
#     `_publish()` can never `await` a full queue. Its overflow policy is
#     therefore COALESCE (drop the single oldest queued item, then insert
#     the newest) -- exactly one of the two options this task's gated
#     closure note names as acceptable for "a non-authoritative convenience
#     channel" (this module's own docstring already establishes that this
#     live push channel is never the durable record; the future
#     `notification_events` ledger write is).
#   - `_generate()`'s bridge queue uses a genuine `await queue.put(...)`
#     (see `_bridge_source_to_queue()`), so a full bridge queue applies REAL
#     backpressure onto that ONE connection's own bridge task -- pausing
#     only that stream's consumption from its (also-bounded) gateway
#     subscriber queue, never blocking `_publish()`'s synchronous caller and
#     never affecting any OTHER stream.
NOTIFICATION_QUEUE_MAXSIZE = 64


class NotificationRateLimiter:
    """Per-type minimum emission interval + a hard global per-minute
    ceiling, both enforced with an INJECTABLE monotonic clock (never wall
    time -- matches `auth.py`'s own session-bookkeeping convention) so
    tests fast-forward instead of sleeping. Stateful and NOT thread-safe by
    design -- this codebase's asyncio-only convention (no `threading.Lock`
    anywhere in `auth.py`/`authz.py`/this module) applies here too; a
    caller reached via a real OS thread (as a future `JobManager` hook
    would be) must marshal onto the event loop before calling `allow()`,
    the same discipline any future caller of `AuthService`'s own
    unsynchronized dict-based state would already need."""

    def __init__(
        self,
        *,
        clock: "Callable[[], float]" = time.monotonic,
        per_minute_ceiling: int = NOTIFICATION_RATE_LIMIT_PER_MINUTE,
        min_interval_seconds_by_type: "dict[str, float] | None" = None,
        min_interval_seconds_fallback: float = _DEFAULT_MIN_INTERVAL_SECONDS_FALLBACK,
    ) -> None:
        self._clock = clock
        self._per_minute_ceiling = per_minute_ceiling
        self._min_interval_by_type = dict(
            min_interval_seconds_by_type
            if min_interval_seconds_by_type is not None
            else _DEFAULT_MIN_INTERVAL_SECONDS_BY_TYPE
        )
        self._min_interval_fallback = min_interval_seconds_fallback
        self._last_emitted_at_by_type: "dict[str, float]" = {}
        self._window_started_at: "float | None" = None
        self._emitted_this_window = 0

    def allow(self, event_type: str) -> bool:
        """Returns `True` (and records the acceptance) if `event_type` may
        be emitted right now under BOTH bounds; `False` (a silent drop,
        never an exception) otherwise."""
        now = self._clock()

        min_interval = self._min_interval_by_type.get(event_type, self._min_interval_fallback)
        last_emitted_at = self._last_emitted_at_by_type.get(event_type)
        if last_emitted_at is not None and (now - last_emitted_at) < min_interval:
            return False

        if self._window_started_at is None or (now - self._window_started_at) >= 60.0:
            self._window_started_at = now
            self._emitted_this_window = 0
        if self._emitted_this_window >= self._per_minute_ceiling:
            return False

        self._last_emitted_at_by_type[event_type] = now
        self._emitted_this_window += 1
        return True


# A§4.2's literal per-type outcome constants, mirrored here (never imported
# from `cortex.control.notifications`'s PRIVATE `_JOB_TYPE_OUTCOME` mapping
# -- this codebase's established "duplicate the SHAPE, not a private
# cross-module import" convention, same reasoning `notifications.py`'s own
# `issue_id` regex mirror already documents).
_JOB_STATE_TO_NOTIFICATION_TYPE: "dict[JobState, str]" = {
    JobState.COMPLETED: "job.completed",
    JobState.FAILED: "job.failed",
    JobState.CANCELLED: "job.cancelled",
}
_JOB_STATE_TO_OUTCOME: "dict[JobState, str]" = {
    JobState.COMPLETED: "succeeded",
    JobState.FAILED: "failed",
    JobState.CANCELLED: "cancelled",
}
_JOB_STATE_TO_SEVERITY: "dict[JobState, str]" = {
    JobState.COMPLETED: "info",
    JobState.FAILED: "warning",
    JobState.CANCELLED: "info",
}


def _extract_item_count(result_summary: "dict | None") -> "int | None":
    """`item_count` (A§4.2: "bounded int, optional") is read defensively
    from a job's free-form `result_summary` (matches `jobs.py`'s own "a
    caller providing something else gets a safe INTERNAL_FAILURE, never a
    leak" posture, applied here as a FIELD-level drop rather than a whole-
    event failure -- A§4.10's "emit nothing on doubt", scoped to just this
    optional field)."""
    if not isinstance(result_summary, dict):
        return None
    value = result_summary.get("item_count")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > 10**9:
        return None
    return value


def job_record_to_notification_envelope(
    record: JobRecord, *, occurred_at: "str | None" = None
) -> "EventEnvelope | None":
    """Maps one `JobRecord` SNAPSHOT to a `notification_events`-shaped
    `EventEnvelope`, or `None` if this snapshot must never be emitted.

    THIS FUNCTION IS THE COALESCING MECHANISM'S STRUCTURAL HALF (A§4.5:
    "a long index job emits ONE job.completed, never a stream of progress
    events -- progress stays in the JobTray"): it returns `None` for every
    `JobState` that is not in `jobs.TERMINAL_JOB_STATES` -- `PENDING`,
    `RUNNING`, and `CANCEL_REQUESTED` snapshots NEVER produce an envelope,
    structurally, because `notifications.EVENT_TYPES`'s job-sourced members
    (`job.completed`/`job.failed`/`job.cancelled`) have no PENDING/RUNNING/
    progress-shaped counterpart in the closed taxonomy at all -- there is no
    schema slot for a progress event to occupy even if a caller wanted to
    emit one. A caller feeding this function EVERY snapshot of a job's
    lifecycle (pending -> running -> running (progress) -> ... ->
    completed) therefore gets exactly one non-`None` result, at the
    terminal snapshot -- see `JobNotificationCoalescer` for the SECOND,
    defensive half (idempotency against a duplicate terminal report for the
    SAME job).

    Also returns `None` (fail-silent, A§4.10) if `record.kind` is not a
    recognized `cortex.control.notifications.JOB_KINDS` member -- the
    closed taxonomy's own source of truth, imported rather than
    hand-duplicated, so the two sets cannot drift apart."""
    if record.state not in TERMINAL_JOB_STATES:
        return None
    if record.kind not in _notifications.JOB_KINDS:
        return None

    event_type = _JOB_STATE_TO_NOTIFICATION_TYPE.get(record.state)
    if event_type is None:  # pragma: no cover - defensive; dict keys == TERMINAL_JOB_STATES
        return None

    data: dict = {
        "job_id": record.job_id,
        "job_kind": record.kind,
        "outcome": _JOB_STATE_TO_OUTCOME[record.state],
        "severity": _JOB_STATE_TO_SEVERITY[record.state],
        "source": "job_manager",
    }
    if event_type == "job.completed":
        item_count = _extract_item_count(record.result_summary)
        if item_count is not None:
            data["item_count"] = item_count
    elif event_type == "job.failed":
        error_code = record.error_code
        if error_code is not None and error_code.value in _notifications.ERROR_CODES:
            data["error_code"] = error_code.value

    return EventEnvelope(
        event_id=uuid.uuid4().hex,
        event_type=event_type,
        data=data,
        occurred_at=occurred_at if occurred_at is not None else _utc_now_iso(),
    )


# Bounded memory for the coalescer's defensive per-job idempotency guard
# (see `JobNotificationCoalescer` below) -- a disclosed judgment call, kept
# consistent with this task's "always bounded, never silent unbounded
# growth" posture (matches `notification_buffer.py`'s own bounds).
_COALESCE_MEMORY_MAX_JOB_IDS = 1000


class JobNotificationCoalescer:
    """Volume discipline for job.* events, full mechanism (A§4.5): (1)
    STRUCTURAL -- `job_record_to_notification_envelope()` itself returns
    `None` for every non-terminal snapshot (see that function's docstring);
    (2) DEFENSIVE idempotency -- a bounded set of already-coalesced
    `job_id`s guards against a duplicate terminal report for the SAME job
    ever producing a second envelope, even if a future caller invokes
    `coalesce()` twice for one transition (e.g. a retry in the eventual
    `JobManager` wiring)."""

    def __init__(self, *, memory_max: int = _COALESCE_MEMORY_MAX_JOB_IDS) -> None:
        self._seen_job_ids: "OrderedDict[str, None]" = OrderedDict()
        self._memory_max = memory_max

    def coalesce(self, record: JobRecord) -> "EventEnvelope | None":
        envelope = job_record_to_notification_envelope(record)
        if envelope is None:
            return None
        if record.job_id in self._seen_job_ids:
            return None
        self._seen_job_ids[record.job_id] = None
        while len(self._seen_job_ids) > self._memory_max:
            self._seen_job_ids.popitem(last=False)
        return envelope


class NotificationGateway:
    """A real, independently-testable `EventSource` implementation (UI-64).

    NOT installed as `create_app()`'s DEFAULT `event_source=` -- that
    remains a deliberate scope boundary, not an oversight: `cortex_ui.
    launcher._build_default_server()` still calls `create_app()` with no
    `event_source=` argument at all (verified by direct read, unchanged by
    task AMD10-22 below), so the shipped default server still installs
    `NullEventSource()`. `SEC-CORTEXUI-9.13.0-014`/`-015` (Tier-2
    `@approved`, UI-22) were explicitly gated to close "before JobManager
    gains its first live route/caller" -- that event is still AMD10-29's
    own declared scope (no HTTP route submits a job through this wiring
    yet), so those gates remain correctly ungated by this task too.

    UPDATED by task AMD10-22 (v9.13.0, plan row AMD10-22, "Jobs producer
    wired"): this paragraph previously ended "a future task calls
    `record_job_transition()` from `JobManager`'s not-yet-added
    `on_transition` hook (see `jobs.py`'s own 'FUTURE HOOK FOR UI-63/64'
    docstring note) without needing to change this class's shape" -- that
    hook now EXISTS (`jobs.py`'s own ON_TRANSITION HOOK section), this
    class's shape is unchanged exactly as anticipated, and
    `cortex_ui.service.app.create_app()` IS the caller: it constructs one
    live `JobManager` per app and, when the app's configured `event_source`
    is a real `NotificationGateway` instance (as a CALLER may explicitly
    pass, e.g. via `create_app(event_source=NotificationGateway(...))`
    exactly as this paragraph already described), wires `on_transition=
    gateway.record_job_transition`. Proven end-to-end by a real ASGI SSE
    round trip: `tests/cortex_ui/test_events.py::TestJobsProducerWiring::
    test_job_transition_emits_notification_event`.

    Composes `JobNotificationCoalescer` (volume discipline) +
    `NotificationRateLimiter` (per-type interval / per-minute ceiling) +
    a plain per-subscriber `asyncio.Queue` fan-out (broadcast to every
    currently-subscribed stream -- this is a single-owner system; any
    authenticated session's stream should see the same job/system/agent
    events, matching `_generate()`'s own type-agnostic forwarding
    posture)."""

    def __init__(
        self,
        *,
        clock: "Callable[[], float]" = time.monotonic,
        rate_limiter: "NotificationRateLimiter | None" = None,
        coalescer: "JobNotificationCoalescer | None" = None,
    ) -> None:
        self._clock = clock
        self._rate_limiter = rate_limiter if rate_limiter is not None else NotificationRateLimiter(clock=clock)
        self._coalescer = coalescer if coalescer is not None else JobNotificationCoalescer()
        self._subscriber_queues: "dict[str, asyncio.Queue]" = {}

    async def subscribe(self, session_id: str) -> "AsyncIterator[EventEnvelope]":
        # SEC-002 fix: bounded (`NOTIFICATION_QUEUE_MAXSIZE`), see that
        # constant's own note for the full remediation.
        queue: "asyncio.Queue" = asyncio.Queue(maxsize=NOTIFICATION_QUEUE_MAXSIZE)
        subscription_id = uuid.uuid4().hex
        self._subscriber_queues[subscription_id] = queue
        try:
            while True:
                yield await queue.get()
        finally:
            self._subscriber_queues.pop(subscription_id, None)

    def _publish(self, envelope: EventEnvelope) -> None:
        for queue in list(self._subscriber_queues.values()):
            try:
                queue.put_nowait(envelope)
            except asyncio.QueueFull:
                # SEC-002 fix: COALESCE, never grow without bound and never
                # block this synchronous method -- drop the single oldest
                # queued item to make room for the newest one. A stalled
                # subscriber therefore always holds AT MOST
                # `NOTIFICATION_QUEUE_MAXSIZE` of the most recently
                # published envelopes, never an unbounded backlog.
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:  # pragma: no cover - defensive race
                    pass
                try:
                    queue.put_nowait(envelope)
                except asyncio.QueueFull:  # pragma: no cover - defensive, maxsize >= 1
                    pass

    def record_job_transition(self, record: JobRecord) -> "EventEnvelope | None":
        """The future `JobManager.on_transition` choke point calls this with
        every snapshot (module docstring's coalescing note). Returns the
        envelope that was actually published (for callers/tests that want
        to observe it), or `None` if this snapshot was coalesced away
        (non-terminal, a duplicate terminal report, an unrecognized
        `job_kind`) or rate-limited."""
        envelope = self._coalescer.coalesce(record)
        if envelope is None:
            return None
        if not self._rate_limiter.allow(envelope.event_type):
            return None
        self._publish(envelope)
        return envelope


@dataclass
class EventStreamService:
    """Per-app configuration `create_app()` stores at `app.state.events`,
    mirroring `AuthService`'s own `app.state.auth` convention. Does NOT
    hold its own reference to `AuthService` -- `_event_stream()` reads
    `request.app.state.auth` directly, the same way every other route in
    this service does (`auth.py`'s `_status`/`_logout`), rather than
    duplicating that reference in a second place.

    UI-64 additions: `replay_buffers` (session-scoped ring buffer for push
    replay, `NotificationBufferRegistry`) and `active_stream_counts`
    (`SEC-CORTEXUI-9.13.0-017`'s per-session concurrent-connection cap
    bookkeeping) -- both `field(default_factory=...)`, so every EXISTING
    `EventStreamService(source=..., heartbeat_seconds=...)` construction
    site (including every pre-UI-64 test) keeps working unchanged, matching
    this dataclass's own established forward-compatible-field convention."""

    source: EventSource
    heartbeat_seconds: float = DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS
    replay_buffers: NotificationBufferRegistry = field(default_factory=NotificationBufferRegistry)
    active_stream_counts: "dict[str, int]" = field(default_factory=dict)


# ---------------------------------------------------------------------------
# SSE wire formatting
# ---------------------------------------------------------------------------


def format_sse_event(envelope: EventEnvelope) -> bytes:
    """Formats one `EventEnvelope` as a complete SSE `id:`/`event:`/`data:`
    record (blank-line terminated). `data:` carries the FULL envelope
    (including `event_id`/`event_type`/`occurred_at`) as a single-line JSON
    object -- redundant with the bare SSE `id:`/`event:` fields, but this
    keeps every consumer (including a future non-browser consumer that
    only reads the `data:` payload) able to reconstruct the whole envelope
    from one field."""
    payload = json.dumps(
        {
            "event_id": envelope.event_id,
            "event_type": envelope.event_type,
            "data": envelope.data,
            "occurred_at": envelope.occurred_at,
        },
        separators=(",", ":"),
    )
    return (
        f"id: {envelope.event_id}\n"
        f"event: {envelope.event_type}\n"
        f"data: {payload}\n\n"
    ).encode("utf-8")


def format_sse_comment(text: str) -> bytes:
    """An SSE comment line (`: <text>`) -- ignored by `EventSource`'s
    `onmessage`/named-event listeners on the browser side, per the SSE
    spec. Used exclusively for this module's own keep-alive heartbeat;
    never carries an envelope."""
    return f": {text}\n\n".encode("utf-8")


_HEARTBEAT_COMMENT = format_sse_comment("heartbeat")


def _error_envelope(code: ErrorCode) -> EventEnvelope:
    """See module docstring's NO SECRET MATERIAL section -- the ONLY shape
    an internal-error notification may take on this channel."""
    return EventEnvelope(
        event_id="",
        event_type="system.stream_error",
        data={"code": code.value},
        occurred_at=_utc_now_iso(),
    )


# ---------------------------------------------------------------------------
# Generator (auth-gated by the caller; see _event_stream())
# ---------------------------------------------------------------------------


async def _bridge_source_to_queue(
    source_iter: "AsyncIterator[EventEnvelope]", queue: "asyncio.Queue"
) -> None:
    """Pumps `source_iter` into `queue`, running as its own task for the
    lifetime of one connection (see `_generate()`). On any exception other
    than cancellation, pushes exactly one closed-taxonomy error envelope
    and stops -- see module docstring's NO SECRET MATERIAL section."""
    try:
        async for envelope in source_iter:
            await queue.put(envelope)
    except asyncio.CancelledError:
        raise
    except Exception:
        await queue.put(_error_envelope(ErrorCode.INTERNAL_FAILURE))


async def _generate(
    *,
    session_id: str,
    auth: AuthService,
    source: EventSource,
    heartbeat_seconds: float,
    replay_buffers: NotificationBufferRegistry,
    last_event_id: "str | None",
    release_stream_slot: "Callable[[], None]",
) -> "AsyncIterator[bytes]":
    """The stream body. Bridges `source.subscribe(session_id)` into a local
    queue on a background task (a plain `asyncio.Queue.get()` is safe to
    retry across repeated `wait_for()` timeouts -- unlike retrying
    `wait_for()` directly against an async generator's own `__anext__()`,
    which asyncio does not guarantee is safe to call again after a prior
    call was cancelled mid-await). Every loop iteration re-checks session
    liveness FIRST (see module docstring's SESSION-EXPIRY-CLOSES-THE-STREAM
    section) -- this is the sole closing condition this module implements.

    UI-64 additions:

    - **Push replay** (`last_event_id`/`replay_buffers`): if the client
      presented a `Last-Event-ID`, it is resolved ONLY against `session_id`'s
      OWN buffer (`NotificationBufferRegistry.replay()` never searches
      another session's buffer -- cross-session isolation is structural, not
      a filter). `status="ok"` replays the missed envelopes BEFORE the live
      loop starts; `status="partial"` (unknown session, foreign/prior-
      session id, or an evicted id) falls straight through to the live loop
      with NO special signal -- structurally identical to "no Last-Event-ID
      was presented at all" (SEC-UINOTIF-9.13.0-009: "never an error that
      discloses whether the id was valid elsewhere").
    - **Buffer recording**: every REAL envelope this generator yields over
      the live loop (never the heartbeat comment, never the one error
      envelope) is also recorded into `session_id`'s buffer, so a LATER
      reconnect can replay it. This happens here, at the transport layer,
      for ANY `EventSource` -- not specific to `NotificationGateway`.
    - **Lifecycle clearing**: when this generator observes the session is
      no longer live (the SAME check that closes the stream itself), it
      also clears that session's buffer (module docstring's LIFECYCLE
      CLEARING mechanism 1, in `notification_buffer.py`).
    - **Concurrent-stream-cap release** (`release_stream_slot`,
      SEC-CORTEXUI-9.13.0-017): called exactly once, unconditionally, in the
      `finally` block below, regardless of how the stream ends.
    """
    if last_event_id:
        replay = replay_buffers.replay(session_id, last_event_id, now=time.monotonic())
        if replay.status == "ok":
            for envelope in replay.events:
                yield format_sse_event(envelope)
        # replay.status == "partial": deliberately no branch here -- falls
        # straight through to the live loop below, exactly as if
        # `last_event_id` had never been presented at all.

    # SEC-002 fix: bounded (`NOTIFICATION_QUEUE_MAXSIZE`) -- see that
    # constant's own note for why this layer's overflow policy is real
    # backpressure (a blocking `await queue.put()` in
    # `_bridge_source_to_queue()`) rather than coalescing.
    queue: "asyncio.Queue" = asyncio.Queue(maxsize=NOTIFICATION_QUEUE_MAXSIZE)
    bridge_task = asyncio.ensure_future(_bridge_source_to_queue(source.subscribe(session_id), queue))
    try:
        while True:
            if auth.get_session(session_id) is None:
                replay_buffers.clear_session(session_id)
                return
            try:
                envelope = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except asyncio.TimeoutError:
                yield _HEARTBEAT_COMMENT
                continue
            replay_buffers.record(session_id, envelope, now=time.monotonic())
            yield format_sse_event(envelope)
    finally:
        release_stream_slot()
        bridge_task.cancel()
        try:
            await bridge_task
        except (asyncio.CancelledError, Exception):
            # A cancelled bridge task, or one that had already raised on its
            # own (already handled -- an error envelope was queued, not
            # re-raised, by _bridge_source_to_queue itself), is never this
            # generator's problem to surface further; the connection is
            # closing either way.
            pass


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

# SEC-CORTEXUI-9.13.0-017: a hard per-session ceiling on concurrent
# `/api/v1/events` connections. Disclosed judgment call (a number not
# literally specified by the governing spec, per this file's own convention
# for such calls): generous enough for ordinary multi-tab-in-one-profile use
# (a fresh tab, a background tab, a reload-in-flight, and one spare) while
# still being a hard, test-enforced bound rather than unbounded per-session
# growth -- Megumi's recommended fix (`.protocol-state/security-review.md`,
# `SEC-CORTEXUI-9.13.0-017`): "a small per-session concurrent-connection
# cap... reject with a stable taxonomy code."
MAX_CONCURRENT_STREAMS_PER_SESSION = 4


async def _event_stream(request: Request) -> StreamingResponse:
    auth: AuthService = request.app.state.auth
    # NO PARALLEL AUTH PATH (module docstring): the SAME shared helper every
    # other authenticated route in this service uses.
    session = require_authenticated_session(request)
    events: EventStreamService = request.app.state.events

    # IMPL-002 fix (Toji, UI-64 re-dispatch 2026-08-12): opportunistic
    # lifecycle-clearing sweep -- see `notification_buffer.py`'s module
    # docstring LIFECYCLE CLEARING section, mechanism 3, for the full
    # disclosure. Runs on EVERY authenticated connect/reconnect (by ANY
    # session, not only a dead one's own), so one active session's ordinary
    # use is enough activity to reclaim another, already-dead session's
    # buffer that no open stream ever observed dying.
    events.replay_buffers.prune_dead(lambda sid: auth.get_session(sid) is not None)

    # SEC-CORTEXUI-9.13.0-017: reserve the slot SYNCHRONOUSLY (no `await`
    # between the read and the write below), before any generator/queue/
    # background task is created -- on a single-threaded asyncio event loop
    # this makes the check-then-increment atomic with respect to every other
    # concurrent request, so N simultaneous connection attempts cannot all
    # observe the same under-cap count and all be admitted.
    current_count = events.active_stream_counts.get(session.session_id, 0)
    if current_count >= MAX_CONCURRENT_STREAMS_PER_SESSION:
        raise CortexUIError(
            ErrorCode.RATE_LIMITED,
            detail=(
                f"session already has {current_count} concurrent /api/v1/events "
                f"connections (cap {MAX_CONCURRENT_STREAMS_PER_SESSION})"
            ),
        )
    events.active_stream_counts[session.session_id] = current_count + 1
    _slot_released = False

    def _release_stream_slot() -> None:
        nonlocal _slot_released
        if _slot_released:  # pragma: no cover - defensive, _generate() calls this exactly once
            return
        _slot_released = True
        remaining = events.active_stream_counts.get(session.session_id, 0) - 1
        if remaining <= 0:
            events.active_stream_counts.pop(session.session_id, None)
        else:
            events.active_stream_counts[session.session_id] = remaining

    generator = _generate(
        session_id=session.session_id,
        auth=auth,
        source=events.source,
        heartbeat_seconds=events.heartbeat_seconds,
        replay_buffers=events.replay_buffers,
        last_event_id=request.headers.get("last-event-id"),
        release_stream_slot=_release_stream_slot,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "connection": "keep-alive"},
    )


def event_routes() -> "list[Route]":
    """The event-stream route this module contributes to `create_app()`,
    matching `auth.py`'s own `auth_routes()` list-of-`Route` convention."""
    return [Route("/api/v1/events", _event_stream, methods=["GET"])]
