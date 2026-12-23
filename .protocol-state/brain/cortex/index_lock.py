"""Host-independent index.lock ownership (ISS-HOOKNOENFORCE-9.13.0-P2-001), with
LOCK IDENTITY (AMD10-102a1: SEC-GATECOMMIT-9.13.0-P2-006, -P2-008, -P1-002).

Historically, `<data_dir>/index.lock` was created and removed ENTIRELY by the
external SessionEnd hook scripts (`scripts/brain-index-hook.ps1` /
`.sh`), around their own `[System.Diagnostics.Process]::Start(...)` /
`"$DZP_PYTHON" ... index --incremental` launch of `brain.py`. That design has
a proven gap: if the hook's OWN host process (the pwsh/bash process running
the hook script) is killed externally BEFORE its `finally`/`trap` cleanup
runs -- observed live 2026-09-04, 2026-09-11, 2026-09-15, `index.log` silent
since 2026-09-04T11:20 despite those recurrences -- the lock is never
released by anything, regardless of whether the CHILD (the actual indexer)
completed successfully or not. The child's own lifecycle is entirely
independent of its parent's lifecycle (an orphaned child process keeps
running on both Windows and POSIX), so lock ownership living OUTSIDE the
child is the single point of failure.

Every writing `brain.py index` invocation holds `<data_dir>/index.lock`
inside the process doing the indexing. The same lock coordinates with
Forget and other store operations. The legacy `--own-lock` flag preserves
the hooks' historical fail-soft exit on contention.

LOCK IDENTITY (AMD10-102a1; revision 1 section 4.6, Megumi conditions 1-2 and 5):
  * The file holds JSON `{pid, token, kind, started_utc, host, create_time}`.
    `kind` says WHO holds it (`indexer`, `backup`, `restore`, `rebuild-job`, `compact`,
    `reset`, `forget`, `cli`), so a skipped index can say why.
  * PUBLISHED ATOMICALLY: the JSON is written to a private `index.lock.<uuid>.tmp`,
    fsynced, then `os.link`ed to `index.lock` (fails if the name exists). There is no
    instant at which `index.lock` exists but is empty and looks like an unowned legacy
    lock. If `os.link` fails for any reason other than "exists" (no hard links on this
    filesystem) acquisition FAILS CLOSED with `IndexLockError`; there is no non-atomic
    fallback.
  * RELEASE unlinks only when the file still carries THIS holder's token, and never gives up silently
    (ISS-SLOTRELEASEORPHAN-9.13.0-001): the token read and the unlink are retried (`_RELEASE_ATTEMPTS`, spaced
    `_RELEASE_RETRY_DELAY_S`); a lock verified ours whose unlink keeps failing (a Windows sharing violation) is
    TRUNCATED, which makes it a legacy lock the age rule reaps; a lock that stays unreadable is untouched and
    recorded in `_PENDING_RELEASES`, retried by this process's next acquire or release. A foreign token is never
    unlinked or truncated. RESIDUAL: a truncated data-directory (`rebuild-job`) lock is reclaimed by the 900 s age
    rule, so the UI rebuild and the hooks are refused or skipped for up to 900 s (fail-closed); it is deliberately
    NOT backdated, because a path-based `os.utime` after the handle closes would reopen the swap window. `O_NOFOLLOW`
    on the truncating open is POSIX-only hardening: the `os` module has no such flag on Windows, where it is 0.
  * STALENESS (AMD10-140 Part C, ISS-KILLEDSERVICEINDEXLOCK-9.13.0-001): the recorded identity is
    consulted BEFORE the age gate. A holder that is provably dead (same host, the pid is not
    running, or it runs with a different process creation time: a recycled pid) makes the
    lock stale AT ONCE, whatever its age, provided the lock recorded a creation time (a
    complete identity): a service killed mid-rebuild no longer blocks a relaunch for 900 s.
    A VERIFIED live holder (the pid answers AND the recorded creation time reads back now and
    matches) is never reaped however old: its heartbeat is the liveness signal and a hung but
    live holder stays visible ("held by pid N"); no ceiling is added, because reaping a live
    indexer risks two writers on one index. Everything that cannot be verified keeps the age
    rule: an empty or unparseable legacy lock, a lock recorded on another host, a platform
    where liveness cannot be asked, a dead pid with no recorded creation time, and a live pid
    whose creation time was not recorded or cannot be read now. On POSIX a creation-time
    mismatch alone is trusted only once the lock is a few seconds old (the computed time moves
    with the wall clock). The reap re-judges under the arbiter (below), so a first look that
    has gone stale never takes a lock a live holder re-created.
  * DISCLOSED LIMITATION (SEC-KILLEDSERVICEINDEXLOCK-9.13.0-P3-001, Megumi condition C1): the
    dead-holder verdict trusts the pid recorded in a lock whose `host` equals this machine's
    hostname. A LIVE holder in a different PID namespace that shares the hostname and the data
    directory (WSL2, or a container pointed at the same data directory through an explicit
    DZP_CORTEX_DATA_DIR) is invisible to `pid_alive` here, so its lock reads as dead at once and
    can be reaped while it is still indexing. Before AMD10-140 Part C the 900 s age gate plus the
    60 s heartbeat protected that holder; that protection is gone for this one topology. The
    likelihood is low (default data directories are per OS, so it needs a deliberately shared
    one) and SQLite still serialises the writes. Future fix: record a boot or PID-namespace
    identity in the lock and treat a mismatch as age-only, or require a missed-heartbeat floor
    before a dead verdict.
  * REAP is atomic: rename the stale file aside, re-check the renamed file, delete it;
    if it turns out fresh (a live holder heartbeated meanwhile) put it back by exclusive
    create, and if that name is taken leave the aside file and say so.
  * HEARTBEAT: every holder compares the token before refreshing the mtime; a mismatch
    marks the lock LOST and the holder aborts at its next checkpoint (`handle.check()`
    raises `LockLost`). REPLACE re-reads the token immediately before `os.replace`.
  * ONE staleness constant, `INDEX_LOCK_STALE_SECONDS`, imported by every other site.
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Optional

# ONE staleness constant (900 s). `cortex.recover.clear_stale_lock`, `cortex_trigger._lock_is_stale`
# and `Store.compact`'s default import or are pinned equal to it by tests.
INDEX_LOCK_STALE_SECONDS = 900
STALE_SECONDS = INDEX_LOCK_STALE_SECONDS  # historical name, kept for existing importers
HEARTBEAT_SECONDS = 60  # a holder refreshes at least this often (staleness is 15x that)

# EXIT CODES of `brain.py index` that look alike and mean different things (Maki 3 / Megumi 4):
#   75 = EX_TEMPFAIL: ADMISSION refused (the machine is too busy), reported with numbers.
#   76 = the index.lock is held by someone else and the caller ASKED to be told (`--report-lock-held`).
#   77 = the run OWNED the lock, then lost it (another process took it over) and STOPPED at the next
#        window boundary without stamping `last_index` (AMD10-102a2, SEC-GATECOMMIT-9.13.0-P3-012).
# The hooks omit that flag and keep their historical exit 0 for 76. All three live here so they cannot drift.
INDEX_EXIT_ADMISSION_REFUSED = 75
INDEX_EXIT_LOCK_HELD = 76
INDEX_EXIT_LOCK_LOST = 77

KIND_INDEXER = "indexer"
KIND_REBUILD_JOB = "rebuild-job"  # the Cortex UI's background rebuild (AMD10-102a2)
LOCK_FILE_NAME = "index.lock"
INFLIGHT_MARKER_NAME = "index-inflight.json"
PROGRESS_FILE_NAME = "index-progress.json"
PROGRESS_INTERVAL_S = 2.0  # the least time between two writes in one phase
PROGRESS_PHASES = ("discover", "window", "waiting_for_store", "finalize")
_CREATE_TIME_TOLERANCE_SECONDS = 2.0
# AMD10-140 Part C (ISS-KILLEDSERVICEINDEXLOCK-9.13.0-001): POSIX computes a process creation time as
# `btime + start_ticks / hz`, and `btime` moves when the wall clock is stepped, so a creation-time MISMATCH alone is
# trusted there only once the lock is older than this floor. A pid that is not running is still dead at once.
_POSIX = os.name != "nt"
_POSIX_MISMATCH_AGE_FLOOR_SECONDS = 5.0


class IndexLockError(RuntimeError):
    """Acquisition failed closed (for example the filesystem cannot hard-link)."""


class LockLost(RuntimeError):
    """The lock file no longer carries this holder's token: another process took it."""


# ---------------------------------------------------------------------------
# Process liveness (typed private WinDLL on Windows; os.kill(pid, 0) on POSIX)
# ---------------------------------------------------------------------------

_win_cache: "dict[str, object]" = {}


def _win_api():
    if _win_cache:
        return _win_cache
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # PRIVATE handle: never ctypes.windll
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    k32.GetProcessTimes.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    _win_cache.update(ctypes=ctypes, wintypes=wintypes, k32=k32)
    return _win_cache


def pid_alive(pid: int) -> "bool | None":
    """True/False when it can be told, None when it cannot (then the caller falls back to age only)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        if os.name == "nt":
            api = _win_api()
            ctypes, wintypes, k32 = api["ctypes"], api["wintypes"], api["k32"]
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                err = ctypes.get_last_error()
                if err == 5:  # ACCESS_DENIED: the process exists
                    return True
                if err == 87:  # INVALID_PARAMETER: no such process
                    return False
                return None
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return None
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    except Exception:  # noqa: BLE001 - liveness is best effort
        return None


def process_create_time(pid: int) -> "float | None":
    """Seconds since the epoch the process was created, or None when it cannot be read."""
    try:
        if os.name == "nt":
            api = _win_api()
            ctypes, wintypes, k32 = api["ctypes"], api["wintypes"], api["k32"]
            handle = k32.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
                ok = k32.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
                )
                if not ok:
                    return None
                ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                return ticks / 10_000_000 - 11_644_473_600  # 100 ns since 1601 -> unix seconds
            finally:
                k32.CloseHandle(handle)
        stat_path = Path(f"/proc/{pid}/stat")
        if stat_path.exists():
            fields = stat_path.read_text().rsplit(")", 1)[1].split()
            start_ticks = int(fields[19])
            hz = os.sysconf("SC_CLK_TCK")
            boot = next(
                (int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime")),
                None,
            )
            return None if boot is None else boot + start_ticks / hz
    except Exception:  # noqa: BLE001
        return None
    return None


# ---------------------------------------------------------------------------
# Reading and judging a lock file
# ---------------------------------------------------------------------------


def _read_lock_info_ex(path: Path) -> "tuple[dict | None, bool]":
    """`(info, read_failed)`: `info` is exactly what `read_lock_info` returns, and `read_failed` is True only when
    the legacy record came from an OSError on the read (a momentary share violation, an antivirus scan), never from
    the file's own content (empty, unparseable, token-less) or from the file being absent."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None, False
    except OSError:
        return {"_legacy": True}, True
    if not raw.strip():
        return {"_legacy": True}, False
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {"_legacy": True}, False
    return (data if isinstance(data, dict) and "token" in data else {"_legacy": True}), False


def read_lock_info(path: Path) -> "dict | None":
    """None when the file does not exist; `{"_legacy": True}` for an empty or unparseable file
    (an old-format lock) or a read that failed with an OSError; otherwise the parsed JSON object."""
    return _read_lock_info_ex(path)[0]


#: SEC-INDEXJOB-9.13.0-P3-002: how long `LockHandle._token_matches` waits before its ONE second look at a lock file
#: whose first read failed with an OSError. A module constant so a test can see it; `_sleep` is the seam a test
#: replaces so no real time passes.
_TOKEN_REREAD_DELAY_S = 0.05
_sleep = time.sleep


def lock_is_stale(path: Path, stale_seconds: int = INDEX_LOCK_STALE_SECONDS, now: "float | None" = None) -> bool:
    """See the module docstring's STALENESS rule. Never raises.

    AMD10-140 Part C: the recorded identity is consulted BEFORE the age gate. A holder that is provably dead makes
    the lock stale at once (a service killed mid-rebuild no longer blocks a relaunch for `stale_seconds`); only a
    VERIFIED live holder (the pid answers AND the recorded creation time reads back now and matches) protects a lock
    from the age rule, and then without limit (its heartbeat is the liveness signal); anything that cannot be
    verified keeps the age rule."""
    try:
        age = (now if now is not None else time.time()) - Path(path).stat().st_mtime
    except OSError:
        return False
    info = read_lock_info(path)
    if info is None:
        return False
    aged = age > stale_seconds
    if info.get("_legacy"):
        return aged  # an empty/unparseable legacy lock: age only
    host = info.get("host")
    if host and host != socket.gethostname():
        return aged  # another host's pid cannot be asked about
    pid = info.get("pid")
    alive = pid_alive(pid) if isinstance(pid, int) and not isinstance(pid, bool) else None  # P3-005: JSON `true` is not a pid
    if alive is None:
        return aged  # liveness cannot be asked on this platform: age only
    recorded = info.get("create_time")
    has_recorded = isinstance(recorded, (int, float)) and not isinstance(recorded, bool)
    if not alive:
        # Provably dead. "At once" needs a COMPLETE identity (a recorded creation time); an incomplete one keeps age.
        return True if has_recorded else aged
    if not has_recorded:
        return aged  # nothing to verify the live pid against: age applies
    current = process_create_time(pid)
    if current is None:
        return aged  # cannot be read now (access denied on a recycled pid, ...): age applies
    if abs(current - recorded) > _CREATE_TIME_TOLERANCE_SECONDS:
        # a recycled pid: the original holder is dead. On POSIX the computed time can drift with the wall clock.
        if _POSIX and age <= _POSIX_MISMATCH_AGE_FLOOR_SECONDS:
            return aged
        return True
    return False  # verified live: visible, never reaped


def _lock_age_seconds(path: Path) -> float:
    try:
        return time.time() - Path(path).stat().st_mtime
    except OSError:
        return 0.0


def holder_summary(path: Path, now: "float | None" = None) -> "dict | None":
    """Who holds the lock: `{kind, pid, age_s, live}` or None when there is no lock."""
    info = read_lock_info(path)
    if info is None:
        return None
    try:
        age = (now if now is not None else time.time()) - Path(path).stat().st_mtime
    except OSError:
        age = 0.0
    if info.get("_legacy"):
        return {"kind": KIND_INDEXER, "pid": None, "age_s": age, "legacy": True}
    pid = info.get("pid")
    return {
        "kind": str(info.get("kind", KIND_INDEXER)),
        "pid": pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        "age_s": age,
        "legacy": False,
    }


def inflight_marker_holder(data_dir) -> "dict | None":
    """The second, independent signal (delta item 4): `index-inflight.json`, written by
    `cortex_trigger._run_index_owned` the instant its child was launched, names a LIVE pid other
    than this process. Returns `{pid, age_s}` or None."""
    path = Path(data_dir) / INFLIGHT_MARKER_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = int(data.get("pid"))
    except Exception:  # noqa: BLE001
        return None
    if pid == os.getpid() or pid_alive(pid) is not True:
        return None
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        age = 0.0
    return {"pid": pid, "age_s": age}


def write_progress(data_dir, *, phase: str, files_done: int, files_total: int) -> bool:
    """ISS-INDEXBLIND-9.13.1-P2-001: publish how far THIS process's index run has got, beside `index.lock`, so
    another process can read it. Numbers and a fixed phase word only; `files_done` counts from 1 and is the file
    being worked on. The run's lock token is saved with them when this process holds the lock. Best effort: never raises, because telemetry must not stop an index; False = not saved.
    Nothing removes the file; `read_progress` decides whose run it describes."""
    path = Path(data_dir) / PROGRESS_FILE_NAME
    tmp = path.with_name(f"{PROGRESS_FILE_NAME}.{uuid.uuid4().hex}.tmp")
    created = False
    try:
        lock = read_lock_info(path.with_name(LOCK_FILE_NAME)) or {}
        token = lock.get("token") if lock.get("pid") == os.getpid() else None
        with open(tmp, "x", encoding="utf-8") as handle:  # "x": never follow or reuse an existing name
            created = True
            json.dump(
                {"pid": os.getpid(), "token": token, "phase": phase, "files_done": files_done, "files_total": files_total},
                handle,
            )
        os.replace(tmp, path)
        return True
    except Exception:  # noqa: BLE001 - includes a reader holding the file open on Windows; the next write retries
        if created:  # only this call's own file
            try:
                tmp.unlink()
            except OSError:
                pass
        return False


def read_progress(data_dir) -> "dict | None":
    """`{phase, files_done, files_total, age_s}` for the run holding `index.lock`, or None. The file must name the
    lock holder's pid and lock token, and be no older than the lock (one second allows for file-time rounding), so an
    earlier run's numbers are never shown for a new one, even from the same process. Anything malformed is None. No pid
    or token is returned."""
    path = Path(data_dir) / PROGRESS_FILE_NAME
    try:
        lock = read_lock_info(Path(data_dir) / LOCK_FILE_NAME)
        with open(path, "rb") as handle:
            data = json.loads(handle.read(4096))
            written = os.fstat(handle.fileno()).st_mtime
        started = datetime.fromisoformat(lock["started_utc"]).timestamp()
        done, total, phase = data["files_done"], data["files_total"], data["phase"]
        if (
            data["pid"] != lock["pid"]
            or not lock["token"]
            or data["token"] != lock["token"]
            or written < started - 1.0
            or phase not in PROGRESS_PHASES
            or type(done) is not int
            or type(total) is not int
            or not 0 <= done <= total
        ):
            return None
        return {"phase": phase, "files_done": done, "files_total": total, "age_s": max(0, int(time.time() - written))}
    except Exception:  # noqa: BLE001 - an advisory signal
        return None


ARBITER_SUFFIX = ".arbiter"
_ARBITER_WAIT_SECONDS = 5.0
_ARBITER_STALE_SECONDS = 30.0


def _arbiter_acquire(arbiter: Path, wait_s: float = _ARBITER_WAIT_SECONDS) -> bool:
    """Toji finding 201 (AMD10-102a1 round 1): stale-lock ARBITRATION is serialized through one exclusive
    file, `index.lock.arbiter`, created with O_EXCL and held only for the few syscalls of a reap. Two reapers
    can therefore never interleave an observe / rename / publish sequence over the same stale lock. An
    arbiter older than 30 s belongs to a crashed reaper and is removed. False = could not become the
    arbiter in time: the caller does NOT reap (the safe direction: the stale lock stays in place)."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(str(arbiter), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                if time.time() - arbiter.stat().st_mtime > _ARBITER_STALE_SECONDS:
                    arbiter.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
            continue
        except OSError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            os.close(fd)
        return True


def _file_identity(path: Path) -> "tuple[int, int, int] | None":
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))


def _reap(lock: Path, stale_seconds: int, log: "Callable[[str], None] | None") -> bool:
    """Arbitrated, identity-bound reap. True when the lock name is free afterwards.

    The caller's earlier staleness observation is NOT trusted: the arbiter is taken first and staleness is
    re-observed INSIDE it, together with the file's identity (inode, mtime_ns, size). The rename-aside
    happens only if the file at the name is still that exact file, and the renamed-aside file is checked
    again afterwards (a fresh live lock that slipped in is put back exclusively)."""
    arbiter = lock.with_name(f"{LOCK_FILE_NAME}{ARBITER_SUFFIX}")
    if not _arbiter_acquire(arbiter):
        if log:
            log("index lock: could not become the reap arbiter in time; the lock was left in place")
        return False
    try:
        if not lock.exists():
            return True
        # SEC-KILLEDSERVICEINDEXLOCK-9.13.0-P3-003: capture the identity BEFORE judging, so the rename below is bound
        # to the very file that was judged stale (a lock replaced after the verdict no longer matches).
        observed = _file_identity(lock)
        if not lock_is_stale(lock, stale_seconds):
            return False  # replaced by a fresh/live lock since the caller looked: leave it
        aside = lock.with_name(f"{LOCK_FILE_NAME}.{uuid.uuid4().hex}.aside")
        if observed is None or _file_identity(lock) != observed:
            return False
        try:
            os.replace(str(lock), str(aside))
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if lock_is_stale(aside, stale_seconds):
            try:
                aside.unlink()
            except OSError:
                pass
            return True
        # a live holder refreshed it between our read and the rename: put it back, exclusively
        try:
            os.link(str(aside), str(lock))
            aside.unlink()
        except FileExistsError:
            if log:
                log(f"index lock: a fresh lock was found while reaping and its name is already taken; left {aside.name}")
        except OSError:
            pass
        return False
    finally:
        try:
            arbiter.unlink()
        except OSError:
            pass


def reap_stale(data_dir, ttl_seconds: int = INDEX_LOCK_STALE_SECONDS) -> "tuple[bool, str]":
    """`cortex.recover.clear_stale_lock`'s engine. Returns (removed, message)."""
    lock = Path(data_dir) / LOCK_FILE_NAME
    if not lock.exists():
        return (False, "no index.lock present")
    try:
        age = time.time() - lock.stat().st_mtime
    except OSError as exc:
        return (False, f"could not read index.lock: {exc}")
    stale = lock_is_stale(lock, ttl_seconds)
    if age < ttl_seconds and not stale:
        return (False, f"index.lock is fresh (age={age:.0f}s < {ttl_seconds}s) — NOT reaped")
    if not stale:
        summary = holder_summary(lock) or {}
        return (
            False,
            f"index.lock is held by a live process (pid {summary.get('pid')}, "
            f"{summary.get('kind')}, no heartbeat for {age:.0f}s) — NOT reaped",
        )
    if _reap(lock, ttl_seconds, None):
        why = "its holder is no longer running" if age < ttl_seconds else "no heartbeat"
        return (True, f"reaped stale index.lock (age={age:.0f}s; {why})")
    return (False, "could not reap index.lock")


# ---------------------------------------------------------------------------
# The handle and the context manager
# ---------------------------------------------------------------------------


#: ISS-SLOTRELEASEORPHAN-9.13.0-001 (Megumi option A). `LockHandle.release` used to give up silently when the token
#: read failed twice or the unlink raised (a Windows sharing violation from a concurrent `read_bytes`), leaving a file
#: that held this process's LIVE pid and token: `lock_is_stale` never reaps a verified-live holder, so a long-lived
#: process (the UI service) kept the capacity class refused until restart. Now: up to `_RELEASE_ATTEMPTS` looks, spaced
#: `_RELEASE_RETRY_DELAY_S` (nothing held between them; the worst-case added delay is (attempts - 1) * delay = 0.2 s
#: plus the I/O itself); a lock whose token is VERIFIED ours but cannot be unlinked is truncated so it parses as a
#: legacy lock and the existing age rule reaps it; a lock that stays unreadable is left untouched and recorded in
#: `_PENDING_RELEASES`, retried by this process's next acquire or release. No lock-format change.
_RELEASE_ATTEMPTS = 6
_RELEASE_RETRY_DELAY_S = 0.04
_PENDING_MAX = 32
_PENDING_RELEASES: "dict[tuple[str, str], bool]" = {}  # (path, token) -> True, insertion ordered
_PENDING_GUARD = threading.Lock()  # protects only the dict operations; never held across I/O or a sleep
_TRUNCATE_READ_LIMIT = 1 << 20


def _truncate_owned(path: Path, token: str) -> str:
    """Empty `path` ONLY if the very file object opened here still carries `token`. Returns "truncated", "gone"
    (no file), "foreign" (another token or not a lock record: left byte-identical) or "failed" (could not open,
    read or truncate: left as it is). `O_NOFOLLOW` where the platform has it. The only truncation in this module."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "failed"
    try:
        raw = b""
        while len(raw) <= _TRUNCATE_READ_LIMIT:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            raw += chunk
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return "foreign"
        if not isinstance(data, dict) or data.get("token") != token:
            return "foreign"
        os.ftruncate(fd, 0)
        return "truncated"
    except OSError:
        return "failed"
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _release_file(path: Path, token: str, attempts: int) -> str:
    """Remove `path` if it is this holder's lock. Returns "gone", "foreign" (not ours: untouched), "truncated"
    (ours, unlink kept failing, emptied so the age rule can reap it), "unreadable" or "failed" (ours could not be
    proven or handled: untouched, caller records it as pending). Every attempt re-reads and re-verifies the token."""
    verified_ours = False
    for attempt in range(max(1, attempts)):
        if attempt:
            _sleep(_RELEASE_RETRY_DELAY_S)
        info, read_failed = _read_lock_info_ex(path)
        if read_failed:
            continue
        if info is None:
            return "gone"
        if info.get("token") != token:
            return "foreign"
        verified_ours = True
        try:
            Path(path).unlink()
            return "gone"
        except FileNotFoundError:
            return "gone"
        except OSError:
            continue
    if verified_ours:
        result = _truncate_owned(path, token)
        return "unreadable" if result == "failed" else result
    return "unreadable"


def _pending_add(path_s: str, token: str, log: "Callable[[str], None] | None") -> None:
    """Record (path, token) as an orphan this process must retry. At the cap the OLDEST entry is dropped and the
    drop is logged (its orphan is then not retried by this process)."""
    evicted = 0
    with _PENDING_GUARD:
        _PENDING_RELEASES.pop((path_s, token), None)
        _PENDING_RELEASES[(path_s, token)] = True
        while len(_PENDING_RELEASES) > _PENDING_MAX:
            _PENDING_RELEASES.pop(next(iter(_PENDING_RELEASES)))
            evicted += 1
    if evicted and log:
        log("index lock release: too many unreleased locks recorded; the oldest is no longer retried by this process")


def _note_release_outcome(path: Path, token: str, outcome: str, log: "Callable[[str], None] | None") -> None:
    if outcome == "truncated":
        if log:
            log("index lock release: the lock file could not be removed; emptied it so the age rule reclaims it")
    elif outcome == "unreadable":
        _pending_add(str(path), token, log)
        if log:
            log("index lock release: the lock file could not be read or removed; left in place and retried later")


def _retry_pending_releases(log: "Callable[[str], None] | None" = None) -> None:
    """One look per recorded orphan of THIS process (called by every acquire and release): the self-heal for a
    release that gave up. Never touches a file whose token is not the recorded one. Each entry is CLAIMED (popped
    under the guard) before its I/O and put back only if it is still unreadable, so one token is processed by one
    thread at a time."""
    with _PENDING_GUARD:
        items = list(_PENDING_RELEASES)
        for key in items:
            _PENDING_RELEASES.pop(key, None)
    remaining = list(items)
    try:
        while remaining:
            path_s, token = remaining[0]
            outcome = _release_file(Path(path_s), token, 1)
            remaining.pop(0)
            if outcome == "unreadable":
                _pending_add(path_s, token, log)
            elif outcome == "truncated" and log:
                log("index lock release: a lock left by an earlier release was emptied so the age rule reclaims it")
    finally:
        # an unexpected exception must not drop claimed entries: the one that raised and the unprocessed rest go back
        for path_s, token in remaining:
            _pending_add(path_s, token, log)


class LockHandle:
    """What `acquire_index_lock` yields. Truthy exactly when the lock is held by this process."""

    def __init__(self, path: Path, token: str, kind: str, acquired: bool, holder: "dict | None") -> None:
        self.path = path
        self.token = token
        self.kind = kind
        self.acquired = acquired
        self.holder = holder  # who blocked us, when not acquired
        self.lost = False
        self._released = False
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None
        self._log: "Callable[[str], None] | None" = None

    def __bool__(self) -> bool:
        return self.acquired and not self._released

    def _token_matches(self) -> bool:
        """True when the file still carries our token. A read that fails with an OSError (a momentary share
        violation) gets exactly ONE second look after `_TOKEN_REREAD_DELAY_S`; a second failure is a real loss.
        An absent file, a readable foreign token and an old-format legacy file are answers, not errors: no retry
        (SEC-INDEXJOB-9.13.0-P3-002). The reaper's reads (`_reap`, `lock_is_stale`) are deliberately not retried."""
        info, read_failed = _read_lock_info_ex(self.path)
        if read_failed:
            _sleep(_TOKEN_REREAD_DELAY_S)
            info, _read_failed_again = _read_lock_info_ex(self.path)
        return bool(info) and info.get("token") == self.token

    def check(self) -> None:
        """Raises `LockLost` unless the file still carries our token. REPLACE calls this
        immediately before `os.replace`."""
        if not self.acquired or self._released:
            raise LockLost("this index lock is not held")
        if not self._token_matches():
            self.lost = True
            raise LockLost("the index lock was taken over by another process")

    def heartbeat(self) -> None:
        """Compare the token FIRST, then refresh the mtime. A mismatch marks the lock lost."""
        self.check()
        try:
            os.utime(self.path, None)
        except OSError:
            pass

    def start_heartbeat(self, interval_s: float = HEARTBEAT_SECONDS, log: "Callable[[str], None] | None" = None) -> None:
        if self._thread is not None or not self.acquired:
            return
        self._log = log

        def _beat() -> None:
            while not self._stop.wait(interval_s):
                try:
                    self.heartbeat()
                except LockLost:
                    if self._log:
                        self._log("index lock lost: another process took the lock; this holder must stop")
                    return

        self._thread = threading.Thread(target=_beat, name="index-lock-heartbeat", daemon=True)
        self._thread.start()

    def release(self) -> None:
        if self._released or not self.acquired:
            return
        self._released = True
        self._stop.set()
        # ISS-SLOTRELEASEORPHAN-9.13.0-001: release must never abandon an owned lock silently. Ownership-safe (a lock
        # another holder now owns is never touched), but bounded retries, a truncate fallback and a pending record
        # replace the two old silent give-ups (a token read that failed twice; an unlink that raised).
        outcome = _release_file(self.path, self.token, _RELEASE_ATTEMPTS)
        _note_release_outcome(self.path, self.token, outcome, self._log)
        _retry_pending_releases(self._log)


def make_lock_loss_hook(
    handle, *, min_interval_s: float = 0.0, clock: "Callable[[], float]" = time.monotonic
) -> "Callable[[object], None]":
    """SEC-GATECOMMIT-9.13.0-P3-012 (AMD10-102a2): a `cortex.ingest` WINDOW HOOK that stops an index run whose
    `index.lock` was taken over.

    The heartbeat thread already notices a lost lock but can only log it. This hook runs on the indexing thread
    before every window and re-reads the lock token (`handle.check()`); a lock that no longer carries this holder's
    token raises `IndexInterrupted("lock_lost")`, which `ingest.index` turns into a partial report with no
    `last_index` stamp. `min_interval_s` throttles the read (0.0 = every call); the window boundary is the
    only place a stop can be honoured, so a throttle only delays detection by at most that interval plus one
    window."""
    last = {"at": None}

    def _hook(info) -> None:
        now = clock()
        if last["at"] is not None and now - last["at"] < min_interval_s:
            return None
        last["at"] = now
        try:
            handle.check()
        except LockLost as exc:
            from .ingest import IndexInterrupted  # lazy: ingest imports far more than this module needs

            raise IndexInterrupted("lock_lost", str(exc)) from None
        return None

    return _hook


def _publish(lock: Path, token: str, kind: str) -> bool:
    """Write the full JSON to a private temp, fsync, `os.link` it to the lock name. True when we
    now hold it, False when the name existed. Any other failure raises (fail closed)."""
    tmp = lock.with_name(f"{LOCK_FILE_NAME}.{uuid.uuid4().hex}.tmp")
    payload = {
        "pid": os.getpid(),
        "token": token,
        "kind": kind,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "host": socket.gethostname(),
        "create_time": process_create_time(os.getpid()),
    }
    fd = os.open(str(tmp), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
    try:
        try:
            os.write(fd, json.dumps(payload, sort_keys=True).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(str(tmp), str(lock))
        except FileExistsError:
            return False
        except OSError as exc:
            raise IndexLockError(
                f"index.lock could not be published atomically ({type(exc).__name__}); this filesystem "
                "may not support hard links. Refusing to fall back to a non-atomic create."
            ) from exc
        return True
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _skip_message(holder: "dict | None") -> str:
    """The index.log line for a skip. A skip because a backup, restore or rebuild holds the lock must
    NOT read as the benign 'concurrent run': it begins with the health check's warning marker and
    does not contain the benign phrase (Megumi 3, SEC-GATECOMMIT-9.13.0-P2-008)."""
    kind = (holder or {}).get("kind", KIND_INDEXER)
    if kind == KIND_INDEXER or (holder or {}).get("legacy"):
        return "index hook skipped; lock exists (concurrent run)"
    age = (holder or {}).get("age_s", 0.0)
    return f"index hook skipped; index not refreshed: lock held by {kind} for {age:.0f}s"


@contextmanager
def acquire_index_lock(
    data_dir,
    *,
    stale_seconds: int = INDEX_LOCK_STALE_SECONDS,
    log: "Callable[[str], None] | None" = None,
    kind: str = KIND_INDEXER,
) -> Iterator[LockHandle]:
    """Atomically acquire `<data_dir>/index.lock` for the lifetime of this `with` block, releasing it
    (only if the token is still ours) in a `finally` that runs regardless of what happens to any
    PARENT process that launched us.

    Yields a `LockHandle`: truthy when the lock is held (proceed), falsy when a live holder owns it
    (skip; `handle.holder` says who). A non-indexer `kind` (a backup, restore, compact, reset...) is
    also refused while the in-flight marker names a live indexer. Log lines mirror the historical
    wording for an indexer holder; a non-indexer holder gets a warning-class line."""
    data_dir = Path(data_dir)
    # ISS-INSTALLLOCKLATE-9.13.0-001: never recreate a purged install directory. A path under the per-user
    # Cortex root that is missing is created only while its install root still exists, under the sibling install
    # lock (paths.ensure_install_child_dir); any other path is created exactly as before.
    from . import paths as _paths

    _paths.ensure_install_child_dir(data_dir, make=lambda p: p.mkdir(parents=True, exist_ok=True))
    lock = data_dir / LOCK_FILE_NAME
    _retry_pending_releases(log)
    token = uuid.uuid4().hex
    handle = LockHandle(lock, token, kind, False, None)
    handle._log = log  # the release/orphan lines reach the caller's log even when no heartbeat is started
    try:
        if kind != KIND_INDEXER:
            marker = inflight_marker_holder(data_dir)
            if marker is not None:
                handle.holder = {"kind": KIND_INDEXER, "pid": marker["pid"], "age_s": marker["age_s"], "legacy": False}
                yield handle
                return
        acquired = _publish(lock, token, kind)
        if not acquired:
            if lock_is_stale(lock, stale_seconds):
                if log:
                    reason = (
                        f"age > {stale_seconds}s"
                        if _lock_age_seconds(lock) > stale_seconds
                        else "its holder is no longer running"
                    )
                    log(f"index hook: reaping stale lock ({reason}); retrying acquire")
                if _reap(lock, stale_seconds, log):
                    acquired = _publish(lock, token, kind)
                    if not acquired and log:
                        log("index hook skipped; lock re-acquired by concurrent run after reap")
            else:
                handle.holder = holder_summary(lock)
                if log and kind == KIND_INDEXER:
                    log(_skip_message(handle.holder))
        handle.acquired = acquired
        if not acquired and handle.holder is None:
            handle.holder = holder_summary(lock)
        yield handle
    finally:
        handle.release()
