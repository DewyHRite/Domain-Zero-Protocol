"""cortex_ui.service.singleflight -- async-native single-flight +
bounded-concurrency coalescing primitive (`SEC-CORTEXINDEXBLOCKSUI-9.13.0-
P2-002` / `SEC-CORTEXFLAPPING-9.13.0-P2-001` remediation, v9.13.0).

CONTEXT: `cortex_ui.service.app._health()`, `cortex_ui.service.api.
retrieval._query()`/`_input()`, and `cortex_ui.service.api.graph.
_entity_query()` each already offload a synchronous, potentially
SQLite-blocking call to the event loop's default executor, bounded by a
per-site `asyncio.wait_for(asyncio.shield(...), timeout=...)` (see each
site's own block comment for the measured root cause this task does not
change). Megumi's `ISS-HYBRIDRECALL-9.13.0-001` review (2026-09-09,
finding 2) flagged that NONE of the four bounded sites had a single-flight
or request-coalescing guard: a burst of overlapping requests during
sustained writer-lock contention independently consumes a default-executor
thread and opens its own SQLite connection per request, with no bound on
how many can fan out at once. `SEC-CORTEXFLAPPING-9.13.0-P2-001` had
already accepted this exact gap for `_health()` alone; this module closes
both findings in one pass by giving all four sites the SAME primitive.

DESIGN (this module is deliberately the ONLY new file this remediation
adds -- Mission Control's ruling: "keep it small and shared"):

  - `SingleFlight.run(key, factory)` -- identical concurrent callers for
    the SAME `key` share ONE `loop.run_in_executor(executor, factory)` future
    (one executor thread, one SQLite connection per key at a time, not
    one per caller; `executor` is the instance's dedicated pool since
    `ISS-EXECUTORISOLATION-9.13.0-001`, see `ServiceExecutors`). Every caller awaits `asyncio.shield(future)`, so a
    caller's own timeout (imposed by ITS `asyncio.wait_for()` around this
    call, unchanged at every site) never cancels the underlying executor
    call for OTHER callers still waiting on it -- exactly the shielding
    discipline each site's own pre-existing `_swallow_background_
    exception` precedent already established for the single-caller case,
    extended here to the multi-caller case.

  - A per-instance `asyncio.Semaphore(limit)` bounds how many DISTINCT
    keys may have a NEW executor call in flight at once, so a burst of
    genuinely different requests cannot fan out unboundedly -- only
    genuinely-new keys consume a permit; a caller joining an EXISTING
    key's in-flight future never touches the semaphore at all. The permit
    is acquired immediately before the executor call starts and released
    ONLY in that future's own done-callback -- never merely because the
    ORIGINAL caller who started it later times out or is cancelled. This
    is a deliberate choice: the semaphore models "how many factory calls
    are actually running right now," not "how many callers are currently
    waiting," and those two are different the moment any caller times out
    while the background call it started keeps running (per every site's
    own existing timeout contract).

  - Finished keys are popped from the in-flight map in the SAME
    done-callback, so the map never grows unboundedly across the life of
    a long-running service (component (e) of this task's own test
    requirement).

  - Exceptions propagate to every concurrent waiter of a key exactly as
    they would with no coalescing at all: `asyncio.Future` already
    delivers the same result/exception to every coroutine awaiting it
    (ordinary asyncio semantics, not something this module has to
    implement). The done-callback still retrieves-and-discards the
    exception via `future.exception()` -- mirroring `_swallow_background_
    exception`'s own reasoning verbatim -- so a caller who abandoned the
    key on timeout never leaves asyncio to log an "exception was never
    retrieved" warning at garbage-collection time, regardless of whether
    any OTHER caller actually awaited (and thus retrieved) the same
    exception first.

NOT CHANGED BY THIS MODULE: route paths, status codes, response shapes, or
any site's existing bounded-wait timeout constant (`_HEALTH_FAST_TIMEOUT_
SECONDS`, `_RETRIEVAL_FAST_TIMEOUT_SECONDS`, `_GRAPH_FAST_TIMEOUT_
SECONDS`) -- per ruling G3 ("no timeout raised without a measured basis"),
this task raises none of them. Each call site keeps its own `asyncio.
wait_for(..., timeout=<its own existing constant>)` around
`SingleFlight.run()` -- this module only changes WHAT is shielded, not
how long any caller waits for it.

AMENDED (`SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001`, AMD10-116): the call sites'
OUTER `asyncio.shield(...)` around `run()` is gone. `run()` shields the
STARTED future itself; the outer shield only kept a still-QUEUED call alive
after its caller had timed out (a write could run after the client saw
`cortex_degraded`). See `run()`'s docstring.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from concurrent.futures import Executor, ThreadPoolExecutor
from typing import Any, Callable, Hashable

from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.store_gate import current_read_token

__all__ = [
    "BLOCKING_LANES_TOTAL_LIMIT",
    "BlockingOffload",
    "DIAGNOSTICS_LANE_LIMIT",
    "LANE_DIAGNOSTICS",
    "LANE_MUTATE",
    "LANE_POSTURE",
    "LANE_SCAN",
    "MUTATE_LANE_LIMIT",
    "POSTURE_LANE_LIMIT",
    "BACKUP_CREATE_MUTATE_LABEL",
    "GATE4_BACKUP_STATUS_MUTATE_LABEL",
    "RESTORE_MUTATE_LABEL",
    "SCAN_LANE_LIMIT",
    "ServiceExecutors",
    "SingleFlight",
    "offload_blocking",
    "run_bounded",
]


class ServiceExecutors:
    """The three dedicated thread pools one Cortex UI app runs its blocking
    work on (`ISS-EXECUTORISOLATION-9.13.0-001`, Maki AMD10-100 F2/F3).

    WHY: every `SingleFlight` used `loop.run_in_executor(None, ...)`, i.e. the
    loop's ONE shared default executor (min(32, cpu+4) threads: 6 on a 2-core
    host). Its consumers include work that holds a thread for many seconds
    (`/indexing/freshness` measured 11-14 s under load, a query 3.4-4.8 s), so
    the cheap calls that must stay instant (`/health`, warm `/cache/status`,
    store resolution) queued behind them: the M2 measurement recorded 5-10 s
    for warm cheap routes at 6 and 12 default workers. Three classes of work
    now get three pools, so no class can starve another:

      * `fast`  -- `/health` and cheap store reads (one coalesced call each).
      * `slow`  -- queries, graph, remember, storage, forget, freshness: the
                   seconds-long occupants; plus the `BlockingOffload` lanes
                   (dry-run, Gate 4, backup create/restore, diagnostics,
                   portability exports; AMD10-115, see below).
      * `build` -- resource CONSTRUCTION (`LazyResolvedResource.resolve()` cold
                   path: model load, key resolution, schema init) and the
                   startup prewarm. A construction that hangs can occupy at
                   most this small pool.

    SIZING: each pool is at least as wide as the SUM of the `SingleFlight`
    limits assigned to it, so a pool never queues internally: the per-instance
    permit count remains the only bound on concurrency, exactly as before this
    change. `tests/cortex_ui/test_executor_isolation.py` pins that invariant
    against the wired app. `ThreadPoolExecutor` starts threads lazily, so an
    unused pool costs nothing and a test app that never runs a job never spawns
    a thread.

    LIFECYCLE: created with the app, shut down by the app's `shutdown` handler
    (`wait=False`, so `shutdown()` itself returns at once even while a worker is
    hung; `cancel_futures` drops queued-but-unstarted jobs). That is NOT a
    guarantee that a hung worker never delays process exit: CPython registers
    an interpreter-exit hook that joins every `ThreadPoolExecutor` thread, so a
    factory still running when the interpreter exits holds the exit until it
    returns. This is no worse than before this change (the loop's default
    executor was joined at loop close and at interpreter exit the same way).
    Never the default executor, never shared across apps."""

    def __init__(self, *, fast_workers: int, slow_workers: int, build_workers: int) -> None:
        self.fast = ThreadPoolExecutor(max_workers=fast_workers, thread_name_prefix="cortex-ui-fast")
        self.slow = ThreadPoolExecutor(max_workers=slow_workers, thread_name_prefix="cortex-ui-slow")
        self.build = ThreadPoolExecutor(max_workers=build_workers, thread_name_prefix="cortex-ui-build")

    def shutdown(self) -> None:
        for pool in (self.fast, self.slow, self.build):
            pool.shutdown(wait=False, cancel_futures=True)


class SingleFlight:
    """Coalesces concurrent identical-key async calls into one executor
    invocation, bounded by a per-instance concurrency limit on distinct
    in-flight keys. See module docstring for the full design rationale.

    One instance is constructed per call site, per app (never shared
    across sites or across independently-constructed apps) -- each site's
    `create_app()` wiring stores its own instance on that site's existing
    per-app service object/`app.state` slot, matching this codebase's
    established "each new seam gets its own `app.state.*`-reachable slot"
    convention (`app.py`'s own wiring section states this convention
    explicitly).
    """

    def __init__(self, *, limit: int, executor: "Executor | None" = None) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self._limit = limit
        # `None` keeps the historical behavior (the loop's default executor);
        # `create_app()` always passes a dedicated pool from `ServiceExecutors`
        # (`ISS-EXECUTORISOLATION-9.13.0-001`).
        self._executor = executor
        # SEC-ARGONSEMLOOP-9.13.0-P3-001 (AMD10-152, Megumi AMD10-116 N8): the permit semaphore is created lazily INSIDE
        # the running loop, one per loop, never here. `__init__` runs from `create_app()` with no running loop; on
        # Python 3.10+ a semaphore built here binds to the first loop that CONTENDS it (a second loop then fails with
        # "bound to a different event loop"), and on the declared 3.9 floor `asyncio.Semaphore()` binds
        # `get_event_loop()` at construction, a loop uvicorn never runs, so the first contended acquire in production
        # fails. Production has one loop; the registry only matters for tests and an in-process loop restart.
        self._semaphores: "dict[asyncio.AbstractEventLoop, asyncio.Semaphore]" = {}
        self._inflight: "dict[Hashable, asyncio.Future]" = {}
        # ISS-STUCKLANEFASTFAIL-9.13.0-001 (AMD10-115 round 1): when each
        # in-flight key's worker STARTED (monotonic). Popped with `_inflight` in
        # `_cleanup()`. Read only by `stuck_age()`; it changes no scheduling.
        self._started: "dict[Hashable, float]" = {}
        # AMD10-152 (the latent P3 folded into ISS-OFFLOADCEILINGS-9.13.0-001): the ceiling each in-flight call was
        # STARTED with (`run(..., ceiling=)`, set by `run_bounded`), so `stuck_age()` judges a holder by ITS ceiling and
        # not by the arriving caller's. Popped with `_inflight` in `_cleanup()`. A call started through plain `run()`
        # has no entry and is judged by the arriving caller's ceiling, exactly as before.
        self._ceilings: "dict[Hashable, float]" = {}

    def _semaphore_for_running_loop(self) -> "asyncio.Semaphore":
        loop = asyncio.get_running_loop()
        semaphore = self._semaphores.get(loop)
        if semaphore is None:
            for stale in [known for known in self._semaphores if known.is_closed()]:
                del self._semaphores[stale]
            semaphore = asyncio.Semaphore(self._limit)
            self._semaphores[loop] = semaphore
        return semaphore

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def executor(self) -> "Executor | None":
        return self._executor

    def in_flight_keys(self) -> "frozenset[Hashable]":
        """Snapshot of keys currently coalescing an in-flight executor
        call. Test/introspection helper only -- no call site depends on
        this for correctness."""
        return frozenset(self._inflight)

    def stuck_age(self, key: Hashable, ceiling: float) -> "float | None":
        """The age in seconds of the call a NEW caller for `key` would be stuck
        behind, or `None` when it is not stuck (ISS-STUCKLANEFASTFAIL-9.13.0-001).

        A caller's own `wait_for` bounds ITS wait; it never releases a hung
        worker's permit (that happens only when the worker returns). So a lane
        whose permit holders are all hung keeps making every later caller wait a
        whole further ceiling. This detects that state:
          * `key` joins an in-flight call that is already older than `ceiling`:
            return that call's age;
          * `key` would need a permit, none is free, and EVERY holder is older
            than `ceiling` (nothing will free up soon): return the oldest age.
        A lane with a free permit, or with at least one young holder, is not
        stuck. This only DETECTS; nothing is cancelled or released.

        A holder counts as stuck only when it is older than BOTH the ceiling IT was
        started with (recorded by `run(..., ceiling=)`, which `run_bounded` always
        sets) AND the ARRIVING caller's `ceiling`: the LARGER of the two is the
        threshold. Two different mistakes are ruled out at once (AMD10-152, the
        latent P3 folded into ISS-OFFLOADCEILINGS-9.13.0-001, and its round 4):
          * judging by the arriving caller's ceiling alone refused a short-ceiling
            caller such as Gate 4 (30 s) as "stuck" behind a healthy long-ceiling
            restore (300 s) that was well inside its own budget;
          * judging by the holder's own ceiling alone refused ANY arrival the moment
            the holder's CALLER had timed out, although a started call is meant to
            finish: the caller's timeout abandons its wait, not the worker, so the
            holder is just past its own ceiling and a longer-patience arrival must
            wait for it (the started-mutate guarantee, pinned by
            `test_loopblock_part2.py::TestQueuedAndStartedMutatesNeverRunLaterOrTwice`).
        A holder started through plain `run()` has no recorded ceiling and is judged
        by the arriving caller's `ceiling` alone, the previous behaviour."""
        now = time.monotonic()
        started = self._started.get(key)
        if started is not None:
            age = now - started
            return age if age > max(self._ceilings.get(key, ceiling), ceiling) else None
        if len(self._started) >= self._limit:
            ages = []
            for holder, holder_started in self._started.items():
                age = now - holder_started
                if age <= max(self._ceilings.get(holder, ceiling), ceiling):
                    return None  # a holder still inside the larger bound: something will free up
                ages.append(age)
            if ages:
                return max(ages)
        return None

    async def run(
        self, key: Hashable, factory: "Callable[[], Any]", *, ceiling: "float | None" = None
    ) -> Any:
        """Runs `factory()` on this instance's executor (the loop's default
        executor only when none was given), unless an identical `key` is
        already in flight -- in which case this call joins that SAME future
        instead of starting a second one. Returns (or raises) exactly what
        `factory()` returned/raised.

        A caller wraps THIS coroutine directly in its own `asyncio.wait_for(
        singleflight.run(key, factory), timeout=...)` -- NO outer
        `asyncio.shield()` (`SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001`, Maki F7).
        This method's internal `asyncio.shield()` (below) already protects
        the SHARED, started future from any single caller's cancellation, so
        a caller's timeout never cancels work another caller is waiting on
        and a started factory always runs to completion. What an outer
        shield ADDED was the opposite of protection: it also kept a call that
        had NOT started yet (still waiting for a permit at the semaphore
        below) alive after its caller had timed out, so a queued `remember`
        or `compact` could execute after the client had been told
        `cortex_degraded`. Without the outer shield the caller's timeout
        cancels this coroutine while it is queued, and it leaves no run
        behind.

        `ceiling` (AMD10-152) is the wait bound the CALLER applies to this call
        (`run_bounded` passes its `timeout`). When this call is the one that starts
        the worker it is recorded beside the start time so `stuck_age()` can judge
        the holder by its own ceiling; a joiner records nothing.
        """
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        semaphore = self._semaphore_for_running_loop()
        await semaphore.acquire()
        # Re-check after acquiring: another coroutine may have registered
        # this SAME key while this one was waiting for a semaphore permit
        # (a real possibility once the limit is exhausted) -- join it
        # instead of starting a redundant second factory call for a key
        # that is, by definition, no longer distinct from an in-flight one.
        existing = self._inflight.get(key)
        if existing is not None:
            semaphore.release()
            return await asyncio.shield(existing)

        loop = asyncio.get_running_loop()
        try:
            future = loop.run_in_executor(self._executor, factory)
        except BaseException:
            # e.g. a shut-down executor ("cannot schedule new futures after
            # shutdown"): no future exists, so nothing else will ever release
            # the permit taken above. Without this the permit leaks and the
            # next caller waits on the semaphore forever.
            semaphore.release()
            raise
        self._inflight[key] = future
        self._started[key] = time.monotonic()
        if ceiling is not None:
            self._ceilings[key] = ceiling

        # AMD10-102a1 (Megumi condition 8, SEC-GATECOMMIT-9.13.0-P1-003): when this
        # call runs on behalf of a request that holds a store-gate READ/READL
        # token, attach that token to the executor call just submitted. The token
        # is then released at the LATER of the request's own release and this
        # worker's end (the `_cleanup()` below runs when the future completes), so
        # a cancelled request whose worker keeps running keeps its hold. Attached
        # on the loop thread at submission, so an executor that has not started
        # the worker yet is covered too. A joiner (the `existing` paths above)
        # attaches nothing: it never runs a worker of its own.
        read_token = current_read_token.get()
        worker_hold = read_token.attach_worker() if read_token is not None else None

        # `_cleanup()` is shared by two call paths below (the done-callback
        # and the `finally` block) and guarded by `cleaned_up` so neither
        # path can ever double-release the semaphore -- see the `finally`
        # block's own comment for WHY a second path is needed at all
        # (`ISS-POSIXSINGLEFLIGHT-9.13.0-001` / `SEC-CORTEXSFCLEANUP-
        # 9.13.0-P3-001`, Megumi Tier-3 plan-review §3/§6).
        cleaned_up = False

        def _cleanup() -> None:
            nonlocal cleaned_up
            if cleaned_up:
                return
            cleaned_up = True
            self._inflight.pop(key, None)
            self._started.pop(key, None)
            self._ceilings.pop(key, None)
            try:
                if not future.cancelled():
                    future.exception()  # noqa: B018 - deliberate retrieve-and-discard, not a no-op (module docstring)
            finally:
                try:
                    if worker_hold is not None:
                        worker_hold.done()
                finally:
                    semaphore.release()

        future.add_done_callback(lambda _done_future: _cleanup())
        try:
            return await asyncio.shield(future)
        finally:
            # SAFETY NET vs. FAST-PATH SYNCHRONOUS CLEANUP:
            #
            # On Python 3.13+, `asyncio.futures._chain_future`'s internal
            # `_call_set_state()` checks `events._get_running_loop() is
            # dest_loop` (rather than 3.12's always-`None` `source_loop`),
            # so a `concurrent.futures.Future` that completes on its worker
            # thread BEFORE `wrap_future()`'s `source.add_done_callback(...)`
            # registration line runs -- a narrow but real window, since
            # `concurrent.futures.Future.add_done_callback` fires
            # synchronously-in-calling-thread for an already-done source --
            # can set the destination `asyncio.Future`'s result INLINE, on
            # the event-loop thread, synchronously inside `run_in_executor()`
            # itself, before `future.add_done_callback(_on_done)` above ever
            # runs. `asyncio.Future`'s own contract then DEFERS an
            # already-registered callback on an already-done future via
            # `loop.call_soon()` rather than firing it inline, and
            # `asyncio.shield()`'s already-done shortcut plus
            # `Future.__await__`'s already-done shortcut mean `await
            # asyncio.shield(future)` above can return to this caller with
            # NO yield point in between -- so this caller can resume and
            # return before the event loop ever gets a turn to run the
            # queued done-callback. Proven with a deterministic,
            # platform-independent seam test in
            # `tests/cortex_ui/test_singleflight.py::TestFastPathCleanupSeam`
            # (does not depend on real thread-scheduling timing).
            #
            # Run cleanup here too, synchronously, so the key/permit are
            # never left stranded for a whole extra loop tick on that fast
            # path. Idempotent against the done-callback via `cleaned_up`
            # -- never double-releases the semaphore.
            #
            # GATED on `future.done()`: on the CANCELLED-waiter path (this
            # caller's OWN outer `asyncio.wait_for()` timing out while the
            # factory keeps running for other joiners --
            # `test_cancellation_of_one_waiter_does_not_cancel_the_shared_
            # future_for_others`), `future` is NOT yet done() when this
            # `finally` runs (the `CancelledError` propagates through
            # `await asyncio.shield(future)` precisely because `future`
            # itself has not resolved), so this block correctly does
            # NOTHING and cleanup remains solely `_on_done`'s job. An
            # UNGATED `finally: _cleanup()` would be a real regression: it
            # would free the key early (letting a fresh same-key caller
            # start a redundant second factory call) and release the
            # semaphore permit while the factory is still actually running
            # for other joiners (genuine over-limit concurrency) --
            # verified against that exact test's `calls == {"k": 1}`
            # assertion during plan review.
            if future.done():
                _cleanup()


# ---------------------------------------------------------------------------
# ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki AMD10-100 review L1-L6 / F1):
# ONE helper for every remaining blocking route, on the app's OWN slow pool.
#
# `run_bounded()` is the shared core (`retrieval.offload_research_read` uses it
# too, so there is one bounded-wait shape, not two). `offload_blocking()` adds
# the per-app lane registry and the mutate rules.
#
# LANES. Each lane is its own `SingleFlight` on `executors.slow`, so one class
# of work cannot starve another, and the slow pool is sized to the SUM of the
# lane limits (`BLOCKING_LANES_TOTAL_LIMIT`, added to `_SLOW_POOL_WORKERS`):
#
#   mutate      limit 1. The work that writes or replaces brain.db-adjacent
#               state: /backup/create, /backup/restore, both portability
#               exports, and Gate 4 (`backup_status_checker`, because Forget's
#               own checker creates a backup inline). These all ran ON the
#               event loop before, which serialised them for free; the single
#               permit keeps them exclusive OF EACH OTHER (two backups in one
#               second would otherwise race on the same `brain-<stamp>.db`
#               name). THE EXCLUSION IS LANE-LOCAL, NOT GLOBAL: a restore excludes
#               only other mutate-lane work. Exclusion against the background
#               rebuild is NOT done here (SEC-GATECOMMIT-9.13.0-P1-001). Since
#               AMD10-102a2 `/indexing/rebuild` is a JobManager job, and the
#               STORE GATE (`store_gate.py`) refuses the overlapping pairs in
#               both directions: the derived JOB hold against
#               the COPY hold (backup create, Forget, the reset scopes) and the
#               REPLACE hold (the restore swap, compact, key and high-water
#               repair), with `index.lock` on disk as the second line. The earlier
#               one-directional label guard (`/indexing/rebuild` refusing while a
#               mutate-lane copy was in flight) is gone: it held only because the
#               rebuild used to block the loop. Forget's retry backup
#               (`forget._ensure_fresh_backup`) still runs on the FORGET lane
#               OUTSIDE this permit, so it can overlap a create/restore/export
#               (Maki AMD10-115 finding 4; pre-existing, not a regression).
#   scan        limit 1. `/indexing/dry-run`: a full `discover()` walk
#               (11-14 s measured for the same walk under `/freshness`).
#   diagnostics limit 2. doctor / dedup / integrity: full-table scans.
#   posture     limit 1. `/diagnostics/posture` only: the `manage-bde`
#               subprocess (up to 8 s). Its own lane so a slow probe never
#               delays a scan and a scan backlog never delays it
#               (ISS-POSTURELANE-9.13.0-001; the Vault panel fires all four
#               reports at once).
#
# MUTATE RULES (SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001 semantics, kept):
#   * a mutate is keyed `(label, uuid4)`: never coalesced with another caller,
#     never replayed for a joiner;
#   * a caller that times out or is cancelled while its call is still QUEUED
#     leaves no run behind (no outer `asyncio.shield`);
#   * a call that had already STARTED runs to completion exactly once, and the
#     `cortex_degraded` detail says so ("may still complete", and to check the
#     backup list before retrying).
#
# TIMEOUTS are disclosed judgment calls, not measurements: each of these calls
# was UNBOUNDED before (it ran on the loop). `scan` reuses the freshness
# ceiling (3x the 14.4 s measured for the same walk). `diagnostics` and
# `posture` are 2x the store-resolution ceiling. `mutate` is deliberately
# generous (a ~613 MB copy plus an integrity check) so a slow-but-healthy backup
# or restore is not reported as failed.
#
# WHAT A CEILING DOES AND DOES NOT DO (correction, AMD10-115 round 1; the first
# version of this comment claimed the opposite): the ceiling bounds the CALLER's
# wait. It does NOT release a hung worker: a permit is returned only when the
# worker itself returns (see `SingleFlight.run`'s done-callback), so a truly
# hung call holds its permit and its pool thread until the process restarts.
# What the code does about that is DETECT it: `SingleFlight.stuck_age()` /
# `run_bounded()` fail a new caller at once ("a previous <what> has been running
# for N s and appears stuck") when it would JOIN an in-flight call already older
# than the ceiling, or when no permit is free and every permit holder it would
# wait behind is older than the ceiling, instead of making it wait a further full
# ceiling. A holder is stuck only past the LARGER of the ceiling it was STARTED with
# (`run(..., ceiling=)`, AMD10-152) and the arriving caller's: a short-ceiling caller
# (Gate 4) is not refused behind a healthy long-ceiling restore, and a started call
# whose own caller already timed out is still waited for, not refused.
# Detection, not recovery: nothing is cancelled. The real values of the
# ceilings are sized by Maki's M4/M6 (ISS-OFFLOADCEILINGS-9.13.0-001); they are
# instance attributes (`BlockingOffload.default_timeouts`) so a test or a
# follow-up can change them without touching a route.
# ---------------------------------------------------------------------------

LANE_MUTATE = "mutate"
LANE_SCAN = "scan"
LANE_DIAGNOSTICS = "diagnostics"
LANE_POSTURE = "posture"

MUTATE_LANE_LIMIT = 1
SCAN_LANE_LIMIT = 1
DIAGNOSTICS_LANE_LIMIT = 2
POSTURE_LANE_LIMIT = 1

# The mutate labels of the routes that copy brain.db (they name the single-flight key and the gate hold;
# they no longer feed any guard of `/indexing/rebuild`, see the lane note above).
RESTORE_MUTATE_LABEL = "backup-restore"
BACKUP_CREATE_MUTATE_LABEL = "backup-create"
GATE4_BACKUP_STATUS_MUTATE_LABEL = "gate4-backup-status"

BLOCKING_LANES_TOTAL_LIMIT = (
    MUTATE_LANE_LIMIT + SCAN_LANE_LIMIT + DIAGNOSTICS_LANE_LIMIT + POSTURE_LANE_LIMIT
)

_MUTATE_LANE_TIMEOUT_SECONDS = 300.0
_SCAN_LANE_TIMEOUT_SECONDS = 45.0
_DIAGNOSTICS_LANE_TIMEOUT_SECONDS = 60.0


class BlockingOffload:
    """The per-app lane registry stored at `app.state.offload`. One instance
    per app (never shared). Each lane is a public attribute holding its own
    `SingleFlight` so introspection (and `tests/cortex_ui/
    test_executor_isolation.py`'s pool-width derivation) sees every permit."""

    def __init__(self, executor: Executor) -> None:
        self.mutate = SingleFlight(limit=MUTATE_LANE_LIMIT, executor=executor)
        self.scan = SingleFlight(limit=SCAN_LANE_LIMIT, executor=executor)
        self.diagnostics = SingleFlight(limit=DIAGNOSTICS_LANE_LIMIT, executor=executor)
        self.posture = SingleFlight(limit=POSTURE_LANE_LIMIT, executor=executor)
        self.default_timeouts: "dict[str, float]" = {
            LANE_MUTATE: _MUTATE_LANE_TIMEOUT_SECONDS,
            LANE_SCAN: _SCAN_LANE_TIMEOUT_SECONDS,
            LANE_DIAGNOSTICS: _DIAGNOSTICS_LANE_TIMEOUT_SECONDS,
            LANE_POSTURE: _DIAGNOSTICS_LANE_TIMEOUT_SECONDS,
        }

    def lane(self, name: str) -> SingleFlight:
        if name not in self.default_timeouts:
            raise KeyError(f"unknown blocking lane: {name!r}")
        return getattr(self, name)

    def mutate_in_flight(self, label: Hashable) -> bool:
        """True when a `mutate=True` call labelled `label` has STARTED its
        worker on the mutate lane and that worker has not returned yet.

        Read on the event-loop thread. The lane records a call in flight on the
        loop in the same turn it submits the worker, and drops it when the
        worker's future completes, so a caller that already timed out does NOT
        clear it (the copy is still running) and a caller checking it with no
        `await` before acting sees a state nothing can change under it. A call
        still QUEUED behind the single permit is deliberately not counted: it has
        not touched anything yet. Mutate keys are `(label, uuid)` (see
        `offload_blocking`). No production code calls this since AMD10-102a2
        removed the rebuild's label guard; it is kept as a small lane probe."""
        return any(
            isinstance(key, tuple) and len(key) == 2 and key[0] == label
            for key in self.mutate.in_flight_keys()
        )


async def run_bounded(
    singleflight: SingleFlight,
    key: Hashable,
    fn: "Callable[[], Any]",
    *,
    timeout: float,
    what: str,
    started_may_complete: bool = False,
    detect_stuck: bool = True,
) -> Any:
    """Runs `fn` through `singleflight` under a bounded wait. No outer
    `asyncio.shield` (see `SingleFlight.run`): a caller that times out while
    still queued leaves no run behind, and a STARTED call keeps running for
    any other joiner. A timeout raises `cortex_degraded`; with
    `started_may_complete` the detail says a started operation may still
    finish and to check the backup list before retrying, so it never implies a
    write did not happen. Anything `fn` raises propagates unchanged.

    `detect_stuck` (ISS-STUCKLANEFASTFAIL-9.13.0-001): before waiting, ask the
    lane whether the call this caller would wait behind is already older than
    `timeout` (`SingleFlight.stuck_age`); if so fail at once with
    "a previous <what> has been running for N s and appears stuck" rather than
    waiting another full ceiling. The hung worker is NOT released or cancelled."""
    if detect_stuck:
        age = singleflight.stuck_age(key, timeout)
        if age is not None:
            raise CortexUIError(
                ErrorCode.CORTEX_DEGRADED,
                detail=f"a previous {what} has been running for {age:.0f}s and appears stuck",
            )
    try:
        return await asyncio.wait_for(singleflight.run(key, fn, ceiling=timeout), timeout=timeout)
    except asyncio.TimeoutError:
        detail = f"{what} exceeded the {timeout}s bounded wait"
        if started_may_complete:
            detail += (
                "; an operation that had already started may still complete -- "
                "check the backup list (or the export location) before retrying"
            )
        raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=detail) from None


async def offload_blocking(
    request: Any,
    lane: str,
    key: Hashable,
    fn: "Callable[[], Any]",
    *,
    what: str,
    timeout: "float | None" = None,
    mutate: bool = False,
) -> Any:
    """Runs the blocking `fn` on the app's slow pool, off the event loop.

    `lane` picks the `SingleFlight` (`LANE_MUTATE`/`LANE_SCAN`/
    `LANE_DIAGNOSTICS`); `timeout=None` uses the lane default. READ calls pass
    a `key` built from their parameters, so identical concurrent calls share
    one run. A `mutate=True` call is keyed `(key, uuid4)` and is never
    coalesced. Call this only AFTER `authorize()` (Gate 0), and keep any
    `LazyResolvedResource.resolve()` that other loop-side callers also use on
    the loop (the closure should only do the blocking work)."""
    offload: BlockingOffload = request.app.state.offload
    singleflight = offload.lane(lane)
    if timeout is None:
        timeout = offload.default_timeouts[lane]
    if mutate:
        key = (key, uuid.uuid4().hex)
    return await run_bounded(
        singleflight, key, fn, timeout=timeout, what=what, started_may_complete=mutate
    )
