"""cortex_ui.service.service_lock -- wiring of the per-install SERVICE lock into the Cortex UI service
(AMD10-102a1, SEC-GATECOMMIT-9.13.0-P2-007, Megumi condition 7).

The primitive and the lock object live in `cortex.service_lock` (so `brain purge-data-dir` and
`brain recover` can probe the same lock without importing the UI package). This module is the glue:

  * `create_app()` ACQUIRES the lock BY DEFAULT and FAILS CLOSED (`ServiceLockHeld`). The only way to
    opt out is the explicit sentinel `NO_SERVICE_LOCK`. There is deliberately NO environment variable
    or config key that disables it: a switch an operator can flip from the environment is a bypass.
    The test suites opt out by setting `DEFAULT_SERVICE_LOCK_MODE` (the module default the parameter
    falls back to) to `NO_SERVICE_LOCK` in their conftest; production code never touches it.
  * The real launcher takes the lock BEFORE it binds the loopback socket (`acquire_for_launch`), so an
    ephemeral-port fallback can never let a second service start (spike B3), and hands the held lock to
    `create_app()`.
  * A direct `create_app()` caller whose data directory does not exist yet DEFERS acquisition to the
    first startup handler, after the sanctioned `cortex.paths.data_dir()` has created and registered the
    directory (the lock code never creates it, condition 7d).
  * A held-lock self-check (file-identity first, probe on a second descriptor second) runs at startup
    and on a timer (`SERVICE_LOCK_CHECK_SECONDS`). On failure the store gate refuses every
    non-`READ_CACHED` store route with "service lock lost, restart".
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from cortex.service_lock import (
    ServiceLock,
    ServiceLockError,
    ServiceLockHeld,
    ServiceLockPrimitive,
    ServiceLockUnavailable,
)

__all__ = [
    "ACQUIRE_SERVICE_LOCK",
    "DEFAULT_SERVICE_LOCK_MODE",
    "NO_SERVICE_LOCK",
    "SERVICE_LOCK_CHECK_SECONDS",
    "ServiceLockHeld",
    "ServiceLockState",
    "ServiceLockWatch",
    "UNSET",
    "acquire_for_launch",
    "release_service_lock",
    "resolve_for_app",
]

_log = logging.getLogger(__name__)

SERVICE_LOCK_CHECK_SECONDS = 30.0


class _Sentinel:
    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:  # pragma: no cover - debug convenience
        return self._name

    def __reduce__(self) -> str:  # singletons survive a copy
        return self._name


#: the explicit opt-out (tests only). Passing it to `create_app(service_lock=...)` skips the lock.
NO_SERVICE_LOCK = _Sentinel("NO_SERVICE_LOCK")
#: the explicit "take the lock" request (the production default).
ACQUIRE_SERVICE_LOCK = _Sentinel("ACQUIRE_SERVICE_LOCK")
#: `create_app`'s parameter default: "use `DEFAULT_SERVICE_LOCK_MODE`".
UNSET = _Sentinel("UNSET")

#: what `create_app()` does when the caller passed nothing. Production: acquire. A test conftest sets
#: this to `NO_SERVICE_LOCK`; a test that wants the real behaviour passes `ACQUIRE_SERVICE_LOCK`.
DEFAULT_SERVICE_LOCK_MODE: Any = ACQUIRE_SERVICE_LOCK

#: every lock this process holds, referenced at module level so a garbage-collected `app` can never
#: drop the OS lock behind the service's back (condition 12: "referenced on app.state and at module
#: level").
_LIVE_LOCKS: "set[ServiceLock]" = set()


def _register(lock: ServiceLock) -> None:
    _LIVE_LOCKS.add(lock)


def _unregister(lock: ServiceLock) -> None:
    _LIVE_LOCKS.discard(lock)


def release_service_lock(lock: ServiceLock) -> None:
    try:
        lock.release()
    finally:
        _unregister(lock)


class ServiceLockState:
    """What `app.state.service_lock_state` holds."""

    def __init__(self, mode: str, lock: "ServiceLock | None", *, owns_lock: bool = True) -> None:
        # mode: "held" | "deferred" (acquire in the first startup handler) | "disabled"
        self.mode = mode
        self.owns_lock = owns_lock
        self.lock = lock
        self.watch: "ServiceLockWatch | None" = None
        self.lost_reason: "str | None" = None

    def reported(self) -> bool:
        """What `gate.snapshot()["service_lock"]` shows: True only when the lock is genuinely held and
        has not been found lost. False for a disabled or deferred lock (the real state, not a hope)."""
        return bool(self.lock is not None and self.lock.held and self.lost_reason is None)

    def release(self) -> None:
        if self.watch is not None:
            self.watch.stop()
            self.watch = None
        lock, self.lock = self.lock, None
        if lock is not None and self.owns_lock:
            release_service_lock(lock)


def _effective_config(repo_root: Any, config: "dict | None") -> dict:
    """The configuration the service's routes will resolve the data directory with. `create_app()`'s
    routes use the caller's `config` when one was passed and otherwise `cortex.config.load(repo_root)`
    (which folds in DZP_CORTEX_DATA_DIR and the install-group settings); the lock must resolve the
    SAME directory the store lives in, never a different default."""
    if config is not None:
        return config
    from cortex import config as _cfgmod

    return _cfgmod.load(Path(repo_root))


def _nocreate_data_dir(repo_root: Any, config: "dict | None") -> "Path | None":
    """The data directory the service will use, resolved WITHOUT creating anything, or None when it
    cannot be resolved here (the first startup handler resolves it through the sanctioned path)."""
    try:
        from cortex import paths as _paths

        return Path(_paths.resolve_data_dir(repo_root, _effective_config(repo_root, config)))
    except Exception:  # noqa: BLE001 - deferral, not a failure: startup resolves it for real
        return None


def acquire_for_launch(
    repo_root: Any,
    config: "dict | None",
    *,
    primitive: "ServiceLockPrimitive | None" = None,
    mode: Any = UNSET,
) -> "ServiceLock | None":
    """The real launcher's acquisition, BEFORE the loopback socket is bound. Uses the SANCTIONED
    `cortex.paths.data_dir()` (which creates and registers the directory the way the service will on
    first use and applies the vanished-install guard), then takes the lock. Returns None when the
    effective mode is `NO_SERVICE_LOCK`. Raises `ServiceLockHeld` / `ServiceLockUnavailable`."""
    effective = DEFAULT_SERVICE_LOCK_MODE if mode is UNSET else mode
    if effective is NO_SERVICE_LOCK:
        return None
    from cortex import paths as _paths

    data_dir = _paths.data_dir(repo_root, _effective_config(repo_root, config), allow_unsafe=False)
    lock = ServiceLock(data_dir, primitive).acquire()
    _register(lock)
    return lock


def resolve_for_app(
    requested: Any,
    repo_root: Any,
    config: "dict | None",
    *,
    primitive: "ServiceLockPrimitive | None" = None,
) -> ServiceLockState:
    """`create_app()`'s decision. `requested` is `UNSET`, `NO_SERVICE_LOCK`, `ACQUIRE_SERVICE_LOCK`, or an
    already-held `ServiceLock` (the launcher's). Raises `ServiceLockHeld` when a live process owns the
    install (fail closed)."""
    if isinstance(requested, ServiceLock):
        owns_lock = requested not in _LIVE_LOCKS
        _register(requested)
        return ServiceLockState("held", requested, owns_lock=owns_lock)
    effective = DEFAULT_SERVICE_LOCK_MODE if requested is UNSET else requested
    if effective is NO_SERVICE_LOCK:
        return ServiceLockState("disabled", None)
    if effective is not ACQUIRE_SERVICE_LOCK:
        raise TypeError(
            "service_lock must be NO_SERVICE_LOCK, ACQUIRE_SERVICE_LOCK or a ServiceLock, "
            f"got {effective!r}"
        )
    data_dir = _nocreate_data_dir(repo_root, config)
    if data_dir is None or not data_dir.is_dir():
        # The directory does not exist yet (a fresh install): the first startup handler acquires, after
        # the sanctioned data_dir() has created it. The lock code never creates the directory itself.
        return ServiceLockState("deferred", None)
    lock = ServiceLock(data_dir, primitive).acquire()
    _register(lock)
    return ServiceLockState("held", lock)


def make_startup_handler(app: Any, state: ServiceLockState, repo_root: Any, config: "dict | None") -> Callable[[], None]:
    """The FIRST startup handler: completes a deferred acquisition, runs the self-check once (a failure
    aborts the start), and starts the timer."""

    def _startup() -> None:
        if state.mode == "disabled":
            return
        if state.lock is None:  # deferred
            from cortex import paths as _paths

            data_dir = _paths.data_dir(repo_root, _effective_config(repo_root, config), allow_unsafe=False)
            state.lock = ServiceLock(data_dir).acquire()
            state.mode = "held"
            _register(state.lock)
        ok, reason = state.lock.self_check()
        if not ok:
            raise ServiceLockUnavailable(f"service lock self-check failed at startup: {reason}")
        gate = getattr(app.state, "store_gate", None)

        def _lost(reason_text: str) -> None:
            state.lost_reason = reason_text
            _log.error("service lock lost: %s", reason_text)
            if gate is not None:
                gate.mark_service_lock_lost(reason_text)

        state.watch = ServiceLockWatch(state.lock, _lost, interval=SERVICE_LOCK_CHECK_SECONDS)
        state.watch.start()

    return _startup


def make_shutdown_handler(state: ServiceLockState) -> Callable[[], None]:
    return state.release


class ServiceLockWatch:
    """The 30 s held-lock self-check, on a daemon thread. `on_lost(reason)` is called once, then the
    watch ends (the gate stays closed until restart)."""

    def __init__(self, lock: ServiceLock, on_lost: Callable[[str], None], *, interval: float = SERVICE_LOCK_CHECK_SECONDS) -> None:
        self._lock = lock
        self._on_lost = on_lost
        self._interval = interval
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="cortex-ui-service-lock-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def check_now(self) -> bool:
        """One self-check; reports a loss through `on_lost`. Returns True while the lock is healthy."""
        ok, reason = self._lock.self_check()
        if not ok:
            try:
                self._on_lost(reason)
            except Exception:  # noqa: BLE001 - reporting must never kill the watch
                _log.exception("service lock loss handler failed")
        return ok

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            if not self.check_now():
                return
