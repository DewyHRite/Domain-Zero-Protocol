"""cortex_ui.service.store_gate -- the store-wide admission gate (AMD10-102a1,
SEC-GATECOMMIT-9.13.0-P1-001 and its sub ids).

WHY THIS EXISTS. Every brain.db user in the Cortex UI service used to be
serialised by accident: the rebuild, restore and backup copy all ran on the
event-loop thread, so none could overlap. The mutate lane (limit 1) excludes
only other mutate-lane work, and the AMD10-115 guard in `indexing.py` is
correct only while the rebuild still blocks the loop. This module replaces
the accident with ONE explicit in-process gate, with modes, a pairwise table,
real tokens and a route manifest that a test keeps complete.

MODES (revision 1 section 4.1; the pairwise table is `_TABLE` below):
  READ        a short read of brain.db. A real token from the end of
              `authorize()` to the response (released by the ASGI wrapper).
  READL       a long read (integrity check, doctor, dedup scan). A READ that a
              restore cannot wait out, and that a running JOB must not be
              starved by. Always counted, never reported "stuck".
  READ_CACHED health, the SSE stream, the job status route. Never takes a token,
              never refused: served from cache while a REPLACE is active.
  WRITE       a short write (remember, cache clear, forget undo, theme install).
  JOB         the rebuild. DERIVED from `JobManager` state (`has_active_job`),
              so there is no token to leak (Megumi 102a1 delta item 6).
  COPY        an exclusive writer: the holder may copy and write; refuses other
              WRITE, JOB and (waits for) COPY; allows READ.
  REPLACE     swaps, deletes or rewrites the file or the whole store.

OUTCOMES. A = allow, R = refuse now (`cortex_degraded`, the detail names the
holder, its label and age; local-diagnostic text), W = wait up to a bound for
holders to drain, inside a worker thread, then refuse. While a COPY or REPLACE
is draining, an INTENT flag makes the requests it is waiting on refuse at once,
so an exclusive cannot starve.

ACQUISITION ORDER (one total order, no deadlock cycle; revision 1 section 4.2):
lane permits, then this gate, then `index.lock`, then SQLite locks. A non-READ
token is acquired INSIDE the worker after the lane permit (`StoreGate.hold`),
never in the coroutine: a queued mutate call whose caller is cancelled never
runs, so a token taken in the coroutine and released in the worker's `finally`
would never be released (SEC-GATECOMMIT-9.13.0-P1-003). The gate has ONE mutex
and does no I/O inside it. LOCK ORDER (Megumi condition 1): gate mutex, then the
`JobManager` lock; the manager never calls into the gate while holding its own.

TOKENS are single use, carry an id, and `release()` is idempotent and thread
safe; a release of any id that is not a current holder is ignored. A missing
token is a hard `raise` (`MissingStoreToken`), never an `assert` (asserts vanish
under `python -O`).

READ TOKEN LIFECYCLE (Megumi 5 / Maki 7, condition 8). The pure ASGI wrapper
`StoreGateMiddleware` (installed INSIDE `HTTPSecurityMiddleware`) owns a mutable
slot on the ASGI `scope`; `authorize()` fills it as its LAST step. The wrapper
releases the token (idempotently) in a `finally` around the whole downstream
call, which covers a client disconnect, a handler exception, a cancelled request
and a mid-stream failure. An ordinary JSON READ releases at the first
`http.response.start` (the handler has returned its response object and never
touches the store again, so a slow client cannot hold a restore hostage); READL
and streaming routes hold to the end. A token that has a WORKER attached
(`SingleFlight.run` attaches the current request's token to the executor call it
submits) is released at the LATER of the release request and the worker's end,
because a worker that outlives a cancelled request would otherwise write to the
old inode on POSIX. A READ token older than `read_stuck_s` (120 s) is reported
"stuck" in refusal text and is no longer counted in REPLACE's drain; READL is
never treated as stuck.

NOT PROVEN HERE. POSIX behaviour of anything below that touches the filesystem
is tracked under ISS-POSIXRUNNER-9.13.0-001; this module itself is pure Python
and platform independent.
"""
from __future__ import annotations

import contextlib
import contextvars
import enum
import threading
import time
import uuid
from typing import Any, Callable, Iterator, Optional

from cortex_ui.service.errors import CortexUIError, ErrorCode

# ---------------------------------------------------------------------------
# Modes, the pairwise table and the judgment-value bounds
# ---------------------------------------------------------------------------


class Mode(str, enum.Enum):
    READ = "read"
    READL = "readl"
    READ_CACHED = "read_cached"
    WRITE = "write"
    JOB = "job"
    COPY = "copy"
    REPLACE = "replace"


READ = Mode.READ
READL = Mode.READL
READ_CACHED = Mode.READ_CACHED
WRITE = Mode.WRITE
JOB = Mode.JOB
COPY = Mode.COPY
REPLACE = Mode.REPLACE

# Judgment values (revision 1 section 4.1; Maki's blackout bars are measurement
# bars, these are only the drain bounds). Instance attributes of the gate so a
# test can shrink them.
READ_DRAIN_SECONDS = 5.0
WRITE_DRAIN_SECONDS = 30.0
COPY_WAIT_SECONDS = 30.0
# Maki 102a1 ruling: 120 s applies to ordinary READ tokens ONLY.
READ_STUCK_SECONDS = 120.0
# A non-READ hold older than this is REPORTED stuck in refusal text and is never
# force released (restart is the remedy). The mutate lane's own ceiling is 300 s.
HOLD_STUCK_REPORT_SECONDS = 600.0

_A = "A"
_R = "R"
_W = "W"
# Wait cells carry the name of the bound attribute they use.
_W_READ = "W:read_drain_s"
_W_WRITE = "W:write_drain_s"
_W_COPY = "W:copy_wait_s"

# Rows are the mode already HELD, columns the mode REQUESTED (revision 1 4.1).
# READ_CACHED is not a held mode (never takes a token).
_TABLE: "dict[tuple[Mode, Mode], str]" = {
    # held READ
    (READ, READ): _A, (READ, READL): _A, (READ, WRITE): _A, (READ, JOB): _A,
    (READ, COPY): _A, (READ, REPLACE): _W_READ,
    # held READL
    (READL, READ): _A, (READL, READL): _A, (READL, WRITE): _A, (READL, JOB): _R,
    (READL, COPY): _A, (READL, REPLACE): _R,
    # held WRITE
    (WRITE, READ): _A, (WRITE, READL): _A, (WRITE, WRITE): _A, (WRITE, JOB): _A,
    (WRITE, COPY): _W_WRITE, (WRITE, REPLACE): _W_WRITE,
    # held JOB (derived from JobManager state)
    (JOB, READ): _A, (JOB, READL): _R, (JOB, WRITE): _A, (JOB, JOB): _R,
    (JOB, COPY): _R, (JOB, REPLACE): _R,
    # held COPY
    (COPY, READ): _A, (COPY, READL): _A, (COPY, WRITE): _R, (COPY, JOB): _R,
    (COPY, COPY): _W_COPY, (COPY, REPLACE): _W_COPY,
    # held REPLACE: refuses everything that takes a token
    (REPLACE, READ): _R, (REPLACE, READL): _R, (REPLACE, WRITE): _R,
    (REPLACE, JOB): _R, (REPLACE, COPY): _R, (REPLACE, REPLACE): _R,
}

# While a request of the KEY mode is draining (its intent), requests of these
# modes are refused at once (revision 1 section 4.1 note 5). READ_CACHED is
# never refused.
_INTENT_REFUSES: "dict[Mode, frozenset[Mode]]" = {
    COPY: frozenset({WRITE, JOB}),
    REPLACE: frozenset({READ, READL, WRITE, JOB, COPY}),
}

_TOKEN_MODES = frozenset({READ, READL, WRITE, COPY, REPLACE})


class MissingStoreToken(RuntimeError):
    """A function that must run under a store-gate hold was called without one
    (or with a token of the wrong mode). A hard `raise`, not an `assert`, so the
    guarantee survives `python -O`."""


class StoreBusy(CortexUIError):
    """The gate refused (or timed out waiting for) a request. A
    `cortex_degraded` carrier whose local-diagnostic `detail` names the holder,
    its label and its age. `holder_mode`, `holder_label` and `holder_age_s`
    are structured copies of the same facts for a caller or test."""

    def __init__(
        self,
        detail: str,
        *,
        holder_mode: "Mode | None" = None,
        holder_label: str = "",
        holder_age_s: "float | None" = None,
        waited_s: float = 0.0,
    ) -> None:
        super().__init__(ErrorCode.CORTEX_DEGRADED, detail)
        self.holder_mode = holder_mode
        self.holder_label = holder_label
        self.holder_age_s = holder_age_s
        self.waited_s = waited_s


# The current request's READ/READL token, for `SingleFlight.run` to attach to
# the executor call it submits (condition 8). Set by `StoreGate.admit_request`.
current_read_token: "contextvars.ContextVar[Optional[Token]]" = contextvars.ContextVar(
    "cortex_ui_store_gate_read_token", default=None
)


class _Waiter:
    __slots__ = ("mode", "label", "waiter_id")

    def __init__(self, mode: Mode, label: str) -> None:
        self.mode = mode
        self.label = label
        self.waiter_id = uuid.uuid4().hex


class Token:
    """One single-use hold. Never construct directly: `StoreGate` mints them."""

    __slots__ = (
        "id", "mode", "label", "acquired_at", "release_on",
        "_gate", "_dropped", "_release_requested", "_workers",
    )

    def __init__(self, gate: "StoreGate", mode: Mode, label: str, now: float, release_on: str) -> None:
        self.id = uuid.uuid4().hex
        self.mode = mode
        self.label = label
        self.acquired_at = now
        self.release_on = release_on
        self._gate = gate
        self._dropped = False
        self._release_requested = False
        self._workers = 0

    @property
    def released(self) -> bool:
        return self._dropped

    def release(self) -> None:
        """Idempotent and thread safe. With a worker attached the hold is
        dropped only when the LAST worker ends (the later of the release request
        and the worker's end)."""
        self._gate._release(self)

    def attach_worker(self) -> "WorkerHold":
        """Marks one executor call as using the store on behalf of this hold.
        Returns a handle whose `done()` (idempotent) ends it. Attaching to a hold
        that is already dropped has no effect."""
        return self._gate._attach_worker(self)

    def __repr__(self) -> str:  # pragma: no cover - debug convenience only
        return f"Token({self.mode.value}, {self.label!r}, id={self.id[:8]})"


class WorkerHold:
    __slots__ = ("_token", "_done", "_noop")

    def __init__(self, token: Token, noop: bool) -> None:
        self._token = token
        self._done = False
        self._noop = noop

    def done(self) -> None:
        if self._noop:
            return
        gate = self._token._gate
        with gate._cond:
            if self._done:
                return
            self._done = True
        gate._worker_done(self._token)


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


class StoreGate:
    """See the module docstring. One per app, at `app.state.store_gate`."""

    def __init__(
        self,
        *,
        clock: "Callable[[], float]" = time.monotonic,
        read_drain_s: float = READ_DRAIN_SECONDS,
        write_drain_s: float = WRITE_DRAIN_SECONDS,
        copy_wait_s: float = COPY_WAIT_SECONDS,
        read_stuck_s: float = READ_STUCK_SECONDS,
        hold_stuck_report_s: float = HOLD_STUCK_REPORT_SECONDS,
    ) -> None:
        self._clock = clock
        self.read_drain_s = read_drain_s
        self.write_drain_s = write_drain_s
        self.copy_wait_s = copy_wait_s
        self.read_stuck_s = read_stuck_s
        self.hold_stuck_report_s = hold_stuck_report_s
        self._cond = threading.Condition(threading.Lock())
        self._reads: "dict[str, Token]" = {}
        self._readls: "dict[str, Token]" = {}
        self._writes: "dict[str, Token]" = {}
        self._copy: "Token | None" = None
        self._replace: "Token | None" = None
        self._restore_windows = 0  # AMD10-102a1 r14: open `restore_window()` spans (advisory suspension only)
        self._waiters: "list[_Waiter]" = []
        self._job_probe: "Callable[[], bool] | None" = None
        self._service_lock_reporter: "Callable[[], Any] | None" = None
        self._service_lock_lost: "str | None" = None
        self._quarantine: "str | None" = None
        self._route_classes: "dict[tuple[str, str], Mode | str]" = dict(STORE_ROUTE_CLASSES)
        self._template_cache: "dict[tuple[int, str], str | None]" = {}

    # -- wiring -------------------------------------------------------------

    def bind_job_probe(self, probe: "Callable[[], bool]") -> None:
        """Registers the callable that answers "is a rebuild job non-terminal".
        Typically `lambda: job_manager.has_active_job("index")`. It is called
        while the gate mutex is held; it must only take the JobManager's lock."""
        self._job_probe = probe

    def bind_service_lock_reporter(self, reporter: "Callable[[], Any]") -> None:
        self._service_lock_reporter = reporter

    def mark_service_lock_lost(self, reason: str) -> None:
        """The held-lock self-check failed (SEC-GATECOMMIT-9.13.0-P2-007): from now on EVERY store route
        except READ_CACHED is refused with "service lock lost, restart". Sticky: a lost lock is never
        silently re-armed; restarting the service is the remedy."""
        with self._cond:
            self._service_lock_lost = reason or "unknown"
            self._cond.notify_all()

    def service_lock_lost(self) -> "str | None":
        return self._service_lock_lost

    def set_quarantine(self, reason: str) -> None:
        """Toji finding 203 (round 1): a restore whose state could not be resolved (reconciliation reported a
        state outside its exact table, or could not run at all) leaves an AMBIGUOUS live store. Until the owner
        resolves it (and the service restarts), every token-taking class is refused with the reason; only
        READ_CACHED (health, the event stream) and the authentication routes keep answering. Sticky."""
        with self._cond:
            self._quarantine = reason or "restore state unresolved"
            self._cond.notify_all()

    def quarantine_reason(self) -> "str | None":
        return self._quarantine

    def _quarantine_text(self) -> str:
        return (
            "the store is quarantined: a previous restore did not finish and could not be resolved "
            f"automatically ({self._quarantine}); resolve restore-pending.json by hand and restart"
        )

    def _lost_text(self) -> str:
        return f"service lock lost, restart the Cortex UI service ({self._service_lock_lost})"

    # -- derived state ------------------------------------------------------

    def job_active(self) -> bool:
        """The derived JOB hold. Never raises: a probe failure counts as active
        (fail closed toward refusing a copy or swap)."""
        probe = self._job_probe
        if probe is None:
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - fail closed
            return True

    def advisory_suspended(self) -> bool:
        """True exactly while a COPY or REPLACE holder exists, or a UI restore is
        between admission and the end of its worker (`restore_window`). DERIVED
        from gate state (a hold, or a counter that only a `finally` decrements). A
        refused or crashed restore always lifts it; a worker that never returns does
        not, and `snapshot()["restore_windows"]` shows it."""
        return self._copy is not None or self._replace is not None or self._restore_windows > 0

    @contextlib.contextmanager
    def restore_window(self, label: str) -> "Iterator[None]":
        """AMD10-102a1 round 14 (ISS-RESTOREHEALTHOUTLIER-9.13.0-001, Maki r13 ruling section 3):
        the span of a UI restore from admission (the worker starts, lane permit already taken)
        to the end of the worker, covering stage, verify, pre-swap and the swap itself. A restore
        stages and verifies with NO gate held (REPLACE covers only the swap), so
        `advisory_suspended()` alone left that window open: `/health` kept stamping
        `cortex_installs.last_seen` on the live store while the staged copy's own `os.fsync`
        saturated the volume (0.3-1.7 s stalls), and the stamp is discarded at the swap anyway.
        Inside this window the in-process advisory writes are skipped and counted. The counter
        is decremented in a `finally`, so a refused or crashed restore always lifts it."""
        with self._cond:
            self._restore_windows += 1
        try:
            yield
        finally:
            with self._cond:
                if self._restore_windows > 0:
                    self._restore_windows -= 1

    def replace_active(self) -> bool:
        """True while a REPLACE holder exists or a REPLACE is draining. What a
        READ_CACHED route (health, SSE, job status) consults to decide it must
        answer from cache without opening the store."""
        with self._cond:
            return self._replace is not None or any(w.mode is REPLACE for w in self._waiters)

    # -- evaluation (mutex held) ---------------------------------------------

    def _age(self, token: Token, now: float) -> float:
        return max(0.0, now - token.acquired_at)

    def _live_reads(self, now: float) -> "tuple[list[Token], list[Token]]":
        live: "list[Token]" = []
        stuck: "list[Token]" = []
        for token in self._reads.values():
            # Toji finding 202 (round 1): age is never proof that a worker stopped. A READ token with an
            # attached executor worker still running keeps excluding a replacement however old it is; it is
            # only REPORTED as old (the 120 s ceiling covers a half-open request that has NO worker).
            aged = self._age(token, now) > self.read_stuck_s and token._workers == 0
            (stuck if aged else live).append(token)
        return live, stuck

    def _describe_hold(self, token: Token, now: float) -> str:
        age = self._age(token, now)
        text = f"{token.label} ({token.mode.value}, held {age:.0f}s)"
        if token.mode in (COPY, REPLACE, WRITE) and age > self.hold_stuck_report_s:
            text += " and appears stuck; restarting the service releases it"
        return text

    def _evaluate(
        self,
        mode: Mode,
        now: float,
        *,
        requester: "_Waiter | None",
        exclude: "Token | None" = None,
    ) -> "tuple[str, Any, str, Mode | None, str, float | None]":
        """Returns (outcome, waits, reason, holder_mode, holder_label, holder_age).
        outcome is "A", "R" or "W"; for "W", `waits` maps the blocking held Mode
        to the bound attribute name."""
        if self._service_lock_lost is not None:
            return (_R, None, self._lost_text(), None, "", None)
        if self._quarantine is not None:
            return (_R, None, self._quarantine_text(), None, "", None)
        replace = self._replace
        if replace is not None and replace is not exclude:
            return (
                _R, None,
                f"{self._describe_hold(replace, now)} is replacing the store",
                REPLACE, replace.label, self._age(replace, now),
            )
        # Intent: another request is draining and refuses this mode at once.
        for waiter in self._waiters:
            if requester is not None and waiter is requester:
                continue
            if mode in _INTENT_REFUSES.get(waiter.mode, ()):
                return (
                    _R, None,
                    f"{waiter.label} is waiting for the store to drain and is refusing new "
                    f"{mode.value} requests meanwhile",
                    waiter.mode, waiter.label, None,
                )
        waits: "dict[Mode, str]" = {}
        live_reads, stuck_reads = self._live_reads(now)
        stuck_note = ""
        if stuck_reads:
            stuck_note = (
                f" ({len(stuck_reads)} read(s) older than {self.read_stuck_s:.0f}s are "
                "reported stuck and not counted)"
            )
        copy = self._copy
        held: "list[tuple[Mode, list[Token]]]" = [
            (READ, live_reads),
            (READL, list(self._readls.values())),
            (WRITE, list(self._writes.values())),
        ]
        if copy is not None and copy is not exclude:
            held.append((COPY, [copy]))
        for held_mode, tokens in held:
            if not tokens:
                continue
            cell = _TABLE[(held_mode, mode)]
            if cell == _A:
                continue
            first = min(tokens, key=lambda t: t.acquired_at)
            if cell == _R:
                return (
                    _R, None,
                    f"{self._describe_hold(first, now)} blocks a {mode.value} request{stuck_note}",
                    held_mode, first.label, self._age(first, now),
                )
            waits[held_mode] = cell[2:]
        # Maki finding 3: the job probe takes the manager's lock and walks its job table, so it is
        # evaluated ONLY when the (JOB held, mode requested) cell is not "allow". READ and WRITE
        # (and every other "allow" cell) never pay for it on the hot path.
        job_cell = _TABLE[(JOB, mode)]
        if job_cell != _A and self.job_active():
            if job_cell == _R:
                return (
                    _R, None,
                    f"a rebuild is running and blocks a {mode.value} request; cancel it or wait",
                    JOB, "index-rebuild", None,
                )
        if waits:
            return (_W, waits, "waiting for holders to drain" + stuck_note, None, "", None)
        return (_A, None, "", None, "", None)

    # -- acquisition -----------------------------------------------------------

    def _grant(self, mode: Mode, label: str, now: float) -> Token:
        release_on = "start" if mode is READ else "end"
        token = Token(self, mode, label, now, release_on)
        if mode is READ:
            self._reads[token.id] = token
        elif mode is READL:
            self._readls[token.id] = token
        elif mode is WRITE:
            self._writes[token.id] = token
        elif mode is COPY:
            self._copy = token
        elif mode is REPLACE:
            self._replace = token
        return token

    def acquire(self, mode: Mode, label: str, *, wait: bool = True) -> Token:
        """Blocking (bounded) acquisition for a worker thread; `wait=False` is
        the non-blocking form the event loop may use. Raises `StoreBusy`.

        READ and READL never wait (their cells are A or R). WRITE waits for
        nothing either (COPY and REPLACE refuse it). COPY and REPLACE wait up to
        the bound of each blocking holder class, raising an intent flag meanwhile
        (cleared in a `finally`, even on timeout)."""
        if mode not in _TOKEN_MODES:
            raise ValueError(f"{mode!r} is not a mode that takes a token")
        with self._cond:
            waiter: "_Waiter | None" = None
            started = self._clock()
            first_seen: "dict[Mode, float]" = {}
            try:
                while True:
                    now = self._clock()
                    outcome, waits, reason, hmode, hlabel, hage = self._evaluate(
                        mode, now, requester=waiter
                    )
                    if outcome == _A:
                        return self._grant(mode, label, now)
                    if outcome == _R or not wait:
                        raise StoreBusy(
                            reason if outcome == _R else f"{reason}; not waiting",
                            holder_mode=hmode, holder_label=hlabel, holder_age_s=hage,
                            waited_s=now - started,
                        )
                    # outcome == W
                    if waiter is None:
                        waiter = _Waiter(mode, label)
                        self._waiters.append(waiter)
                    remaining = None
                    for held_mode, attr in waits.items():
                        first_seen.setdefault(held_mode, now)
                        left = first_seen[held_mode] + getattr(self, attr) - now
                        remaining = left if remaining is None else min(remaining, left)
                    if remaining is not None and remaining <= 0:
                        raise StoreBusy(
                            f"timed out after {now - started:.1f}s waiting for "
                            f"{', '.join(sorted(m.value for m in waits))} holders to finish "
                            f"before {label} ({mode.value}); a stage may have been wasted, retry",
                            holder_mode=next(iter(waits)), holder_label="",
                            holder_age_s=None, waited_s=now - started,
                        )
                    self._cond.wait(timeout=remaining)
            finally:
                if waiter is not None:
                    with contextlib.suppress(ValueError):
                        self._waiters.remove(waiter)
                    self._cond.notify_all()

    def upgrade_to_replace(self, token: Token, *, wait: bool = True) -> Token:
        """Atomically upgrades the current COPY holder to REPLACE (reset all,
        unrecoverable, factory): there is no release in between, so a backup
        taken under the COPY stays current at the wipe. Waits (bounded) for READ
        tokens to drain, refuses at once while a READL exists. On failure the
        token stays a COPY hold and the caller decides."""
        self.require(token, COPY)
        with self._cond:
            if self._copy is not token or token._dropped:
                raise MissingStoreToken("the COPY hold being upgraded is no longer current")
            waiter: "_Waiter | None" = None
            started = self._clock()
            first_seen: "dict[Mode, float]" = {}
            try:
                while True:
                    now = self._clock()
                    outcome, waits, reason, hmode, hlabel, hage = self._evaluate(
                        REPLACE, now, requester=waiter, exclude=token
                    )
                    if outcome == _A:
                        self._copy = None
                        token.mode = REPLACE
                        token.release_on = "end"
                        self._replace = token
                        return token
                    if outcome == _R or not wait:
                        raise StoreBusy(
                            reason, holder_mode=hmode, holder_label=hlabel,
                            holder_age_s=hage, waited_s=now - started,
                        )
                    if waiter is None:
                        waiter = _Waiter(REPLACE, token.label)
                        self._waiters.append(waiter)
                    remaining = None
                    for held_mode, attr in waits.items():
                        first_seen.setdefault(held_mode, now)
                        left = first_seen[held_mode] + getattr(self, attr) - now
                        remaining = left if remaining is None else min(remaining, left)
                    if remaining is not None and remaining <= 0:
                        raise StoreBusy(
                            f"timed out after {now - started:.1f}s waiting for readers to "
                            f"drain before {token.label} could replace the store; retry",
                            waited_s=now - started,
                        )
                    self._cond.wait(timeout=remaining)
            finally:
                if waiter is not None:
                    with contextlib.suppress(ValueError):
                        self._waiters.remove(waiter)
                    self._cond.notify_all()

    @contextlib.contextmanager
    def hold(self, mode: Mode, label: str, *, wait: bool = True) -> "Iterator[Token]":
        """Worker-side wrapper: acquire, run the body, release in a `finally`.
        Call it INSIDE the function that runs on the lane's worker thread, after
        the lane permit, so a cancelled queued call never takes a token."""
        token = self.acquire(mode, label, wait=wait)
        try:
            yield token
        finally:
            token.release()

    def peek_job(self) -> None:
        """Non-consuming, non-blocking: raises `StoreBusy` (with the holder's label and age) if a JOB could not start
        right now, else returns. AMD10-102a2: the rebuild route calls this BEFORE it spends an admission measurement,
        so a doomed start is refused cheaply. It takes no hold and is only advice: `start_job` below is the atomic check."""
        with self._cond:
            now = self._clock()
            outcome, _waits, reason, hmode, hlabel, hage = self._evaluate(JOB, now, requester=None)
            if outcome != _A:
                raise StoreBusy(reason, holder_mode=hmode, holder_label=hlabel, holder_age_s=hage)
            if self.job_active():
                raise StoreBusy(
                    "a rebuild is already running; cancel it or wait",
                    holder_mode=JOB, holder_label="index-rebuild",
                )

    def start_job(self, label: str, submit: "Callable[[], Any]") -> Any:
        """Admits a JOB and registers it ATOMICALLY with COPY and REPLACE
        admission (Megumi condition 1): the check and `submit()` (which must
        register the job record, so that `job_active()` is true on return) run in
        one critical section under the gate mutex. A COPY or REPLACE requested
        concurrently is therefore refused or the job is refused, never both
        granted. `submit` must be a plain synchronous callable. If it raises,
        nothing is held (the hold is derived, so there is nothing to undo).

        CONTRACT (Maki 102a1 finding 12, AMD10-102a2): `submit` runs while the gate mutex is held, and it starts
        the job thread and fires the job-transition callback. That callback must therefore NEVER call back into
        this gate synchronously (the mutex is not re-entrant). Production wiring cannot: `JobManager` marshals every
        transition onto the event loop it captured at the first submit (`call_soon_threadsafe`), so the callback runs
        later, after this critical section. A JobManager with `on_transition` and NO running loop would call it
        inline; do not build one for the rebuild job. `tests/cortex_ui/test_index_job_routes.py::
        TestRegistrationCallableUnderTheGateMutex` pins the production shape."""
        with self._cond:
            now = self._clock()
            outcome, _waits, reason, hmode, hlabel, hage = self._evaluate(JOB, now, requester=None)
            if outcome != _A:
                raise StoreBusy(reason, holder_mode=hmode, holder_label=hlabel, holder_age_s=hage)
            if self.job_active():
                raise StoreBusy(
                    "a rebuild is already running; cancel it or wait",
                    holder_mode=JOB, holder_label=label,
                )
            return submit()

    # -- request admission (the authorize() hook) ---------------------------------

    def peek_refuse(self, mode: Mode) -> None:
        """Non-consuming check used right after Gate 0: refuse while a REPLACE
        holds or is draining, for every class except READ_CACHED. Takes no hold."""
        if mode is READ_CACHED:
            return
        with self._cond:
            now = self._clock()
            if self._service_lock_lost is not None:
                raise StoreBusy(self._lost_text())
            if self._quarantine is not None:
                raise StoreBusy(self._quarantine_text())
            replace = self._replace
            if replace is not None:
                raise StoreBusy(
                    f"{self._describe_hold(replace, now)} is replacing the store",
                    holder_mode=REPLACE, holder_label=replace.label,
                    holder_age_s=self._age(replace, now),
                )
            for waiter in self._waiters:
                if mode in _INTENT_REFUSES.get(waiter.mode, ()):
                    raise StoreBusy(
                        f"{waiter.label} is waiting for the store to drain",
                        holder_mode=waiter.mode, holder_label=waiter.label,
                    )

    def classify(self, method: str, path_template: str) -> "Mode | str | None":
        """The manifest class for a route: a `Mode`, `"exempt"`, or `None` when
        the route is in neither table (a completeness-test failure)."""
        method = method.upper()
        found = self._route_classes.get((method, path_template))
        if found is not None:
            return found
        if exempt_reason(method, path_template):
            return "exempt"
        # Starlette dispatches implicit HEAD requests to the GET handler.
        if method == "HEAD":
            return self.classify("GET", path_template)
        return None

    def _template_for(self, request: Any) -> "str | None":
        scope = request.scope
        endpoint = scope.get("endpoint")
        method = scope.get("method", "GET").upper()
        cache_key = (id(endpoint), method)
        if cache_key in self._template_cache:
            return self._template_cache[cache_key]
        template: "str | None" = None
        for route in getattr(request.app, "routes", ()):
            if getattr(route, "endpoint", None) is endpoint and endpoint is not None:
                methods = getattr(route, "methods", None) or ()
                if method in methods or (method == "HEAD" and "GET" in methods):
                    template = getattr(route, "path", None)
                    break
        self._template_cache[cache_key] = template
        return template

    def class_for_request(self, request: Any) -> "Mode | str | None":
        template = self._template_for(request)
        if template is None:
            return None
        return self.classify(request.scope.get("method", "GET"), template)

    def admit_request(self, request: Any) -> None:
        """The LAST step of `authorize()` (after Gate 0 and every other gate).
        READ and READL routes take a real token and park it in the scope slot
        (and the contextvar `SingleFlight.run` reads); every other non-exempt
        class gets the REPLACE refusal only (its real hold is taken in the
        worker). A hand-built app without the ASGI wrapper takes a momentary
        token (admission check only) so it cannot leak one."""
        klass = self.class_for_request(request)
        if klass is None or klass == "exempt" or klass is READ_CACHED:
            return
        if klass not in (READ, READL):
            self.peek_refuse(klass)  # type: ignore[arg-type]
            return
        slot = request.scope.get(SCOPE_SLOT_KEY)
        if slot is not None and slot.token is not None:
            return  # already admitted (authorize() called twice for one request)
        label = f"{request.scope.get('method', 'GET')} {self._template_for(request) or request.scope.get('path', '')}"
        token = self.acquire(klass, label, wait=False)  # type: ignore[arg-type]
        if slot is None:
            token.release()
            return
        slot.token = token
        current_read_token.set(token)

    def peek_request(self, request: Any) -> None:
        """Called right after Gate 0, before any gate that consumes something."""
        klass = self.class_for_request(request)
        if klass is None or klass == "exempt" or klass is READ_CACHED:
            return
        self.peek_refuse(klass)  # type: ignore[arg-type]

    # -- release machinery -------------------------------------------------------

    def _drop_locked(self, token: Token) -> None:
        token._dropped = True
        self._reads.pop(token.id, None)
        self._readls.pop(token.id, None)
        self._writes.pop(token.id, None)
        if self._copy is token:
            self._copy = None
        if self._replace is token:
            self._replace = None
        self._cond.notify_all()

    def _is_current(self, token: Token) -> bool:
        return (
            token.id in self._reads or token.id in self._readls or token.id in self._writes
            or self._copy is token or self._replace is token
        )

    def _release(self, token: Token) -> None:
        with self._cond:
            if token._dropped or not self._is_current(token):
                token._dropped = True
                return  # idempotent; a stale id is ignored
            token._release_requested = True
            if token._workers == 0:
                self._drop_locked(token)

    def _attach_worker(self, token: Token) -> WorkerHold:
        with self._cond:
            if token._dropped or not self._is_current(token):
                return WorkerHold(token, noop=True)
            token._workers += 1
            return WorkerHold(token, noop=False)

    def _worker_done(self, token: Token) -> None:
        with self._cond:
            if token._workers > 0:
                token._workers -= 1
            if token._release_requested and token._workers == 0 and not token._dropped:
                self._drop_locked(token)

    def require(self, token: "Token | None", *modes: Mode) -> Token:
        """Hard-raises `MissingStoreToken` unless `token` is a live hold of one
        of `modes`. Never an `assert`."""
        if token is None or not isinstance(token, Token):
            raise MissingStoreToken("this operation must run under a store-gate hold")
        if token._gate is not self:
            raise MissingStoreToken("the store-gate token belongs to a different gate")
        if modes and token.mode not in modes:
            wanted = "/".join(m.value for m in modes)
            raise MissingStoreToken(
                f"this operation needs a {wanted} hold, got a {token.mode.value} hold"
            )
        with self._cond:
            if token._dropped or not self._is_current(token):
                raise MissingStoreToken("the store-gate hold has already been released")
        return token

    # -- introspection ---------------------------------------------------------

    def snapshot(self) -> "dict[str, Any]":
        """Holders and ages for status text, refusal messages and tests. Never
        opens the store."""
        with self._cond:
            now = self._clock()
            live_reads, stuck_reads = self._live_reads(now)
            holders: "list[dict[str, Any]]" = []
            every = (
                list(self._reads.values()) + list(self._readls.values())
                + list(self._writes.values())
            )
            if self._copy is not None:
                every.append(self._copy)
            if self._replace is not None:
                every.append(self._replace)
            for token in every:
                holders.append(
                    {
                        "id": token.id, "mode": token.mode.value, "label": token.label,
                        "age_s": round(self._age(token, now), 3), "workers": token._workers,
                    }
                )
            reporter = self._service_lock_reporter
            snap: "dict[str, Any]" = {
                "reads": len(self._reads),
                "stuck_reads": len(stuck_reads),
                "long_reads": len(self._readls),
                "writes": len(self._writes),
                "job": self.job_active(),
                "copy": self._holder_dict(self._copy, now),
                "replace": self._holder_dict(self._replace, now),
                "intent": sorted({w.mode.value for w in self._waiters}),
                "service_lock_lost": self._service_lock_lost,
                "quarantine": self._quarantine,
                # AMD10-142 (ISS-RESTOREWINDOWTIDY-9.13.0-001): open `restore_window()` spans, so a stuck window
                # (a restore worker that never returned) is visible next to the holders it sits beside.
                "restore_windows": self._restore_windows,
                "holders": holders,
                "token_count": len(every),
            }
        snap["service_lock"] = None
        if reporter is not None:
            try:
                snap["service_lock"] = reporter()
            except Exception:  # noqa: BLE001 - reporting must never raise
                snap["service_lock"] = None
        return snap

    def _holder_dict(self, token: "Token | None", now: float) -> "dict[str, Any] | None":
        if token is None:
            return None
        return {"id": token.id, "label": token.label, "age_s": round(self._age(token, now), 3)}

    def token_count(self) -> int:
        with self._cond:
            return (
                len(self._reads) + len(self._readls) + len(self._writes)
                + (1 if self._copy is not None else 0) + (1 if self._replace is not None else 0)
            )


# ---------------------------------------------------------------------------
# The ASGI wrapper (pure ASGI; installed INSIDE HTTPSecurityMiddleware)
# ---------------------------------------------------------------------------

SCOPE_SLOT_KEY = "cortex_ui.store_gate.slot"


class ScopeSlot:
    """A mutable box on the ASGI `scope`, shared by reference with the dependency
    code running in a thread pool (a context variable would not propagate there)."""

    __slots__ = ("token",)

    def __init__(self) -> None:
        self.token: "Token | None" = None


class StoreGateMiddleware:
    """Pure ASGI (never `BaseHTTPMiddleware`: a streaming body must not be
    buffered). Creates the scope slot, wraps `send` to release an ordinary READ
    at `http.response.start`, and releases whatever the slot holds in a `finally`
    around the whole downstream call. websocket and lifespan scopes pass through
    untouched. Installed INSIDE `HTTPSecurityMiddleware` so an unauthenticated or
    rejected request never reaches the gate at all."""

    def __init__(self, app: Any, gate: "StoreGate | None" = None) -> None:
        self.app = app
        self.gate = gate

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        slot = ScopeSlot()
        scope[SCOPE_SLOT_KEY] = slot

        async def _send(message: Any) -> None:
            if message.get("type") == "http.response.start":
                token = slot.token
                if token is not None and token.release_on == "start":
                    token.release()
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            token = slot.token
            if token is not None:
                token.release()


# ---------------------------------------------------------------------------
# Small helpers for route modules
# ---------------------------------------------------------------------------


def gate_of(request: Any) -> "StoreGate | None":
    """The app's gate from a request, or `None` for a hand-built stub app."""
    state = getattr(getattr(request, "app", None), "state", None)
    return getattr(state, "store_gate", None) if state is not None else None


def hold_for(request: Any, mode: Mode, label: str, *, wait: bool = True) -> Any:
    """A context manager that holds `mode` for the body and yields the token (or
    `None` for a stub app with no gate). Call it INSIDE the function that runs on
    the lane's worker thread, AFTER the lane permit: never in the coroutine."""
    gate = gate_of(request)
    if gate is None:
        return contextlib.nullcontext(None)
    return gate.hold(mode, label, wait=wait)


@contextlib.contextmanager
def held_index_lock(data_dir: Any, kind: str) -> "Iterator[Any]":
    """The cross-process half of a COPY or REPLACE (revision 1 section 3.7, delta item 10): hold
    `<data_dir>/index.lock` for the body, with this caller's `kind` in the file so a skipped hook
    can say WHY. A fresh foreign lock (or an in-flight indexer named by `index-inflight.json`)
    refuses with the holder's kind and age, as `operation_conflict`. Call it INSIDE the worker,
    after the gate hold (total order: lane permit, gate, index.lock). Yields the `LockHandle`
    (`.check()` raises if the lock was taken over; a REPLACE-class caller calls `check_lock(handle)`
    immediately before its destructive step).

    AMD10-102a1 round 1 (Megumi findings 2 and 5): (a) while `restore-pending.json` exists EVERY holder
    of this lock refuses with `cortex_degraded` naming the marker -- a reset, compact, repair or set-key
    must never run over a store whose restore state is unresolved (the one reconciliation that is allowed
    to touch it takes the lock itself, not through this helper); (b) the holder HEARTBEATS for the life of
    the hold, so a UI backup, restore, reset or compact that outlives the staleness constant keeps a fresh
    mtime and no reaper ever sees an old lock."""
    from cortex.index_lock import acquire_index_lock
    from cortex.recover import restore_marker_blocks

    with acquire_index_lock(data_dir, kind=kind) as handle:
        if not handle:
            holder = getattr(handle, "holder", None) or {}
            raise CortexUIError(
                ErrorCode.OPERATION_CONFLICT,
                detail=(
                    f"index.lock is held by {holder.get('kind', 'another process')} "
                    f"(pid {holder.get('pid')}) for {float(holder.get('age_s') or 0.0):.0f}s; "
                    "retry when it finishes"
                ),
            )
        blocker = restore_marker_blocks(data_dir)
        if blocker:
            raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=blocker)
        handle.start_heartbeat()
        yield handle


def check_lock(handle: Any) -> None:
    """Megumi finding 2: re-read the `index.lock` token immediately before a destructive step. A lock that
    was taken over means another process may be writing: refuse, nothing is changed."""
    from cortex.index_lock import LockLost

    try:
        handle.check()
    except LockLost as exc:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"{exc}; the operation was stopped before it changed anything",
        ) from None


# ---------------------------------------------------------------------------
# The synchronous JOB helper (structurally cannot contain an await)
# ---------------------------------------------------------------------------


def start_index_job(
    gate: StoreGate,
    jobs: Any,
    facade_fn: "Callable[..., Any]",
    run: "Callable[[Any], dict | None]",
    *,
    idempotency_key: "str | None" = None,
    cancellable: bool = True,
    on_not_run: "Callable[[], None] | None" = None,
) -> Any:
    """Checks the gate and registers the rebuild job in ONE synchronous function
    (a sync function cannot contain an `await`, so no coroutine can be cancelled
    between the check and the registration). The handler calls only this helper;
    `tests/cortex_ui/test_store_gate.py` forbids any direct `submit_job` call in
    `indexing.py`. Returns the job record."""
    return gate.start_job(
        "index-rebuild",
        lambda: jobs.submit_job(
            "index", facade_fn, run, idempotency_key=idempotency_key, cancellable=cancellable,
            # passed only when given, so a job source without the parameter keeps working unchanged
            **({"on_not_run": on_not_run} if on_not_run is not None else {}),
        ),
    )


# ---------------------------------------------------------------------------
# The route manifest (revision 1 section 4.3; completeness enforced by test)
# ---------------------------------------------------------------------------

# Classes: a Mode, or "exempt". The two copy-then-replace routes carry COPY and
# are upgraded in their handler. `rebuild` was WRITE while it ran inline on the
# loop (102a1); AMD10-102a2 made it a background JOB.
STORE_ROUTE_CLASSES: "dict[tuple[str, str], Mode]" = {
    # READ_CACHED: answered from cache while a REPLACE is active
    ("GET", "/api/v1/health"): READ_CACHED,
    ("GET", "/api/v1/events"): READ_CACHED,
    # AMD10-102a2: the rebuild job's status. Memory only (the status object), so it is answered while a REPLACE
    # swaps the store and needs no hold. The cancel route is exempt below: it opens no store.
    ("GET", "/api/v1/indexing/job"): READ_CACHED,
    # READ
    ("POST", "/api/v1/retrieval/query"): READ,
    ("POST", "/api/v1/retrieval/input"): READ,
    ("POST", "/api/v1/research/search"): READ,
    ("POST", "/api/v1/graph/query"): READ,
    ("POST", "/api/v1/graph/counts"): READ,
    ("POST", "/api/v1/release/check"): READ,
    ("GET", "/api/v1/cache/status"): READ,
    ("GET", "/api/v1/storage/budgets"): READ,
    ("GET", "/api/v1/storage/eviction-preview"): READ,
    ("POST", "/api/v1/indexing/dry-run"): READ,
    ("GET", "/api/v1/indexing/freshness"): READ,
    ("GET", "/api/v1/recovery/diagnose"): READ,
    ("POST", "/api/v1/forget/preview"): READ,
    ("POST", "/api/v1/portability/memory/export"): READ,
    ("GET", "/api/v1/backup/list"): READ,
    ("GET", "/api/v1/encryption/key-status"): READ,
    ("GET", "/api/v1/themes/inspect"): READ,
    ("GET", "/api/v1/themes/preview"): READ,
    ("POST", "/api/v1/themes/activate"): READ,
    # READL: full-table scans
    ("GET", "/api/v1/diagnostics/doctor"): READL,
    ("GET", "/api/v1/diagnostics/dedup"): READL,
    ("GET", "/api/v1/diagnostics/integrity"): READL,
    # WRITE
    ("POST", "/api/v1/memory/remember"): WRITE,
    ("POST", "/api/v1/cache/clear"): WRITE,
    ("POST", "/api/v1/forget/undo"): WRITE,
    ("POST", "/api/v1/themes/install"): WRITE,
    # AMD10-102a2: the rebuild is a background JOB. Its hold is DERIVED from `JobManager` state (no token to
    # leak) and is taken by `start_index_job` in the handler; the route only gets the REPLACE refusal at admission.
    ("POST", "/api/v1/indexing/rebuild"): JOB,
    # COPY (the wipe routes upgrade to REPLACE inside their worker)
    ("POST", "/api/v1/backup/create"): COPY,
    ("POST", "/api/v1/forget"): COPY,
    ("POST", "/api/v1/reset/self"): COPY,
    ("POST", "/api/v1/reset/orphans"): COPY,
    ("POST", "/api/v1/reset/all"): COPY,
    ("POST", "/api/v1/reset/unrecoverable"): COPY,
    # REPLACE
    ("POST", "/api/v1/backup/restore"): REPLACE,
    ("POST", "/api/v1/storage/compact"): REPLACE,
    ("POST", "/api/v1/recovery/repair-high-water"): REPLACE,
    ("POST", "/api/v1/encryption/key"): REPLACE,
}

# Routes that never open brain.db, each with a one-line reason. (method, path,
# reason); method "*" matches any; a path ending in "*" is a prefix.
STORE_EXEMPT: "tuple[tuple[str, str, str], ...]" = (
    ("*", "/api/v1/auth/*", "owner identity and sessions live in control.db"),
    ("*", "/api/v1/profile*", "profile and preferences live in control.db"),
    (
        "POST", "/api/v1/reset/factory",
        "control.db only: the facade wipes the cross-table control.db state and never brain.db "
        "(read in cortex_ui/facade/reset.py::factory_reset; revision 1 had classed it COPY then REPLACE)",
    ),
    (
        "POST", "/api/v1/indexing/job/cancel",
        "AMD10-102a2: flags the running rebuild job to stop (in-memory JobManager state); it opens no store and must "
        "stay answerable while a restore swaps the store",
    ),
    ("*", "/api/v1/notifications/*", "notification history lives in control.db"),
    ("*", "/api/v1/siem/*", "SIEM telemetry lives in control.db"),
    ("*", "/api/v1/research/investigations*", "research investigations live in control.db"),
    ("*", "/api/v1/research/comparisons*", "research comparisons live in control.db"),
    ("*", "/api/v1/research/study-artifacts*", "study artifacts live in control.db"),
    ("*", "/api/v1/research/evidence-refs*", "evidence references live in control.db"),
    ("*", "/api/v1/themes", "theme registry lives in control.db"),
    ("*", "/api/v1/themes/accent", "theme accent lives in control.db"),
    ("*", "/api/v1/themes/validate", "validation reads the candidate theme only"),
    ("*", "/api/v1/themes/deactivate", "control.db only"),
    (
        "*", "/api/v1/themes/remove",
        "control.db only for the removal itself. Its OPTIONAL brain.db orphan cleanup takes its own non-blocking "
        "WRITE hold (construction, schema init, cleanup, close) and is skipped when that hold is refused "
        "(SEC-THEMEREMOVESTOREGATE-9.13.0-P2-001)",
    ),
    ("*", "/api/v1/themes/revert", "control.db only"),
    ("GET", "/api/v1/portability/status", "reads the memories directory, not brain.db"),
    ("POST", "/api/v1/portability/snapshot/export", "reads the memories directory, not brain.db"),
    ("GET", "/api/v1/diagnostics/posture", "disk-encryption posture probe, no store"),
    ("GET", "/api/v1/mission-control/session-digest", "session-tracking state, not Cortex"),
    ("GET", "/{full_path:path}", "SPA catch-all: static assets only"),
    ("HEAD", "/{full_path:path}", "SPA catch-all: static assets only"),
)


def exempt_reason(method: str, path_template: str) -> "str | None":
    method = method.upper()
    for ex_method, ex_path, reason in STORE_EXEMPT:
        if ex_method not in ("*", method):
            continue
        if ex_path.endswith("*"):
            if path_template.startswith(ex_path[:-1]):
                return reason
        elif path_template == ex_path:
            return reason
    return None
