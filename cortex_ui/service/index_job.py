"""cortex_ui.service.index_job -- the moving parts of the Cortex UI's BACKGROUND REBUILD JOB (AMD10-102a2,
ISS-CORTEXINDEXBLOCKSUI-9.13.0-001, SEC-GATECOMMIT-9.13.0-P1-001 / -P3-012).

`POST /api/v1/indexing/rebuild` used to run `cortex.ingest.index` synchronously on the event-loop thread, so a
rebuild froze every request the service served for its whole length (health included: the UI showed "Cortex
unavailable"). It is now a `JobManager` job (its own daemon thread). This module holds what that job needs and
the routes should not carry:

  * `IndexJobStatus`  -- a small thread-safe status object the job thread writes and the routes and `/health`
                         read. It is the only thing `/health` consults while a job runs, so health opens NO store.
  * `JobWindowHook`   -- the `cortex.ingest` window hook the job passes: progress, cancel, `index.lock` heartbeat
                         and ownership check, and the COMPOSITION SLOT AMD10-124's pressure control plugs into.
  * `run_rebuild_job` -- the job's `run`: take `index.lock`, run the engine with the hook, turn the engine's
                         report into the JobManager outcome (CANCELLED never COMPLETED), release the grant.
  * `job_record_to_dict`, `make_index_job_shutdown_handler`.

Design authority: `.protocol-state/pending-appends/2026-10-10-yuuji-AMD10-102-phase0-design.md` section 2 and
`...-phase0-revision1.md` (R6 to R9, R13; Megumi change 16).

MESSAGES ARE FIXED STRINGS AND NUMBERS (Megumi change 16). `progress_message`, every field of the status detail and
`last_refusal` come from `FIXED_MESSAGES` or from integers and floats the engine reported. An exception's text and a
path (which can carry the user name and the data directory) never reach the browser through here.

WHAT THIS MODULE DOES NOT DO (so AMD10-124 and AMD10-126 find a hook point, not a surprise). Corrected 2026-11-11
(ISS-INDEXJOBDOCSTALE-9.13.0-P3-001): this text first said "No pressure controller" and "No capacity lease"; commit
9b54c14f (AMD10-147) added both, so the two points below now describe how they plug in, not an absence:
  * The pressure controller is NOT built or owned by this module. `JobWindowHook(pressure=...)` calls the slot's callable
    with each `WindowInfo` and returns its `WindowDecision` (or lets its `IndexInterrupted("pressure")` through);
    `run_rebuild_job` fills the slot per job from `pressure_factory(hook)` (the production factory lives in
    `cortex_ui/service/api/indexing.py`, the controller in `index_pressure.py`). While it pauses it must keep
    `index.lock` alive (the production controller calls `hook.pulse` once per step, at most 1 s apart), or another
    process will reap a live `index.lock`.
  * The host capacity lease is NOT acquired here either: admission hands the job a grant, `consume_grant` makes the job its
    owner at job start, and `release_grant(grant)` is called exactly once, in a `finally`, after the lock is released
    (the production release frees the lease; the module-level default is a no-op). Admission stays at JOB START only
    (never in the window loop), and the shared Embedder is never released or rebuilt by a job (Maki R13).
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from cortex import index_lock as _il
from cortex.ingest import IndexInterrupted, WindowDecision, WindowInfo
from cortex_ui.service.api import is_database_locked_error, map_cortex_exception_to_error_code
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.jobs import TERMINAL_JOB_STATES, JobCancelled, JobRecord
from cortex_ui.service.store_gate import held_index_lock

_log = logging.getLogger(__name__)

__all__ = [
    "FIXED_MESSAGES",
    "INDEX_JOB_KIND",
    "INDEX_JOB_SHUTDOWN_WAIT_S",
    "IndexJobStatus",
    "JobWindowHook",
    "job_record_to_dict",
    "make_index_job_shutdown_handler",
    "run_rebuild_job",
    "summarize_report",
]

INDEX_JOB_KIND = "index"  # the JobManager kind (`events.JOB_KINDS` carries it, so terminal states reach SSE)

# R9: the shutdown handler waits at most this long for a job to leave its window, then proceeds. A judgment value.
INDEX_JOB_SHUTDOWN_WAIT_S = 15.0

FIXED_MESSAGES = {
    "starting": "Starting the rebuild",
    "discovering": "Looking for files to index",
    "waiting_for_store": "Waiting for the store to be free",
    "finalizing": "Finishing up",
    "done": "Rebuild complete",
    "cancelled": "Cancelled. Files already indexed are kept.",
    "pressure": "Stopped because the machine is too busy. Files already indexed are kept.",
    "lock_lost": "Stopped because another operation took over the index lock. Files already indexed are kept.",
    "lock_held": "Another operation is using the index. Try again when it finishes.",
    "store_busy": "The store stayed busy. Windows already indexed are kept; run the rebuild again to resume.",
    "failed": "The rebuild failed. Files already indexed are kept; run the rebuild again to resume.",
}

_PHASE_NAMES = {
    "discover": "discovering",
    "window": "indexing",
    "waiting_for_store": "waiting_for_store",
    "finalize": "finalizing",
    # AMD10-147: not an ingest phase. The pressure controller reports "paused" through `on_state`; the frontend already
    # knows this phase word (rebuildJobTypes.ts) and its message whitelist is unchanged (no new FIXED_MESSAGES key).
    "paused": "paused",
}

#: ISS-JOBSTOPREASON-9.13.0-001: WHY a rebuild stopped, as a closed enum of fixed words. Anything else is recorded as
#: None: no exception text, no path and no free text can ever reach the browser through this field.
STOP_REASONS = frozenset(
    {"cancelled", "shutdown", "pressure", "pressure_unmeasurable", "lock_lost", "lease_lost"}
)

#: AMD10-163 (ISS-PRESSUREPAUSELOWRAM-9.13.0-P2-001): the closed words `detail.pressure` and `detail.stop_cause` may carry.
#: The controller sends them; anything else is dropped, so no free text can reach the browser through these fields.
PRESSURE_LEVELS = frozenset({"normal", "downshift", "paused"})
PRESSURE_REASONS = ("memory", "cpu", "unmeasurable")  # also the order they are reported in
STOP_CAUSES = frozenset({"critical_memory", "pause_limit", "unmeasurable"})
# The controller's own level word -> the public one. "critical" is deliberately absent: it ends the run, so the last
# shown level stays and `stop_cause` carries the stop.
_MAX_DISPLAY_GB = 1_000_000.0  # upper clamp for the RAM numbers shown in `detail.pressure` (display only)
_PRESSURE_LEVEL_WORDS = {"normal": "normal", "downshift": "downshift", "pause": "paused", "unmeasurable": "paused"}

# The existing FIXED_MESSAGES key each stop reason uses (a new key would trip the frontend's message whitelist).
_STOP_MESSAGE_KEY = {"pressure": "pressure", "pressure_unmeasurable": "pressure", "lock_lost": "lock_lost"}
# The refusal code `last_refusal` carries for a pressure stop (numbers come from the controller's last reading).
_PRESSURE_STOP_CODE = {"pressure": "PRESSURE_STOP", "pressure_unmeasurable": "PRESSURE_UNMEASURABLE"}


def _utc_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _number(value: Any) -> "int | float | None":
    """A finite int or float, else None. Keeps free text and non-finite values out of the status."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


# ---------------------------------------------------------------------------
# The status object
# ---------------------------------------------------------------------------


class IndexJobStatus:
    """What the rest of the service may know about the rebuild job without touching the store.

    `active` follows `active_probe` when one is bound (the app binds `JobManager.has_active_job("index")`, the
    authority: a job cancelled before its thread started still ends non-active), else "begun and not finished".
    Written by the job thread and the routes, read by routes and `/health`; one lock, no I/O inside it."""

    def __init__(
        self,
        *,
        active_probe: "Optional[Callable[[], bool]]" = None,
        clock: "Callable[[], float]" = time.monotonic,
        wall: "Callable[[], datetime]" = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._lock = threading.Lock()
        self._probe = active_probe
        self._clock = clock
        self._wall = wall
        self._job_id: "Optional[str]" = None
        self._begun = False
        self._finished = False
        self._outcome: "Optional[str]" = None
        self._phase = "idle"
        self._files_scanned = 0
        self._files_done = 0
        self._chunks = 0
        self._batch: "Optional[int]" = None
        self._started_wall: "Optional[str]" = None
        self._started_at: "Optional[float]" = None
        self._last_beat: "Optional[float]" = None
        self._last_activity: "Optional[float]" = None
        self._grant: "Optional[dict]" = None
        self._thread_cap: "Optional[int]" = None
        self._cancelling = False
        self._shutting_down = False
        self._refusal: "Optional[dict]" = None
        self._stop_reason: "Optional[str]" = None
        self._stop_cause: "Optional[str]" = None
        self._stale_refs_pending: "Optional[int]" = None
        self._pressure: "Optional[dict]" = None

    def bind_active_probe(self, probe: "Callable[[], bool]") -> None:
        self._probe = probe

    @property
    def active(self) -> bool:
        probe = self._probe
        if probe is not None:
            try:
                return bool(probe())
            except Exception:  # noqa: BLE001 - fail toward "a job may be running": health then opens no store
                return True
        with self._lock:
            return self._begun and not self._finished

    @property
    def job_id(self) -> "Optional[str]":
        with self._lock:
            return self._job_id

    # -- writers ---------------------------------------------------------

    def begin(self, job_id: str, grant: Any = None) -> None:
        now = self._clock()
        with self._lock:
            self._job_id = job_id
            self._begun = True
            self._finished = False
            self._outcome = None
            self._phase = "starting"
            self._files_scanned = self._files_done = self._chunks = 0
            self._batch = None
            self._started_wall = _utc_iso(self._wall())
            self._started_at = now
            self._last_beat = now
            self._last_activity = now
            self._cancelling = False
            self._shutting_down = False
            self._refusal = None  # a refusal explains a failed START; a job that started supersedes it
            self._stop_reason = None
            self._stop_cause = None
            self._stale_refs_pending = None
            self._pressure = None
            self._grant = None
            self._thread_cap = None
            if grant is not None:
                cap = _number(getattr(grant, "thread_cap", None))
                self._thread_cap = int(cap) if cap is not None else None
                self._grant = {
                    "profile": str(getattr(grant, "profile", "")) or None,
                    "cap": self._thread_cap,
                    "cap_source": str(getattr(grant, "cap_source", "")) or None,
                    "waited_s": _number(getattr(grant, "waited_s", None)),
                }

    def register_job(self, job_id: str) -> None:
        """Called by the route right after the job record exists (before its thread necessarily ran) so a
        status poll in that gap names the job. `begin` replaces it with the full detail."""
        with self._lock:
            if self._job_id == job_id:
                return  # the job thread already began (or even finished) this job: never rewind its state
            self._job_id = job_id
            self._begun = False
            self._finished = False
            self._outcome = None
            self._phase = "starting"
            self._files_scanned = self._files_done = self._chunks = 0
            self._batch = None
            self._started_wall = None
            self._started_at = None
            self._last_beat = self._last_activity = None
            self._cancelling = False
            self._shutting_down = False
            self._stop_reason = None
            self._stop_cause = None
            self._stale_refs_pending = None
            self._pressure = None
            self._grant = None
            self._thread_cap = None

    def update_window(self, info: WindowInfo) -> None:
        now = self._clock()
        with self._lock:
            self._phase = _PHASE_NAMES.get(str(info.phase), "indexing")
            self._files_scanned = int(_number(info.files_scanned) or 0)
            self._files_done = int(_number(info.files_done) or 0)
            self._chunks = int(_number(info.chunks_upserted) or 0)
            batch = _number(info.batch_size)
            self._batch = int(batch) if batch is not None else None
            self._last_activity = now

    def beat(self) -> None:
        now = self._clock()
        with self._lock:
            self._last_beat = now
            self._last_activity = now

    def set_cancelling(self) -> None:
        with self._lock:
            self._cancelling = True

    def set_shutting_down(self) -> None:
        """The service is exiting: a cancel that arrives now is a SHUTDOWN stop (Maki 102a2 finding 5). The window
        hook then raises `IndexInterrupted("shutdown")`, which the engine answers by skipping its stop-time stale-ref
        prune (up to 30 s) because the shutdown wait is only 15 s."""
        with self._lock:
            self._shutting_down = True

    @property
    def shutting_down(self) -> bool:
        with self._lock:
            return self._shutting_down

    def set_paused(self, paused: bool) -> None:
        """The pressure controller's pause, as a phase word: "paused" while it blocks, "indexing" when it resumes."""
        with self._lock:
            if self._finished:
                return
            self._phase = "paused" if paused else "indexing"
            self._last_activity = self._clock()

    def set_pressure_view(self, payload: Any) -> None:
        """What the pressure controller last reported, as `detail.pressure` (additive; AMD10-163). Closed words and
        numbers only. The level, the reasons and the pause floor are the CONTROLLER's own values: nothing here
        computes a threshold. A payload with an unknown level changes nothing; a "critical" one keeps the last shown
        level (the stop is carried by `set_stop`'s cause). Numbers are rounded for display only."""
        if not isinstance(payload, dict):
            return
        word = payload.get("level")
        if not isinstance(word, str) or word == "critical" or word not in _PRESSURE_LEVEL_WORDS:
            return
        raw_reasons = payload.get("reasons")
        given = set(r for r in raw_reasons if isinstance(r, str)) if isinstance(raw_reasons, (list, tuple)) else set()
        reasons = [r for r in PRESSURE_REASONS if r in given]

        def _rounded(key: str, places: int, high: float) -> "Optional[float]":
            # display only: finite, then clamped into 0..high (a wild controller value never reaches the browser as is)
            number = _number(payload.get(key))
            return round(min(max(float(number), 0.0), high), places) if number is not None else None

        view = {
            "level": _PRESSURE_LEVEL_WORDS[word],
            "reasons": reasons,
            "free_ram_gb": _rounded("free_ram_gb", 2, _MAX_DISPLAY_GB),
            "pause_floor_gb": _rounded("pause_floor_gb", 2, _MAX_DISPLAY_GB),
            "cpu_percent": _rounded("cpu_percent", 1, 100.0),
            "max_cpu_percent": _rounded("max_cpu_percent", 1, 100.0),
        }
        with self._lock:
            if self._finished:
                return
            self._pressure = view

    def set_stop(self, reason: Any, stale_refs_pending: Any = None, stop_cause: Any = None) -> None:
        """WHY the run stopped (ISS-JOBSTOPREASON-9.13.0-001): a reason from the closed enum `STOP_REASONS`, else None,
        and the number of flushed sources whose stale refs were NOT pruned (a non-negative int, else None). Fixed words
        and one integer only: never an exception text, never a path."""
        clean_reason = reason if isinstance(reason, str) and reason in STOP_REASONS else None
        clean_pending = (
            stale_refs_pending
            if isinstance(stale_refs_pending, int) and not isinstance(stale_refs_pending, bool) and stale_refs_pending >= 0
            else None
        )
        clean_cause = stop_cause if isinstance(stop_cause, str) and stop_cause in STOP_CAUSES else None
        with self._lock:
            self._stop_reason = clean_reason
            self._stop_cause = clean_cause
            self._stale_refs_pending = clean_pending

    def finish(self, outcome: str) -> None:
        with self._lock:
            self._finished = True
            self._outcome = str(outcome)
            self._phase = "finished"
            self._pressure = None  # nothing is "currently" paused once the job is over

    def set_refusal(self, reason_codes: "list | tuple", gate: "Optional[dict]") -> None:
        """Keeps the numbers of the latest refusal (replaced each time). Free text from the gate is NOT forwarded."""
        gate = gate or {}
        codes = [str(c) for c in list(reason_codes)[:8] if str(c).replace("_", "").isalnum()]
        with self._lock:
            self._refusal = {
                "at": _utc_iso(self._wall()),
                "reason_codes": codes,
                "cpu_percent": _number(gate.get("cpu_percent")),
                "max_cpu_percent": _number(gate.get("max_cpu_percent")),
                "free_ram_gb": _number(gate.get("free_ram_gb")),
                "min_free_ram_gb": _number(gate.get("min_free_ram_gb")),
            }

    # -- readers ---------------------------------------------------------

    def last_refusal(self) -> "Optional[dict]":
        with self._lock:
            return dict(self._refusal) if self._refusal is not None else None

    def snapshot(self) -> "Optional[dict]":
        """The `detail` block of `GET /indexing/job`: None when no job ever ran in this process."""
        now = self._clock()
        with self._lock:
            if self._job_id is None and not self._begun:
                return None
            latest = max([t for t in (self._last_beat, self._last_activity) if t is not None], default=None)
            return {
                "phase": self._phase,
                "files_scanned": self._files_scanned,
                "files_done": self._files_done,
                "chunks_upserted": self._chunks,
                "started_at": self._started_wall,
                "heartbeat_age_s": round(now - latest, 3) if latest is not None else None,
                "thread_cap": self._thread_cap,
                "grant": dict(self._grant) if self._grant is not None else None,
                "effective_batch_size": self._batch,
                "cancelling": self._cancelling,
                "outcome": self._outcome,
                "stop_reason": self._stop_reason,
                "stale_refs_pending": self._stale_refs_pending,
                # AMD10-163, additive: an older client that ignores them is unaffected
                "pressure": dict(self._pressure, reasons=list(self._pressure["reasons"])) if self._pressure is not None else None,
                "stop_cause": self._stop_cause,
            }

    def health_block(self) -> dict:
        """The `indexing` block `/health` returns while a job runs: numbers and fixed words only."""
        active = self.active  # takes the lock itself, so read it before taking it here
        now = self._clock()
        with self._lock:
            elapsed = round(now - self._started_at, 3) if self._started_at is not None else 0.0
            return {
                "active": active,
                "phase": self._phase,
                "files_scanned": self._files_scanned,
                "files_done": self._files_done,
                "chunks_upserted": self._chunks,
                "elapsed_s": elapsed,
                "cancelling": self._cancelling,
            }


# ---------------------------------------------------------------------------
# The window hook
# ---------------------------------------------------------------------------


class JobWindowHook:
    """The `window_hook` the job hands to `cortex.ingest.index` (call sites: discover, every window, the
    back-off wait, finalize). Runs on the job thread. Per call it: records the counts, honours a cancel request,
    keeps `index.lock` alive and owned, reports progress, and consults the pressure slot.

    Cadence (Maki R8; checked by fake clock): progress at most once per 500 ms, the lock token re-read at most once
    per second, the lock mtime refreshed at most once per 5 s. The lock's own background thread (60 s) is the
    ceiling for a window that never returns to the hook; `HEARTBEAT_HARD_MAX_S` documents it.
    The hook itself does no store work and takes no gate lock."""

    PROGRESS_INTERVAL_S = 0.5
    LOCK_CHECK_INTERVAL_S = 1.0
    HEARTBEAT_INTERVAL_S = 5.0
    HEARTBEAT_HARD_MAX_S = 60.0

    def __init__(
        self,
        ctx: Any,
        status: IndexJobStatus,
        lock_handle: Any,
        *,
        clock: "Callable[[], float]" = time.monotonic,
        pressure: "Optional[Callable[[WindowInfo], Optional[WindowDecision]]]" = None,
        lease_check: "Optional[Callable[[], bool]]" = None,
    ) -> None:
        self._ctx = ctx
        self._status = status
        self._handle = lock_handle
        self._clock = clock
        self._pressure = pressure
        # AMD10-147: what a per-job pressure controller is built from (see `build_pressure_inputs`): the lease check
        # (True while the admission grant's lease is held), and the last numbers the controller reported.
        self.lease_check: "Callable[[], bool]" = lease_check if lease_check is not None else (lambda: True)
        self.last_pressure_payload: dict = {}
        now = clock()
        self._last_beat = now
        self._last_check: "Optional[float]" = None  # the first call reads the token at once
        self._last_progress: "Optional[float]" = None

    def heartbeat(self) -> None:
        """Refreshes `index.lock` (and checks the token) and the status."""
        self._beat(self._clock())

    # -- what a per-job pressure controller needs from the job (AMD10-147) -----------------------------------------

    def set_pressure(self, pressure: "Optional[Callable[[WindowInfo], Optional[WindowDecision]]]") -> None:
        """Installs the controller built for THIS job (it needs this hook's `pulse`, so it cannot exist before it)."""
        self._pressure = pressure

    @property
    def cancel_requested(self) -> bool:
        return bool(self._ctx.cancel_requested)

    def pulse(self) -> None:
        """Called by the pressure controller once per pause or gap step, where a window call would have been: it keeps
        the lock token read, the lock mtime and the status heartbeat on the SAME throttled cadence a window call uses
        (token re-read at most once a second, mtime at most every 5 s), and raises `IndexInterrupted("lock_lost")` if
        the lock was taken over. A pause therefore never lets `index.lock` go stale."""
        now = self._clock()
        self._keep_lock_alive(now)
        self._status.beat()

    def on_pressure_state(self, state: str) -> None:
        """The controller's `on_state`: "paused" shows the phase word "paused", "normal" returns it to "indexing"."""
        self._status.set_paused(state == "paused")

    def payload_sink(self, payload: dict) -> None:
        """The controller's `payload_sink`: keeps its last reading (numbers and fixed words only) for a stop."""
        clean = {
            str(k): v
            for k, v in dict(payload).items()
            if isinstance(v, str) or _number(v) is not None or v is None
        }
        self.last_pressure_payload = clean
        self._status.set_pressure_view(payload)  # closed words and numbers only; see `set_pressure_view`

    def _lost(self, exc: BaseException) -> IndexInterrupted:
        return IndexInterrupted("lock_lost", str(exc))

    def _beat(self, now: float) -> None:
        try:
            self._handle.heartbeat()
        except _il.LockLost as exc:
            raise self._lost(exc) from None
        self._status.beat()
        self._last_beat = now
        self._last_check = now

    def _check(self, now: float) -> None:
        try:
            self._handle.check()
        except _il.LockLost as exc:
            raise self._lost(exc) from None
        self._last_check = now

    def _progress(self, info: WindowInfo, now: float) -> None:
        if self._last_progress is not None and now - self._last_progress < self.PROGRESS_INTERVAL_S:
            return
        self._last_progress = now
        scanned = int(_number(info.files_scanned) or 0)
        done = int(_number(info.files_done) or 0)
        fraction = min(max(done / scanned, 0.0), 1.0) if scanned > 0 else None
        phase = str(info.phase)
        if phase == "window" and scanned > 0:
            message = f"Indexing: {done} of {scanned} files"
        else:
            message = FIXED_MESSAGES.get(_PHASE_NAMES.get(phase, ""), FIXED_MESSAGES["starting"])
        self._ctx.report_progress(fraction, message)

    def _keep_lock_alive(self, now: float) -> None:
        if now - self._last_beat >= self.HEARTBEAT_INTERVAL_S:
            self._beat(now)
        elif self._last_check is None or now - self._last_check >= self.LOCK_CHECK_INTERVAL_S:
            self._check(now)

    def __call__(self, info: WindowInfo) -> "Optional[WindowDecision]":
        self._status.update_window(info)
        if self._ctx.cancel_requested:
            self._status.set_cancelling()
            if self._status.shutting_down:
                raise IndexInterrupted("shutdown")
            # A cancelled run can still prune references, so do not reuse a
            # throttled ownership check from an earlier window.
            self._check(self._clock())
            raise IndexInterrupted("cancelled")
        now = self._clock()
        self._keep_lock_alive(now)
        self._progress(info, now)
        # AMD10-147: the controller sees only "discover" (it primes) and "window" (it acts). Its other phases are
        # forwarded nowhere: it would ignore them, and a call per back-off step is cost for no decision.
        if self._pressure is not None and str(info.phase) in ("discover", "window"):
            return self._pressure(info)
        return None


# ---------------------------------------------------------------------------
# The run wrapper
# ---------------------------------------------------------------------------


def summarize_report(report: dict) -> dict:
    """The job's `result_summary`: counts only. The ingest report's `archive_recent` lists hold repository paths, so
    they become two counts; every other non-number is dropped."""
    out: dict = {}
    for key, value in report.items():
        if isinstance(value, bool) or isinstance(value, int):
            out[key] = value
    archive = report.get("archive_recent")
    if isinstance(archive, dict):
        out["archive_recent_promoted"] = len(archive.get("promoted") or [])
        out["archive_recent_demoted"] = len(archive.get("demoted") or [])
    return out


def _stop_cause(reason: str, last_payload: dict) -> "Optional[str]":
    """WHY a pressure stop happened (AMD10-163): "pressure" covers both the critical-memory stop and the pause ceiling,
    and the controller's last payload tells them apart (it emits level "critical" immediately before it raises)."""
    if reason == "pressure_unmeasurable":
        return "unmeasurable"
    if reason == "pressure":
        level = last_payload.get("level")
        if level == "critical":
            return "critical_memory"
        # the pause ceiling ends a run that was last reported paused; with no such report the cause is unknown (None)
        return "pause_limit" if level == "pause" else None
    return None


_CLASS_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")  # used with fullmatch: `$` would accept a trailing newline
_ERROR_CODE_VALUES = frozenset(code.value for code in ErrorCode)


def _log_failed_job(reason: "Optional[str]", code: "Optional[Any]", exc: "Optional[BaseException]") -> None:
    """ISS-REBUILDJOBFAILFIREFOX-9.13.0-001: ONE warning line for a rebuild job that ended FAILED, so a failure that reaches
    the browser as the generic "did not finish" copy can still be explained from the service log. Fixed vocabulary only:
    the stop reason (closed set `STOP_REASONS`), the error code (closed set `ErrorCode`) and the exception CLASS NAME (a
    plain identifier, else `other`). Never an exception message, a path, a job id or any request value. Never raises:
    a failing log call must not change the job's outcome."""
    try:
        reason_token = "none" if reason is None else (reason if reason in STOP_REASONS else "other")
        code_value = getattr(code, "value", code)
        code_token = "none" if code_value is None else (code_value if code_value in _ERROR_CODE_VALUES else "other")
        if exc is None:
            exc_token = "none"
        else:
            name = type(exc).__name__
            exc_token = name if _CLASS_NAME_RE.fullmatch(name) else "other"
        _log.warning("index job: failed state=failed reason=%s code=%s exc=%s", reason_token, code_token, exc_token)
    except Exception:  # noqa: BLE001 - logging is best effort by definition
        pass


def _safe_release(release_grant: "Optional[Callable[[Any], None]]", grant: Any) -> None:
    if release_grant is None:
        return
    try:
        release_grant(grant)
    except Exception as exc:  # noqa: BLE001 - a failing lease release must never mask the job's outcome
        _log.warning("index job: release_grant failed (%s); ignored", type(exc).__name__)


def run_rebuild_job(
    ctx: Any,
    *,
    status: IndexJobStatus,
    data_dir: Any,
    run_index_fn: "Callable[[Any], Any]",
    build_request: "Callable[[JobWindowHook], Any]",
    grant: Any = None,
    release_grant: "Optional[Callable[[Any], None]]" = None,
    consume_grant: "Optional[Callable[[Any], bool]]" = None,
    pressure: "Optional[Callable[[WindowInfo], Optional[WindowDecision]]]" = None,
    pressure_factory: "Optional[Callable[[JobWindowHook], Callable[[WindowInfo], Optional[WindowDecision]]]]" = None,
    lease_check: "Optional[Callable[[Any], bool]]" = None,
    clock: "Callable[[], float]" = time.monotonic,
) -> dict:
    """The `run(ctx)` of the rebuild job (it runs on the JobManager's own daemon thread).

    Order, which is the design's: begin the status -> `consume_grant(grant)` (AMD10-147: the job now OWNS the grant's
    host capacity lease and the unconsumed-grant watchdog is cancelled; False means the lease is already gone and the job
    fails `cortex_degraded` with stop reason `lease_lost`, running nothing) -> take `index.lock` (kind `rebuild-job`; a
    fresh foreign lock, an in-flight indexer or an unresolved restore marker refuses with `operation_conflict` /
    `cortex_degraded`) -> build THIS job's pressure controller (`pressure_factory(hook)`, else the legacy shared
    `pressure` callable) -> run the engine with the hook -> in a `finally`: the lock is released by its context manager
    first, THEN `release_grant(grant)` (exactly once, on EVERY path, including a `status.begin` that raises: Megumi Item 5),
    THEN the status is finished.

    Outcome mapping (Maki R7): a report with `interrupted` and reason "cancelled" (or "shutdown") raises `JobCancelled`, so the
    record is CANCELLED and never COMPLETED; reason "pressure" or "lock_lost" is a FAILED `cortex_degraded` with a
    fixed message; any other exception maps to the closed taxonomy and never carries its text. The job result of a
    success is counts only (`summarize_report`)."""
    outcome = "failed"
    fail_reason: "Optional[str]" = None  # what the one failure log line carries (ISS-REBUILDJOBFAILFIREFOX-9.13.0-001)
    fail_code: "Optional[Any]" = None
    fail_exc: "Optional[BaseException]" = None
    try:
        status.begin(ctx.job_id, grant)
        if consume_grant is not None:
            try:
                lease_held = bool(consume_grant(grant))
            except Exception:  # noqa: BLE001 - a consume that cannot be answered is a lease that cannot be shown held
                lease_held = False
            if not lease_held:
                fail_reason, fail_code = "lease_lost", ErrorCode.CORTEX_DEGRADED
                status.set_stop("lease_lost", None)
                ctx.report_progress(None, FIXED_MESSAGES["failed"])
                raise CortexUIError(ErrorCode.CORTEX_DEGRADED)
        try:
            with held_index_lock(data_dir, _il.KIND_REBUILD_JOB) as handle:
                hook = JobWindowHook(
                    ctx,
                    status,
                    handle,
                    clock=clock,
                    pressure=None,
                    lease_check=(lambda: bool(lease_check(grant))) if lease_check is not None else None,
                )
                hook.set_pressure(pressure_factory(hook) if pressure_factory is not None else pressure)
                result = run_index_fn(build_request(hook))
        except CortexUIError as exc:
            fail_code, fail_exc = exc.code, exc
            lock_refusal = exc.code in (ErrorCode.OPERATION_CONFLICT, ErrorCode.CORTEX_DEGRADED)
            ctx.report_progress(None, FIXED_MESSAGES["lock_held" if lock_refusal else "failed"])
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to the closed taxonomy, text never forwarded
            fail_exc = exc
            fail_code = map_cortex_exception_to_error_code(exc)
            ctx.report_progress(
                None, FIXED_MESSAGES["store_busy" if is_database_locked_error(exc) else "failed"]
            )
            raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
        report = dict(getattr(result, "report", None) or {})
        if report.get("interrupted"):
            reason = str(report.get("reason") or "")
            fail_reason, fail_code = reason, ErrorCode.CORTEX_DEGRADED
            status.set_stop(reason, report.get("stale_refs_pending"), _stop_cause(reason, hook.last_pressure_payload))
            if reason in ("cancelled", "shutdown"):  # a shutdown stop is the owner-side cancel of a dying service
                outcome = "cancelled"
                ctx.report_progress(None, FIXED_MESSAGES["cancelled"])
                raise JobCancelled()
            if reason in _PRESSURE_STOP_CODE:
                # the controller's last numbers reach the browser through `last_refusal`, as a refusal's do
                status.set_refusal((_PRESSURE_STOP_CODE[reason],), hook.last_pressure_payload)
            ctx.report_progress(None, FIXED_MESSAGES[_STOP_MESSAGE_KEY.get(reason, "failed")])
            raise CortexUIError(ErrorCode.CORTEX_DEGRADED)
        outcome = "completed"
        ctx.report_progress(1.0, FIXED_MESSAGES["done"])
        return summarize_report(report)
    except BaseException as exc:
        # a failure outside the engine call (e.g. `status.begin` raising) still names its class; the wrapper's own
        # CortexUIError / JobCancelled raises are already described by `fail_reason` / `fail_code`.
        if fail_exc is None and not isinstance(exc, (CortexUIError, JobCancelled)):
            fail_exc = exc
        raise
    finally:
        if outcome == "failed":
            _log_failed_job(fail_reason, fail_code, fail_exc)
        _safe_release(release_grant, grant)
        status.finish(outcome)


# ---------------------------------------------------------------------------
# Serialising a record, and the shutdown handler
# ---------------------------------------------------------------------------


def job_record_to_dict(record: JobRecord) -> dict:
    return {
        "job_id": record.job_id,
        "kind": record.kind,
        "state": record.state.value,
        "idempotency_key": record.idempotency_key,
        "cancellable": record.cancellable,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "started_at": record.started_at,
        "completed_at": record.completed_at,
        "progress_fraction": record.progress_fraction,
        "progress_message": record.progress_message,
        "result_summary": record.result_summary,
        "error_code": record.error_code.value if record.error_code is not None else None,
    }


def make_index_job_shutdown_handler(app: Any) -> "Callable[[], Any]":
    """R9: an ASYNC shutdown handler (registered BEFORE `executors.shutdown`). It asks every active index job to
    cancel, then waits for the job thread to leave its window, polling with `asyncio.sleep` so the loop is never
    blocked, for at most `INDEX_JOB_SHUTDOWN_WAIT_S`; then it returns regardless. A thread that does not leave is a
    daemon thread and dies with the process; its `index.lock` goes stale in at most 900 s, the bound a crashed CLI
    index already has."""

    async def _shutdown() -> None:
        jobs = getattr(app.state, "jobs", None)
        if jobs is None or not jobs.has_active_job(INDEX_JOB_KIND):
            return
        # Maki 102a2 finding 5: mark the stop as a SHUTDOWN stop first, so the engine skips its stop-time prune.
        job_status = getattr(getattr(app.state, "indexing", None), "job_status", None)
        if job_status is not None:
            job_status.set_shutting_down()
        for record in jobs.list_jobs():
            if record.kind == INDEX_JOB_KIND and record.state not in TERMINAL_JOB_STATES:
                try:
                    jobs.request_cancel(record.job_id)
                except CortexUIError:
                    pass  # already terminal, or not cancellable: nothing more to ask
        loop = asyncio.get_running_loop()
        deadline = loop.time() + INDEX_JOB_SHUTDOWN_WAIT_S
        while jobs.has_active_job(INDEX_JOB_KIND) and loop.time() < deadline:
            await asyncio.sleep(0.05)

    return _shutdown
