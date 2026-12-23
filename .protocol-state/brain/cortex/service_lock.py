"""cortex.service_lock -- the per-install SERVICE lock (AMD10-102a1, SEC-GATECOMMIT-9.13.0-P2-007).

WHY. The store gate (`cortex_ui.service.store_gate`) is an IN-PROCESS control. A second Cortex UI
service process on the same install (a stale launcher, a second port, a different working copy) would
bypass it entirely and race the first on brain.db. This module is the cross-process half: ONE
exclusive OS lock per install, taken before the service binds a port or builds its gate, held for the
life of the process, released by the OS if the process dies (including `TerminateProcess` / `kill -9`).

PRIMITIVE (USER-approved ruling, Megumi 102a1 condition 7). Behind one interface,
`ServiceLockPrimitive`:
  - Windows: `msvcrt.locking(fd, LK_NBLCK, 1)` on the first byte of `<data_dir>/service.lock`.
    Measured (spike B): exactly one winner in 30 of 30 simultaneous starts, released by
    `TerminateProcess`, not inherited by a child (handles are non-inheritable), file unlink and replace
    refused while held, unaffected by an ephemeral-port fallback because the lock is taken first.
  - POSIX: `fcntl.flock(fd, LOCK_EX | LOCK_NB)` -- `flock`, NOT `lockf`: the held-lock probe on a
    SECOND descriptor in the same process relies on per-open-file-description conflict, which POSIX
    record locks (`lockf`) do not give inside one process -- on a descriptor opened with close-on-exec.

UNPROVEN ON POSIX (rule 8, ISS-POSIXRUNNER-9.13.0-001). This project's test matrix has no POSIX runner.
The POSIX branch is covered by a HERMETIC test with an injected fake `fcntl` module: it proves the BRANCH
LOGIC (a non-blocking exclusive request is made, close-on-exec is set, the probe uses a second
descriptor, release closes it) and does NOT prove OS behaviour. POSIX release on `kill -9` and
non-inheritance by a forked child are UNPROVEN until a runner exists. No skip site was added for it.

IDENTITY. The lock file holds nothing the lock depends on. A best-effort sidecar
`service.lock.info` (pid, port, started) is written AFTER the lock is held, only to give a refusal its
identity ("last recorded holder": it is best effort and may be stale).

SELF-CHECK (condition 7b). The PRIMARY check is that our descriptor is still open (`fstat` succeeds)
and its file identity equals the PATH's identity (a same-user unlink/replace of the lock file would
otherwise let a second service take a lock on a different inode). The probe -- try the lock on a second
descriptor; it must be DENIED -- is secondary: if the probe ever ACQUIRES, it releases at once and the
check FAILS CLOSED. A denied probe alone cannot tell "ours" from "someone else took it after we lost
it", which is why identity comes first.

THE LOCK NEVER CREATES THE DATA DIRECTORY (condition 7d). It is given a directory that already exists;
if it does not, it raises `ServiceLockUnavailable` and the caller defers to the sanctioned
initialisation path (`cortex.paths.data_dir`, which owns the vanished-install guard, the install marker
and the ledger). The names this module writes are registered in `KNOWN_RUNTIME_FILES` below so the
data-directory checks never report them as foreign.
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

LOCK_FILE_NAME = "service.lock"
INFO_FILE_NAME = "service.lock.info"

# Every runtime (non-content) file name the Cortex runtime creates inside a data directory, as glob
# patterns. A data-directory check that wants to recognise "ours" consults `is_known_runtime_file`.
# `IGNORABLE_FOR_EMPTINESS` is the strict subset a stale copy of which does NOT make a directory
# "non-empty" for `brain recover --from-mirror`: ONLY the two service-lock names, and only while no
# service holds the lock (`lock_is_held`). A restore marker or a staged partial is NEVER ignorable.
KNOWN_RUNTIME_FILES = (
    "index.lock",
    "index.lock.*.tmp",
    "index-inflight.json",
    "index-progress.json",
    "index-progress.json.*.tmp",
    "restore-pending.json",
    "brain.db.restore-*.partial",
    LOCK_FILE_NAME,
    INFO_FILE_NAME,
    INFO_FILE_NAME + ".*.tmp",
    "index.lock.arbiter",
    "index.lock.*.aside",
)
IGNORABLE_FOR_EMPTINESS = (LOCK_FILE_NAME, INFO_FILE_NAME)


def is_known_runtime_file(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in KNOWN_RUNTIME_FILES)


class ServiceLockError(RuntimeError):
    """Base class."""


class ServiceLockHeld(ServiceLockError):
    """Another process holds the install's service lock. `holder` is the sidecar's LAST RECORDED
    holder (best effort, possibly stale or empty)."""

    def __init__(self, message: str, holder: "dict | None" = None) -> None:
        super().__init__(message)
        self.holder = holder or {}


class ServiceLockUnavailable(ServiceLockError):
    """The lock could not be taken for a reason other than a live holder (the directory is missing,
    the file cannot be opened, the platform has no primitive)."""


# ---------------------------------------------------------------------------
# The primitive interface and its two implementations
# ---------------------------------------------------------------------------


class ServiceLockPrimitive:
    """acquire / probe / release / identity behind one interface. Subclasses implement `_try_lock`
    and `_unlock`; everything else is shared so the Windows and POSIX branches differ only in the
    syscall."""

    name = "abstract"

    # -- syscall layer (overridden) -------------------------------------------
    def _open(self, path: str) -> int:
        raise NotImplementedError

    def _try_lock(self, fd: int) -> bool:
        """True if the exclusive non-blocking lock was taken, False if it is held elsewhere."""
        raise NotImplementedError

    def _unlock(self, fd: int) -> None:
        raise NotImplementedError

    # -- shared ---------------------------------------------------------------
    def acquire(self, path: "str | Path") -> "int | None":
        """Opens `path` (creating the FILE, never its directory) and takes the exclusive lock.
        Returns the descriptor, or None when another holder owns it. The descriptor is
        non-inheritable."""
        fd = self._open(str(path))
        try:
            if self._try_lock(fd):
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
        return None

    def probe_denied(self, path: "str | Path") -> bool:
        """Tries the lock on a SECOND descriptor. True = denied (somebody holds it, which for a
        healthy holder is us). False = the probe ACQUIRED it: it is released and closed immediately,
        and the caller must treat that as 'we do not hold the lock'."""
        fd = self._open(str(path))
        try:
            if self._try_lock(fd):
                try:
                    self._unlock(fd)
                except OSError:
                    pass
                return False
            return True
        finally:
            os.close(fd)

    def release(self, fd: int) -> None:
        try:
            self._unlock(fd)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    @staticmethod
    def identity(fd_or_path: "int | str | Path") -> "tuple[int, int]":
        """(st_dev, st_ino) of an open descriptor or a path. Raises OSError when it cannot be read."""
        st = os.fstat(fd_or_path) if isinstance(fd_or_path, int) else os.stat(str(fd_or_path))
        return (int(st.st_dev), int(st.st_ino))


class WindowsMsvcrtPrimitive(ServiceLockPrimitive):
    name = "msvcrt"

    def __init__(self, msvcrt_module: Any = None) -> None:
        if msvcrt_module is None:
            import msvcrt as msvcrt_module  # type: ignore[no-redef]
        self._m = msvcrt_module

    def _open(self, path: str) -> int:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.set_inheritable(fd, False)
        except OSError:
            pass
        return fd

    def _try_lock(self, fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            self._m.locking(fd, self._m.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(self, fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        self._m.locking(fd, self._m.LK_UNLCK, 1)


class PosixFlockPrimitive(ServiceLockPrimitive):
    """`fcntl.flock` with a close-on-exec descriptor. `fcntl_module` is injectable so the branch logic
    is tested hermetically on every platform; real-syscall behaviour is UNPROVEN (module docstring)."""

    name = "flock"

    def __init__(self, fcntl_module: Any = None) -> None:
        if fcntl_module is None:
            import fcntl as fcntl_module  # type: ignore[no-redef]
        self._f = fcntl_module

    def _open(self, path: str) -> int:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.set_inheritable(fd, False)
        except OSError:
            pass
        # Belt and braces for a platform whose os.open ignores O_CLOEXEC: set FD_CLOEXEC explicitly.
        try:
            flag = self._f.fcntl(fd, self._f.F_GETFD)
            self._f.fcntl(fd, self._f.F_SETFD, flag | self._f.FD_CLOEXEC)
        except (OSError, AttributeError):
            pass
        return fd

    def _try_lock(self, fd: int) -> bool:
        try:
            self._f.flock(fd, self._f.LOCK_EX | self._f.LOCK_NB)
        except (BlockingIOError, PermissionError):
            return False
        except OSError as exc:
            import errno

            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        return True

    def _unlock(self, fd: int) -> None:
        self._f.flock(fd, self._f.LOCK_UN)


def default_primitive() -> ServiceLockPrimitive:
    if os.name == "nt":
        return WindowsMsvcrtPrimitive()
    return PosixFlockPrimitive()


# ---------------------------------------------------------------------------
# The lock object
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_holder_info(data_dir: "str | Path") -> "dict | None":
    """The sidecar's LAST RECORDED holder, or None. Best effort: it may be stale (a holder that was
    killed leaves it behind) or empty; callers label it 'last recorded holder'."""
    try:
        raw = (Path(data_dir) / INFO_FILE_NAME).read_bytes()[:4096]
        info = json.loads(raw.decode("utf-8", "replace"))
        return info if isinstance(info, dict) else None
    except (OSError, ValueError):
        return None


def describe_holder(info: "dict | None") -> str:
    if not info:
        return "last recorded holder: unknown"
    return (
        f"last recorded holder: pid {info.get('pid')}, port {info.get('port')}, "
        f"started {info.get('started')}"
    )


class ServiceLock:
    """One acquired (or acquirable) per-install service lock."""

    def __init__(self, data_dir: "str | Path", primitive: "ServiceLockPrimitive | None" = None) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / LOCK_FILE_NAME
        self.info_path = self.data_dir / INFO_FILE_NAME
        self.primitive = primitive or default_primitive()
        self._fd: "int | None" = None
        self._identity: "tuple[int, int] | None" = None
        self.lost_reason: "str | None" = None

    # -- state ----------------------------------------------------------------
    @property
    def held(self) -> bool:
        return self._fd is not None and self.lost_reason is None

    def acquire(self) -> "ServiceLock":
        """Takes the lock or raises. `ServiceLockHeld` when a live process owns it,
        `ServiceLockUnavailable` when the directory is missing or the file cannot be opened."""
        if self._fd is not None:
            raise ServiceLockUnavailable("this ServiceLock already holds the lock")
        if not self.data_dir.is_dir():
            raise ServiceLockUnavailable(
                f"the Cortex data directory {self.data_dir} does not exist; the service lock never "
                "creates it (it defers to cortex.paths.data_dir)"
            )
        try:
            fd = self.primitive.acquire(self.path)
        except OSError as exc:
            raise ServiceLockUnavailable(f"could not open or lock {self.path}: {exc}") from exc
        if fd is None:
            holder = read_holder_info(self.data_dir)
            raise ServiceLockHeld(
                f"another Cortex UI service already holds this install's service lock "
                f"({self.path}); {describe_holder(holder)}",
                holder,
            )
        self._fd = fd
        self.lost_reason = None
        try:
            self._identity = self.primitive.identity(fd)
        except OSError as exc:
            self.release()
            raise ServiceLockUnavailable(f"could not read the identity of {self.path}: {exc}") from exc
        self.record_holder()
        return self

    def record_holder(self, port: "int | None" = None) -> None:
        """Best-effort sidecar write (pid, port, started). Never raises; the lock does not depend on it."""
        info = {"pid": os.getpid(), "port": port, "started": _utc_now()}
        previous = None
        if port is not None:
            previous = read_holder_info(self.data_dir)
            if previous and previous.get("pid") == os.getpid() and previous.get("started"):
                info["started"] = previous["started"]
        try:
            tmp = self.data_dir / f"{INFO_FILE_NAME}.{os.getpid()}.tmp"
            tmp.write_bytes(json.dumps(info).encode("utf-8"))
            os.replace(tmp, self.info_path)
        except OSError:
            pass

    #: Maki finding 2 (AMD10-102a1): an OSError during the self-check (an antivirus scanner or a sync
    #: client holding the file for a moment) is confirmed once after this many seconds before the lock is
    #: marked lost, because a lost lock closes every store route until a restart. "The probe acquired the
    #: lock" and "the file was replaced" are DEFINITIVE and are never retried.
    transient_retry_seconds = 1.0

    def self_check(self) -> "tuple[bool, str]":
        """(ok, reason). PRIMARY: our descriptor is open and its identity equals the path's.
        SECONDARY: a probe on a second descriptor is denied. A definitive failure marks the lock lost at
        once; a transient OSError is re-checked once after `transient_retry_seconds`."""
        if self._fd is None:
            return self._fail("the service lock is not held")
        verdict, reason = self._check_once()
        if verdict == "transient":
            if self.transient_retry_seconds > 0:
                time.sleep(self.transient_retry_seconds)
            verdict, reason = self._check_once()
        if verdict == "ok":
            return True, ""
        return self._fail(reason)

    def _check_once(self) -> "tuple[str, str]":
        """('ok', '') | ('definitive', reason) | ('transient', reason)."""
        try:
            held_identity = self.primitive.identity(self._fd)
        except OSError as exc:
            return "transient", f"the service lock descriptor is no longer valid ({exc})"
        try:
            path_identity = self.primitive.identity(self.path)
        except OSError as exc:
            return "transient", f"the service lock file is gone or unreadable ({exc})"
        if held_identity != path_identity or (self._identity is not None and held_identity != self._identity):
            return "definitive", "the service lock file was replaced; this process no longer holds the live lock"
        try:
            denied = self.primitive.probe_denied(self.path)
        except OSError as exc:
            return "transient", f"the service lock probe failed ({exc})"
        if not denied:
            return "definitive", "the service lock probe ACQUIRED the lock, so this process did not hold it"
        return "ok", ""

    def _fail(self, reason: str) -> "tuple[bool, str]":
        self.lost_reason = reason
        return False, reason

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            self.primitive.release(fd)

    def report(self) -> "dict[str, Any]":
        return {
            "held": self.held,
            "path": str(self.path),
            "primitive": self.primitive.name,
            "lost_reason": self.lost_reason,
        }


def lock_is_held(data_dir: "str | Path", primitive: "ServiceLockPrimitive | None" = None) -> bool:
    """True when some process holds `<data_dir>/service.lock`. Never creates the file or the
    directory: an absent lock file is 'not held'. Fails SAFE toward 'held' when the file exists but
    the probe cannot run (a caller using this to refuse a destructive act must refuse)."""
    path = Path(data_dir) / LOCK_FILE_NAME
    if not path.exists():
        return False
    prim = primitive or default_primitive()
    try:
        return prim.probe_denied(path)
    except OSError:
        return True
