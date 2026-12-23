"""cortex_ui.service._verify_lockout -- shared cancellation-safe,
per-session-serialized fresh-password verification primitive.

SEC-ARGONOFFLOAD-9.13.0-P1-001 / -P2-001 / -P3-001 / -P3-002 remediation
(AMD10-94 round 1, Megumi's 2026-09-26 @remediation-required review of round
0's `asyncio.to_thread(auth.verify_owner_password, ...)` offload at
`auth.py::_login()`/`_reauthenticate()`, `authz.py::authorize()` Gate 1, and
`siem_export_connector.py::_require_fresh_password()`).

Round 0 moved ONLY the blocking Argon2id call itself off the event loop.
Megumi's review found two real gaps that widening the verify call's own
wall-clock duration (a genuine hash, not an instant comparison) exposes:

P1 (cancellation): if the AWAITING coroutine is cancelled while the
`asyncio.to_thread` future is already running on a worker thread, the
thread cannot be force-stopped (`Future.cancel()` returns `False` once
started) -- but a bare, unshielded `await` still raises `CancelledError`
immediately back into the caller, which means the STATEMENTS AFTER that
`await` (the four sites' own success/failure lockout bookkeeping) never
run. Every OTHER `asyncio.to_thread`/executor call in this codebase already
has an established house idiom for exactly this hazard -- `asyncio.shield()`
(see `cortex_ui.service.api.forget.py`'s own `_do_backup_and_delete` /
`graph.py` / `retrieval.py` / `indexing.py` / `watcher.py`) -- but
`shield()` ALONE only keeps the inner call itself alive; it does not, on
its own, guarantee the CALLER's own post-verify bookkeeping fires once that
background call finishes, because `CancelledError` still propagates out of
the `await asyncio.shield(...)` expression the instant the outer task is
cancelled, before the caller's own next statement runs.

This module closes that second half by taking the same shape
`forget.py::_do_backup_and_delete` already uses for its own SIEM-emission
bookkeeping: the bookkeeping call itself (`on_success`/`on_failure` below)
runs INSIDE the threaded callable, immediately after `verify()` returns, so
it has already happened by the time the THREAD's own task finishes --
regardless of whether the coroutine that was awaiting that task got
cancelled first. `verify_password_with_shielded_bookkeeping()` additionally
catches its own `CancelledError` and awaits the (still-shielded, still
running) background task ONE more time before re-raising, so a caller that
holds a lock across this call (see `SessionLockRegistry` below) is
guaranteed the bookkeeping has already landed by the time it releases that
lock -- closing the exact ordering gap a bare `asyncio.shield()` alone would
still leave.

P2 (check-then-act race, widened by P1's own root cause): every one of the
four call sites reads `is_*_locked_out(session_id)`, then awaits the (now
genuinely slow) verify, then writes `record_*_success/failure(session_id)`
-- with no lock spanning the three steps. Two concurrent requests against
the SAME session_id can each pass the "not locked out yet" read before
either one's write lands, letting more verify attempts through per unit
wall-clock time than the rate-limit constant intends. `SessionLockRegistry`
serializes exactly this three-step sequence, keyed by session_id, with no
unbounded growth (each key's `asyncio.Lock` is reference-counted and evicted
once the last waiter releases it).

P3-001 (resource amplification): pre-fix, the single-threaded event loop was
an ACCIDENTAL ceiling of one concurrent Argon2id hash (64 MiB memory cost)
process-wide. `asyncio.to_thread`'s default executor can now run up to
`min(32, os.cpu_count() + 4)` of them in parallel. `ARGON2_VERIFY_
CONCURRENCY_LIMIT` below reinstates an explicit, disclosed bound
(independent of the executor's general-purpose sizing) rather than leaving
that trade-off unweighed.

P3-002 (keyring pepper thread-safety): `cortex.crypto._keyring_get`/
`_keyring_set` (invoked from inside `owner_identity.verify()`, itself
invoked from `verify()` below, when a pepper is enrolled) delegate to the
third-party `keyring` package's OS backend. On this project's primary target
(Windows), that backend is `keyring.backends.Windows.WinVaultKeyring`, a
thin ctypes/pywin32 wrapper over the `CredReadW`/`CredWriteW` Win32 APIs --
APIs Microsoft's own documentation does not restrict to a single thread; no
handle or buffer is shared BETWEEN calls, each call opens and closes its own
credential-manager handle. Pre-fix this call could never be invoked
concurrently at all (the whole server was single-threaded); post-fix,
`ARGON2_VERIFY_CONCURRENCY_LIMIT` bounds how many worker threads can be
inside `verify()` (and therefore inside a keyring call) at once. This is
disclosed, not exhaustively audited, for non-Windows keyring backends
(macOS Keychain / SecretService via `dbus`) -- a follow-up row, not silently
assumed identical.

AMD10-100 (v9.13.0) -- the three disclosures Megumi left open on AMD10-94:

P3-004 (bounded, honest rejoin): the rejoin after a cancellation used
`contextlib.suppress(BaseException)` around an UNBOUNDED `await task`, so (a)
a truly hung worker (a stuck OS-keyring call) held the caller -- and any
per-session lock the caller held -- forever, and (b) `KeyboardInterrupt` /
`SystemExit` were swallowed too. The rejoin is now `_bounded_rejoin()`: it
waits on a SHIELD of the worker future (so abandoning the wait never cancels
the worker, and never leaves its exception unretrieved), for at most
`ARGON2_REJOIN_TIMEOUT_SECONDS`; a second cancellation ends the wait at once;
only `Exception` and `CancelledError` are absorbed. DISCLOSED RESIDUAL: when
the wait is abandoned (timeout or second cancel) the caller's per-session lock
is released BEFORE the worker's in-thread bookkeeping has necessarily landed;
the bookkeeping still runs when the worker finally returns. That reopens the
P2 check-then-act window for that one session for the duration of a genuinely
hung worker only -- a worker that cannot finish is exactly the case in which
holding the lock forever would turn one stuck call into a permanent sign-in
outage for the session. A hung worker also keeps occupying one of the pool's
worker threads (a thread cannot be killed); with `ARGON2_VERIFY_CONCURRENCY_
LIMIT` such workers hung, further submissions queue behind them -- unchanged in kind
from the pre-AMD10-100 default-executor behaviour, and now confined to this
pool instead of starving unrelated work.

P3-005 (dedicated executor): Argon2 work now runs on its own lazily-created
`ThreadPoolExecutor(max_workers=ARGON2_VERIFY_CONCURRENCY_LIMIT,
thread_name_prefix="argon2-verify")` via `loop.run_in_executor`, never the
loop's default executor, so 4 concurrent 64 MiB hashes can no longer occupy
default-pool workers that `SingleFlight` retrieval / graph work also needs on
a low-core host, and unrelated `to_thread` work can no longer queue a sign-in.
The calling `contextvars` context is copied into the worker, exactly as
`asyncio.to_thread` did.

`run_argon2_offloaded()` is the ONE shared shield-and-rejoin core; the
verify wrapper and the enroll / change-password sites (ISS-ARGONSYNCREST-
9.13.0-001) all call it, so there is still exactly one offload pattern.

P3-006 (dict thread-safety) is fixed at the dict owners, not here: see
`AuthService._counters_lock` / `AuthzService._counters_lock`.

AMD10-152 (v9.13.0) -- two additions:

SEC-ARGONSEMLOOP-9.13.0-P3-001 (the concurrency semaphore is PER EVENT LOOP): the
module used to hold ONE module-level `asyncio.Semaphore(4)`, created at import time
outside any running loop. On Python 3.10+ a semaphore binds to the first loop that
CONTENDS it, so a second loop in the same process (every `asyncio.run` in a test; a
launcher that restarts the loop in-process) failed its fifth concurrent hash with
`RuntimeError: ... bound to a different event loop`; on the declared Python 3.9 floor
`asyncio.Semaphore()` binds `get_event_loop()` AT CONSTRUCTION, i.e. to a loop uvicorn
never runs, so the first contended acquire in production failed. It is now created
lazily INSIDE the running loop, one per loop (`_argon2_semaphore()`); closed loops are
dropped from the registry when a new loop first asks. The 4-worker `ThreadPoolExecutor`
stays process-wide, so the real concurrency bound across loops is still its 4 workers;
failure behaviour is unchanged (an acquire that cannot proceed waits, nothing is
bypassed).

SEC-AUTHINPUTBOUND-9.13.0-P3-001 (input bounds on the Argon2id routes): nothing bounded
how large a password, or a request body, the enroll / login / reauthenticate /
change-password routes would hand to the hash. `MAX_PASSWORD_CHARS` (1024 characters;
enrollment's own rule only had a floor of 8, so the ceiling is far above anything an
owner types or a password manager generates, and an owner at the cap still signs in) and
`AUTH_BODY_MAX_BYTES` (16384; sized so a 1024-character password in its worst JSON
encoding, 12 bytes per astral character, still fits) are enforced BEFORE any hashing and
before any control.db read, by `read_capped_json_body()` (the body, counted as it
streams) and `password_exceeds_cap()` (the value). The route modules decide the answer:
a password being CREATED is `validation_failed`, one being CHECKED is the same uniform
`authentication_failed` (and the same rate-limit count) a wrong password gets. What is and is not guaranteed: no owner
whose password is AT OR UNDER 1024 characters is locked out. An owner whose password is longer (possible in principle:
enrollment had only a floor, and the browser field sets no maxLength) is refused at sign-in with the uniform failure and
recovers through the terminal `--reset-owner-password` ceremony, which has no cap yet (carried: SEC-INPUTBOUNDRESID-9.13.0-P3-001).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

__all__ = [
    "STATUS_READ_TIMEOUT_SECONDS",
    "run_status_read_offloaded",
    "LockedOutError",
    "SessionLockRegistry",
    "ARGON2_VERIFY_CONCURRENCY_LIMIT",
    "ARGON2_REJOIN_TIMEOUT_SECONDS",
    "AUTH_BODY_MAX_BYTES",
    "MAX_PASSWORD_CHARS",
    "password_exceeds_cap",
    "read_capped_json_body",
    "PEPPER_RETRY_DELAYS_SECONDS",
    "retry_on_pepper_unavailable",
    "retry_on_pepper_unavailable_sync",
    "run_argon2_offloaded",
    "verify_password_with_shielded_bookkeeping",
    "verify_with_lockout",
]


class LockedOutError(Exception):
    """Raised by `verify_with_lockout()` when `is_locked_out()` is True at
    the moment the per-key lock is actually held. Callers map this to
    whatever `ErrorCode.RATE_LIMITED` envelope their own route already used
    before this remediation -- this module raises no `CortexUIError` itself
    so it stays free of any one route module's own error-taxonomy import."""


class SessionLockRegistry:
    """Per-key `asyncio.Lock` registry with reference-counted cleanup.

    A plain `dict[str, asyncio.Lock]` that never evicts would leak one Lock
    object per distinct session id for the lifetime of the process -- for
    this project's single-owner, long-lived local service that is a slow
    leak, not a crash, but is disclosed rather than accepted silently.
    Reference-counting a key's own outstanding `acquire()` calls lets the
    LAST one to finish remove both the count and the Lock object, so
    steady-state memory is O(currently in-flight distinct keys), not
    O(every key ever seen).

    Safe under the single-threaded asyncio event loop model this class is
    used from: the increment / `setdefault` / decrement / pop operations
    below never themselves `await`, so no other coroutine can observe a
    half-updated state between them -- the only actual suspension point is
    `async with lock:` itself, and `asyncio.Lock` already guarantees FIFO
    fairness across concurrent `acquire()` calls for the SAME Lock object
    regardless of how many other coroutines are concurrently doing their own
    refcount bookkeeping on OTHER keys.
    """

    def __init__(self) -> None:
        self._locks: "dict[str, asyncio.Lock]" = {}
        self._refcounts: "dict[str, int]" = {}

    @contextlib.asynccontextmanager
    async def acquire(self, key: str):
        self._refcounts[key] = self._refcounts.get(key, 0) + 1
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                yield
        finally:
            remaining = self._refcounts[key] - 1
            if remaining <= 0:
                self._refcounts.pop(key, None)
                self._locks.pop(key, None)
            else:
                self._refcounts[key] = remaining

    def outstanding_key_count(self) -> int:
        """Test/diagnostic hook only: the number of keys currently tracked
        (i.e. with at least one in-flight `acquire()`). Used by
        `tests/cortex_ui/test_verify_lockout.py` to prove cleanup actually
        happens rather than merely asserting the absence of a crash."""
        return len(self._locks)


# P3-001: an explicit, disclosed bound on concurrent Argon2id verification
# work, independent of `asyncio.to_thread`'s own general-purpose default
# executor sizing (`min(32, os.cpu_count() + 4)` workers) -- see module
# docstring. A judgment call, not a measured number -- this codebase's own
# precedent for exactly this kind of disclosed-not-measured bound:
# `FORGET_SINGLEFLIGHT_LIMIT` / `RETRIEVAL_SINGLEFLIGHT_LIMIT` /
# `GRAPH_SINGLEFLIGHT_LIMIT` in the sibling `api/` modules.
ARGON2_VERIFY_CONCURRENCY_LIMIT = 4

# SEC-ARGONSEMLOOP-9.13.0-P3-001 (AMD10-152): one semaphore PER running event loop, created lazily inside that loop
# (see the module docstring). Keyed by the loop object; a closed loop is dropped when the next new loop asks.
_argon2_semaphores: "dict[asyncio.AbstractEventLoop, asyncio.Semaphore]" = {}
_argon2_semaphores_lock = threading.Lock()


def _argon2_semaphore() -> "asyncio.Semaphore":
    """The Argon2 concurrency semaphore of the RUNNING event loop (created on first use in that loop)."""
    loop = asyncio.get_running_loop()
    with _argon2_semaphores_lock:
        semaphore = _argon2_semaphores.get(loop)
        if semaphore is None:
            for stale in [known for known in _argon2_semaphores if known.is_closed()]:
                del _argon2_semaphores[stale]
            semaphore = asyncio.Semaphore(ARGON2_VERIFY_CONCURRENCY_LIMIT)
            _argon2_semaphores[loop] = semaphore
        return semaphore

# SEC-ARGONOFFLOAD-9.13.0-P3-004 (AMD10-100): the longest a CANCELLED caller
# waits for its worker before abandoning the wait. A judgment call anchored on
# a measurement: 5 real Argon2id verifies (64 MiB) on the development host,
# unloaded (resource gate PASS, cpu 24-30%), took 0.156-0.188 s each (median
# 0.172 s); a whole real change-password (verify + hash) request took 0.359 s.
# 30 s is >150x that, so it only ever fires for a worker that is genuinely
# stuck (e.g. a hung OS keyring call), never for a slow-but-healthy hash. NOT
# measured: behaviour under heavy CPU contention -- the bound is a disclosed
# judgment call there, not a load measurement.
ARGON2_REJOIN_TIMEOUT_SECONDS: float = 30.0

# SEC-ARGONOFFLOAD-9.13.0-P3-005 (AMD10-100): see module docstring.
ARGON2_EXECUTOR_THREAD_PREFIX = "argon2-verify"
_argon2_executor_instance: "ThreadPoolExecutor | None" = None
_argon2_executor_lock = threading.Lock()

_T = TypeVar("_T")


def _argon2_executor() -> ThreadPoolExecutor:
    """The dedicated Argon2 pool, created on first use (never at import, so
    importing this module costs no threads)."""
    global _argon2_executor_instance
    executor = _argon2_executor_instance
    if executor is None:
        with _argon2_executor_lock:
            executor = _argon2_executor_instance
            if executor is None:
                executor = ThreadPoolExecutor(
                    max_workers=ARGON2_VERIFY_CONCURRENCY_LIMIT,
                    thread_name_prefix=ARGON2_EXECUTOR_THREAD_PREFIX,
                )
                _argon2_executor_instance = executor
    return executor


def _retrieve_exception(future: "asyncio.Future") -> None:
    """Done-callback: mark the worker's exception retrieved even when every
    waiter abandoned it, so asyncio never logs 'exception was never
    retrieved' for an abandoned wait."""
    if not future.cancelled():
        future.exception()


async def _bounded_rejoin(task: "asyncio.Future") -> None:
    """Waits for the (still-running, never-cancelled) worker after the caller
    was cancelled -- but never forever, and never swallowing anything except
    the worker's own exception, a timeout, or a further cancellation (all of
    which simply end the wait; the caller re-raises its ORIGINAL
    `CancelledError`). `KeyboardInterrupt`/`SystemExit` propagate."""
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=ARGON2_REJOIN_TIMEOUT_SECONDS)
    except (asyncio.CancelledError, Exception):
        pass


async def run_argon2_offloaded(fn: "Callable[[], _T]", *, at_dispatch: "Callable[[], None]" = lambda: None) -> "_T":
    """Runs `fn` on the dedicated Argon2 pool, bounded by the concurrency
    semaphore, shielded from the caller's cancellation. If the caller is
    cancelled the worker still runs to completion (a credential write is
    never aborted mid-flight) and the caller waits for it via
    `_bounded_rejoin()` before re-raising `CancelledError`.

    `at_dispatch` runs on the loop once a worker is free, and may raise to
    refuse: whatever the caller checked earlier can have changed in the queue."""
    async with _argon2_semaphore():
        at_dispatch()
        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()
        task: "asyncio.Future[_T]" = loop.run_in_executor(_argon2_executor(), context.run, fn)
        task.add_done_callback(_retrieve_exception)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await _bounded_rejoin(task)
            raise


# ISS-STATUSPOLLLANE-9.13.0-P3-001 (AMD10-152 round 2, Megumi B2 Finding 5): the session-liveness POLL's own lane.
#
# `/auth/status`, `/auth/continue` and `/auth/reauthenticate` read the owner's pepper state from control.db. Round 1 ran that
# read through `run_argon2_offloaded`, i.e. behind the four-permit Argon2 semaphore and the four-thread Argon2 pool, so a poll
# could queue behind four concurrent hashes, or behind a worker stuck in a hung keyring call, with no wait bound. The read now
# has its OWN small pool (two threads, no semaphore: the pool is the bound) and a BOUNDED wait. It is a read, so a caller that
# is cancelled or times out simply abandons it (nothing to rejoin; the worker finishes and its exception is retrieved), and a
# timeout is `cortex_degraded`, never a hang. Two threads are enough: the read is one control.db open plus one SELECT
# (0.021-0.028 s measured), and a poll that cannot get a thread inside the bound is refused rather than queued.
STATUS_READ_TIMEOUT_SECONDS: float = 10.0
STATUS_READ_EXECUTOR_THREAD_PREFIX = "auth-status"
STATUS_READ_WORKERS = 2
_status_executor_instance: "ThreadPoolExecutor | None" = None
_status_executor_lock = threading.Lock()


def _status_executor() -> ThreadPoolExecutor:
    global _status_executor_instance
    executor = _status_executor_instance
    if executor is None:
        with _status_executor_lock:
            executor = _status_executor_instance
            if executor is None:
                executor = ThreadPoolExecutor(
                    max_workers=STATUS_READ_WORKERS, thread_name_prefix=STATUS_READ_EXECUTOR_THREAD_PREFIX
                )
                _status_executor_instance = executor
    return executor


async def run_status_read_offloaded(fn: "Callable[[], _T]") -> "_T":
    """Runs the read-only `fn` on the status lane's own pool under `STATUS_READ_TIMEOUT_SECONDS`, independent of the Argon2
    semaphore and pool. Cancellation abandons the wait without cancelling the worker; a timeout raises `cortex_degraded`.
    The timeout is read at call time so a test can shrink it."""
    from cortex_ui.service.errors import CortexUIError, ErrorCode

    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    task: "asyncio.Future[_T]" = loop.run_in_executor(_status_executor(), context.run, fn)
    task.add_done_callback(_retrieve_exception)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=STATUS_READ_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail="status read exceeded its bounded wait") from None


# SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): see the module docstring for the choice of both numbers.
MAX_PASSWORD_CHARS = 1024
AUTH_BODY_MAX_BYTES = 16384


def password_exceeds_cap(value: object) -> bool:
    """True when `value` is a string longer than `MAX_PASSWORD_CHARS` characters. Callers check this BEFORE any hash
    or control.db read and choose the answer that fits the route (creation: validation; check: the uniform failure)."""
    return isinstance(value, str) and len(value) > MAX_PASSWORD_CHARS


async def read_capped_json_body(request, *, max_bytes: int = AUTH_BODY_MAX_BYTES) -> dict:
    """Reads the request body as a JSON OBJECT, refusing anything larger than `max_bytes` before it is parsed.

    The size is checked twice: a declared `Content-Length` over the cap is refused without reading a byte, and the stream
    itself is counted as it arrives (a body with no `Content-Length`, or a lying one, cannot slip past). Over the cap, an
    unparseable body and a non-object body are all `validation_failed`; `detail` is local-diagnostic text and never carries
    body content. The route taxonomy is imported lazily so this module stays free of it at import time."""
    from cortex_ui.service.errors import CortexUIError, ErrorCode

    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="request body too large")
        except ValueError:
            pass  # a malformed header is not trusted either way: the stream count below decides
    chunks: "list[bytes]" = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > max_bytes:
            raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="request body too large")
        chunks.append(chunk)
    try:
        data = json.loads(b"".join(chunks))
    except Exception as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"malformed JSON body: {exc}") from None
    if not isinstance(data, dict):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="request body must be a JSON object")
    return data


async def verify_password_with_shielded_bookkeeping(
    *,
    verify: "Callable[[], bool]",
    on_success: "Callable[[], None]",
    on_failure: "Callable[[], None]",
    at_dispatch: "Callable[[], None]" = lambda: None,
) -> bool:
    """Runs `verify()` on a worker thread (`asyncio.to_thread`) and, still ON
    THAT SAME THREAD, immediately calls `on_success()` or `on_failure()`
    depending on its boolean result -- see module docstring's P1 section for
    why the bookkeeping call must live INSIDE the threaded callable rather
    than after the `await`, and P3-001 for why this whole call is gated
    behind the module's shared Argon2 concurrency semaphore.

    If `verify()` raises, NEITHER `on_success` nor `on_failure` is called
    (matches every existing call site's own pre-remediation behavior: the
    three `Owner*Error` exceptions are a system-state failure, never counted
    against a session's lockout budget) and the exception propagates to the
    caller unchanged.

    If the AWAITING coroutine is cancelled while the background task is
    still running, this function catches that `CancelledError`, awaits the
    (still-running, shielded, never itself cancelled) background task to ITS
    OWN completion -- so `on_success`/`on_failure` has already fired, or the
    real exception has already been observed, by the time this function's
    own `except` block finishes -- and only THEN re-raises the original
    `CancelledError`, so cancellation still reaches the caller exactly once,
    just after the bookkeeping this function owns is guaranteed to have
    landed."""

    def _do_verify() -> bool:
        ok = verify()
        if ok:
            on_success()
        else:
            on_failure()
        return ok

    return await run_argon2_offloaded(_do_verify, at_dispatch=at_dispatch)


async def verify_with_lockout(
    *,
    lock_registry: SessionLockRegistry,
    key: str,
    is_locked_out: "Callable[[], bool]",
    verify: "Callable[[], bool]",
    on_success: "Callable[[], None]",
    on_failure: "Callable[[], None]",
    require_eligible: "Callable[[], None]" = lambda: None,
) -> bool:
    """Runs `is_locked_out()` -> `verify()` (worker thread) ->
    `on_success()`/`on_failure()` as ONE atomic sequence with respect to any
    OTHER caller using the same `(lock_registry, key)` pair -- see module
    docstring's P2 section. Raises `LockedOutError` if `is_locked_out()` is
    True once the lock is actually held (a SECOND, authoritative check --
    callers may still keep their own pre-existing early, lock-free
    `is_locked_out()` check before ever calling this function, for the
    identical fast-path behavior/ordering they had before this remediation;
    this call is what closes the actual race, not a replacement for that
    early exit).

    `require_eligible()` raises if the page or session behind the check has
    ended. It runs once the lock is held and again when a worker is free,
    because an ended one has no lockout counters left to charge."""
    async with lock_registry.acquire(key):
        require_eligible()
        if is_locked_out():
            raise LockedOutError()
        return await verify_password_with_shielded_bookkeeping(
            verify=verify, on_success=on_success, on_failure=on_failure, at_dispatch=require_eligible
        )


# ---------------------------------------------------------------------------
# AMD10-134 (ISS-LOGIN500RELAUNCH-9.13.0-001): the ONE shared handling of a momentary OS-keyring miss.
#
# `owner_identity.verify()` fetches the keyring pepper BEFORE it hashes; `cortex.crypto._keyring_get()` is fail-soft
# (any keyring exception -> None) and `verify()` turns that into `OwnerKeyringPepperUnavailableError`. On a loaded host
# (Windows Credential Manager under a many-worker batch) that is transient, yet every owner-password verify caller
# mapped it to HTTP 500 `internal_failure` after ~96 ms (shorter than one Argon2id hash) and logged nothing.
# `retry_on_pepper_unavailable()` re-runs the SAME awaitable verify -- which re-takes the per-session lock, re-checks the
# lockout, and records NOTHING for a system-state exception -- so a retry can neither leak nor spend the owner's guess
# budget. When the pepper is still unavailable after the last retry the failure is a typed, retryable
# `cortex_unavailable` (HTTP 503), never an `internal_failure` (500). Every other exception propagates unchanged.
# ---------------------------------------------------------------------------

#: Causes a retry cannot fix (set by `owner_identity.verify()` as `keyring_status`): the entry is absent, the
#: stored value is corrupt, or the `keyring` package is not installed. A read that RAISED ("error") may recover.
_PERSISTENT_PEPPER_STATUSES = frozenset({"absent", "corrupt", "no_backend"})

#: Pause before each bounded retry (total 0.6 s). Module-level so a test can shorten it.
PEPPER_RETRY_DELAYS_SECONDS: "tuple[float, ...]" = (0.05, 0.15, 0.4)


async def retry_on_pepper_unavailable(call, *, label: str):
    """`await call()`, retrying only on `OwnerKeyringPepperUnavailableError`. `label` is a short STATIC caller name
    (never request-derived) written with the exception TYPE only via the fail-soft leaf logger."""
    from cortex.errors import OwnerKeyringPepperUnavailableError
    from cortex_ui.fail_soft_log import log_fail_soft_exception_type
    from cortex_ui.service.errors import CortexUIError, ErrorCode

    attempt = 0
    while True:
        try:
            return await call()
        except OwnerKeyringPepperUnavailableError as exc:
            status = getattr(exc, "keyring_status", "error")
            persistent = status in _PERSISTENT_PEPPER_STATUSES
            # The hint is operator-facing (stderr only, static text). The wire carries the closed
            # `cortex_unavailable` code plus a whitelisted owner-facing sub-reason (`reason=` below, copy in
            # `ERROR_REASON_MESSAGE`): AMD10-109 part B, `ISS-AUTHZPEPPERRETRY-9.13.0-001`.
            hint = (
                f"{label}: owner keyring pepper is {status}; retrying cannot help -- run "
                "python dzp.py cortex-ui --reset-owner-password, or restore the keyring entry"
                if persistent
                else f"{label}: owner keyring pepper lookup failed; unlock or check the OS keyring if this persists"
            )
            log_fail_soft_exception_type(hint, exc)
            if persistent or attempt >= len(PEPPER_RETRY_DELAYS_SECONDS):
                # Two owner-facing reasons, chosen from the cause the exception already carries: the pepper
                # entry is gone / unusable / has no backend (only a reset fixes it) vs the keyring read raised
                # (unlock or check the OS keyring). Neither value names a path, an account or a secret.
                raise CortexUIError(
                    ErrorCode.CORTEX_UNAVAILABLE,
                    detail=status,
                    reason="keyring_pepper_missing" if persistent else "keyring_unreadable",
                ) from None
            await asyncio.sleep(PEPPER_RETRY_DELAYS_SECONDS[attempt])
            attempt += 1


def retry_on_pepper_unavailable_sync(call, *, label: str):
    """Synchronous twin of `retry_on_pepper_unavailable()` for the terminal owner-password reset ceremony
    (`launcher._run_reset_owner_password_cli`, AMD10-109 part B), which has no event loop. Same schedule
    (`PEPPER_RETRY_DELAYS_SECONDS`), same persistent-cause rule (`_PERSISTENT_PEPPER_STATUSES`), same
    exception-type-only logging. Unlike the async twin it re-raises the ORIGINAL
    `OwnerKeyringPepperUnavailableError` when it gives up: the CLI has no HTTP surface, so there is no typed
    `CortexUIError` to translate it into, and its caller already treats any exception as "could not tell"."""
    import time

    from cortex.errors import OwnerKeyringPepperUnavailableError
    from cortex_ui.fail_soft_log import log_fail_soft_exception_type

    attempt = 0
    while True:
        try:
            return call()
        except OwnerKeyringPepperUnavailableError as exc:
            status = getattr(exc, "keyring_status", "error")
            persistent = status in _PERSISTENT_PEPPER_STATUSES
            if persistent or attempt >= len(PEPPER_RETRY_DELAYS_SECONDS):
                log_fail_soft_exception_type(
                    f"{label}: owner keyring pepper is {status}; giving up after {attempt} retr"
                    f"{'y' if attempt == 1 else 'ies'}",
                    exc,
                )
                raise
            time.sleep(PEPPER_RETRY_DELAYS_SECONDS[attempt])
            attempt += 1
