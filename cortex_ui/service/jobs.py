"""cortex_ui.service.jobs -- Job manager for the Cortex Browser UI
(task UI-22, v9.13.0 Phase 3).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec5.1's "Job manager" component boundary: "Runs
indexing, compaction, encryption, restore, recovery, reset, and other long
operations as explicit jobs. Gives every job a stable local identifier,
operation kind, state, progress, timestamps, result summary, and
cancellation policy. Never automatically retries a mutation. A user may
explicitly retry an idempotent or safely restartable operation after
reviewing its result." Sec9.3 ("State model"): "Mutations use server-issued
idempotency keys where the domain operation supports idempotency.
Destructive operations are never silently retried. A browser refresh
reconnects to existing job state rather than starting a duplicate job."
Sec19.1's test list this module's companion suite
(`tests/cortex_ui/test_jobs.py`) implements verbatim: "Job start, progress,
cancellation, disconnection, process interruption, restart, idempotency,
and rollback tests" plus Sec9.3's own reconnect-not-duplicate test.

SCOPE (plan row UI-22, Phase 3): this module is the ENGINE, not the routes.
It is deliberately NOT wired into `cortex_ui.service.app.create_app()` in
this task -- no business routes exist yet to submit a real Cortex job
through (Phase 3 "produces a running, authenticated, empty-of-business-
content /api/v1 shell that Phase 4 fills with real routes", plan Sec2
Phase-3 intro; the same posture `authz.py`'s own SCOPE note already states
for `authorize()`). Wiring `JobManager` into `app.state` and real long-
running facade calls (indexing, encryption, restore, recovery, reset -- the
governing Sec5.1 examples) is each such route's own job when it lands
(Phase 4 onward). UPDATED by task AMD10-22 (v9.13.0, Phase 4 onward, as
this paragraph itself anticipated): `JobManager` IS now wired into
`app.state` by `create_app()` -- see this module's own ON_TRANSITION HOOK
section below for the full wiring description. No business route yet
calls `submit_job()` through it (still AMD10-29's own declared scope) --
this paragraph's "no business routes exist yet to submit a real Cortex job
through" therefore remains true in that one narrower sense, but the
CONSTRUCTION/WIRING half this paragraph described as future work is done.

CAPABILITY CLASS -- REUSES UI-19, NO PARALLEL PATH (task brief: "job-
creating operations carry capability classes; integrate with the authz
layer's model, no parallel path"): `submit_job()` resolves a job's
capability class by calling `cortex_ui.service.authz.capability_class_of()`
directly against the caller-supplied `facade_fn` -- the SAME single source
of truth (UI-02's `fn.capability_class` attribute) UI-19's authorization
gate reads. This module does not re-derive, re-validate, or duplicate that
resolution logic anywhere; `test_jobs.py::test_capability_class_of_is_the_
same_function_object_as_authz` proves the import is the identical function
object, not a lookalike reimplementation.

CANCELLATION POLICY (a documented judgment call flagged for Megumi
scrutiny -- governing Sec5.1 states every job HAS a cancellation policy but
does not enumerate what it is per capability class):
`_DEFAULT_CANCELLABLE_BY_CAPABILITY_CLASS` makes `read`/`mutate` jobs
cancellable by default (interrupting an observation or an ordinarily-
reversible change is assumed safe) and `destructive`/`break_glass` jobs
NON-cancellable by default (interrupting deletion, replacement, a key/
restore/purge/factory-reset-class operation mid-flight can leave Cortex in
a worse, harder-to-diagnose state than either completing or never starting
-- fail-closed toward "let it finish or never start it" for the highest-
consequence classes). `submit_job(..., cancellable=...)` lets a caller
override this default for a SPECIFIC operation it knows to be safely
interruptible (e.g. governing Sec10's "encrypt check" is `mutate`-adjacent
but read-shaped in effect) -- the override is per-call, never a blanket
policy change, and is always visible on the returned `JobRecord.
cancellable` field so the frontend can grey out a Cancel button truthfully
rather than guessing from capability class alone. A cancellation
requested during the PENDING window (before the background thread has
even started) is honored too, never silently discarded -- task AMD10-29's
`SEC-CORTEXUI-9.13.0-014` closure, see that id's paragraph below.

NO AUTOMATIC MUTATION RETRY, EVER (governing Sec5.1, verbatim: "Never
automatically retries a mutation"): this module contains no retry loop, no
backoff timer, and no code path that re-invokes a job's `run` callable more
than once for any reason -- not on failure, not on cancellation, not on
service restart (see RESTART section below). A failed, cancelled, or
abandoned (restart-orphaned) job simply sits in its terminal state forever;
the ONLY way more work happens is an explicit NEW `submit_job()` call from
a caller who has reviewed the prior result -- which always produces a
brand-new, independently-tracked `job_id` (governing's own "a user may
explicitly retry ... after reviewing its result"). `test_jobs.py::
test_failed_job_is_never_automatically_retried` proves the `run` callable
is invoked exactly once even when the manager is left running well past
the failure.

RESULT SUMMARIES NEVER CARRY RAW EXCEPTIONS OR SECRETS (task hard rule;
governing Sec11.1's "API errors never expose ... raw exception
representations", extended here to the job-manager layer that sits
upstream of any future HTTP response): on ANY exception from a job's `run`
callable -- a `CortexUIError` or an arbitrary Python exception -- this
module stores ONLY a stable `ErrorCode` on the job record. It NEVER stores
`str(exc)`, `repr(exc)`, a traceback, or a `CortexUIError.detail` (which
`errors.py`'s own docstring already documents as "local-diagnostic-only ...
never shown to the browser verbatim" -- a job record is exactly the kind of
browser-reachable state that promise protects). `result_summary` (the
SUCCESS path) is caller-supplied and must be a `dict` or `None` --
enforced structurally so an accidental `return some_exception_object` or
`return "raw string with a token in it"` from a `run` callable cannot slip
an unreviewed, unshaped value into browser-visible state; a caller
providing something else gets a safe `INTERNAL_FAILURE`, never a leak of
the bad value itself.

IDEMPOTENCY / BROWSER-REFRESH-RECONNECTS-NOT-DUPLICATES (governing Sec9.3):
every job carries an `idempotency_key` -- server-issued
(`secrets.token_urlsafe`) when the caller does not supply one, so the
caller can persist the RETURNED key (e.g. in page/route state that
survives a refresh, per governing Sec5.1's frontend boundary: "transient
view state for the life of a page" is fine to hold, it is simply never
authoritative) and present it again after a browser refresh. Calling
`submit_job()` again with an ALREADY-TRACKED `idempotency_key` is a pure
reconnect: the EXISTING `JobRecord` is returned, no new thread starts, and
the underlying `run` callable is not invoked a second time -- this is the
direct mechanism behind governing Sec9.3's "a browser refresh reconnects to
existing job state rather than starting a duplicate job."
`test_jobs.py::test_browser_refresh_reconnects_not_duplicates` simulates
exactly this two-step flow (initial submit without a key, then a second
submit using the server-issued key as a stand-in for the frontend's
post-refresh resubmission). A reconnect additionally requires the stored
job's `kind`/`capability_class` to match the reconnecting request's --
task AMD10-29's `SEC-CORTEXUI-9.13.0-015` closure, see that id's paragraph
below.

RESTART = STRUCTURAL INVALIDATION (matches `auth.py`'s own SESSION STORE
precedent, reused deliberately -- see that module's docstring): `JobManager`
state is purely in-process (a plain dict guarded by one lock), never
persisted to disk. A service restart is therefore both a job-tracking
invalidation AND a structural guarantee that nothing auto-resumes or
auto-retries across it -- a fresh `JobManager` instance shares no state
with any prior one, by construction, not by an explicit "clear on startup"
step this class must remember to run. `test_jobs.py::
test_new_manager_instance_has_no_memory_of_prior_jobs` proves this
directly, the same way `test_auth.py` proves it for `AuthService`.

ON_TRANSITION HOOK FOR UI-63/64 (notification-center `job.*` events) --
CLOSED by task AMD10-22 (v9.13.0, plan row AMD10-22, "Jobs producer
wired"). This section previously read (through UI-22's own close and every
task up to AMD10-22): "NOT this task's scope to emit ... This module does
not add that hook itself" -- that was accurate through AMD10-22's own
predecessor tasks and is corrected here, not silently rewritten, per this
codebase's own "never leave a stale claim standing" discipline (see
`events.py`'s NotificationGateway docstring for the matching correction on
the CALLER side of this same hook).

`JobManager.__init__` now accepts an optional `on_transition: Callable[
[JobRecord], None] | None` parameter. When set, it fires at every
transition choke point this module's state machine already had before
AMD10-22 -- `_execute()`'s few `with self._lock:` blocks (RUNNING, then
each of CANCELLED/FAILED/COMPLETED), `submit_job()`'s own PENDING creation
snapshot, `request_cancel()` (CANCEL_REQUESTED), and `_report_progress()`
(an in-place RUNNING snapshot carrying updated `progress_fraction`/
`progress_message`) -- with NO change to the state machine, job-record
shape, or thread-execution logic themselves (exactly the condition this
section always said such a hook must satisfy; `test_jobs.py::
TestOnTransitionHook` proves every pre-existing test in that file still
passes unchanged with no `on_transition` argument at all -- true no-op by
default).

THREAD-SAFETY (`NotificationGateway`'s own documented requirement -- see
`events.py`'s `NotificationRateLimiter` docstring: "a caller reached via a
real OS thread ... must marshal onto the event loop before calling
`allow()`"): `_execute()` runs on a dedicated background OS thread (see
RESTART section below), never the caller's own thread, so a naive direct
call to a hook wired to `NotificationGateway` would touch its asyncio
state from the wrong thread. `submit_job()` opportunistically captures
`asyncio.get_running_loop()` (best-effort: `None` if no loop is running at
submit time -- an ordinary, fully-supported synchronous caller, matching
every test in this file except the one dedicated marshaling test) and
`_notify()` marshals every subsequent call for that job onto the SAME
captured loop via `loop.call_soon_threadsafe()` -- safe to call from ANY
thread, including the loop's own (the ordinary case once AMD10-29 adds a
route: an async route handler calling `request_cancel()` runs ON that same
loop thread already). When no loop was captured, `_notify()` invokes the
hook directly on the calling thread instead -- a synchronous caller has no
cross-thread hazard to marshal away in the first place. Proven directly by
`test_jobs.py::TestOnTransitionHook::test_hook_is_marshaled_onto_the_loop_
captured_at_submit_time_not_the_job_thread` (a REAL `asyncio.run()` loop,
not a mock) and its synchronous-caller counterpart.

A hook failure NEVER breaks job execution or corrupts the job's own state
(matches this module's own RESULT SUMMARIES NEVER CARRY RAW EXCEPTIONS
fail-silent posture, applied here to hook failures): `_notify()` swallows
any exception the hook itself raises, and any `RuntimeError` `call_soon_
threadsafe()` itself can raise (e.g. a closed loop) -- silently, per this
module's own "job execution is never at the mercy of a downstream
observer" design, matching `events.py`'s own A§4.10 "emit nothing on
doubt" fail-silent convention on the OTHER side of this same hook.

`cortex_ui.service.app.create_app()` is the first, and so far only,
caller: it constructs one live `JobManager` per app (stored at
`app.state.jobs`, matching `AuthService`'s own `app.state.auth`
convention) and, when the app's configured `event_source` is a real
`NotificationGateway` instance, wires `on_transition=gateway.record_job_
transition` -- proven end-to-end by a real ASGI SSE round trip
(`tests/cortex_ui/test_events.py::TestJobsProducerWiring::test_job_
transition_emits_notification_event`). No HTTP route submits a job
through this wiring yet -- AMD10-29's own declared scope (cancellation
during PENDING, idempotency-key kind check, bounded read timeout).

TASK AMD10-29 CLOSES THREE PREVIOUSLY-DEFERRED FINDINGS (v9.13.0):

`SEC-CORTEXUI-9.13.0-014` (cancellation during PENDING was silently
discarded): `_execute()` previously transitioned PENDING straight to
RUNNING unconditionally, even when `request_cancel()` had already flagged
`CANCEL_REQUESTED` during the window between `submit_job()` starting the
background thread and that thread acquiring the lock. Fixed: `_execute()`
now checks, INSIDE the same lock acquisition that used to only set
RUNNING, whether the job is already `CANCEL_REQUESTED`; if so it
transitions straight to `CANCELLED` and returns WITHOUT ever entering
RUNNING or invoking `run` at all. Proven by `test_jobs.py::
test_cancel_during_pending_is_honoured`.

`SEC-CORTEXUI-9.13.0-015` (idempotency-key reconnect ignored `kind`/
`capability_class`): a reused, guessed, or misrouted idempotency key
previously reconnected to ANY existing job with that key, regardless of
whether it was even the same kind of operation -- silently returning an
unrelated job's record and never invoking the newly-requested operation.
Fixed: `submit_job()`'s reconnect branch now compares the stored job's
`kind`/`capability_class` against the request's; a mismatch raises the
existing `CortexUIError(ErrorCode.OPERATION_CONFLICT)` (no new error code
invented) instead of silently reconnecting. Proven by `test_jobs.py::
test_idempotency_key_requires_matching_kind`.

`SEC-CORTEXUI-9.13.0-P2-001` (CWE-362, `self._loop` unguarded shared
instance state): `submit_job()` used to unconditionally overwrite
`self._loop` on every call with whatever `asyncio.get_running_loop()`
observed at THAT call (or `None`), with no lock around the read-then-write
-- a concurrent synchronous `submit_job()` call (no running loop) could
silently clobber a previously-captured real loop out from under an
IN-FLIGHT job's later `_notify()` calls, which would then invoke a wired
`NotificationGateway` hook directly on the job's own background thread
instead of marshaling onto the loop, the exact cross-thread hazard the
THREAD-SAFETY section above exists to prevent. Closed by asserting the
single-persistent-loop contract as a hard, tested invariant (Megumi's
offered option 2, chosen because AMD10-22's own `create_app()` wiring
already guarantees exactly this: one `JobManager` per app, every
`submit_job()` call made from that app's one long-lived ASGI event loop):
the loop observed at the FIRST `submit_job()` call (while `on_transition`
is set) is captured, under `self._lock`, as the manager's one permanent
loop; every SUBSEQENT call re-observes the running loop (or `None`) under
the SAME lock and, if it differs from the captured one, raises
`RuntimeError` immediately rather than silently reassigning `self._loop`.
A `JobManager` with no `on_transition` is entirely unaffected (the whole
capture-and-assert block is skipped, matching this module's existing
"true no-op by default" contract). Proven by `test_jobs.py::
TestOnTransitionHook::test_submit_job_from_a_second_loop_raises_
runtime_error_hard_invariant`.

Governing contract: docs/superpowers/specs/2026-08-03-cortex-browser-
control-plane-v9-12-design.md Sec5.1 (component boundary, quoted above),
Sec6.3 (capability classes, reused via UI-19), Sec9.3 (state model,
idempotency, reconnect), Sec10 ("Each operation declares its capability
class, request and response schema, idempotency behavior, job behavior,
cancellation policy, step-up requirement, and stable error codes." -- job
behavior/cancellation policy live here; step-up/capability-class gating is
UI-19's job, not re-implemented here), Sec11.2 (stable error taxonomy,
reused verbatim), Sec19.1 (job test list, quoted above).
"""
from __future__ import annotations

import asyncio
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Callable

from cortex_ui.service.authz import capability_class_of
from cortex_ui.service.errors import CortexUIError, ErrorCode

__all__ = [
    "JobState",
    "TERMINAL_JOB_STATES",
    "JobCancelled",
    "JobContext",
    "JobRecord",
    "JobManager",
    "capability_class_of",
]


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    (governing spec Sec7.5; the same format `cortex/control/profile.py`'s
    and `cortex/control/owner_identity.py`'s own `_utc_now_iso()` helpers
    already use -- duplicated here per this codebase's established
    per-module self-contained-helper convention, see `authz.py`'s own
    `_read_json_body` docstring note for the precedent)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class JobState(str, Enum):
    """A job's lifecycle state. Closed, stable string values -- see module
    docstring's FUTURE HOOK section for why this is deliberately shaped to
    be notification-event-friendly without requiring rework."""

    PENDING = "pending"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_JOB_STATES = frozenset({JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED})

# Maki finding 3 (AMD10-102a1): finished jobs kept in memory (and scanned by `has_active_job`).
DEFAULT_MAX_FINISHED_JOBS = 200


class JobCancelled(Exception):
    """Raised by a job's `run` callable (via `JobContext.raise_if_cancelled()`)
    to signal that cooperative cancellation was observed and honored. Caught
    internally by `JobManager._execute()` -- never escapes `submit_job()` or
    any public method, and is never itself stored as a job's `error_code`
    (a cancelled job's `state` becomes `JobState.CANCELLED`, not `FAILED` --
    cancellation is not an error)."""


# Default cancellation policy by capability class -- see module docstring's
# CANCELLATION POLICY section for the full rationale. `submit_job(...,
# cancellable=...)` may override per-operation.
_DEFAULT_CANCELLABLE_BY_CAPABILITY_CLASS: "dict[str, bool]" = {
    "read": True,
    "mutate": True,
    "destructive": False,
    "break_glass": False,
}


@dataclass(frozen=True)
class JobRecord:
    """Immutable snapshot of one job's state at a point in time.
    `JobManager` never hands out a mutable reference to its own internal
    record -- every accessor returns a fresh, frozen copy, so a caller
    cannot corrupt manager state by mutating a returned record. NEVER put a
    raw exception, password, key, or any secret-shaped material in
    `result_summary`/`error_code` -- see module docstring's RESULT
    SUMMARIES section; this dataclass has no field shaped to hold one in
    the first place (no `raw_error`/`traceback`/`exception` field exists,
    structurally, not merely by convention)."""

    job_id: str
    kind: str
    capability_class: str
    state: JobState
    idempotency_key: str
    cancellable: bool
    created_at: str
    updated_at: str
    started_at: "str | None" = None
    completed_at: "str | None" = None
    progress_fraction: "float | None" = None
    progress_message: str = ""
    result_summary: "dict | None" = None
    error_code: "ErrorCode | None" = None


class JobContext:
    """Handed to a job's `run` callable as its only argument. The SOLE
    channel through which running work reports progress or observes a
    cancellation request -- generalizes the existing per-operation
    `progress` callback convention already used by
    `cortex_ui/facade/indexing.py`'s `IndexRequest.progress` (itself wired
    to `cortex.ingest.index`), so every job kind gets the same shape rather
    than each facade module inventing its own."""

    __slots__ = ("_job_id", "_manager")

    def __init__(self, job_id: str, manager: "JobManager") -> None:
        self._job_id = job_id
        self._manager = manager

    @property
    def job_id(self) -> str:
        return self._job_id

    @property
    def cancel_requested(self) -> bool:
        """True once `JobManager.request_cancel()` has been called for this
        job and the job has not yet observed/honored it. A cooperative
        `run` callable should poll this (or call `raise_if_cancelled()`)
        periodically during long-running work."""
        return self._manager._is_cancel_requested(self._job_id)

    def raise_if_cancelled(self) -> None:
        """Convenience: raises `JobCancelled` if `cancel_requested` is
        True, else returns normally. A `run` callable that wants clean
        cooperative-cancellation semantics calls this at safe checkpoints
        instead of hand-rolling the `if self.cancel_requested: raise ...`
        check itself."""
        if self.cancel_requested:
            raise JobCancelled()

    def report_progress(self, fraction: "float | None" = None, message: str = "") -> None:
        """Records a progress update. `fraction`, when given, must be
        within `[0.0, 1.0]` -- a job kind that cannot express fractional
        progress may omit it and rely on `message` alone (e.g. "skip N of
        M, reason: ...", matching governing Sec10's indexing row: "skips
        and reasons")."""
        self._manager._report_progress(self._job_id, fraction, message)


@dataclass
class _MutableJob:
    """Internal, lock-guarded mutable state for one job. Never handed to a
    caller directly -- `snapshot()` is the only way state leaves this
    class, always as a fresh, independent `JobRecord`."""

    job_id: str
    kind: str
    capability_class: str
    idempotency_key: str
    cancellable: bool
    created_at: str
    updated_at: str
    state: JobState = JobState.PENDING
    started_at: "str | None" = None
    completed_at: "str | None" = None
    progress_fraction: "float | None" = None
    progress_message: str = ""
    result_summary: "dict | None" = None
    error_code: "ErrorCode | None" = None

    def snapshot(self) -> JobRecord:
        return JobRecord(
            job_id=self.job_id,
            kind=self.kind,
            capability_class=self.capability_class,
            state=self.state,
            idempotency_key=self.idempotency_key,
            cancellable=self.cancellable,
            created_at=self.created_at,
            updated_at=self.updated_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            progress_fraction=self.progress_fraction,
            progress_message=self.progress_message,
            result_summary=dict(self.result_summary) if self.result_summary is not None else None,
            error_code=self.error_code,
        )


class JobManager:
    """In-process job engine for one running cortex-ui service instance.
    Purely in-memory -- like `AuthService`/`AuthzService`, NEVER persisted
    to disk (see module docstring's RESTART section): a fresh instance
    shares no state with any prior one.

    WIRED into `cortex_ui.service.app.create_app()` as of task AMD10-22
    (v9.13.0) -- this paragraph previously read "Not wired ... by this
    task ... a future route module constructs and stores one at
    `app.state.jobs`", which was accurate through UI-22's own close and is
    corrected here rather than silently rewritten (module docstring's own
    "never leave a stale claim standing" discipline): `create_app()` now
    IS that constructor, storing one live instance per app at
    `app.state.jobs`, matching `AuthService`'s own `app.state.auth`
    convention. See the module docstring's ON_TRANSITION HOOK section for
    the `on_transition=`/`NotificationGateway` wiring this task adds
    alongside that construction.
    """

    def __init__(
        self,
        *,
        clock: "Callable[[], float]" = time.monotonic,
        on_transition: "Callable[[JobRecord], None] | None" = None,
        max_finished_jobs: int = DEFAULT_MAX_FINISHED_JOBS,
    ) -> None:
        self._clock = clock
        self._max_finished_jobs = max(int(max_finished_jobs), 0)
        self._lock = threading.Lock()
        self._jobs: "dict[str, _MutableJob]" = {}
        self._by_idempotency_key: "dict[str, str]" = {}
        # AMD10-147 (SEC-INDEXJOB-9.13.0-P3-001): job_id -> the `on_not_run` callback of a job that has not started yet.
        self._not_run_callbacks: "dict[str, Callable[[], None]]" = {}
        self._on_transition = on_transition
        self._loop: "asyncio.AbstractEventLoop | None" = None
        # SEC-CORTEXUI-9.13.0-P2-001: True once the single-persistent-loop
        # contract has been captured by a first `submit_job()` call; see
        # that id's module-docstring paragraph and `submit_job()` below.
        self._loop_captured = False

    # -- transition notification (task AMD10-22) ------------------------

    def _notify(self, record: JobRecord) -> None:
        """Fires the optional `on_transition` hook for one job snapshot.
        See module docstring's ON_TRANSITION HOOK section for the full
        THREAD-SAFETY rationale (why marshaling via the loop captured at
        `submit_job()` time is required) and fail-silent contract (a hook
        failure, or a `call_soon_threadsafe()` failure such as a closed
        loop, never breaks job execution or corrupts the job's own
        state)."""
        on_transition = self._on_transition
        if on_transition is None:
            return

        def _safe_call() -> None:
            try:
                on_transition(record)
            except Exception:
                pass

        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(_safe_call)
            except RuntimeError:
                pass
        else:
            _safe_call()

    # -- submission ---------------------------------------------------

    def submit_job(
        self,
        kind: str,
        facade_fn: Callable,
        run: "Callable[[JobContext], dict | None]",
        *,
        idempotency_key: "str | None" = None,
        cancellable: "bool | None" = None,
        on_not_run: "Callable[[], None] | None" = None,
    ) -> JobRecord:
        """Starts (or reconnects to) a job.

        `on_not_run` (AMD10-147, SEC-INDEXJOB-9.13.0-P3-001): called at most once, fail-soft, when the job ends
        CANCELLED while still PENDING, i.e. `run` was never invoked and so the `finally` inside `run` that would have
        released something (a host capacity lease) never will. It is never called for a job that did run, and a
        reconnect (an `idempotency_key` already tracked) registers no second callback.

        `facade_fn` is a REAL `cortex_ui.facade` function -- its capability
        class is resolved via `capability_class_of()`, imported verbatim
        from `cortex_ui.service.authz` (module docstring's CAPABILITY
        CLASS section: no parallel classification path exists here).

        `idempotency_key`, when supplied and already tracked, makes this
        call a NO-OP reconnect: the EXISTING job record is returned and
        `run` is NOT invoked again (module docstring's IDEMPOTENCY
        section). When omitted, a fresh server-issued key is minted and
        returned on the record for the caller to persist and replay after
        a browser refresh.

        `cancellable` overrides the capability-class default cancellation
        policy (module docstring's CANCELLATION POLICY section) for an
        operation with a known-different cancellation story.

        Raises whatever `capability_class_of()` raises (a plain
        `ValueError`, never a client-facing `CortexUIError` -- see that
        function's own docstring) if `facade_fn` is unclassified or
        misclassified; this is a programmer/wiring error, never a
        client-triggerable condition, matching `authz.py`'s own posture.

        THREAD-SAFETY (task AMD10-22, module docstring's ON_TRANSITION
        HOOK section): when `on_transition` is set, this call
        opportunistically captures `asyncio.get_running_loop()` --
        `None` if no loop is running (an ordinary synchronous caller) --
        so a LATER hook invocation from `_execute()`'s own background
        thread can marshal safely back onto it.
        """
        capability_class = capability_class_of(facade_fn)

        if self._on_transition is not None:
            try:
                observed_loop = asyncio.get_running_loop()
            except RuntimeError:
                observed_loop = None
            # SEC-CORTEXUI-9.13.0-P2-001: capture-and-assert happens under
            # the SAME lock as the read, so two concurrent submit_job()
            # calls can never race each other into clobbering `self._loop`
            # (the CWE-362 this closes). The FIRST call (per manager
            # instance) captures whatever it observes as the permanent
            # loop; every later call must observe the identical loop
            # (including "no running loop", i.e. `None`, matching itself)
            # or this raises loudly instead of silently reassigning state
            # a background thread's `_notify()` may already be relying on.
            with self._lock:
                if not self._loop_captured:
                    self._loop = observed_loop
                    self._loop_captured = True
                elif observed_loop is not self._loop:
                    raise RuntimeError(
                        "JobManager.submit_job(): on_transition requires a "
                        "single persistent event loop for the lifetime of "
                        "this JobManager instance (SEC-CORTEXUI-9.13.0-"
                        "P2-001 hard invariant) -- this call observed a "
                        f"different loop context ({observed_loop!r}) than "
                        f"the one captured at first use ({self._loop!r}). "
                        "Construct a separate JobManager per event loop, or "
                        "omit on_transition for a manager shared across "
                        "loops / synchronous-only callers."
                    )

        with self._lock:
            if idempotency_key is not None:
                existing_job_id = self._by_idempotency_key.get(idempotency_key)
                if existing_job_id is not None:
                    existing_job = self._jobs[existing_job_id]
                    if (
                        existing_job.kind != kind
                        or existing_job.capability_class != capability_class
                    ):
                        # SEC-CORTEXUI-9.13.0-015: a reused/guessed/
                        # misrouted idempotency key must never silently
                        # reconnect to an unrelated operation's job record.
                        raise CortexUIError(
                            ErrorCode.OPERATION_CONFLICT,
                            detail=(
                                f"idempotency_key {idempotency_key!r} is "
                                f"already bound to kind={existing_job.kind!r}"
                                f"/capability_class="
                                f"{existing_job.capability_class!r}; "
                                "refusing to reconnect a mismatched request "
                                f"(kind={kind!r}/capability_class="
                                f"{capability_class!r})"
                            ),
                        )
                    # A pure reconnect -- no new transition occurred, so
                    # `_notify()` is deliberately NOT called here (module
                    # docstring's IDEMPOTENCY section: `run` is not
                    # invoked again either).
                    return existing_job.snapshot()

            key = idempotency_key if idempotency_key is not None else secrets.token_urlsafe(16)
            job_id = uuid.uuid4().hex
            resolved_cancellable = (
                cancellable
                if cancellable is not None
                else _DEFAULT_CANCELLABLE_BY_CAPABILITY_CLASS.get(capability_class, False)
            )
            now = _utc_now_iso()
            job = _MutableJob(
                job_id=job_id,
                kind=kind,
                capability_class=capability_class,
                idempotency_key=key,
                cancellable=resolved_cancellable,
                created_at=now,
                updated_at=now,
            )
            self._jobs[job_id] = job
            self._by_idempotency_key[key] = job_id
            if on_not_run is not None:
                self._not_run_callbacks[job_id] = on_not_run
            self._prune_finished_locked()
            snapshot = job.snapshot()

        self._notify(snapshot)

        thread = threading.Thread(
            target=self._execute,
            args=(job_id, run),
            daemon=True,
            name=f"cortex-ui-job-{job_id}",
        )
        try:
            thread.start()
        except BaseException:
            # SEC-GATECOMMIT-9.13.0-P1-003 (Megumi 102a1 condition 2): the record
            # above was inserted as PENDING BEFORE the thread started, and a thread
            # that fails to start (it raises under memory or thread pressure) would
            # leave that record non-terminal forever. With the store gate deriving
            # its JOB hold from "any non-terminal index job", that is a permanent
            # refusal of restore, backup, Forget and reset until restart. So a
            # failed start marks the job FAILED (internal failure), drops its
            # idempotency binding so the key is reusable, notifies, and re-raises
            # the original error to the caller.
            with self._lock:
                failed = self._jobs.get(job_id)
                if failed is not None and failed.state not in TERMINAL_JOB_STATES:
                    failed.state = JobState.FAILED
                    failed.error_code = ErrorCode.INTERNAL_FAILURE
                    failed.completed_at = _utc_now_iso()
                    failed.updated_at = failed.completed_at
                if self._by_idempotency_key.get(key) == job_id:
                    del self._by_idempotency_key[key]
                # The caller (the route) releases what it holds when `submit_job` raises: no callback may be left that
                # could release it a second time.
                self._not_run_callbacks.pop(job_id, None)
                failed_snapshot = failed.snapshot() if failed is not None else None
            if failed_snapshot is not None:
                self._notify(failed_snapshot)
            raise
        return snapshot

    # -- execution (background thread) ---------------------------------

    def _execute(self, job_id: str, run: "Callable[[JobContext], dict | None]") -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            not_run = self._not_run_callbacks.pop(job_id, None)
            if job is None:  # pragma: no cover - defensive; submit_job always inserts first
                return
            if job.state == JobState.CANCEL_REQUESTED:
                # SEC-CORTEXUI-9.13.0-014: cancellation was requested during
                # the PENDING window, before this background thread got a
                # chance to acquire this lock and start the job. Honor it
                # now -- transition straight to CANCELLED and never enter
                # RUNNING or invoke `run` at all.
                job.state = JobState.CANCELLED
                job.completed_at = _utc_now_iso()
                job.updated_at = job.completed_at
                snapshot = job.snapshot()
                cancelled_before_start = True
            else:
                job.state = JobState.RUNNING
                job.started_at = _utc_now_iso()
                job.updated_at = job.started_at
                snapshot = job.snapshot()
                cancelled_before_start = False
        self._notify(snapshot)
        if cancelled_before_start:
            if not_run is not None:
                try:
                    not_run()
                except Exception:  # noqa: BLE001 - a failing callback must never break the job manager
                    pass
            return

        ctx = JobContext(job_id, self)
        try:
            result = run(ctx)
            if result is not None and not isinstance(result, dict):
                # RESULT SUMMARIES NEVER CARRY RAW EXCEPTIONS OR SECRETS
                # (module docstring): a non-dict, non-None return is a
                # wiring error, not a value this module will store or
                # leak. Raising here routes it through the SAME
                # INTERNAL_FAILURE handling as any other unexpected
                # exception below -- never a special case that echoes the
                # bad value.
                raise TypeError(
                    "job run() must return a dict result summary or None"
                )
        except JobCancelled:
            with self._lock:
                job = self._jobs[job_id]
                job.state = JobState.CANCELLED
                job.completed_at = _utc_now_iso()
                job.updated_at = job.completed_at
                snapshot = job.snapshot()
            self._notify(snapshot)
            return
        except CortexUIError as exc:
            with self._lock:
                job = self._jobs[job_id]
                job.state = JobState.FAILED
                job.error_code = exc.code
                job.completed_at = _utc_now_iso()
                job.updated_at = job.completed_at
                snapshot = job.snapshot()
            self._notify(snapshot)
            return
        except Exception:
            with self._lock:
                job = self._jobs[job_id]
                job.state = JobState.FAILED
                job.error_code = ErrorCode.INTERNAL_FAILURE
                job.completed_at = _utc_now_iso()
                job.updated_at = job.completed_at
                snapshot = job.snapshot()
            self._notify(snapshot)
            return
        except BaseException:
            # SEC-GATECOMMIT-9.13.0-P1-003 (Megumi 102a1 condition 2): a run that
            # ends in a non-Exception (SystemExit, KeyboardInterrupt, a stray
            # CancelledError, GeneratorExit) used to leave the job RUNNING
            # forever, which the store gate's derived JOB hold would turn into a
            # permanent refusal of restore, backup, Forget and reset. Every path
            # out of `run` now ends in a terminal state: mark FAILED, notify, then
            # re-raise so the interpreter's own handling of that exception is
            # unchanged.
            with self._lock:
                job = self._jobs[job_id]
                job.state = JobState.FAILED
                job.error_code = ErrorCode.INTERNAL_FAILURE
                job.completed_at = _utc_now_iso()
                job.updated_at = job.completed_at
                snapshot = job.snapshot()
            self._notify(snapshot)
            raise

        with self._lock:
            job = self._jobs[job_id]
            job.state = JobState.COMPLETED
            job.result_summary = result
            job.completed_at = _utc_now_iso()
            job.updated_at = job.completed_at
            snapshot = job.snapshot()
        self._notify(snapshot)

    # -- progress / cancellation callbacks (called via JobContext) ------

    def _is_cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            return job is not None and job.state == JobState.CANCEL_REQUESTED

    def _report_progress(
        self, job_id: str, fraction: "float | None", message: str
    ) -> None:
        if fraction is not None and not (0.0 <= fraction <= 1.0):
            raise ValueError(
                f"progress fraction must be within [0.0, 1.0], got {fraction!r}"
            )
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:  # pragma: no cover - job vanished (cannot happen via public API)
                return
            if fraction is not None:
                job.progress_fraction = fraction
            if message:
                job.progress_message = message
            job.updated_at = _utc_now_iso()
            snapshot = job.snapshot()
        self._notify(snapshot)

    # -- queries ---------------------------------------------------------

    def get_job(self, job_id: str) -> "JobRecord | None":
        """Read-only lookup -- a browser-refresh reconnect calls this
        repeatedly with no side effect on job state (module docstring's
        IDEMPOTENCY section: reconnecting never restarts or duplicates
        work)."""
        with self._lock:
            job = self._jobs.get(job_id)
            return job.snapshot() if job is not None else None

    def list_jobs(self) -> "tuple[JobRecord, ...]":
        with self._lock:
            return tuple(job.snapshot() for job in self._jobs.values())

    def _prune_finished_locked(self) -> None:
        """Maki finding 3 (AMD10-102a1): the table of finished jobs is BOUNDED. Keeps the newest
        `max_finished_jobs` terminal records (insertion order is creation order) and drops older ones
        together with their idempotency bindings; a non-terminal job is never dropped. Called with
        `self._lock` held. A reconnect to a pruned job's key simply becomes a new job, which is the
        same outcome as a key that was never used."""
        finished = [job_id for job_id, job in self._jobs.items() if job.state in TERMINAL_JOB_STATES]
        excess = len(finished) - self._max_finished_jobs
        for job_id in finished[: max(excess, 0)]:
            pruned = self._jobs.pop(job_id)
            if self._by_idempotency_key.get(pruned.idempotency_key) == job_id:
                del self._by_idempotency_key[pruned.idempotency_key]

    def get_job_by_idempotency_key(self, idempotency_key: str) -> "JobRecord | None":
        """Read-only: the tracked job bound to `idempotency_key`, or None. AMD10-102a2: a route that must reconnect
        by key BEFORE it asks the store gate whether a new job may start (a repeat POST with the same key while the
        job runs is a reconnect, not a refusal) looks the key up here first. Same lock, same snapshot discipline as
        `get_job`; a key whose job was pruned (`_prune_finished_locked`) is simply unknown."""
        with self._lock:
            job_id = self._by_idempotency_key.get(idempotency_key)
            job = self._jobs.get(job_id) if job_id is not None else None
            return job.snapshot() if job is not None else None

    def active_job(self, kind: str) -> "JobRecord | None":
        """Read-only: the NON-terminal job of `kind` (newest first if there are several), or None."""
        with self._lock:
            for job in reversed(list(self._jobs.values())):
                if job.kind == kind and job.state not in TERMINAL_JOB_STATES:
                    return job.snapshot()
            return None

    def has_active_job(self, kind: str) -> bool:
        """True while any job of `kind` is NON-terminal (PENDING, RUNNING or
        CANCEL_REQUESTED), from the moment its record exists until a terminal
        state. This is what the store gate DERIVES its JOB hold from, so there
        is no separate token to leak (Megumi 102a1 delta item 6 and condition
        1). A lock-guarded read: the gate calls it while holding its own mutex,
        so the lock order is gate mutex then this lock, and this class never
        calls into the gate while holding its lock (`_notify()` runs outside
        it)."""
        with self._lock:
            return any(
                job.kind == kind and job.state not in TERMINAL_JOB_STATES
                for job in self._jobs.values()
            )

    # -- cancellation ------------------------------------------------------

    def request_cancel(self, job_id: str) -> JobRecord:
        """Requests cooperative cancellation of a running/pending job.

        Raises `CortexUIError(ErrorCode.RESOURCE_NOT_FOUND)` for an unknown
        `job_id`, or `CortexUIError(ErrorCode.JOB_NOT_CANCELLABLE)` when the
        job has already reached a terminal state OR its cancellation policy
        forbids interruption (module docstring's CANCELLATION POLICY
        section). Cancellation is cooperative, never forced: this method
        only flags the request (`JobState.CANCEL_REQUESTED`) -- the running
        `run` callable must itself observe `JobContext.cancel_requested` /
        `raise_if_cancelled()` to actually stop. This module never kills or
        interrupts a thread from the outside (Python offers no safe
        mechanism to do so), matching the same at-most-cooperative posture
        every long-running facade operation must itself implement.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise CortexUIError(
                    ErrorCode.RESOURCE_NOT_FOUND, detail=f"no job with id {job_id!r}"
                )
            if job.state in TERMINAL_JOB_STATES:
                raise CortexUIError(
                    ErrorCode.JOB_NOT_CANCELLABLE,
                    detail=f"job {job_id!r} already reached terminal state {job.state.value!r}",
                )
            if not job.cancellable:
                raise CortexUIError(
                    ErrorCode.JOB_NOT_CANCELLABLE,
                    detail=(
                        f"job {job_id!r} (kind={job.kind!r}, "
                        f"capability_class={job.capability_class!r}) has a "
                        "cancellation policy that forbids interruption"
                    ),
                )
            job.state = JobState.CANCEL_REQUESTED
            job.updated_at = _utc_now_iso()
            snapshot = job.snapshot()
        self._notify(snapshot)
        return snapshot
