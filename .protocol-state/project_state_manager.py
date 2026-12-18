#!/usr/bin/env python3
"""
Domain Zero Protocol - Centralized Project State Manager
Version: 1.1.0
Purpose: Unified state access with atomic operations and backward compatibility

PATCH: PATCH-STATE-001 (State File Consolidation)
SECURITY FIX: SEC-016, SEC-019 (Race Condition Remediation)
Part of: v8.12.0

This module provides a centralized interface for reading and writing all
project state data, with automatic fallback to legacy files during migration.

Security Features:
- Cross-platform file locking (Windows msvcrt, Unix fcntl)
- Atomic read-modify-write operations with exclusive locks
- Lock timeout with retry logic to prevent deadlocks
- Migration lock support for safe concurrent access during migration
"""

import json
import os
import sys
import tempfile
import time
from datetime import datetime as _datetime
from pathlib import Path
from typing import Dict, Any, Optional
from contextlib import contextmanager

try:
    import yaml
    _YAML_AVAILABLE = True
except ImportError:  # pragma: no cover - PyYAML is a declared dep (requirements-dev.txt)
    yaml = None  # type: ignore[assignment]
    _YAML_AVAILABLE = False

# ISS-083: local write-attestation (fail-soft; module lives alongside this
# one in .protocol-state/). Absence must never break state read/write.
try:
    from attestation import record_write as _attest_record_write
    _ATTESTATION_AVAILABLE = True
except ImportError:
    _ATTESTATION_AVAILABLE = False

# v9.12.0 A2 phase (b) (ADR D1, docs/superpowers/specs/2026-08-04-clock-
# authority-adr.md): every persisted timestamp this module stamps MUST go
# through the single TimeProvider.utc_now() authority instead of a bare
# `datetime.now(timezone.utc)` read (CODE-001 closure). Deliberately the
# bare `TimeProvider()` (default clock-health tolerances), NOT
# `timing_policy.load_timing_policy()` -- this module has no need for the
# YAML-config-resolved policy fields (thresholds, user zone); it only ever
# stamps a fresh "now" instant, never a policy decision, so importing the
# heavier config loader (and its `InvalidTimezoneConfigError` failure mode)
# here would be an unjustified new coupling for a low-level, always-on
# module every other subsystem depends on. Not fail-soft/optional like
# attestation above: `time_provider.py` is a core v9.12.0 file, always
# present alongside this one.
from time_provider import TimeProvider

# v9.12.0 A5 (ADR D6.1/D8.6, IMPL-004 full closure): `TIMING_POLICY_DEFAULTS`
# is a PLAIN DICT of literal default values (no YAML parsing, no zoneinfo
# resolution, no `InvalidTimezoneConfigError` failure mode) -- importing it
# does NOT reintroduce the "heavier config loader" coupling the comment
# above deliberately avoids for `TimeProvider`/`load_timing_policy()`. This
# is the single source `_default_session_tracking()`'s `thresholds` dict
# below now reads from, instead of a second, independently-hardcoded copy
# of the same 7 literals (the exact four-independently-drifting-copies
# pattern IMPL-004 named).
#
# CODE-SESSIONSTATE-9.13.0-001 (Yuuji, AMD10-42): `default_session_metrics()`
# is the SAME kind of plain, YAML-free factory -- importing it does not
# reintroduce the heavier config-loader coupling either. This closes the
# sibling recurrence of the exact same drift class, this time for the
# `session_metrics` dict (see that function's docstring in timing_policy.py).
from timing_policy import TIMING_POLICY_DEFAULTS, default_session_metrics

# Lock configuration constants
LOCK_TIMEOUT_SECONDS = 30
LOCK_RETRY_DELAY_SECONDS = 0.1
LOCK_MAX_RETRIES = 300  # 30 seconds / 0.1 second delay

# ISS-STATEWRITECONTENTION-9.13.0-001 (Yuuji, AMD10-42): `_atomic_write()`'s
# `os.replace()` call gets a small, BOUNDED retry-with-backoff, scoped
# EXCLUSIVELY to this narrow transient class -- a Windows `PermissionError`
# carrying `winerror` 5 ("Access is denied") or 32 ("The process cannot
# access the file because it is being used by another process"), observed
# twice in one session (2026-09-06) while another reader (OneDrive sync, or
# any other process) briefly held a share handle across the rename. Every
# OTHER exception -- including a `PermissionError` for any other reason, on
# any platform -- is NEVER treated as transient and always propagates on the
# first attempt, unretried, into `_atomic_write()`'s existing SEC-015
# temp-file cleanup path. The watcher's own read pattern
# (`cortex_ui/service/watcher.py:50-55`) was independently confirmed to
# already avoid holding an exclusive lock, so this fix hardens the WRITE
# side rather than "fixing" a reader that was not the actual defect.
_ATOMIC_WRITE_MAX_RETRIES = 4
_ATOMIC_WRITE_RETRY_BACKOFF_SECONDS = 0.1


def _is_transient_windows_sharing_violation(exc: BaseException) -> bool:
    """True ONLY for the narrow transient-sharing-violation class this retry
    exists for. Never true for a `PermissionError` lacking a `winerror`
    attribute (e.g. every POSIX `PermissionError`), never true for a
    `winerror` outside `{5, 32}`, and never true for any non-`PermissionError`
    exception (including a plain `OSError`)."""
    if not isinstance(exc, PermissionError):
        return False
    winerror = getattr(exc, "winerror", None)
    return winerror in (5, 32)


# ISS-CASCADEMISS-9.13.0-001: fallback used ONLY when protocol.config.yaml
# cannot be read/parsed (missing PyYAML, missing file, malformed YAML, or a
# missing/malformed `versioning.protocol_version` key). Deliberately NOT a
# plausible real release number -- a fresh-install default that silently
# looked like a valid (if stale) version would recreate exactly the bug this
# fix closes. Any consumer seeing this literal knows immediately that the
# config read failed rather than that a version cascade was missed.
_PROTOCOL_VERSION_FALLBACK_UNREADABLE = "0.0.0-config-unreadable"


class ProjectStateManager:
    """
    Centralized manager for all Domain Zero Protocol state files.

    Provides:
    - Atomic read/write with file locking
    - Namespace-based access (session_tracking, tier_tracking, troubleshooting, agent_invocation_tracking)
    - Backward compatibility fallback to legacy files
    - Validation integration
    - Migration detection and warnings
    """

    def __init__(self, protocol_root: Path):
        """
        Initialize state manager.

        Args:
            protocol_root: Path to project root (parent of .protocol-state/)
        """
        self.protocol_root = Path(protocol_root)
        self.state_dir = self.protocol_root / ".protocol-state"

        # v9.12.0 A2 phase (b) (ADR D1): the sole clock-authority instance
        # for every timestamp this manager stamps. See the module-level
        # import comment for why this is a bare TimeProvider(), not the
        # timing-policy-config-resolved variant.
        self.time_provider = TimeProvider()

        # Primary unified state file
        self.project_state_file = self.state_dir / "project-state.json"

        # Legacy files (for fallback during migration)
        self.session_state_file = self.state_dir / "session-state.json"
        self.troubleshooting_history_file = self.state_dir / "troubleshooting-history.json"
        self.agent_invocation_file = self.state_dir / "agent-invocation-tracker.json"

        # Platform detection (BUG-STATE-001, v9.12.0 C1): sourced from
        # os.name, NOT platform.system() and NOT sys.platform. Both of the
        # obvious alternatives have a real, DEMONSTRATED poisoning window on
        # this exact code path; os.name has neither.
        #
        # 1) platform.system() calls platform.uname(), which lazily computes
        #    its result on the FIRST call anywhere in the process and then
        #    PERMANENTLY CACHES it in a module-level global
        #    (platform._uname_cache) for every later call, regardless of what
        #    changes afterward. On Windows, os.uname() does not exist, so
        #    uname()'s fallback path seeds that one-time result from
        #    sys.platform directly -- so if the FIRST call in the whole
        #    process happens while something has temporarily spoofed
        #    sys.platform (tests/test_create_snapshot_gate_validation.py's
        #    isolated module load does exactly this, for an unrelated
        #    reason), the wrong OS is cached PROCESS-WIDE forever, corrupting
        #    every later ProjectStateManager instance even after sys.platform
        #    is correctly restored. Originally fixed by switching to
        #    sys.platform -- reverted below.
        # 2) sys.platform == "win32" (the first fix attempted here) closes
        #    (1) but reopens a DIFFERENT, equally real hole:
        #    tests/test_session_monitor_envelope.py and
        #    tests/test_session_monitor_json_flag_characterization.py
        #    legitimately monkeypatch sys.platform = "linux" for the
        #    DURATION of a real session_monitor.py CLI call (same win32
        #    stdout-rewrap workaround, but scoped around actual execution,
        #    not just an isolated import) -- and that CLI call genuinely
        #    exercises ProjectStateManager locking while the monkeypatch is
        #    active. Reading sys.platform live then correctly (mechanically)
        #    took the fcntl branch, which correctly failed, because fcntl
        #    genuinely does not exist on this real Windows host -- 11
        #    previously-green tests broken, reproduced in total isolation
        #    (single file, single process, nothing else involved) BEFORE
        #    committing to this as the fix. Neither of the two obvious,
        #    already-used-elsewhere-in-this-codebase idioms is actually safe
        #    for a module instantiated to do REAL locking work (as opposed to
        #    the one-shot cosmetic win32 stdout-rewrap checks in
        #    attestation.py/create-snapshot.py/etc., which have no
        #    comparable in-scope side effect to protect against).
        #
        # os.name is immune to BOTH: it is a plain string fixed once at
        # interpreter startup ('nt' or 'posix'), never recomputed from
        # sys.platform, never cached-on-first-call the way
        # platform.uname() is, and is not a value any test in this
        # repository spoofs (only sys.platform is a documented/idiomatic
        # test-simulation target here) -- confirmed empirically immune to a
        # live sys.platform monkeypatch in the same process.
        self.is_windows = os.name == "nt"

        # Lock file for exclusive state access (SEC-016, SEC-019)
        self.lock_file_path = self.state_dir / ".state.lock"

        # Migration lock file (SEC-024)
        self.migration_lock_path = self.state_dir / ".migration.lock"

    def _canonical_protocol_version(self) -> str:
        """Single source of truth for the fresh-install `protocol_version`
        stamp: `protocol.config.yaml::versioning.protocol_version`, read
        live on every call (not cached at import/construction time).

        ISS-CASCADEMISS-9.13.0-001: `_load_project_state_internal()`'s
        FileNotFoundError branch and `_default_session_tracking()` both
        independently hardcoded this value as a string literal, so the
        v9.13.0 version cascade (which only updates the canonical config
        stamp) silently left both two releases stale. Deriving from the
        config here means a FUTURE cascade that bumps
        `protocol.config.yaml` automatically carries both call sites with
        it -- there is no second literal left to miss.

        Deliberately resolved relative to THIS MODULE's own file location
        (`<repo_root>/.protocol-state/project_state_manager.py` -> two
        parents up is `<repo_root>`), NOT `self.protocol_root`.
        `protocol_root` is a caller-supplied working directory for reading
        and writing STATE files, and legitimately points elsewhere in
        isolated test fixtures (e.g. a tmp_path with no config file at
        all) -- but "which codebase install this module's source came
        from, and therefore which protocol_version it currently ships" is
        a property of the module's own location on disk, not of wherever
        a caller happens to be storing state for a given instance. This
        matches how `tests/test_project_state_version_default.py`'s own
        `canonical_protocol_version` fixture resolves its comparison
        value: from the real repo root via `Path(__file__)`, never via a
        constructor argument.

        Never raises: on any failure (PyYAML unavailable, config missing,
        malformed YAML, missing/malformed `versioning.protocol_version`
        key) this prints a loud warning to stderr and returns
        `_PROTOCOL_VERSION_FALLBACK_UNREADABLE`, an obviously-not-a-real
        version string so a config-read failure can never be mistaken for
        a live, current stamp.
        """
        module_repo_root = Path(__file__).resolve().parent.parent
        config_path = module_repo_root / "protocol.config.yaml"
        if not _YAML_AVAILABLE:
            print(
                "[WARN] PyYAML unavailable -- cannot read protocol.config.yaml "
                "for protocol_version; using fallback marker.",
                file=sys.stderr,
            )
            return _PROTOCOL_VERSION_FALLBACK_UNREADABLE
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)
            version = config["versioning"]["protocol_version"]
            if not isinstance(version, str) or not version:
                raise ValueError(f"non-string/empty protocol_version: {version!r}")
            return version
        except Exception as e:
            print(
                f"[WARN] Failed to read protocol_version from {config_path} "
                f"({type(e).__name__}: {e}); using fallback marker.",
                file=sys.stderr,
            )
            return _PROTOCOL_VERSION_FALLBACK_UNREADABLE

    @contextmanager
    def _file_lock(self, file_path: Path, mode: str = 'r'):
        """
        Cross-platform file locking context manager.

        Args:
            file_path: Path to lock
            mode: File open mode ('r' or 'w')

        Yields:
            Open file handle with exclusive lock

        Note: This method is kept for backward compatibility but
        _exclusive_lock() should be used for atomic operations.
        """
        file_handle = None
        lock_acquired = False
        lock_size = None  # Store lock size for Windows unlock

        try:
            file_handle = open(file_path, mode, encoding='utf-8')

            # Retry loop with timeout (SEC-009 fix)
            for attempt in range(LOCK_MAX_RETRIES):
                try:
                    if self.is_windows:
                        import msvcrt
                        # Lock entire file, not just 1 byte (SEC-008 fix)
                        # Seek to beginning and lock a large region
                        file_handle.seek(0, 2)  # Seek to end to get size
                        file_size = file_handle.tell()
                        file_handle.seek(0)  # Seek back to beginning
                        lock_size = max(file_size, 1024 * 1024)  # At least 1MB, store for unlock
                        msvcrt.locking(file_handle.fileno(), msvcrt.LK_NBLCK, lock_size)
                    else:
                        import fcntl
                        fcntl.flock(file_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_acquired = True
                    break
                except (IOError, OSError) as e:
                    if attempt < LOCK_MAX_RETRIES - 1:
                        time.sleep(LOCK_RETRY_DELAY_SECONDS)
                    else:
                        raise TimeoutError(
                            f"Could not acquire file lock on {file_path} after "
                            f"{LOCK_TIMEOUT_SECONDS} seconds"
                        ) from e

            yield file_handle

        except Exception:
            # SEC-010 fix: Ensure file is closed on lock acquisition failure
            if file_handle and not lock_acquired:
                file_handle.close()
            raise

        finally:
            # CRITICAL: Unlock BEFORE closing on Windows
            if file_handle and lock_acquired:
                try:
                    if self.is_windows:
                        import msvcrt
                        # Use stored lock_size from acquisition (fixes fragility bug)
                        file_handle.seek(0)
                        msvcrt.locking(file_handle.fileno(), msvcrt.LK_UNLCK, lock_size)
                    else:
                        import fcntl
                        fcntl.flock(file_handle.fileno(), fcntl.LOCK_UN)
                except (OSError, ValueError):
                    # File already closed or lock already released - safe to ignore
                    pass
                finally:
                    file_handle.close()

    @contextmanager
    def _exclusive_lock(self):
        """
        Acquire exclusive lock for atomic read-modify-write operations.

        This lock ensures that the entire read-modify-write cycle is atomic,
        preventing race conditions between concurrent processes.

        Security Fix: SEC-016, SEC-019

        Yields:
            None (lock is held during context)

        Raises:
            TimeoutError: If lock cannot be acquired within timeout
        """
        # Check for migration lock first - block during migration (SEC-024)
        if self.migration_lock_path.exists():
            raise RuntimeError(
                "Migration in progress. State access blocked until migration completes. "
                "Wait for migration to finish or check for stale lock file."
            )

        lock_file = None
        lock_acquired = False

        try:
            # Create lock file if it doesn't exist
            self.lock_file_path.parent.mkdir(parents=True, exist_ok=True)

            # Open lock file (create if not exists)
            lock_file = open(self.lock_file_path, 'w', encoding='utf-8')

            # Retry loop with timeout
            for attempt in range(LOCK_MAX_RETRIES):
                try:
                    if self.is_windows:
                        import msvcrt
                        # Use LK_NBLCK for non-blocking, retry manually
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_acquired = True
                    break
                except (IOError, OSError):
                    if attempt < LOCK_MAX_RETRIES - 1:
                        time.sleep(LOCK_RETRY_DELAY_SECONDS)
                    else:
                        raise TimeoutError(
                            f"Could not acquire exclusive state lock after "
                            f"{LOCK_TIMEOUT_SECONDS} seconds. Another process may be "
                            "holding the lock."
                        )

            # Write PID to lock file for debugging
            lock_file.write(f"{os.getpid()}\n{self.time_provider.utc_now().isoformat()}\n")
            lock_file.flush()

            yield

        finally:
            if lock_file:
                try:
                    if lock_acquired:
                        if self.is_windows:
                            import msvcrt
                            lock_file.seek(0)
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except (OSError, ValueError):
                    pass
                finally:
                    lock_file.close()

    @contextmanager
    def _migration_lock(self):
        """
        Acquire migration lock that blocks all other state access.

        This lock is used during migration to prevent data corruption
        from concurrent access by other processes (session_monitor,
        troubleshooting_tracker, etc.).

        Security Fix: SEC-024

        Yields:
            None (lock is held during context)

        Raises:
            TimeoutError: If lock cannot be acquired within timeout
            RuntimeError: If migration is already in progress
        """
        lock_file = None
        lock_acquired = False

        try:
            # Check for existing migration lock
            if self.migration_lock_path.exists():
                raise RuntimeError(
                    "Migration already in progress. Another migration process "
                    "holds the lock. Wait for it to complete or remove stale lock."
                )

            # Create migration lock directory if needed
            self.migration_lock_path.parent.mkdir(parents=True, exist_ok=True)

            # Create and lock migration file
            lock_file = open(self.migration_lock_path, 'w', encoding='utf-8')

            # Acquire lock with retry
            for attempt in range(LOCK_MAX_RETRIES):
                try:
                    if self.is_windows:
                        import msvcrt
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_acquired = True
                    break
                except (IOError, OSError):
                    if attempt < LOCK_MAX_RETRIES - 1:
                        time.sleep(LOCK_RETRY_DELAY_SECONDS)
                    else:
                        raise TimeoutError(
                            f"Could not acquire migration lock after "
                            f"{LOCK_TIMEOUT_SECONDS} seconds."
                        )

            # Write migration info
            lock_file.write(f"Migration started: {self.time_provider.utc_now().isoformat()}\n")
            lock_file.write(f"PID: {os.getpid()}\n")
            lock_file.flush()

            yield

        finally:
            if lock_file:
                try:
                    if lock_acquired:
                        if self.is_windows:
                            import msvcrt
                            lock_file.seek(0)
                            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except (OSError, ValueError):
                    pass
                finally:
                    lock_file.close()

            # Remove migration lock file
            try:
                if self.migration_lock_path.exists():
                    self.migration_lock_path.unlink()
            except OSError:
                pass

    def _atomic_write(self, data: Dict[str, Any], target_file: Path) -> None:
        """
        Atomically write JSON data to file.

        Args:
            data: Dictionary to write
            target_file: Target file path

        Security Fix: SEC-014 (fsync before replace), SEC-015 (temp file cleanup)
        ISS-STATEWRITECONTENTION-9.13.0-001 (Yuuji, AMD10-42): bounded
        retry-with-backoff around `os.replace()`, scoped EXCLUSIVELY to a
        transient Windows sharing violation (see
        `_is_transient_windows_sharing_violation()` above this class) --
        every other exception propagates on the first attempt, unretried.

        Note: This method should be called within an _exclusive_lock() context
        to ensure atomic read-modify-write operations.
        """
        tmp_path = None
        try:
            # Write to temp file first
            with tempfile.NamedTemporaryFile(
                'w',
                encoding='utf-8',
                delete=False,
                dir=target_file.parent,
                suffix='.tmp'
            ) as tmp_file:
                json.dump(data, tmp_file, indent=2, ensure_ascii=False)
                # SEC-014 fix: Flush and fsync before atomic replace
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
                tmp_path = tmp_file.name

            # Atomic replace, with a bounded retry for the narrow transient
            # Windows sharing-violation class this fix targets
            # (ISS-STATEWRITECONTENTION-9.13.0-001) -- e.g. OneDrive sync or
            # another reader briefly holding a share handle across the
            # rename. The target file is never touched until os.replace()
            # actually succeeds, so atomicity is preserved on every retry
            # (no partial file is ever possible); every OTHER exception
            # (including a PermissionError for any other reason) propagates
            # immediately on the FIRST attempt into the except block below.
            attempt = 0
            while True:
                try:
                    os.replace(tmp_path, target_file)
                    break
                except OSError as replace_exc:
                    if (
                        not _is_transient_windows_sharing_violation(replace_exc)
                        or attempt >= _ATOMIC_WRITE_MAX_RETRIES
                    ):
                        raise
                    attempt += 1
                    print(
                        f"[!] ISS-STATEWRITECONTENTION-9.13.0-001: transient sharing "
                        f"violation replacing {target_file.name} "
                        f"(retrying, attempt {attempt}/{_ATOMIC_WRITE_MAX_RETRIES}): "
                        f"{replace_exc}",
                        file=sys.stderr,
                    )
                    time.sleep(_ATOMIC_WRITE_RETRY_BACKOFF_SECONDS * attempt)
        except Exception:
            # SEC-015 fix: Clean up temp file on error
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

        # ISS-083: stamp a local write-attestation for this sanctioned
        # write. This runs AFTER the write has already succeeded above and
        # is strictly best-effort observability for drift detection -- any
        # failure here must never surface as a failure of the state write
        # itself (hence the isolated try/except and no re-raise).
        self._attest_write(target_file)

    def _attest_write(self, target_file: Path) -> None:
        """
        Best-effort ISS-083 write attestation for a just-completed atomic
        write to *target_file*.

        Reads back the exact bytes now on disk (rather than re-serializing
        the in-memory dict) so the recorded content hash always matches
        reality, and stamps a signed ledger entry keyed by the file's
        basename -- the same key scripts/validate-protocol.py's drift
        detection uses (Path(result.file).name).

        Never raises: attestation is advisory metadata for drift detection,
        not a correctness requirement of the state write itself (which has
        already completed by the time this runs).

        CodeRabbit PR#108: when `_ATTESTATION_AVAILABLE` is False (module
        absent), we return SILENTLY -- that's an expected, common
        deployment shape (attestation.py just isn't present) and not worth
        warning about on every write. When attestation IS available but a
        runtime failure occurs during the actual stamp attempt (corrupt
        ledger, permission error, unexpected exception, etc.), that's a
        DIFFERENT and more actionable condition -- print a concise stderr
        warning identifying the target file and the exception so an
        operator can tell "module absent" (silent, expected) apart from
        "attestation attempted and failed" (warned, worth investigating).
        Still fully fail-soft: never re-raises, never blocks the caller.

        CodeRabbit PR#108 round 2: `record_write()` is fail-soft internally
        -- it can return False (e.g. lock never acquired, ledger save
        failed) WITHOUT raising. The exception handler alone missed that
        path, silently dropping the exact observability gap ISS-083 exists
        to close. A False return now gets the same class of stderr warning
        as an exception; a True return stays silent (the common case).

        SEC-ATTEST-PSM-001 (Megumi, P2, CWE-532): REDACTED -- only the
        file's basename (never the full `target_file` path) and the
        exception's TYPE name (never `str(e)`) are printed. For the
        OSError family in particular, `str(e)` commonly embeds the full
        absolute path that failed (e.g. `C:\\Users\\<user>\\...`), which
        would leak the local username/path layout to stderr/CI logs/
        transcripts. Mirrors the same redaction already applied to
        `session_monitor.py::_attest_write` (Megumi @approved there). The
        new False-return warning below carries no path/exception detail
        either -- only the basename and a fixed reason token.
        """
        if not _ATTESTATION_AVAILABLE:
            return
        try:
            content = target_file.read_bytes()
            attested = _attest_record_write(
                self.state_dir, target_file.name, content, writer="ProjectStateManager"
            )
            if not attested:
                print(
                    f"[WARN] Write attestation returned failure for {target_file.name} "
                    "(record_write returned False)",
                    file=sys.stderr,
                )
        except Exception as e:
            print(
                f"[WARN] Write attestation failed for {target_file.name} ({type(e).__name__})",
                file=sys.stderr,
            )

    def load_project_state(self) -> Dict[str, Any]:
        """
        Load complete project state with file locking.

        Returns:
            Complete project state dictionary

        Security Fix: SEC-013 (TOCTOU race condition)
        """
        # SEC-013 fix: Remove exists check, handle FileNotFoundError from open
        try:
            with self._file_lock(self.project_state_file, 'r') as f:
                return json.load(f)
        except FileNotFoundError:
            raise FileNotFoundError(f"project-state.json not found: {self.project_state_file}")

    def _load_project_state_internal(self) -> Dict[str, Any]:
        """
        Internal load without locking - for use within _exclusive_lock context.

        Returns:
            Complete project state dictionary

        Note: Creates default state on fresh install (fixes FileNotFoundError on update methods)
        """
        try:
            with open(self.project_state_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            # Fresh install - create default state structure
            return {
                "protocol_version": self._canonical_protocol_version(),
                "session_tracking": {},
                "troubleshooting": {"sessions": [], "metadata": {"total_sessions_all_time": 0}},
                "agent_invocation_tracking": {},
                "tier_tracking": {},
                # DZP-Train (v9.13.0, spec residual R-6, docs/superpowers/specs/
                # 2026-08-12-dzp-train-skill-design.md): a genuinely empty {}
                # here (mirroring the other fresh-install namespaces above) is
                # deliberately tolerated as "no train has ever started" by
                # get_train_tracking() below -- see that method's raw == {}
                # branch. Kept as a bare {} literal (not a full
                # _default_train_tracking() shape) for the same reason the
                # sibling namespaces above are bare {} too: this dict is the
                # "nothing has been consolidated/initialized yet" shape, not
                # the "namespace initialized with defaults" shape -- the two
                # are deliberately distinct so a genuinely-untouched fresh
                # install is trivially distinguishable from one that has
                # already written (and could therefore have corrupted) a
                # real train_tracking block.
                "train_tracking": {}
            }

    def save_project_state(self, state: Dict[str, Any]) -> None:
        """
        Save complete project state atomically with exclusive lock.

        Args:
            state: Complete project state dictionary

        Security Fix: SEC-016 (No lock during save operation)

        Note: This method acquires an exclusive lock before writing.
        For read-modify-write operations, use the update_* methods instead
        which hold the lock through the entire operation.
        """
        with self._exclusive_lock():
            self._atomic_write(state, self.project_state_file)

    # =========================================================================
    # NAMESPACE-SPECIFIC METHODS
    # =========================================================================

    def get_session_tracking(self) -> Dict[str, Any]:
        """
        Get session tracking data with fallback to legacy file.

        Returns:
            Session tracking namespace data

        Security Fix: SEC-017 (legacy file read with lock)
        """
        state = self.load_project_state()

        # Check for new consolidated format
        if "session_tracking" in state and not state["session_tracking"].get("_deprecated"):
            return state["session_tracking"]

        # Fallback to legacy session-state.json with locking (SEC-017 fix)
        if self.session_state_file.exists():
            print(f"Tell /Sukuna[WARN] Using legacy session-state.json (migration pending)")
            with self._file_lock(self.session_state_file, 'r') as f:
                legacy_data = json.load(f)
            return legacy_data

        # Return empty structure
        return self._default_session_tracking()

    def update_session_tracking(self, session_data: Dict[str, Any]) -> None:
        """
        Update session tracking data atomically.

        Args:
            session_data: Updated session tracking data

        Security Fix: SEC-019 (Read-modify-write race condition)
        Lock is held through entire read-modify-write cycle.
        """
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            state["session_tracking"] = session_data
            state["session_tracking"]["last_updated"] = self.time_provider.utc_now().isoformat()
            self._atomic_write(state, self.project_state_file)

    def get_agent_invocation_tracking(self) -> Dict[str, Any]:
        """
        Get agent invocation tracking with fallback to legacy file.

        Returns:
            Agent invocation tracking namespace data

        Security Fix: SEC-017 (legacy file read with lock)
        """
        state = self.load_project_state()

        # Check for new consolidated format
        if "agent_invocation_tracking" in state and not state["agent_invocation_tracking"].get("_deprecated"):
            return state["agent_invocation_tracking"]

        # Fallback to legacy agent-invocation-tracker.json with locking (SEC-017 fix)
        if self.agent_invocation_file.exists():
            print(f"Tell /Sukuna[WARN] Using legacy agent-invocation-tracker.json (migration pending)")
            with self._file_lock(self.agent_invocation_file, 'r') as f:
                legacy_data = json.load(f)
            return legacy_data

        # Return empty structure
        return self._default_agent_invocation_tracking()

    def update_agent_invocation_tracking(self, invocation_data: Dict[str, Any]) -> None:
        """
        Update agent invocation tracking atomically.

        Args:
            invocation_data: Updated agent invocation data

        Security Fix: SEC-019 (Read-modify-write race condition)
        Lock is held through entire read-modify-write cycle.
        """
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            state["agent_invocation_tracking"] = invocation_data
            state["agent_invocation_tracking"]["_last_updated"] = self.time_provider.utc_now().isoformat()
            self._atomic_write(state, self.project_state_file)

    def get_troubleshooting(self) -> Dict[str, Any]:
        """
        Get troubleshooting data with fallback to legacy file and old sections.

        Returns:
            Troubleshooting namespace data

        Security Fix: SEC-017 (legacy file read with lock)
        """
        state = self.load_project_state()

        # Check for new consolidated format
        if "troubleshooting" in state and not state["troubleshooting"].get("_deprecated"):
            return state["troubleshooting"]

        # Build from legacy sections + file
        troubleshooting_data = {
            "_comment": "Troubleshooting session tracking - consolidated",
            "_schema_version": "2.0.0",
            "active_session": state.get("troubleshooting_session", {}),
            "statistics": state.get("troubleshooting_statistics", {}),
            "history": {
                "sessions": [],
                "metadata": {}
            }
        }

        # Merge history from troubleshooting-history.json with locking (SEC-017 fix)
        if self.troubleshooting_history_file.exists():
            print(f"Tell /Sukuna[WARN] Using legacy troubleshooting-history.json (migration pending)")
            with self._file_lock(self.troubleshooting_history_file, 'r') as f:
                legacy_history = json.load(f)
            troubleshooting_data["history"] = {
                "sessions": legacy_history.get("sessions", []),
                "metadata": legacy_history.get("metadata", {})
            }

        return troubleshooting_data

    def update_troubleshooting(self, troubleshooting_data: Dict[str, Any]) -> None:
        """
        Update troubleshooting data atomically.

        Args:
            troubleshooting_data: Updated troubleshooting data

        Security Fix: SEC-019 (Read-modify-write race condition)
        Lock is held through entire read-modify-write cycle.
        """
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            state["troubleshooting"] = troubleshooting_data
            if "statistics" in troubleshooting_data:
                state["troubleshooting"]["statistics"]["last_updated"] = self.time_provider.utc_now().isoformat()
            self._atomic_write(state, self.project_state_file)

    def get_tier_tracking(self) -> Dict[str, Any]:
        """
        Get tier tracking data (deduplicated from tier_usage_statistics and tier_statistics).

        Returns:
            Tier tracking namespace data
        """
        state = self.load_project_state()

        # Check for new consolidated format
        if "tier_tracking" in state and not state["tier_tracking"].get("_deprecated"):
            return state["tier_tracking"]

        # Merge from old duplicated sections
        tier_stats = state.get("tier_statistics", {})
        tier_usage = state.get("tier_usage_statistics", {})

        # Prefer tier_statistics (more complete), fallback to tier_usage_statistics
        if tier_stats and not tier_stats.get("_deprecated"):
            return tier_stats
        elif tier_usage and not tier_usage.get("_deprecated"):
            return tier_usage
        else:
            return self._default_tier_tracking()

    def update_tier_tracking(self, tier_data: Dict[str, Any]) -> None:
        """
        Update tier tracking data atomically.

        Args:
            tier_data: Updated tier tracking data

        Security Fix: SEC-019 (Read-modify-write race condition)
        Lock is held through entire read-modify-write cycle.
        """
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            state["tier_tracking"] = tier_data
            state["tier_tracking"]["last_updated"] = self.time_provider.utc_now().isoformat()
            self._atomic_write(state, self.project_state_file)

    # =========================================================================
    # DEFAULT STRUCTURES
    # =========================================================================

    # =========================================================================
    # WORK STREAK (v9.12.0 A3 -- ADR docs/superpowers/specs/2026-08-04-
    # clock-authority-adr.md decision D7, Toji gate 2; governing audit
    # audits/2026-08-01-toji-session-time-authority-claude-codex.md finding
    # SEC-001, HIGH). Durable rolling protected-work state that survives
    # every session-lifecycle boundary -- see session_monitor.py's
    # start_session()/_archive_session()/update_interaction()/record_break()
    # for the read/write call sites; this class owns ONLY the D7.6
    # fail-closed persistence contract.
    # =========================================================================

    _WORK_STREAK_SCHEMA_VERSION = 1

    def _default_work_streak(self) -> Dict[str, Any]:
        """ADR D7.2 default/empty work-streak record (no streak open yet).
        Carries every field D7.2 names, plus `work_streak_schema` (D7.1) and
        one internal bookkeeping field, `_streak_session_baseline_minutes`
        -- NOT part of the ADR's normative field list. It records the
        accumulated-minutes value inherited from BEFORE the currently
        active session joined the streak, so session_monitor.py's
        update_interaction()/_archive_session() can implement D7.7's
        "flush the incremental delta on every recorded interaction" rule as
        `baseline + this_session_elapsed` without re-summing session_history
        on every call."""
        return {
            "work_streak_schema": self._WORK_STREAK_SCHEMA_VERSION,
            "streak_start_utc": None,
            "accumulated_protected_work_minutes": 0,
            "last_qualifying_break_utc": None,
            "last_qualifying_break_duration_minutes": None,
            "high_risk_block_active": False,
            "last_trusted_boundary_utc": None,
            "_streak_session_baseline_minutes": 0,
            "last_updated": None,
        }

    @staticmethod
    def _parse_utc_or_none(value: Any) -> Optional[_datetime]:
        """Local, dependency-light ISO-8601 parser used ONLY by the D7.6
        internal-consistency check below. Deliberately NOT
        session_monitor.py's `_parse_utc()` -- this module must stay
        import-independent of session_monitor.py (session_monitor.py already
        imports THIS module; the reverse would be circular)."""
        if not isinstance(value, str) or not value:
            return None
        try:
            normalized = value.strip()
            if normalized.endswith("Z"):
                normalized = normalized[:-1] + "+00:00"
            return _datetime.fromisoformat(normalized)
        except (ValueError, TypeError):
            return None

    def _work_streak_is_internally_consistent(self, record: Any) -> bool:
        """D7.6's 'internal-consistency check': a negative accumulated
        minutes value, an unparseable UTC-instant field, or a
        work_streak_schema mismatch are each independently disqualifying --
        any one of them means this record fails closed rather than being
        trusted as-is."""
        if not isinstance(record, dict):
            return False
        if record.get("work_streak_schema") != self._WORK_STREAK_SCHEMA_VERSION:
            return False
        minutes = record.get("accumulated_protected_work_minutes")
        if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes < 0:
            return False
        for key in ("streak_start_utc", "last_qualifying_break_utc", "last_trusted_boundary_utc"):
            value = record.get(key)
            if value is not None and self._parse_utc_or_none(value) is None:
                return False
        return True

    def get_work_streak(self) -> Dict[str, Any]:
        """ADR D7.6 fail-closed read contract.

        - `time_schema` absent from the top-level state entirely (a
          genuinely pre-migration file, or a fresh install that has never
          run the A5 migration): the Migration Policy's `.get(..., default)`
          tolerance applies -- an absent `work_streak` block is simply a
          fresh, empty streak, exactly like any other consolidated
          namespace's first read (session_tracking/tier_tracking
          precedent). This is the ONLY case this tolerant fallback is
          permitted to cover for `work_streak` (D7.6).
        - `time_schema >= 1` (a migrated install) but `work_streak` is
          absent, unparseable, or fails the internal-consistency check:
          FAIL CLOSED -- never a silent default. Returns a record with
          `high_risk_block_active=True`, every timestamp field left at its
          conservative "streak still open" default (never fabricated as a
          fresh boundary an anomalous read could exploit), a transient
          `_fail_closed: True` marker (stripped by `update_work_streak()`,
          never persisted), and a loud stderr diagnostic (never silent).
        """
        try:
            state = self.load_project_state()
        except FileNotFoundError:
            # A genuinely fresh install (no project-state.json at all yet)
            # is the same "no time_schema" tolerance case as an existing
            # file that simply predates this namespace.
            return self._default_work_streak()
        time_schema = state.get("time_schema")
        raw = state.get("work_streak")

        if time_schema is None:
            if isinstance(raw, dict) and self._work_streak_is_internally_consistent(raw):
                return raw
            return self._default_work_streak()

        if isinstance(raw, dict) and self._work_streak_is_internally_consistent(raw):
            return raw

        print(
            "[!] SEC-CLOCKADR-9.12.0-001: work_streak block is absent, "
            "unparseable, or internally inconsistent on a migrated "
            "(time_schema >= 1) state file. Failing CLOSED per ADR D7.6: "
            "treating the protection window as still OPEN and enabling "
            "high_risk_block_active -- never silently resetting to a fresh "
            "streak.",
            file=sys.stderr,
        )
        fail_closed = self._default_work_streak()
        fail_closed["high_risk_block_active"] = True
        fail_closed["_fail_closed"] = True
        return fail_closed

    def update_work_streak(self, work_streak_data: Dict[str, Any]) -> None:
        """Atomic read-modify-write, same locking discipline as every other
        namespace accessor in this module (SEC-019 precedent)."""
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            data = dict(work_streak_data)
            data.pop("_fail_closed", None)  # transient read-time marker, never persisted
            data["last_updated"] = self.time_provider.utc_now().isoformat()
            state["work_streak"] = data
            self._atomic_write(state, self.project_state_file)

    # =========================================================================
    # TRAIN TRACKING (v9.13.0 -- docs/superpowers/specs/2026-08-12-dzp-train-
    # skill-design.md §6, and its executable counterpart protocol/skills/
    # dzp-train.md §4. Mirrors the WORK STREAK section immediately above:
    # same three-method namespace-accessor shape (get_/update_/_default_),
    # same atomic-lock discipline (update_* holds _exclusive_lock() through
    # the entire read-modify-write cycle), and -- because this namespace
    # AUTHORIZES autonomous per-task git commits and agent dispatches, a
    # strictly HIGHER-stakes surface than the read-only work_streak gate --
    # the SAME fail-closed philosophy as _work_streak_is_internally_
    # consistent()/get_work_streak() (ADR D7.6 precedent), adapted to this
    # namespace's own corruption classes (schema-version mismatch;
    # unparseable gates/phase_cursor timestamp; an out-of-enum
    # task_ledger.state) rather than duplicated verbatim, since train_tracking
    # has no work_streak-style "genuinely pre-migration file" tolerance case
    # to preserve -- it is a brand-new namespace with exactly one tolerated
    # absence shape (see get_train_tracking() below).
    # =========================================================================

    _TRAIN_TRACKING_SCHEMA_VERSION = 1

    # Spec §6 "History bounding": hard cap of the last 20 closed trains in
    # `history`; older entries are pruned ON WRITE (enforced inside
    # update_train_tracking(), never left to callers), with cumulative
    # counts preserved in `history_summary` so long-run statistics are not
    # lost -- only the per-train narrative detail.
    _TRAIN_HISTORY_HARD_CAP = 20

    # Spec §6 schema (v1) `task_ledger[].state` enumerated set, and the skill
    # file's (protocol/skills/dzp-train.md §4) non-skippable invariant 6
    # verbatim: "pending|dispatched|delivered|approved|committed".
    _TRAIN_LEDGER_STATES = frozenset(
        {"pending", "dispatched", "delivered", "approved", "committed"}
    )

    # SEC-DZPTRAIN-9.13.0-005 (Megumi, AMD16-1 review 2026-09-10): the
    # `active_train.park` enums, mirroring dzp_train.PARK_WAKE_PROVIDERS /
    # PARK_CLOSERS -- deliberately DUPLICATED, not imported, for the same
    # reason _TRAIN_LEDGER_STATES mirrors dzp_train.TASK_LEDGER_STATES (that
    # module must stay free of this module's lock/attestation/clock chain).
    # tests/test_dzp_train_park.py pins both pairs against each other.
    _TRAIN_PARK_WAKE_PROVIDERS = frozenset({"claude-code-cron", "none"})
    _TRAIN_PARK_CLOSERS = frozenset({"wake", "manual", "session-start-go"})

    # SEC-TRAIN-9.13.0-001 (Toji 2026-08-13 audit, AI-002): the closed
    # `active_train.station` enum, verbatim from protocol/skills/dzp-train.md
    # §6's own sample schema block ("spec|plan|plan-review|run|final-audit|
    # awaiting-disposition|complete|aborted") -- this field was PREVIOUSLY
    # never checked against any known value at all.
    _TRAIN_STATIONS = frozenset(
        {
            "spec",
            "plan",
            "plan-review",
            "run",
            "final-audit",
            "awaiting-disposition",
            "complete",
            "aborted",
        }
    )

    # SEC-TRAIN-9.13.0-001 (Toji 2026-08-13 audit, AI-002): stations only
    # reachable BY PASSING THROUGH Station 4 (RUN) -- per dzp-train.md's own
    # strictly sequential lifecycle (SPEC -> PLAN -> PLAN-REVIEW ->
    # [GATE 3: "go"] -> RUN -> FINAL AUDIT -> DISPOSITION), reaching any one
    # of these requires GATE 1 (spec_approved_utc), GATE 2
    # (plan_approved_utc), AND GATE 3 (activated_utc) to have ALL already
    # fired. `"aborted"` is deliberately EXCLUDED: a train may abort from
    # ANY station, including before GATE 1 ever fired (e.g. aborted during
    # SPEC), so a null gate at that station is not itself disqualifying.
    _TRAIN_STATIONS_REQUIRING_FULL_GATE_HISTORY = frozenset(
        {"run", "final-audit", "awaiting-disposition", "complete"}
    )

    def _default_train_tracking(self) -> Dict[str, Any]:
        """Default/empty train_tracking record -- no train ever started, or
        (get_train_tracking() only) a synthetic placeholder shape used to
        carry the fail-closed markers when a PRESENT block fails validation.
        `resume_blocked` is this namespace's `high_risk_block_active`
        equivalent: the one boolean every consumer (the /dzp-train resume
        skill instructions, and any future orchestration code) MUST check
        before treating "no active_train" as trustworthy."""
        return {
            "schema": self._TRAIN_TRACKING_SCHEMA_VERSION,
            "active_train": None,
            "history": [],
            "history_summary": {"total_trains_closed": 0},
            "resume_blocked": False,
            "last_updated": None,
        }

    def _train_tracking_is_internally_consistent(self, record: Any) -> bool:
        """Fail-closed internal-consistency check, mirroring
        _work_streak_is_internally_consistent()'s discipline: a
        schema-version mismatch, an out-of-enum `active_train.station`, an
        unparseable UTC-instant field anywhere under `active_train.gates` /
        `active_train.phase_cursor`, a `task_ledger` entry whose `state` is
        outside `_TRAIN_LEDGER_STATES`, a malformed `active_train.park`
        (SEC-DZPTRAIN-9.13.0-005: non-dict; unparseable `at_utc` /
        `resume_at_utc`; unparseable `closed_utc`; `closed_by` outside
        `_TRAIN_PARK_CLOSERS`; a half-closed park where exactly one of
        `closed_utc`/`closed_by` is null; `wake.provider` outside
        `_TRAIN_PARK_WAKE_PROVIDERS`; or a non-list `park_history`) -- a
        corrupted park must trip `resume_blocked`, never surface later as a
        raw ValueError from dzp_train.park_state() at a call site that was
        told to trust this read -- OR a station at/after RUN reached
        with any preceding gate timestamp still null (SEC-TRAIN-9.13.0-001,
        Toji 2026-08-13 audit finding AI-002 -- protocol/skills/dzp-train.md
        Station 4's own documented entry condition: GATE 1/2/3 must all
        have already fired) are each INDEPENDENTLY disqualifying -- any one
        of them means this record fails closed rather than being trusted
        as-is. Reuses the SAME `_parse_utc_or_none()` static helper the
        work-streak check uses (single source of truth for "what counts as
        a parseable UTC-instant string" across both fail-closed contracts
        in this module)."""
        if not isinstance(record, dict):
            return False
        if record.get("schema") != self._TRAIN_TRACKING_SCHEMA_VERSION:
            return False

        history = record.get("history", [])
        if not isinstance(history, list):
            return False

        active_train = record.get("active_train")
        if active_train is None:
            return True
        if not isinstance(active_train, dict):
            return False

        station = active_train.get("station")
        if station not in self._TRAIN_STATIONS:
            return False

        gates = active_train.get("gates") or {}
        if not isinstance(gates, dict):
            return False
        gate_values: Dict[str, Any] = {}
        for key in ("spec_approved_utc", "plan_approved_utc", "activated_utc"):
            value = gates.get(key)
            if value is not None and self._parse_utc_or_none(value) is None:
                return False
            gate_values[key] = value

        if station in self._TRAIN_STATIONS_REQUIRING_FULL_GATE_HISTORY:
            # SEC-TRAIN-9.13.0-001: reaching RUN or any later station is
            # only possible once GATE 1, GATE 2, AND GATE 3 have all
            # recorded a timestamp -- a null value here means either
            # corrupted/hand-edited state, or a resume attempt against a
            # ledger that never legitimately reached this station. Either
            # way it must fail closed, never be trusted as "not yet
            # provided."
            for key in ("spec_approved_utc", "plan_approved_utc", "activated_utc"):
                if gate_values[key] is None:
                    return False

        phase_cursor = active_train.get("phase_cursor") or {}
        if not isinstance(phase_cursor, dict):
            return False
        pc_value = phase_cursor.get("last_phase_close_utc")
        if pc_value is not None and self._parse_utc_or_none(pc_value) is None:
            return False

        task_ledger = active_train.get("task_ledger", [])
        if not isinstance(task_ledger, list):
            return False
        for entry in task_ledger:
            if not isinstance(entry, dict):
                return False
            if entry.get("state") not in self._TRAIN_LEDGER_STATES:
                return False

        # SEC-DZPTRAIN-9.13.0-005: `park` is durable state inside the one
        # namespace that authorizes unattended resume; it is held to the
        # same fail-closed bar as every field above. Absent (None) is the
        # ordinary "never parked" case and is fine.
        park = active_train.get("park")
        if park is not None:
            if not isinstance(park, dict):
                return False
            for key in ("at_utc", "resume_at_utc"):
                if self._parse_utc_or_none(park.get(key)) is None:
                    return False
            closed_utc = park.get("closed_utc")
            if closed_utc is not None and self._parse_utc_or_none(closed_utc) is None:
                return False
            closed_by = park.get("closed_by")
            if closed_by is not None and closed_by not in self._TRAIN_PARK_CLOSERS:
                return False
            if (closed_utc is None) != (closed_by is None):
                return False
            wake = park.get("wake")
            if not isinstance(wake, dict):
                return False
            if wake.get("provider") not in self._TRAIN_PARK_WAKE_PROVIDERS:
                return False
        if not isinstance(active_train.get("park_history", []), list):
            return False

        return True

    def get_train_tracking(self) -> Dict[str, Any]:
        """Fail-closed read contract for `train_tracking` (spec §6 /
        protocol/skills/dzp-train.md §4 non-skippable invariant 6).

        - No `project-state.json` at all yet (genuinely fresh install), OR
          the `train_tracking` key is entirely ABSENT, OR it is present but
          a bare `{}` (the fresh-install literal in
          _load_project_state_internal() above -- "namespace slot exists
          but was never initialized"): tolerated as "no train has ever
          started", returning `_default_train_tracking()`. This is the ONLY
          tolerated-absence shape for this namespace -- there is no
          work_streak-style "genuinely pre-migration file" distinction to
          make here, since train_tracking did not exist before v9.13.0.
        - Present with real content (a non-empty dict) and passes
          `_train_tracking_is_internally_consistent()`: returned as-is.
        - Present with real content but FAILS validation (schema mismatch,
          unparseable gates/phase_cursor timestamp, or an out-of-enum
          task_ledger.state): FAIL CLOSED -- never silently reported as "no
          active train". Returns `_default_train_tracking()` with
          `resume_blocked=True` and a transient `_fail_closed=True` marker
          (stripped by update_train_tracking(), never persisted), plus a
          loud stderr diagnostic. Per the spec, ONLY `/dzp-train resume`
          explicitly forcing past this may proceed -- this method itself
          never does anything but report the fail-closed state loudly.
        """
        try:
            state = self.load_project_state()
        except FileNotFoundError:
            return self._default_train_tracking()

        raw = state.get("train_tracking")
        if raw is None or raw == {}:
            return self._default_train_tracking()

        if isinstance(raw, dict) and self._train_tracking_is_internally_consistent(raw):
            return raw

        print(
            "[!] train_tracking block is present but unparseable or "
            "internally inconsistent (schema-version mismatch, an "
            "unparseable gates/phase_cursor timestamp, or a task_ledger "
            "entry with an out-of-enum state). Failing CLOSED per the "
            "DZP-Train spec (docs/superpowers/specs/2026-08-12-dzp-train-"
            "skill-design.md §6): refusing to report 'no active train' -- "
            "only an explicit '/dzp-train resume' force-past may proceed.",
            file=sys.stderr,
        )
        fail_closed = self._default_train_tracking()
        fail_closed["resume_blocked"] = True
        fail_closed["_fail_closed"] = True
        return fail_closed

    def update_train_tracking(self, train_tracking_data: Dict[str, Any]) -> None:
        """Atomic read-modify-write, same locking discipline as every other
        namespace accessor in this module (SEC-019 precedent), plus the
        spec §6 "History bounding" enforcement: `history` is capped at the
        last `_TRAIN_HISTORY_HARD_CAP` (20) entries on EVERY write, with any
        entries pruned this call folded into `history_summary.
        total_trains_closed` so long-run counts are never lost -- only the
        per-train narrative detail for anything beyond the most recent 20.

        Callers pass the FULL desired `train_tracking` shape each time
        (read via get_train_tracking(), mutated in memory, written back --
        the same round-trip convention every sibling namespace uses), so
        `history_summary` here is read FROM the caller's own payload (which
        itself came from a prior get_train_tracking() read) rather than
        re-derived from the currently-persisted state -- this mirrors
        update_work_streak()'s "trust the caller's round-tripped record"
        convention exactly.
        """
        with self._exclusive_lock():
            state = self._load_project_state_internal()
            data = dict(train_tracking_data)
            data.pop("_fail_closed", None)  # transient read-time marker, never persisted

            history = list(data.get("history") or [])
            summary = dict(data.get("history_summary") or {"total_trains_closed": 0})
            if len(history) > self._TRAIN_HISTORY_HARD_CAP:
                pruned_count = len(history) - self._TRAIN_HISTORY_HARD_CAP
                summary["total_trains_closed"] = summary.get("total_trains_closed", 0) + pruned_count
                history = history[-self._TRAIN_HISTORY_HARD_CAP:]
            data["history"] = history
            data["history_summary"] = summary
            # Belt-and-suspenders: every record written through THIS accessor
            # carries `resume_blocked` explicitly (defaulting False for a
            # normal, caller-authorized write) so a round-tripped record
            # (get -> mutate -> update -> get) always has the flag a caller
            # must check -- get_train_tracking()'s FAIL-CLOSED path sets it
            # to True independently of this default; this default only ever
            # applies to a genuine, caller-driven write.
            data.setdefault("resume_blocked", False)

            data["last_updated"] = self.time_provider.utc_now().isoformat()
            state["train_tracking"] = data
            self._atomic_write(state, self.project_state_file)

    def _default_session_tracking(self) -> Dict[str, Any]:
        """Return default session tracking structure."""
        return {
            "_comment": "Work session state tracking - migrated from session-state.json",
            "_schema_version": "1.0.0",
            "current_session": {
                "session_id": None,
                "session_active": False,
                "start_time": None,
                "last_interaction_time": None,
                "last_alert_time": None,
                "alert_count": 0,
                "escalation_level": 0,
                "user_last_choice": None,
                "break_acknowledged": False,
                "high_risk_operations_blocked": False,
                # Toji audit 2026-08-06 (IMPL-001/SEC-002 direct fixes) --
                # mirrors session_monitor.py's `_default_state()` shape.
                "streak_contribution_start_time": None,
                "pending_break_started_utc": None,
                "pending_break_reported_minutes": None
            },
            # CODE-SESSIONSTATE-9.13.0-001 (Yuuji, AMD10-42): previously a
            # SECOND, independently-hardcoded dict literal here that had
            # drifted from session_monitor.py's `_default_state()` shape by
            # missing `alerts_acknowledged` -- the same "two copies of one
            # default shape" drift class IMPL-004 already fixed once for
            # `thresholds` below. Now sourced from the single
            # `timing_policy.default_session_metrics()` factory both shapes
            # read from, so the two can never silently disagree again (see
            # tests/test_code_sessionstate_9_13_0_001_session_metrics_single_source.py).
            "session_metrics": default_session_metrics(),
            # v9.12.0 A5 (IMPL-004 full closure): sourced from the single
            # `timing_policy.py` defaults map (`TIMING_POLICY_DEFAULTS`,
            # imported above) instead of a second, independently-hardcoded
            # copy of these literals -- this dict previously also lacked
            # `late_night_end_hour` entirely, which is IMPL-004's direct
            # symptom (project_state_manager.py's default-state shape could
            # never represent the field session_monitor.py's in-memory
            # fallback already resolved).
            "thresholds": {
                "initial_alert_minutes": TIMING_POLICY_DEFAULTS["initial_alert_minutes"],
                "escalated_alert_minutes": TIMING_POLICY_DEFAULTS["escalated_alert_minutes"],
                "critical_session_minutes": TIMING_POLICY_DEFAULTS["critical_session_minutes"],
                "max_continuous_minutes": TIMING_POLICY_DEFAULTS["max_continuous_minutes"],
                "late_night_hour": TIMING_POLICY_DEFAULTS["late_night_hour"],
                "late_night_end_hour": TIMING_POLICY_DEFAULTS["late_night_end_hour"],
                "minimum_break_minutes": TIMING_POLICY_DEFAULTS["minimum_break_minutes"]
            },
            "session_history": [],
            "last_updated": None,
            "protocol_version": self._canonical_protocol_version()
        }

    def _default_agent_invocation_tracking(self) -> Dict[str, Any]:
        """Return default agent invocation tracking structure."""
        return {
            "_comment": "Agent invocation patterns - migrated from agent-invocation-tracker.json",
            "_purpose": "Track agent invocation patterns to detect session monitoring bypass",
            "_version": "1.0.0",
            "_last_updated": None,
            "tracking_enabled": True,
            "invocations": {
                "gojo": {"total_count": 0, "last_invocation": None, "description": "Mission Control & Protocol Guardian"},
                "yuuji": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Implementation Specialist"},
                "megumi": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Security & Performance Analyst"},
                "nobara": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Creative Strategy & UX Specialist"},
                "todo": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Database & Backend Specialist"},
                "maki": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Performance Optimization Specialist"},
                "panda": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "Build & Integration Specialist"},
                "inumaki": {"total_count": 0, "direct_invocations": 0, "routed_invocations": 0, "last_invocation": None, "description": "API & Communication Specialist"},
                "sukuna": {"total_count": 0, "direct_invocations": 0, "last_invocation": None, "description": "System Update Adversary"}
            },
            "bypass_detection": {
                "enabled": True,
                "threshold_minutes": 30,
                "bypass_alerts": []
            },
            "session_correlation": {
                "enabled": True,
                "track_duration_at_invocation": True,
                "_comment": "Correlates agent invocations with session duration"
            }
        }

    def _default_tier_tracking(self) -> Dict[str, Any]:
        """Return default tier tracking structure."""
        return {
            "_comment": "Unified tier statistics - replaces tier_usage_statistics and tier_statistics",
            "last_updated": self.time_provider.utc_now().isoformat(),
            "total_features": 0,
            "tier_distribution": {
                "tier_1": 0,
                "tier_2": 0,
                "tier_3": 0
            },
            "average_time_per_tier": {
                "tier_1": 0.0,
                "tier_2": 0.0,
                "tier_3": 0.0
            },
            "compliance_rate": {
                "tier_1": 1.0,
                "tier_2": 1.0,
                "tier_3": 1.0
            },
            "bypass_count": 0,
            "violation_count": 0,
            "last_30_days": {
                "tier_1": 0,
                "tier_2": 0,
                "tier_3": 0
            },
            "events": []
        }

    # =========================================================================
    # MIGRATION SUPPORT
    # =========================================================================

    def is_migration_needed(self) -> bool:
        """
        Check if state consolidation migration is needed.

        Returns:
            True if migration required, False otherwise
        """
        state = self.load_project_state()

        # Check for new namespaces
        has_session_tracking = "session_tracking" in state and not state.get("session_tracking", {}).get("_deprecated")
        has_agent_invocation = "agent_invocation_tracking" in state and not state.get("agent_invocation_tracking", {}).get("_deprecated")
        has_tier_tracking = "tier_tracking" in state and not state.get("tier_tracking", {}).get("_deprecated")
        has_troubleshooting = "troubleshooting" in state and not state.get("troubleshooting", {}).get("_deprecated")

        # Check for old files
        has_old_session_file = self.session_state_file.exists()
        has_old_troubleshooting_file = self.troubleshooting_history_file.exists()
        has_old_agent_invocation_file = self.agent_invocation_file.exists()

        # Check for old sections
        has_tier_duplication = ("tier_usage_statistics" in state or "tier_statistics" in state) and not has_tier_tracking

        # Migration needed if:
        # 1. Old files exist OR
        # 2. New namespaces missing OR
        # 3. Tier duplication exists
        return (
            has_old_session_file or
            has_old_troubleshooting_file or
            has_old_agent_invocation_file or
            not has_session_tracking or
            not has_agent_invocation or
            not has_tier_tracking or
            not has_troubleshooting or
            has_tier_duplication
        )

    def get_migration_status(self) -> Dict[str, Any]:
        """
        Get detailed migration status for reporting.

        Returns:
            Migration status dictionary with details
        """
        state = self.load_project_state()

        return {
            "migration_needed": self.is_migration_needed(),
            "checks": {
                "session_tracking_present": "session_tracking" in state and not state.get("session_tracking", {}).get("_deprecated"),
                "agent_invocation_present": "agent_invocation_tracking" in state and not state.get("agent_invocation_tracking", {}).get("_deprecated"),
                "tier_tracking_present": "tier_tracking" in state and not state.get("tier_tracking", {}).get("_deprecated"),
                "troubleshooting_present": "troubleshooting" in state and not state.get("troubleshooting", {}).get("_deprecated"),
                "session_state_file_exists": self.session_state_file.exists(),
                "troubleshooting_history_file_exists": self.troubleshooting_history_file.exists(),
                "agent_invocation_file_exists": self.agent_invocation_file.exists(),
                "tier_duplication_exists": ("tier_usage_statistics" in state or "tier_statistics" in state) and "tier_tracking" not in state
            },
            "legacy_file_sizes": {
                "session-state.json": self.session_state_file.stat().st_size if self.session_state_file.exists() else 0,
                "troubleshooting-history.json": self.troubleshooting_history_file.stat().st_size if self.troubleshooting_history_file.exists() else 0,
                "agent-invocation-tracker.json": self.agent_invocation_file.stat().st_size if self.agent_invocation_file.exists() else 0
            }
        }


# Usage example
if __name__ == "__main__":
    import sys

    # Detect protocol root (script is in .protocol-state/, parent is root)
    protocol_root = Path(__file__).parent.parent

    manager = ProjectStateManager(protocol_root)

    # Check migration status
    status = manager.get_migration_status()

    print("=== Domain Zero Protocol - State Manager ===\n")
    print(f"Protocol Root: {protocol_root}")
    print(f"Migration Needed: {status['migration_needed']}\n")

    if status['migration_needed']:
        print("Migration Checks:")
        for check, result in status['checks'].items():
            symbol = "[X]" if result else "[ ]"
            print(f"  {symbol} {check}")

        print("\nLegacy File Sizes:")
        for file, size in status['legacy_file_sizes'].items():
            if size > 0:
                print(f"  {file}: {size} bytes")

        print("\nRun migration: python .protocol-state/migrate_state_consolidation.py --execute")
    else:
        print("[OK] State already consolidated - no migration needed")
