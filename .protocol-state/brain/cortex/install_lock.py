"""G1/G2 concurrency guard -- Cortex data-directory install lock (AMD10-55
batch 3, `ISS-LIVEDATADIRDELETE-9.13.0-001`, `SEC-DATADIRGUARD-9.13.0-P3-002`
/ `SEC-DATADIRGUARD-9.13.0-P3-003`).

Two independent races were disclosed (and deferred) in AMD10-55 batch 1/2:

  - P3-002 (F6): `cortex.install_marker.ensure_marker()` is a plain
    read-decide-write sequence with no synchronization. Two processes racing
    to FIRST-OPEN the same brand-new data directory can both observe "no
    marker yet", independently decide a `kind` from their OWN process's
    environment, and both call `write_marker()` -- the LAST writer wins,
    regardless of which decision was "correct" for that directory. In the
    dangerous direction this can leave a genuinely LIVE install's marker
    reading `kind="throwaway"`, which is exactly the G1 anti-spoofing
    invariant the module's own docstring calls "the critical anti-spoofing
    rule".
  - P3-003 (F7): `cortex.recover.safe_remove_data_dir()` reads the marker,
    the ledger, and `control/control.db` to DECIDE whether a target is safe
    to remove, then calls `shutil.rmtree()` -- with no lock held across that
    span. A concurrent `cortex.paths.data_dir()` open of the SAME directory
    (which writes a fresh marker/ledger record the moment it recreates the
    directory) can interleave between the decision and the delete.

This module closes BOTH races with ONE mechanism: a short-lived, per-data-
directory advisory lock file (`.dzp-cortex-guard.lock`, deliberately
DISTINCT from `cortex.index_lock`'s `index.lock` -- a different purpose, a
different holder-lifetime, must never contend with an in-progress index
run). `cortex.paths.data_dir()`'s marker-write step and
`cortex.recover.safe_remove_data_dir()`'s decide-then-delete span both
acquire THIS SAME lock (keyed on the resolved data directory path), so a
creator and a deleter of the same directory can never interleave with each
other, and two racing creators serialize their marker read-decide-write
sequence instead of both writing independently.

Deliberately modeled on `cortex.index_lock.acquire_index_lock()`'s own
atomic-touch-then-reap-stale pattern (own `try`/`finally` release, ownership-
safe cleanup, best-effort staleness reaping) but as its own, separate module:
the two locks protect different invariants, have very different expected
hold times (this one: a single marker write or delete decision, sub-second
in the overwhelming common case; `index_lock`: a full incremental index run,
potentially minutes), and must never be confused for one another by a future
reader of either module.

Never raises for an expected I/O condition (missing/unwritable directory) --
matching this codebase's established "typed result (here: a bool yield),
never an exception, for a non-exceptional filesystem condition" convention.
An OPENER (`data_dir()`) that cannot acquire the lock within
`timeout_seconds` proceeds UNLOCKED rather than hanging or raising: this is
advisory, best-effort concurrency HARDENING of an already-narrow window, not
a hard mutual-exclusion guarantee an ordinary `data_dir()` caller should ever
be made to block indefinitely for. A PURGE is different
(`ISS-PURGEUNLOCKED-9.13.0-001`, owner decision "Fail closed"): `recover.
safe_remove_data_dir()` checks the yielded bool and REFUSES
(`install-lock-unavailable`, nothing deleted) when it is False.

SIBLING LOCK (`ISS-INSTALLLOCKRACE-9.13.0-001`): the per-data-directory lock
file above lives INSIDE the directory it guards, and `safe_remove_data_dir()`
deletes that directory (lock file included) while holding it. A `data_dir()`
open racing a purge therefore lost its lock file to `rmtree`, proceeded
UNLOCKED, and either wrote a marker into a deleted directory (returning a
path that no longer exists) or created its lock inside the half-deleted
directory so the purge's final `rmdir` failed with WinError 145. The race
callers now pass `lock_file=sibling_lock_path(data_dir)`: a lock file in the
PARENT directory, named after the data directory, which no purge deletes, and
which is held across the existence check, the directory creation and the
marker decision (`data_dir()`) or across the marker read and the `rmtree`
(`safe_remove_data_dir()`). The ledger lock (`lock_filename=`) is unchanged.

HOLDER IDENTITY (`ISS-INSTALLLOCKKILLSTALL-9.13.0-001`, AMD10-140 Part A): the
sibling lock is taken on EVERY `data_dir()` call, and a process killed while it
holds it (TerminateProcess on Windows runs no `finally`) used to leave an EMPTY
file no contender could tell from a live holder's. It was reaped only by age
(`STALE_SECONDS`, 30 s) while each contender waited 5 s per call, so a relaunch
of a killed service burned 4 x 5 s = its whole 20 s readiness budget. The holder
now writes `{pid, create_time, host}` into the lock right after creating it
(`cortex.index_lock`'s own liveness primitives, not a second implementation). A
contender that finds the lock judges it: `dead` (reaped at once) when the holder
is provably gone on this host, the pid is not running or runs with a different
process creation time (a recycled pid); `live` only when the pid answers AND the
recorded creation time reads back NOW and matches; `unknown` for everything else
(legacy empty or unparseable lock, another host, a pid that cannot be asked
about, a creation time that was not recorded or cannot be read). Only `live`
protects a lock from the age rule, and even a verified live holder's lock is
reaped past `LIVE_HOLDER_CEILING_SECONDS` (no lock is immortal); `unknown` keeps
the age rule (`STALE_SECONDS`). On POSIX a creation-time mismatch alone is not
trusted until the lock is a few seconds old (the computed time moves with the
wall clock). Reapers are serialised through `<lock>.arbiter` (the
`cortex.index_lock` pattern): the lock is re-read and re-judged under the
arbiter and unlinked directly only if still reapable; a reaper that cannot
become the arbiter does not reap. A lock that cannot be unlinked stays.

NEVER PUBLISHED EMPTY (`ISS-INSTALLLOCKEMPTYORPHAN-9.13.0-P2-001`): the identity
write above was a SECOND step after `touch()`, so a process killed between the two
still left an empty lock (the same 20 s stall; measured in the e2e lane 2026-11-13,
login-recovery B3 "does not refire"). An empty lock cannot be attributed to a dead
holder (`_holder_state("")` stays `unknown`, deliberately), so it waits out the age
rule. The create is now ONE atomic step: the identity and a per-acquire nonce are
written to a private temp file `<lock.name>.<nonce>.tmp` in the same directory
(created O_EXCL, written, flushed and CLOSED), and `os.link(temp, lock)` publishes
it (an existing lock raises FileExistsError, the same contract as
`touch(exist_ok=False)`, so the contention loop is unchanged). The temp is unlinked
in a `finally` on every outcome. A kill at any step leaves either no lock or a
COMPLETE one, and a complete lock of a dead holder is reaped at once. On this path
the lock carries its nonce from its first visible instant, so the "nonce-less
holder versus an empty successor" window of `_release` does not exist here.

HARD LINKS (what is and is not known): a link-and-FileExistsError probe on 2026-12-01
succeeded on exactly these roots: the NTFS temp directory, `C:/dzp-wt`, the OneDrive
Documents folder and the per-user LOCALAPPDATA. That shows `os.link` works there and
reports an existing target as FileExistsError; it says NOTHING about how a cloud sync
client treats a hard-linked name. Nothing is measured for the MSIX-virtualized
LOCALAPPDATA of a Microsoft Store Python, FAT/exFAT, SMB shares or a
`DZP_CORTEX_DATA_DIR` override elsewhere, and nothing here claims those work. The
fallback fires on EVIDENCE only: errno ENOTSUP/EOPNOTSUPP/ENOSYS/EXDEV/EPERM or Windows
error 1 or 50 act at once; a PermissionError while the lock name is plainly absent is
AMBIGUOUS (it can be a sharing violation on the fresh temp) and is retried for the
bounded `_TRANSIENT_PERMISSION_SECONDS` window before it counts; a PermissionError with
the lock present is contention. A remembered parent is forgotten after
`_LINK_MEMORY_SECONDS` (60 s) and probed again, so no transient becomes permanent. The
memory is per parent directory and a stderr line is printed once per parent per process. The fallback is the previous
touch-then-write path, so it is never worse than before, and on such a root the
empty-orphan stall REMAINS possible (disclosed residual, not hidden).

A stale temp (older than `STALE_SECONDS`; a live acquirer refreshes its temp's
mtime before every link attempt, so none of its temps ever looks that old) is swept
best-effort on the contended path and once per lock path per process on the first
successful link-path acquire. A temp is never a lock and never read as one.
"""
from __future__ import annotations

import errno
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

GUARD_LOCK_FILENAME = ".dzp-cortex-guard.lock"

# Held only for the brief span of a marker write or a delete decision (never
# an indexing run) -- a short staleness ceiling is safe here and prevents an
# abnormally-killed holder (e.g. a killed test/agent process) from wedging
# every future data_dir()/safe_remove_data_dir() call on this one directory
# forever. Deliberately much shorter than cortex.index_lock.STALE_SECONDS
# (900s), which protects a genuinely long-running operation.
STALE_SECONDS = 30

# How long a caller waits for a contended lock before giving up and
# proceeding UNLOCKED (best-effort hardening, never a hard dependency -- see
# module docstring). The two operations this module protects are both
# expected to complete in well under this window.
DEFAULT_TIMEOUT_SECONDS = 5.0

_POLL_INTERVAL_SECONDS = 0.02

#: Suffix of the sibling lock file (`<parent>/<segment>.dzp-guard.lock`).
SIBLING_LOCK_SUFFIX = ".dzp-guard.lock"

# Windows reports a lock file that another holder is deleting (or that a
# contender is briefly stat-ing) as PermissionError (WinError 5/32), not as
# FileExistsError. Treated as contention for a bounded span -- an immediate
# "degrade to unlocked" there reopens the very race this module closes. POSIX
# has no such state, so a PermissionError there is a genuine unwritable
# directory and degrades immediately. A module flag (not an inline platform
# test) so a test can exercise the retry on any platform. The retry on CREATE
# applies to the SIBLING lock only (Megumi condition A): the ledger lock and the
# in-directory lock keep the immediate degrade, so a root where file creation is
# simply denied does not add a wait to every entry. A sibling path whose window
# expired once in this process is remembered and does not wait again.
_RETRY_TRANSIENT_PERMISSION = sys.platform == "win32"
_TRANSIENT_PERMISSION_SECONDS = 1.0
_RELEASE_RETRY_SECONDS = 0.5
_PERMISSION_WINDOW_EXPIRED: "set[str]" = set()

# `ISS-DELETEPENDINGEXISTS-9.13.0-001`: on Python 3.12+ `Path.exists()` (and `os.makedirs`) raise PermissionError
# on a directory that is delete-pending (a purge's rmtree has returned but an indexer or antivirus handle keeps
# the directory alive for a moment). A holder of the SIBLING lock decides about the directory the instant it has
# the lock, which is exactly when a purge has just released it, so it waits out that window (bounded) before
# yielding. The wait is a probe of the directory's existence; it never changes anything.
_DELETE_PENDING_SECONDS = 1.0

# `ISS-STALELOCKSPIN-9.13.0-001`: a reap that reports "the name is free, retry the create" is believed at most this
# many times in a row without a pause; after that every further retry backs off (exponentially, capped) and the
# acquire deadline applies, so a name that cannot be created never turns the loop into a busy spin.
_IMMEDIATE_REAP_RETRIES = 2
_REAP_BACKOFF_MAX_SECONDS = 0.2

# One stderr line per lock path per process for the "cannot create the lock
# file" degrade: `data_dir()` is called many times per run, and a permanently
# unwritable parent (e.g. a `data_dir` override under a read-only directory)
# would otherwise repeat the line on every call.
_REPORTED_SIBLING_FAILURES: "set[str]" = set()


def sibling_lock_path(data_dir: "str | Path") -> Path:
    """`<parent of data_dir>/<name of data_dir>.dzp-guard.lock`.

    The PARENT is resolved (so a creator and a deleter that spell the same
    location differently -- a symlinked or short-named parent, `..` -- still
    contend on one file); the final component is NOT resolved. Resolving an
    existing directory that is mid-delete makes Windows report a path under
    `$Extend/$Deleted` on the volume, which would give an opener racing a
    purge a different lock file than the purge holds. The one exception is a final
    component that is itself a symlink or junction, which the purge side
    resolves before taking its lock, so it is resolved here too. Pure
    computation: creates nothing, never raises."""
    p = Path(os.path.abspath(str(data_dir)))
    try:
        is_junction = getattr(p, "is_junction", None)
        if p.is_symlink() or (is_junction is not None and is_junction()):
            p = p.resolve()
        return p.parent.resolve() / (p.name + SIBLING_LOCK_SUFFIX)
    except (OSError, RuntimeError, ValueError):
        return p.parent / (p.name + SIBLING_LOCK_SUFFIX)


def _lock_path(data_dir: "str | Path", lock_filename: str = GUARD_LOCK_FILENAME) -> Path:
    return Path(data_dir) / lock_filename


def _is_stale(lock: Path, ttl_seconds: int) -> bool:
    try:
        age = time.time() - lock.stat().st_mtime
    except OSError:
        # Lock vanished between the FileExistsError and this stat (another
        # holder released/reaped it) -- not stale, just gone; the retry loop
        # will attempt to touch() again and succeed.
        return False
    return age > ttl_seconds


_HOLDER_DEAD = "dead"
_HOLDER_LIVE = "live"
_HOLDER_UNKNOWN = "unknown"
#: Same tolerance `cortex.index_lock` uses when it compares a recorded process creation time with the current one.
_CREATE_TIME_TOLERANCE_SECONDS = 2.0
#: A verified-live holder's lock is never reaped by the ordinary age rule, but no lock is immortal: past this age the
#: holder is treated as hung and the lock is reaped with a stderr line. 10 x STALE_SECONDS = 300 s: the longest
#: legitimate hold is the purge's recursive delete of a data directory (seconds, a minute for a very large model
#: cache), and every caller already stops waiting after 5 s whatever this value is, so the ceiling only bounds how
#: long a hung live holder or an un-released lock of a long-lived process keeps contenders running unlocked.
LIVE_HOLDER_CEILING_SECONDS = 10 * STALE_SECONDS
#: POSIX only: a creation-time MISMATCH is not proof of a recycled pid (the computed time is `btime + ticks/hz` and
#: `btime` moves when the wall clock is stepped), so it counts only once the lock is older than this floor.
_POSIX = os.name != "nt"
_POSIX_MISMATCH_AGE_FLOOR_SECONDS = 5.0
#: Reapers are serialised through `<lock>.arbiter` (the `cortex.index_lock` pattern). Reaping is an optimisation, so
#: a reaper that cannot become the arbiter quickly simply does not reap this round.
ARBITER_SUFFIX = ".arbiter"
_ARBITER_WAIT_SECONDS = 1.0
_ARBITER_STALE_SECONDS = 30.0
_IDENTITY_WRITE_ATTEMPTS = 3
_own_identity: "tuple[int, str] | None" = None


def _own_identity_fields() -> dict:
    """This process's `{pid, create_time, host}`, cached per pid (a forked child recomputes)."""
    global _own_identity
    pid = os.getpid()
    cached = _own_identity
    if cached is None or cached[0] != pid:
        create_time = None
        try:
            from . import index_lock as _index_lock

            create_time = _index_lock.process_create_time(pid)
        except Exception:  # noqa: BLE001 - identity is best effort; an unreadable creation time only weakens it
            create_time = None
        cached = (pid, json.dumps({"pid": pid, "create_time": create_time, "host": socket.gethostname()}, sort_keys=True))
        _own_identity = cached
    return json.loads(cached[1])


def _own_identity_json(nonce: "str | None" = None) -> str:
    """`_own_identity_fields()` as JSON, plus this ACQUIRE's `nonce` when given. The per-pid identity is shared by
    every thread of a process, so only the nonce tells two acquires of one process apart. Readers that predate the
    nonce (`_holder_state`) look only at `pid`/`create_time`/`host` and ignore the extra key."""
    fields = _own_identity_fields()
    if nonce is not None:
        fields["nonce"] = nonce
    return json.dumps(fields, sort_keys=True)


def _record_holder(lock: Path) -> "str | None":
    """Write this process's identity and a fresh per-acquire nonce into the lock file it just created, and return
    the nonce (`ISS-INSTALLLOCKRELEASE-9.13.0-001`: release removes the lock only while it still carries it).
    Best effort and never raises: a lock whose identity could not be written stays an EMPTY legacy lock, judged by
    age exactly as before, and `None` is returned (its release then removes only a lock that carries no nonce).
    Opens WITHOUT O_CREAT so it can never resurrect a lock that is already gone."""
    nonce = secrets.token_hex(16)
    text = _own_identity_json(nonce).encode("utf-8")
    flags = os.O_WRONLY | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    for attempt in range(_IDENTITY_WRITE_ATTEMPTS):
        try:
            fd = os.open(str(lock), flags)
        except OSError:
            if attempt + 1 < _IDENTITY_WRITE_ATTEMPTS:
                time.sleep(0.01)
            continue
        written = False
        try:
            written = os.write(fd, text) == len(text)
        except OSError:
            pass
        finally:
            os.close(fd)
        return nonce if written else None
    return None


#: `ISS-INSTALLLOCKEMPTYORPHAN-9.13.0-P2-001`: the temp a link-path acquire stages is `<lock.name>.<32 hex>.tmp`.
LOCK_TEMP_SUFFIX = ".tmp"
_LOCK_TEMP_TAIL = re.compile(r"\.[0-9a-f]{32}\.tmp\Z")
#: Each hard-link refusal has a deadline. Keep expired entries to remember which parents already
#: emitted their warning. Reading an expired entry never clears a concurrent renewal.
_LINK_MEMORY_SECONDS = 60.0
_LINK_UNSUPPORTED_UNTIL: dict[str, float] = {}
_LINK_MEMORY_LOCK = threading.Lock()
#: Lock paths whose directory was swept once for stale temps on a first successful acquire (`MEG-EO-002`).
_SWEPT_LOCKS: "set[str]" = set()
_LINK_UNSUPPORTED_ERRNOS = frozenset(
    getattr(errno, n) for n in ("ENOTSUP", "EOPNOTSUPP", "ENOSYS", "EXDEV", "EPERM") if hasattr(errno, n)
)
#: ERROR_INVALID_FUNCTION and ERROR_NOT_SUPPORTED: how a Windows volume says it has no hard links.
_LINK_UNSUPPORTED_WINERRORS = frozenset({1, 50})
_TEMP_LOSS_LIMIT = 3


def is_lock_temp_name(name: str, lock_name: str) -> bool:
    """True when `name` is exactly a link-path temp of the lock called `lock_name` (`<lock_name>.<32 hex>.tmp`).
    Pure; a look-alike (another prefix, a non-hex middle, a trailing suffix) is not one."""
    return name.startswith(lock_name) and _LOCK_TEMP_TAIL.fullmatch(name, len(lock_name)) is not None


def _write_temp_payload(fd: int, data: bytes) -> None:
    """Write all of `data` to the temp's descriptor (a seam: tests kill the process here)."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _make_lock_temp(lock: Path, nonce: str, text: str) -> Path:
    """Create `<lock.name>.<nonce>.tmp` beside `lock` (O_EXCL), write `text`, and CLOSE it, so the link publishes a
    COMPLETE file. Raises OSError (FileNotFoundError for a missing parent) with nothing left behind."""
    temp = lock.with_name(f"{lock.name}.{nonce}{LOCK_TEMP_SUFFIX}")
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
    try:
        try:
            _write_temp_payload(fd, text.encode("utf-8"))
        finally:
            os.close(fd)
    except BaseException:
        _discard_temp(temp)
        raise
    return temp


def _link_lock(temp: Path, lock: Path) -> None:
    """The atomic create: a second name for the temp's inode. FileExistsError when `lock` exists (a seam)."""
    os.link(str(temp), str(lock))


def _discard_temp(temp: Path) -> None:
    """Remove a temp (a seam). Best effort and never raises: a temp that stays is swept later and is never a lock."""
    try:
        temp.unlink()
    except OSError:
        pass


def _refresh_temp_mtime(temp: Path) -> None:
    """The lock's mtime is the temp's (one inode): refresh it before each link attempt so a lock born after a long
    wait does not look aged to the age rule or the POSIX mismatch floor. Best effort."""
    try:
        os.utime(str(temp), None)
    except OSError:
        pass


def _link_unsupported(exc: OSError, lock: Path) -> "bool | None":
    """Classify an `os.link` failure. True = EVIDENCE that this root has no (usable) hard links, acted on at once
    (errno ENOTSUP/EOPNOTSUPP/ENOSYS/EXDEV/EPERM, Windows error 1 or 50). None = AMBIGUOUS (`MEG-EO-001`): a
    PermissionError while the lock name is plainly absent can be a sharing violation on the fresh temp (antivirus,
    the indexer) as easily as a refusing root, so it is retried for a bounded window before it counts. False = not
    evidence (FileExistsError is contention; a PermissionError with the lock PRESENT is a delete-pending lock)."""
    if isinstance(exc, FileExistsError):
        return False
    if exc.errno in _LINK_UNSUPPORTED_ERRNOS or getattr(exc, "winerror", None) in _LINK_UNSUPPORTED_WINERRORS:
        return True
    if isinstance(exc, PermissionError):
        return None if not _lock_file_is_present(lock) else False
    return False


def _link_known_unsupported(parent: str) -> bool:
    """Return whether `parent` has an unexpired hard-link refusal."""
    until = _LINK_UNSUPPORTED_UNTIL.get(parent)
    return until is not None and time.monotonic() < until


def _remember_link_unsupported(lock: Path, exc: OSError) -> None:
    parent = str(lock.parent)
    with _LINK_MEMORY_LOCK:
        first_refusal = parent not in _LINK_UNSUPPORTED_UNTIL
        _LINK_UNSUPPORTED_UNTIL[parent] = time.monotonic() + _LINK_MEMORY_SECONDS
    if not first_refusal:
        return
    print(
        f"[cortex.install_lock] hard links are not available in {parent} ({exc}) -- the empty-lock protection is "
        "not active there; using the touch-then-write lock (a process killed between the two steps can still "
        "stall the next open for up to 30 s; re-checked about once a minute, reported once per parent per process)",
        file=sys.stderr,
    )


def _sweep_stale_temps(lock: Path, own: "Path | None") -> None:
    """Remove link-path temps of THIS lock older than `STALE_SECONDS` (best effort, never raises). No arbiter is
    needed: a temp is never a lock, and a live acquirer refreshes its temp's mtime before every link attempt (and
    holds a temp for at most its 5 s wait), so a temp this old belongs to no live acquirer. Deleting a temp that
    shares an inode with a published lock only removes a name; the lock stays."""
    try:
        cutoff = time.time() - STALE_SECONDS
        for entry in os.scandir(str(lock.parent)):
            if not is_lock_temp_name(entry.name, lock.name) or (own is not None and entry.name == own.name):
                continue
            try:
                if entry.is_symlink() or not entry.is_file() or entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                    continue
                Path(entry.path).unlink()
            except OSError:
                continue
    except Exception:  # noqa: BLE001 - a sweep is hygiene only
        return


def _holder_state(text: str, age_seconds: "float | None" = None) -> str:
    """Judge a lock file's recorded holder: `dead` only when that is PROVABLE on this host, `live` only when the
    holder is VERIFIED running (the pid answers AND a recorded creation time was read back now and matches), and
    `unknown` for everything else (legacy/empty/unparseable, another host, a pid that cannot be asked about, a live
    pid whose creation time was not recorded or cannot be read now). Only `live` protects a lock from the age rule
    (SEC-INSTALLLOCKKILLSTALL-9.13.0-P2-001). Never raises."""
    try:
        info = json.loads(text)
    except Exception:  # noqa: BLE001
        return _HOLDER_UNKNOWN
    if not isinstance(info, dict):
        return _HOLDER_UNKNOWN
    pid = info.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return _HOLDER_UNKNOWN
    if info.get("host") != socket.gethostname():
        return _HOLDER_UNKNOWN
    try:
        from . import index_lock as _index_lock

        alive = _index_lock.pid_alive(pid)
        if alive is None:
            return _HOLDER_UNKNOWN
        if not alive:
            return _HOLDER_DEAD
        recorded = info.get("create_time")
        if not isinstance(recorded, (int, float)) or isinstance(recorded, bool):
            return _HOLDER_UNKNOWN  # nothing to verify against: the age rule applies
        current = _index_lock.process_create_time(pid)
        if current is None:
            return _HOLDER_UNKNOWN  # cannot be read now (access denied on a recycled pid, ...): the age rule applies
        if abs(current - recorded) > _CREATE_TIME_TOLERANCE_SECONDS:
            # A different process now owns the pid. On POSIX the computed creation time can also drift with a
            # wall-clock step, so a mismatch alone is trusted only once the lock is a few seconds old.
            if _POSIX and (age_seconds is None or age_seconds <= _POSIX_MISMATCH_AGE_FLOOR_SECONDS):
                return _HOLDER_UNKNOWN
            return _HOLDER_DEAD
        return _HOLDER_LIVE
    except Exception:  # noqa: BLE001 - liveness is best effort
        return _HOLDER_UNKNOWN


def _read_lock_text(lock: Path) -> "str | None":
    """The lock file's text, `None` if it does not exist, `""` if it cannot be read (judged unknown)."""
    try:
        return lock.read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError:
        return ""


def _lock_age_seconds(lock: Path) -> "float | None":
    try:
        return time.time() - lock.stat().st_mtime
    except OSError:
        return None


def _reap_reason(lock: Path, text: str, stale_seconds: int) -> "str | None":
    """Why `lock` (whose current text is `text`) may be reaped now, or `None` when it must be left alone."""
    age = _lock_age_seconds(lock)
    state = _holder_state(text, age)
    if state == _HOLDER_DEAD:
        return "its recorded holder is no longer running (a killed process leaves its lock behind)"
    if age is None:
        return None
    if state == _HOLDER_LIVE:
        if age > LIVE_HOLDER_CEILING_SECONDS:
            return (
                f"its verified live holder has kept it for more than the {LIVE_HOLDER_CEILING_SECONDS} s "
                "ceiling (treated as hung)"
            )
        return None
    if age > stale_seconds:
        return f"older than {stale_seconds} s and its holder cannot be verified"
    return None


def _arbiter_acquire(arbiter: Path, wait_s: float) -> bool:
    """Serialise reapers (the `cortex.index_lock` pattern): `<lock>.arbiter` is created O_EXCL and held for the few
    syscalls of one reap. An arbiter older than `_ARBITER_STALE_SECONDS` belongs to a crashed reaper and is removed.
    False = could not become the arbiter in time; the caller does NOT reap (the safe direction)."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fd = os.open(str(arbiter), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                if time.time() - arbiter.stat().st_mtime > _ARBITER_STALE_SECONDS:
                    os.unlink(str(arbiter))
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
        except OSError:
            pass
        finally:
            os.close(fd)
        return True


def _try_reap(lock: Path, stale_seconds: int) -> bool:
    """Reap `lock` when it may be reaped. True when the name is free afterwards (reaped, or already gone), so the
    caller retries the create at once; False when the lock is left in place.

    The first look is NOT trusted: it only decides whether to ask for the arbiter. Under the arbiter the lock is read
    and judged again and is unlinked directly only if it is STILL reapable, so a lock another reaper took and a live
    holder re-created in between is never touched (SEC-INSTALLLOCKKILLSTALL-9.13.0-P2-002). There is no move-aside,
    no restore and nothing left behind to sweep. A lock that cannot be unlinked (a holder or contender has it open)
    stays and the caller keeps waiting."""
    text = _read_lock_text(lock)
    if text is None:
        return True
    if _reap_reason(lock, text, stale_seconds) is None:
        return False
    arbiter = lock.with_name(lock.name + ARBITER_SUFFIX)
    if not _arbiter_acquire(arbiter, _ARBITER_WAIT_SECONDS):
        return False
    try:
        text = _read_lock_text(lock)
        if text is None:
            return True
        reason = _reap_reason(lock, text, stale_seconds)
        if reason is None:
            return False
        try:
            os.unlink(str(lock))
        except FileNotFoundError:
            return True
        except OSError:
            return False
        print(f"[cortex.install_lock] reaped {lock}: {reason}", file=sys.stderr)
        return True
    finally:
        try:
            os.unlink(str(arbiter))
        except OSError:
            pass


@contextmanager
def acquire_install_guard_lock(
    data_dir: "str | Path",
    *,
    stale_seconds: int = STALE_SECONDS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    lock_filename: str = GUARD_LOCK_FILENAME,
    lock_file: "str | Path | None" = None,
    create_lock_parent: bool = False,
) -> Iterator[bool]:
    """Atomically acquire `<data_dir>/.dzp-cortex-guard.lock` for the
    lifetime of this `with` block, releasing it in a `finally`.

    `lock_file` (`ISS-INSTALLLOCKRACE-9.13.0-001`): an explicit lock path,
    normally `sibling_lock_path(data_dir)`. When given, the lock does NOT live
    in `data_dir` and `data_dir` need not exist -- that is the point: the
    holder can create or delete `data_dir` while holding it, and nothing a
    purge deletes carries the lock. `create_lock_parent=True` lets the acquire
    create a missing parent directory (only after the first attempt fails with
    FileNotFoundError, so the common path performs no extra stat); without it a
    missing parent degrades silently to `yield False`, like a missing
    `data_dir` in the legacy form. Existing callers pass neither.

    If the sibling lock file cannot be created (an unwritable parent, e.g. a
    configured `data_dir` under a read-only directory) and `data_dir` exists,
    the legacy in-directory lock is used instead; only if that also fails does
    the call proceed unlocked. Either outcome prints one stderr line per lock
    path per process.

    `lock_filename` (AMD10-105 round 1, `SEC-ENROLLLEDGER-9.13.0-P2-001`): the
    install-ledger writers (`cortex.install_ledger`) reuse this exact primitive
    on a LEDGER ROOT directory under their own file name (`installs.json.lock`)
    so a ledger update can never contend with the per-data-directory guard above.
    The default is the historical name; every existing caller is unchanged.

    Yields `True` if the lock was acquired, or `False` if it could not be
    acquired within `timeout_seconds` (a live lock is held by a concurrent
    process/thread for longer than the wait). An opener may proceed either
    way (advisory hardening, never a hard block, see module docstring); a
    destructive caller must check the yielded bool -- `recover.
    safe_remove_data_dir()` refuses on False (`ISS-PURGEUNLOCKED-9.13.0-001`). Ownership-safe release: only a lock THIS invocation created
    is ever removed (mirrors `cortex.index_lock.acquire_index_lock()`'s own
    `acquired` tracking), so a losing racer never deletes the winner's live
    lock out from under it.

    LEGACY AND LEDGER FORMS (`lock_file=None`): `data_dir` MUST already exist
    -- in these forms this function deliberately NEVER creates it (the ledger
    caller passes its own, already-created ledger root). An earlier draft had
    it `mkdir(parents=True, exist_ok=True)` unconditionally, which would have
    let a losing racer on the DELETE side silently RECREATE an empty
    directory at a path `safe_remove_data_dir()` had just legitimately
    removed, purely as a side effect of trying to place a lock file there --
    turning a real deletion into "an empty directory mysteriously
    reappears". If `data_dir` does not exist (or is not a directory) at
    acquire time, these forms degrade immediately to `yield False` (unlocked):
    the caller's own logic for "target vanished" handles that condition on its
    own; this lock must never manufacture filesystem state trying to protect
    state that no longer exists.

    SIBLING FORM (`lock_file=sibling_lock_path(data_dir)`): the opposite, by
    design. The lock lives in the parent, `data_dir` need not exist, and
    `cortex.paths.data_dir()` takes the lock BEFORE it checks for, creates or
    marks the directory (`safe_remove_data_dir()` takes the same lock before
    its marker read and holds it across the `rmtree`). Once the sibling lock
    is held, a delete-pending `data_dir` is waited out for a bounded span
    (`_DELETE_PENDING_SECONDS`, Windows only) so the holder's own `exists()`
    does not raise on Python 3.12+ (`ISS-DELETEPENDINGEXISTS-9.13.0-001`).
    """
    d = Path(data_dir)
    if lock_file is None:
        if not d.is_dir():
            yield False
            return
        lock = _lock_path(d, lock_filename)
        holder: "list[str]" = []
        status, exc = _attempt_lock(
            lock,
            sibling=False,
            create_lock_parent=False,
            stale_seconds=stale_seconds,
            timeout_seconds=timeout_seconds,
            holder=holder,
        )
        if status == _CREATE_FAILED:
            # Cannot create the lock file at all (permissions, vanished
            # directory) -- degrade to unlocked rather than raising. Same
            # NEWID-C disclosure as the contention timeout: a genuine (if
            # rarer) error condition, not the ordinary "directory does not
            # exist yet" early return above, which is intentionally silent.
            print(
                f"[cortex.install_lock] could not create lock file {lock} "
                f"({exc}) -- proceeding UNLOCKED for this call",
                file=sys.stderr,
            )
        acquired = status == _ACQUIRED
    else:
        lock = Path(lock_file)
        holder = []
        status, exc = _attempt_lock(
            lock,
            sibling=True,
            create_lock_parent=create_lock_parent,
            stale_seconds=stale_seconds,
            timeout_seconds=timeout_seconds,
            holder=holder,
        )
        acquired = status == _ACQUIRED
        if acquired:
            # Inside the lock, before the caller decides about `d`: let a delete-pending `d` settle
            # (`ISS-DELETEPENDINGEXISTS-9.13.0-001`). Bounded, Windows only, never raises.
            try:
                _settle_delete_pending(d)
            except BaseException:  # noqa: BLE001 - the lock must still be released by the finally below
                _release(lock, holder[0] if holder else None)
                raise
        if status == _CREATE_FAILED:
            # The sibling lock cannot be created (an unwritable parent, e.g. a
            # configured `data_dir` under a read-only directory). When the data
            # directory exists, the legacy IN-DIRECTORY lock still serializes
            # two first-openers' marker decision, so use it before degrading to
            # unlocked. The sibling form's own purge-versus-open protection does
            # not apply here (a purge only removes installs under the per-user
            # root, whose parent is writable).
            fallback_exc = None
            if d.is_dir():
                fallback = _lock_path(d, lock_filename)
                fholder: "list[str]" = []
                fstatus, fallback_exc = _attempt_lock(
                    fallback,
                    sibling=False,
                    create_lock_parent=False,
                    stale_seconds=stale_seconds,
                    timeout_seconds=timeout_seconds,
                    holder=fholder,
                )
                if fstatus == _ACQUIRED:
                    holder = fholder
                    acquired = True
                    _report_sibling_failure(lock, exc, fallback=fallback)
                    lock = fallback
            if not acquired:
                _report_sibling_failure(lock, exc, fallback_exc=fallback_exc)
    try:
        yield acquired
    finally:
        if acquired:
            _release(lock, holder[0] if holder else None)


_ACQUIRED = "acquired"
_TIMED_OUT = "timed-out"
_UNAVAILABLE = "unavailable"
_CREATE_FAILED = "create-failed"


def _attempt_lock(
    lock: Path,
    *,
    sibling: bool,
    create_lock_parent: bool,
    stale_seconds: int,
    timeout_seconds: float,
    holder: "list[str] | None" = None,
) -> "tuple[str, BaseException | None]":
    """One acquire attempt: create the lock (publish a staged temp with `os.link`, or touch-then-write where hard
    links are unavailable), reap a stale holder, wait for a live one.
    Returns `(status, exception)`: `_ACQUIRED`; `_TIMED_OUT` (a live holder
    outlasted the wait -- the stderr line is printed here); `_UNAVAILABLE` (the
    lock's directory is missing and was not to be created -- silent, expected);
    or `_CREATE_FAILED` with the exception (the caller reports it, and the
    sibling form may fall back to the in-directory lock).

    The Windows PermissionError-as-contention retry applies ONLY to the sibling
    form (`ISS-INSTALLLOCKRACE-9.13.0-001`, Megumi condition A): that is where a
    lock file another holder is deleting is the expected cause. The ledger lock
    and the in-directory lock keep the immediate degrade, so an ACL that simply
    denies file creation does not add a wait to every entry. A sibling path
    whose retry window already expired once in this process does not retry again.

    `holder` (`ISS-INSTALLLOCKRELEASE-9.13.0-001`): when given, the nonce this acquire wrote into the lock is
    appended to it (nothing is appended when the identity could not be written).

    `ISS-INSTALLLOCKEMPTYORPHAN-9.13.0-P2-001`: the create is `os.link` of a complete private temp (see the module
    docstring), so no empty lock is ever published; the temp is removed on every outcome (`finally`). The
    touch-then-write create remains only as the fallback for a root without hard links."""
    key = str(lock)
    deadline = time.monotonic() + max(timeout_seconds, 0.0)
    permission_deadline = None
    parent_attempted = False
    free_streak = 0
    # `ISS-INSTALLLOCKEMPTYORPHAN-9.13.0-P2-001`: the link path stages ONE temp per attempt (identity + nonce, written
    # and closed) and publishes it with `os.link`, so the lock is never visible empty. `link_ok` goes False for the
    # rest of this attempt when the root shows no hard links (remembered per parent) or a temp cannot be staged; the
    # touch-then-write path is then used exactly as before.
    link_ok = not _link_known_unsupported(str(lock.parent))
    link_ambiguous_deadline: "float | None" = None
    nonce_hex = secrets.token_hex(16)
    temp: "Path | None" = None
    temp_losses = 0
    swept = False
    try:
        while True:
            try:
                if link_ok:
                    if temp is None:
                        try:
                            temp = _make_lock_temp(lock, nonce_hex, _own_identity_json(nonce_hex))
                        except FileNotFoundError:
                            raise  # a missing parent: the handling below is the one `touch` always had
                        except OSError:
                            # A temp cannot be staged here: the touch path reports or handles it exactly as before.
                            link_ok = False
                            continue
                    _refresh_temp_mtime(temp)
                    _link_lock(temp, lock)  # the atomic create; FileExistsError when the lock exists
                    _PERMISSION_WINDOW_EXPIRED.discard(key)
                    if holder is not None:
                        holder.append(nonce_hex)  # only now: the lock carries it from its first visible instant
                    if key not in _SWEPT_LOCKS:
                        # MEG-EO-002: temps a killed acquirer left behind are removed even where nothing contends
                        _SWEPT_LOCKS.add(key)
                        _sweep_stale_temps(lock, temp)
                    return _ACQUIRED, None
                lock.touch(exist_ok=False)
                _PERMISSION_WINDOW_EXPIRED.discard(key)
                nonce = _record_holder(lock)
                if holder is not None and nonce is not None:
                    holder.append(nonce)
                return _ACQUIRED, None
            except FileNotFoundError as exc:
                if link_ok and temp is not None and not os.path.lexists(str(temp)):
                    # The temp itself vanished (a sweep by another process); stage a new one, a bounded number of times.
                    temp = None
                    temp_losses += 1
                    if temp_losses > _TEMP_LOSS_LIMIT:
                        link_ok = False
                    continue
                if not sibling:
                    # Legacy form: the directory vanished between the is_dir()
                    # check and this touch.
                    return _CREATE_FAILED, exc
                if not create_lock_parent:
                    # Parent missing and we were not asked to create it: same
                    # silent degrade as a missing data_dir in the legacy form.
                    return _UNAVAILABLE, None
                if parent_attempted:
                    # The parent was created, yet the create still failed (a
                    # concurrent remover took it away again, or the name is too
                    # long for the platform): an uncovered path, so it is reported.
                    return _CREATE_FAILED, exc
                parent_attempted = True
                try:
                    lock.parent.mkdir(parents=True, exist_ok=True)
                except OSError as mk_exc:
                    return _CREATE_FAILED, mk_exc
                continue
            except FileExistsError:
                if link_ok and not swept:
                    swept = True
                    _sweep_stale_temps(lock, temp)
                if _try_reap(lock, stale_seconds):
                    # "Free, retry at once" is believed a couple of times in a row (a real reap followed by a create
                    # is the ordinary case); a name that keeps answering "exists" while the reap keeps saying "free"
                    # (a dangling or delete-pending name) must not become a busy spin without a deadline.
                    free_streak += 1
                    if free_streak <= _IMMEDIATE_REAP_RETRIES:
                        continue
                    if time.monotonic() < deadline:
                        time.sleep(
                            min(
                                _POLL_INTERVAL_SECONDS * (2 ** (free_streak - _IMMEDIATE_REAP_RETRIES - 1)),
                                _REAP_BACKOFF_MAX_SECONDS,
                            )
                        )
                        continue
                else:
                    free_streak = 0
                if time.monotonic() >= deadline:
                    # NEWID-C (CODE-INSTALLLOCK-9.13.0-P3-001): this degrade-to-
                    # unlocked path is the module's own deliberate, documented
                    # design (see the module + this function's own docstrings --
                    # advisory hardening, never a hard block) -- but under
                    # genuine contention it silently reopens exactly the
                    # P3-002/P3-003 race for THIS ONE invocation, with zero
                    # signal anywhere that the hardening was bypassed. A
                    # best-effort stderr line (never raised, never blocking) is
                    # the only change: it makes a real-world contention episode
                    # observable after the fact instead of indistinguishable
                    # from the ordinary uncontended case.
                    print(
                        f"[cortex.install_lock] could not acquire {lock} within "
                        f"{timeout_seconds}s (held by a concurrent process/thread) "
                        "-- proceeding UNLOCKED for this call (best-effort "
                        "hardening only; see acquire_install_guard_lock()'s own "
                        "docstring)",
                        file=sys.stderr,
                    )
                    return _TIMED_OUT, None
                time.sleep(_POLL_INTERVAL_SECONDS)
            except PermissionError as exc:
                if link_ok:
                    verdict = _link_unsupported(exc, lock)
                    if verdict is True:
                        _remember_link_unsupported(lock, exc)
                        link_ok = False
                        continue
                    if verdict is None:
                        # MEG-EO-001: ambiguous. Retry the link (same temp) through the bounded window; give up on
                        # the link only if the refusal persists, and remember it only then (and not for long).
                        now = time.monotonic()
                        if link_ambiguous_deadline is None:
                            link_ambiguous_deadline = now + _TRANSIENT_PERMISSION_SECONDS
                        if now < min(link_ambiguous_deadline, deadline):
                            time.sleep(_POLL_INTERVAL_SECONDS)
                            continue
                        if now >= link_ambiguous_deadline:
                            _remember_link_unsupported(lock, exc)
                        link_ok = False  # this attempt uses the touch path (the acquire deadline came first, or it persisted)
                        continue
                # The sibling form always treats it as possible contention (see above). The ledger and in-directory
                # forms do so only on EVIDENCE that the lock file itself is the cause (`SEC-ENROLLLEDGER-9.13.0-P3-008`
                # clause 2): a lock file that is present (or that cannot even be stat-ed) is a delete-pending file;
                # a lock file that is simply absent means the directory denies creation, which degrades at once.
                if (
                    (sibling or _lock_file_is_present(lock))
                    and _RETRY_TRANSIENT_PERMISSION
                    and key not in _PERMISSION_WINDOW_EXPIRED
                ):
                    now = time.monotonic()
                    if permission_deadline is None:
                        permission_deadline = now + _TRANSIENT_PERMISSION_SECONDS
                    if now < min(permission_deadline, deadline):
                        time.sleep(_POLL_INTERVAL_SECONDS)
                        continue
                    if now >= permission_deadline:
                        _PERMISSION_WINDOW_EXPIRED.add(key)
                return _CREATE_FAILED, exc
            except OSError as exc:
                if link_ok and _link_unsupported(exc, lock) is True:
                    _remember_link_unsupported(lock, exc)
                    link_ok = False
                    continue
                return _CREATE_FAILED, exc
    finally:
        if temp is not None:
            _discard_temp(temp)


def _lock_file_is_present(lock: Path) -> bool:
    """True when the lock file exists or cannot be stat-ed (Windows reports a delete-pending file as access
    denied), False when it is plainly absent. Read-only; never raises."""
    try:
        os.lstat(str(lock))
        return True
    except FileNotFoundError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _settle_delete_pending(d: Path) -> None:
    """`ISS-DELETEPENDINGEXISTS-9.13.0-001`: wait (bounded by `_DELETE_PENDING_SECONDS`) while `d.exists()` raises
    PermissionError, the Windows/Python 3.12 answer for a directory that is delete-pending, so the holder of the
    sibling lock sees a settled directory when it decides about it. Windows only (the same module flag as the lock
    file retries). Never raises; an exhausted window simply lets the caller proceed as it would have before."""
    if not _RETRY_TRANSIENT_PERMISSION:
        return
    deadline = time.monotonic() + max(_DELETE_PENDING_SECONDS, 0.0)
    while True:
        try:
            d.exists()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                return
            time.sleep(_POLL_INTERVAL_SECONDS)
        except OSError:
            return


def _report_sibling_failure(
    lock: Path,
    exc: "BaseException | None",
    *,
    fallback: "Path | None" = None,
    fallback_exc: "BaseException | None" = None,
) -> None:
    """The sibling lock file could not be created (an unwritable parent, e.g. a
    configured `data_dir` under a read-only directory, or a lock name the
    platform rejects). Says so once per lock path per process: either that the
    in-directory lock is used instead (`fallback`), or that the call proceeds
    UNLOCKED -- the same availability-over-strictness posture as the contention
    timeout (`fallback_exc` is the in-directory lock's own failure, if it was
    tried)."""
    key = str(lock)
    if key in _REPORTED_SIBLING_FAILURES:
        return
    _REPORTED_SIBLING_FAILURES.add(key)
    if fallback is not None:
        print(
            f"[cortex.install_lock] could not create lock file {lock} ({exc}) "
            f"-- using the in-directory lock {fallback} instead (reported once "
            "per lock path per process)",
            file=sys.stderr,
        )
        return
    tried = f" and the in-directory lock also failed ({fallback_exc})" if fallback_exc is not None else ""
    print(
        f"[cortex.install_lock] could not create lock file {lock} ({exc}){tried} "
        "-- proceeding UNLOCKED for this call (reported once per lock path "
        "per process)",
        file=sys.stderr,
    )


def _is_successors_lock(text: str, nonce: "str | None") -> bool:
    """True when the lock file's `text` is not this acquire's lock. A holder that has a nonce wrote it itself, so a
    file that lacks it (another acquire's nonce, or a legacy empty / older-format lock) is a different file. A holder
    that has NO nonce (its identity write failed, so its own lock is empty) treats only a lock that carries a nonce
    as foreign."""
    try:
        info = json.loads(text)
    except Exception:  # noqa: BLE001
        info = None
    on_disk = info.get("nonce") if isinstance(info, dict) else None
    if nonce is None:
        return isinstance(on_disk, str)
    return on_disk != nonce


def _release(lock: Path, nonce: "str | None" = None) -> None:
    """Remove a lock THIS invocation created, and only while it is still THIS acquire's lock
    (`ISS-INSTALLLOCKRELEASE-9.13.0-001`). A holder whose lock was reaped (past the live-holder ceiling, or by the
    age rule while it was still working) must not remove the lock its successor created at the same name, so the
    file is read first and left alone, with one stderr line, when it is not carrying this acquire's nonce. The
    release never raises, so it cannot mask the exception already propagating out of the caller's `with` block.

    REMAINING WINDOW: the read and the unlink are two steps (there is no portable compare-and-unlink). A reap plus
    a successor's create that both land between them still lets this release remove the successor's lock; the
    window is the few microseconds between the read and the unlink, no longer the whole time since the reap. The
    lock stays advisory hardening, not mutual exclusion.

    NONCE-LESS HOLDER: a holder whose own identity write failed has no nonce, so it is outside the nonce
    protection. It treats an empty lock as its own, and can therefore remove a successor's lock in the instant
    between that successor creating the (still empty) file and writing its nonce. Same consequence as the window
    above (an advisory lock lost once); it needs the identity write to have failed, the empty lock to have been
    reaped by age, and the release to land in that gap.

    A failed unlink would leave the lock to the staleness ceiling and push every contender into its timeout
    degrade, so a Windows PermissionError (a contender momentarily holding the file open), on the read or on the
    unlink, is retried for a bounded span. A lock that cannot be read for any other reason is left in place: it
    cannot be shown to be ours."""
    deadline = time.monotonic() + _RELEASE_RETRY_SECONDS
    while True:
        try:
            try:
                text = lock.read_bytes().decode("utf-8", errors="replace")
            except FileNotFoundError:
                return
            if _is_successors_lock(text, nonce):
                print(
                    f"[cortex.install_lock] not releasing {lock}: it was reaped while held and now belongs to "
                    "another acquire (that lock is left in place)",
                    file=sys.stderr,
                )
                return
            lock.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if _RETRY_TRANSIENT_PERMISSION and time.monotonic() < deadline:
                time.sleep(0.01)
                continue
            return
        except OSError:
            return
