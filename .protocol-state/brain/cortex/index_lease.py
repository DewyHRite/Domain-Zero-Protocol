"""AMD10-147 Step 6 (ISS-CAPACITYLEASE-9.13.0-001): the host capacity lease.

WHAT IT IS. Two fixed capacity classes, ``bulk`` (profiles ``ui`` and ``cli``) and ``light`` (``lifecycle`` and
``hook``), capacity ONE each, host-wide per OS user. A lease is a slot file ``<root>/<class>/index.lock`` published
and judged by ``cortex.index_lock``'s own primitives (atomic publish by ``os.link``, holder identity of pid, token,
creation time and host, a PROVABLY DEAD holder reaped at once, a VERIFIED LIVE holder never reaped by age, an
arbiter-guarded reap). It is a thin layer: no second copy of the staleness rules exists here.

WHERE. The root is OUTSIDE every Cortex data directory and outside the reach of ``brain purge-data-dir`` and
``brain repair-perms`` (``cortex.paths.host_lease_root``, a sibling of ``dzp-cortex``). This module reads NO
environment variable: the root is passed in. The lease is a cooperation mechanism between honest processes of one
OS user, NOT a security boundary against that user (the same user can already kill an indexer); another OS user
cannot reach the root.

WAITERS. A waiting profile writes a ticket ``<root>/<class>/wait/<utc_ns>-<pid>-<token8>`` carrying the waiter's
process identity (the same fields a lock records) and may take a free slot only as the OLDEST LIVE ticket; a
non-waiting profile may take a free slot only when no live waiter is queued. A ticket is live by the SAME rule a
lock is (``index_lock.lock_is_stale``: provably dead is stale at once, verified live is live, unverifiable falls
back to age) plus a hard age ceiling for a live pid that stopped refreshing it. A name or body that does not parse
is ignored, never an exception.

THE HANDLE. ``LeaseHandle`` is a small state machine under one lock (``pending`` -> ``consumed`` -> ``released``).
``consume()`` after the unconsumed-grant watchdog released the lease returns False, and the caller must treat False
as a refusal and start no work. A held lease owns two daemon threads named for it, a heartbeat and a watchdog; both
are cancelled by ``release()``.

WHAT IT DELETES. Only its own token's slot file (through ``LockHandle.release``), its own ticket, and
exact-pattern leftovers older than ``LEASE_SWEEP_AGE_S`` inside its own slot and wait directories. It never
removes a directory, never recurses, never deletes under the Cortex data root (rule G7). Directory creation is
only ever through ``recovery.ensure_owner_only_dir``, one level at a time.

DISCLOSED LIMITS (also in ``docs/guides/DZP_CORTEX.md``): scope is one OS user on one local disk; processes that
resolve a different root (WSL or a container with its own XDG path, a Store-packaged interpreter with a
virtualised %LOCALAPPDATA%) do not coordinate; the PID-namespace limitation of ``index_lock`` applies unchanged;
``os.link`` must work on the volume or acquisition fails closed. Check-then-use of the directory checks is not
atomic: closed against other OS users by owner-only permissions, open only against a same-user attacker.
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat as _stat
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from . import index_lock

__all__ = [
    "LEASE_CAPACITY",
    "CLASS_OF",
    "LEASE_STALE_S",
    "LEASE_HEARTBEAT_S",
    "LEASE_TICKET_STALE_S",
    "LEASE_TICKET_MAX_AGE_S",
    "LEASE_SWEEP_AGE_S",
    "UNCONSUMED_TTL_S",
    "LeaseRefused",
    "LeaseLost",
    "LeaseHandle",
    "acquire_lease",
    "sweep_leftovers",
]

LEASE_CAPACITY = {"bulk": 1, "light": 1}
CLASS_OF = {"ui": "bulk", "cli": "bulk", "lifecycle": "light", "hook": "light"}
LEASE_STALE_S = 60  # the age rule for a slot whose holder cannot be verified (heartbeat is 10 s)
LEASE_HEARTBEAT_S = 10
LEASE_TICKET_STALE_S = 45  # the age rule for a ticket whose waiter cannot be verified
LEASE_TICKET_MAX_AGE_S = 300.0  # a live pid that has not refreshed its ticket for this long is no longer waiting
LEASE_SWEEP_AGE_S = 600  # leftovers younger than this are never swept
UNCONSUMED_TTL_S = 300.0  # pinned equal to index_admission.GRANT_TTL_S by a test

_WAIT_DIR = "wait"
_TICKET_NAME_RE = re.compile(r"\A(\d{20})-(\d+)-([0-9a-f]{8})\Z")
_LEFTOVER_RES = (
    re.compile(r"\Aindex\.lock\.[0-9a-f]+\.tmp\Z"),
    re.compile(r"\Aindex\.lock\.[0-9a-f]+\.aside\Z"),
    re.compile(r"\Aindex\.lock\.arbiter\Z"),
)

# Fixed refusal wording: no path, no pid, no exception text ever (Megumi Item 13).
_DETAILS = {
    "LEASE_BUSY": "the host capacity lease for this kind of run is held by another run",
    "LEASE_TIMEOUT": "the host capacity lease did not become free before the wait ended",
    "LEASE_UNAVAILABLE": "the host capacity lease root cannot be used on this machine",
}


class LeaseRefused(Exception):
    """A lease was not granted. ``code`` is LEASE_BUSY, LEASE_TIMEOUT or LEASE_UNAVAILABLE; ``detail`` is a fixed string."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.detail = _DETAILS[code]
        super().__init__(self.detail)


class LeaseLost(RuntimeError):
    """The slot file no longer carries this lease's token, or the lease was already released."""


# ---------------------------------------------------------------------------
# platform seams (module attributes, so a test can stand in for another platform)
# ---------------------------------------------------------------------------


def _is_windows() -> bool:
    return sys.platform == "win32"


def _geteuid() -> int:
    return os.geteuid()  # POSIX only; never called on Windows


def _lstat(path):
    return os.lstat(path)


def _ensure_owner_only_dir(path) -> None:
    from . import recovery

    recovery.ensure_owner_only_dir(path)


def _verify_owner_only(path) -> bool:
    from . import recovery

    return bool(recovery.verify_owner_only(Path(path)))


def _owner_check_possible() -> bool:
    from .health import _owner_only_check_possible

    return bool(_owner_only_check_possible())


def _is_link_or_reparse(path) -> bool:
    from .repair import _is_link_or_reparse as _link

    return bool(_link(Path(path)))


# ---------------------------------------------------------------------------
# the root: created one level at a time, refused when it is a link or not ours
# ---------------------------------------------------------------------------


def _level_dirs(root: Path) -> list:
    levels = [root]
    for cls in LEASE_CAPACITY:
        levels.append(root / cls)
        levels.append(root / cls / _WAIT_DIR)
    return levels


def _prepare_root(root) -> "tuple[Path, list]":
    """Create (when missing) and verify every level of the lease tree. Returns ``(resolved_root, warning_codes)``
    or raises ``LeaseRefused("LEASE_UNAVAILABLE")`` having created nothing further. Each level is created by
    ``ensure_owner_only_dir`` on its own (on POSIX only the LEAF of a ``makedirs`` gets mode 0700). A link or
    reparse point at ANY level refuses on every platform; the owner-only verdict is a hard refusal on POSIX (our
    uid, no group or other write bit) and ADVISORY on Windows (``LEASE_ROOT_NOT_OWNER_ONLY`` /
    ``LEASE_ROOT_PERMS_UNVERIFIED``) because pywin32 is an optional extra and refusing there would brick every
    install without it."""
    warnings: list = []
    try:
        base = Path(root)
        for level in _level_dirs(base):
            if not os.path.lexists(level):
                _ensure_owner_only_dir(level)
            if _is_link_or_reparse(level):
                raise LeaseRefused("LEASE_UNAVAILABLE")
            if not level.is_dir():
                raise LeaseRefused("LEASE_UNAVAILABLE")
        # A linked INTERMEDIATE component of the root (a parent that is itself a link) would not show up as a link at
        # any level above, but it moves the real location: the root as given must be where it really is.
        if os.path.normcase(os.path.realpath(base)) != os.path.normcase(os.path.abspath(base)):
            raise LeaseRefused("LEASE_UNAVAILABLE")
        if _is_windows():
            if not _owner_check_possible():
                warnings.append("LEASE_ROOT_PERMS_UNVERIFIED")
            elif not all(_verify_owner_only(level) for level in _level_dirs(base)):
                warnings.append("LEASE_ROOT_NOT_OWNER_ONLY")
        else:
            euid = _geteuid()
            for level in _level_dirs(base):
                st = _lstat(level)
                if st.st_uid != euid or (st.st_mode & 0o022) != 0:
                    raise LeaseRefused("LEASE_UNAVAILABLE")
        return base.resolve(), warnings
    except LeaseRefused:
        raise
    except Exception:  # noqa: BLE001 - any failure to create or inspect the tree is "unavailable", fixed wording
        raise LeaseRefused("LEASE_UNAVAILABLE") from None


# ---------------------------------------------------------------------------
# tickets
# ---------------------------------------------------------------------------


def _ticket_record(path: Path) -> "Optional[tuple]":
    """``(sort_key, pid)`` for a ticket that PARSES, else None (ignored). A parseable ticket has a name of the
    exact shape and a JSON body that is an object carrying a token."""
    match = _TICKET_NAME_RE.match(path.name)
    if match is None:
        return None
    info = index_lock.read_lock_info(path)
    if not isinstance(info, dict) or info.get("_legacy") or "token" not in info:
        return None
    return match.group(1) + match.group(3), int(match.group(2))


def _ticket_is_live(path: Path, now: Optional[float] = None) -> bool:
    """Live = parses, is not stale by the lock rule (provably dead is stale at once, verified live is live,
    unverifiable falls back to age), and a live pid has refreshed it within the hard ceiling."""
    if _ticket_record(path) is None:
        return False
    try:
        age = (now if now is not None else time.time()) - path.stat().st_mtime
    except OSError:
        return False
    if age > LEASE_TICKET_MAX_AGE_S:
        return False
    return not index_lock.lock_is_stale(path, LEASE_TICKET_STALE_S, now=now)


def _live_tickets(wait_dir: Path) -> list:
    """The live tickets, oldest first, as ``(sort_key, path)``."""
    out = []
    try:
        names = sorted(os.listdir(wait_dir))
    except OSError:
        return out
    for name in names:
        path = wait_dir / name
        record = _ticket_record(path)
        if record is not None and _ticket_is_live(path):
            out.append((record[0], path))
    out.sort(key=lambda item: item[0])
    return out


def _write_ticket(wait_dir: Path) -> Path:
    token = uuid.uuid4().hex
    name = f"{time.time_ns():020d}-{os.getpid()}-{token[:8]}"
    path = wait_dir / name
    body = {
        "pid": os.getpid(),
        "token": token,
        "kind": "lease-ticket",
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "host": socket.gethostname(),
        "create_time": index_lock.process_create_time(os.getpid()),
    }
    # ISS-LEASEWAITERUNIONFAIL-9.13.0-001: the ticket appears under its final name only once its body is complete. An
    # empty file under the final name parses as "not a ticket" and is ignored, so a non-waiting caller arriving between
    # the create and the write (a starved thread on a loaded machine widens that window) would take a freed slot ahead
    # of this waiter. The temporary name never matches the ticket shape, so it is ignored, and ``sweep_leftovers``
    # removes it as a dead ticket if this process dies before the rename (only after its age floor, 600 s).
    # ``_remove_own_ticket`` is also used for this temporary file on a failure before the rename.
    tmp = wait_dir / f".{name}.tmp"
    fd = os.open(str(tmp), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(fd, json.dumps(body, sort_keys=True).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(path))
    except BaseException:
        _remove_own_ticket(tmp)
        raise
    return path


# ISS-LEASEORPHANTICKET-9.13.0-001: on Windows a concurrent reader of a ticket (``Path.read_bytes`` shares read and write
# but not delete) makes the owner's unlink fail with a sharing violation. Swallowing that left a LIVE ticket behind for up
# to LEASE_TICKET_MAX_AGE_S while the slot was free. The reader holds the file for microseconds, so a short bounded retry
# clears it; if it does not, the ticket is truncated (opening for write is allowed against readers that share write, and
# an empty body parses as "not a ticket", so it is ignored at once and ``sweep_leftovers`` removes it later). Worst case
# added to the release path: (_REMOVE_UNLINK_TRIES - 1 + _REMOVE_TRUNCATE_TRIES - 1) sleeps of _REMOVE_RETRY_S, i.e.
# 3 + 2 = 5 x 10 ms = 50 ms plus the syscalls. Nothing is held while sleeping.
_REMOVE_UNLINK_TRIES = 4
_REMOVE_TRUNCATE_TRIES = 3
_REMOVE_RETRY_S = 0.010


def _truncate_own_ticket(path: Path) -> bool:
    """Empty the file so it no longer parses as a ticket. True when it is empty or gone. Never raises an OSError."""
    for attempt in range(_REMOVE_TRUNCATE_TRIES):
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return True
        except OSError:
            fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            return True
        if attempt < _REMOVE_TRUNCATE_TRIES - 1:
            time.sleep(_REMOVE_RETRY_S)
    return False


def _remove_own_ticket(path: Optional[Path]) -> None:
    """The one place a ticket is deleted by its owner. Never raises an OSError, so it is safe in a ``finally``.
    Unlink with a bounded retry; if the file cannot be removed, truncate it (see the note above). The honest residual
    when both fail for the whole bound: the ticket stays live until its LEASE_TICKET_MAX_AGE_S ceiling."""
    if path is None:
        return
    for attempt in range(_REMOVE_UNLINK_TRIES):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt < _REMOVE_UNLINK_TRIES - 1:
                time.sleep(_REMOVE_RETRY_S)
    _truncate_own_ticket(path)


def _touch(path: Path) -> None:
    try:
        os.utime(path, None)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# leftovers
# ---------------------------------------------------------------------------


def _remove_leftover(path: Path) -> bool:
    """The one place a leftover is deleted: a regular file the caller already matched against an exact pattern."""
    try:
        path.unlink()
        return True
    except OSError:
        return False


def sweep_leftovers(root, *, now: Optional[float] = None, age_floor_s: float = LEASE_SWEEP_AGE_S) -> int:
    """Remove, non-recursively and only inside this tree's own slot and wait directories, files that are exact
    ``index_lock`` leftovers (``index.lock.<hex>.tmp``, ``index.lock.<hex>.aside``, ``index.lock.arbiter``) older
    than ``age_floor_s``, and tickets that are not live and are older than the floor. Never touches the live slot
    file, any other name, or any subdirectory. A root that does not exist is left alone. Returns the count."""
    base = Path(root)
    if not base.is_dir() or _is_link_or_reparse(base):
        return 0
    stamp = now if now is not None else time.time()
    removed = 0
    for cls in LEASE_CAPACITY:
        slot_dir = base / cls
        wait_dir = slot_dir / _WAIT_DIR
        for directory, is_wait in ((slot_dir, False), (wait_dir, True)):
            if not directory.is_dir() or _is_link_or_reparse(directory):
                continue
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                path = directory / name
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if not _stat.S_ISREG(st.st_mode) or stamp - st.st_mtime < age_floor_s:
                    continue
                if is_wait:
                    if _ticket_is_live(path, now=stamp):
                        continue
                elif not any(rx.match(name) for rx in _LEFTOVER_RES):
                    continue
                if _remove_leftover(path):
                    removed += 1
    return removed


# ---------------------------------------------------------------------------
# the handle
# ---------------------------------------------------------------------------

_PENDING, _CONSUMED, _RELEASED = "pending", "consumed", "released"


class LeaseHandle:
    """A held lease. States: ``pending`` (acquired, unconsumed), ``consumed`` (a run owns it), ``released``."""

    def __init__(
        self,
        *,
        profile: str,
        lease_class: str,
        stack: ExitStack,
        lock_handle,
        reason_codes: tuple,
        unconsumed_ttl_s: float,
        heartbeat_s: float,
    ) -> None:
        self.profile = profile
        self.lease_class = lease_class
        self.lease_id = uuid.uuid4().hex
        self.reason_codes = tuple(reason_codes)
        self._stack = stack
        self._lock_handle = lock_handle
        self._state = _PENDING
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._lost = False
        self._heartbeat_s = heartbeat_s
        self._beat_thread = threading.Thread(
            target=self._beat, name=f"lease-heartbeat-{self.lease_id}", daemon=True
        )
        self._watchdog = threading.Timer(unconsumed_ttl_s, self._on_watchdog)
        self._watchdog.name = f"lease-watchdog-{self.lease_id}"
        self._watchdog.daemon = True
        self._beat_thread.start()
        self._watchdog.start()

    # -- state ---------------------------------------------------------------

    @property
    def released(self) -> bool:
        with self._state_lock:
            return self._state == _RELEASED

    @property
    def consumed(self) -> bool:
        with self._state_lock:
            return self._state == _CONSUMED

    def consume(self) -> bool:
        """A run takes ownership: the watchdog is cancelled. True while the lease is held; False once it has been
        released (the watchdog won the race), and the caller must then treat the grant as refused."""
        with self._state_lock:
            if self._state == _RELEASED:
                return False
            self._state = _CONSUMED
        self._watchdog.cancel()
        return True

    def _on_watchdog(self) -> None:
        """The unconsumed-grant watchdog: releases a lease nobody consumed, and only that."""
        with self._state_lock:
            if self._state != _PENDING:
                return
        self.release()

    def check(self) -> None:
        """Raises ``LeaseLost`` unless the lease is still held and the slot file still carries our token."""
        if self.released:
            raise LeaseLost("this lease is not held")
        try:
            self._lock_handle.check()
        except index_lock.LockLost:
            self._lost = True
            raise LeaseLost("the lease slot was taken over") from None

    def release(self) -> None:
        """Idempotent, never raises. Cancels both threads, then frees the slot (only if the token is still ours)."""
        with self._state_lock:
            if self._state == _RELEASED:
                return
            self._state = _RELEASED
        self._stop.set()
        self._watchdog.cancel()
        try:
            self._stack.close()
        except Exception:  # noqa: BLE001 - a release must never raise into a refusal path
            pass
        me = threading.current_thread()
        for thread in (self._beat_thread, self._watchdog):
            if thread is not me and thread.is_alive():
                thread.join(timeout=2.0)

    def _beat(self) -> None:
        while not self._stop.wait(self._heartbeat_s):
            try:
                self._lock_handle.heartbeat()
            except index_lock.LockLost:
                self._lost = True
                return
            except Exception:  # noqa: BLE001 - a missed beat is retried at the next interval
                continue


# ---------------------------------------------------------------------------
# acquisition
# ---------------------------------------------------------------------------


def _try_take(slot_dir: Path, profile: str, stack: ExitStack):
    """One attempt at the slot file. Returns the (truthy) lock handle or None."""
    handle = stack.enter_context(
        index_lock.acquire_index_lock(slot_dir, stale_seconds=LEASE_STALE_S, kind=f"lease-{profile}")
    )
    return handle if handle else None


def acquire_lease(
    profile: str,
    root,
    *,
    deadline_at: Optional[float] = None,
    retry_s: float = 0.0,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    log_fn: Optional[Callable[[str], None]] = None,
    unconsumed_ttl_s: float = UNCONSUMED_TTL_S,
    heartbeat_s: float = LEASE_HEARTBEAT_S,
    root_overridden: bool = False,
) -> LeaseHandle:
    """Take the capacity lease for ``profile`` under ``root``, or raise ``LeaseRefused``.

    ``deadline_at is None`` (or ``retry_s <= 0``): ONE try, ``LEASE_BUSY`` if held or a live waiter is queued.
    Otherwise the caller WAITS: it queues a ticket, may take the slot only as the oldest live ticket, and gives up
    at ``deadline_at`` on ``clock_fn`` with ``LEASE_TIMEOUT``. ``LEASE_UNAVAILABLE`` means the root cannot be
    resolved, created or written (or ``os.link`` does not work): nothing further is created."""
    if profile not in CLASS_OF:
        raise ValueError(f"unknown lease profile {profile!r}")
    cls = CLASS_OF[profile]
    base, warnings = _prepare_root(root)
    if root_overridden:
        warnings.append("LEASE_ROOT_OVERRIDDEN")
    try:
        sweep_leftovers(base)
    except Exception:  # noqa: BLE001 - housekeeping must never stop an acquire
        pass
    slot_dir = base / cls
    wait_dir = slot_dir / _WAIT_DIR
    waiting = deadline_at is not None and retry_s > 0
    ticket: Optional[Path] = None
    stack = ExitStack()
    try:
        if not waiting:
            if _live_tickets(wait_dir):
                raise LeaseRefused("LEASE_BUSY")
            lock_handle = _try_take(slot_dir, profile, stack)
            if lock_handle is None:
                raise LeaseRefused("LEASE_BUSY")
        else:
            ticket = _write_ticket(wait_dir)
            my_key = _ticket_record(ticket)[0]
            while True:
                queue = _live_tickets(wait_dir)
                if queue and queue[0][0] == my_key:
                    lock_handle = _try_take(slot_dir, profile, stack)
                    if lock_handle is not None:
                        break
                now = clock_fn()
                if now >= deadline_at:
                    raise LeaseRefused("LEASE_TIMEOUT")
                _touch(ticket)
                sleep_fn(min(retry_s, max(0.0, deadline_at - now)))
        handle = LeaseHandle(
            profile=profile,
            lease_class=cls,
            stack=stack,
            lock_handle=lock_handle,
            reason_codes=tuple(warnings),
            unconsumed_ttl_s=unconsumed_ttl_s,
            heartbeat_s=heartbeat_s,
        )
        return handle
    except LeaseRefused:
        stack.close()
        raise
    except index_lock.IndexLockError:
        stack.close()
        raise LeaseRefused("LEASE_UNAVAILABLE") from None
    except BaseException:
        stack.close()
        raise
    finally:
        _remove_own_ticket(ticket)
