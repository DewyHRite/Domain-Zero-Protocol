"""Phase-1 encryption posture advisory (PLAN-CORTEX-ENC-001).
Best-effort, never raises — pure reporting for `brain status`.
"""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Final

# Reuse the cloud-sync token convention used by paths.py safety checks.
_SYNC_TOKENS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "box sync")

# ISS-CORTEXFLAPPING-9.13.0-001 (CORTEXSTARTUPSTATE-2 resume, backend caching
# half): `_disk_encryption_status()`'s OS-disk-encryption probe answers a
# question that changes on the order of "never during a session" (whether
# whole-disk encryption is on), yet was being re-shelled-out on EVERY single
# `posture_advisory()` call -- measured at ~5.14-5.41s per call on this task's
# own reference machine (`manage-bde.exe -status C:` on Windows), entirely
# independent of any SQLite lock contention. Combined with the frontend's 15s
# "unavailable" health-poll guard and lock-contention latency, this was a
# root contributor to the observed authenticated-health-call flapping
# (measured ~10.65s per authenticated `/api/v1/health` call, ~5.21s of which
# was this one uncached probe -- see this task's own checkpoint record).
#
# TTL chosen at 300s (5 minutes): long enough that a routine health poll
# (frontend cadence ~15-30s) almost never re-pays the subprocess cost, short
# enough that a mid-session change to disk-encryption state (rare, but not
# impossible -- an owner enabling BitLocker while Cortex UI stays open) is
# still reflected within one session-scale window rather than requiring a
# full service restart to notice. Reasoned, not measured against a real
# encryption-state-change event (out of this task's scope); a future
# adjustment is a one-line constant change, not a redesign.
#
# `bypass_cache=True` is the explicit-diagnostic escape hatch: a `brain
# doctor`/`get_posture` caller (`cortex_ui.facade.diagnostics.get_posture`)
# is asking THIS INSTANT's real posture on purpose, and must never be
# answered from a stale cache -- wired at that one call site, not the
# routine `cortex.health.build_status()` path, which keeps its default
# (cached) behavior. A bypassed call deliberately does NOT refresh the
# cache either (see `_disk_encryption_status`'s own comment) -- an explicit
# one-off diagnostic read must not silently suppress the NEXT routine
# call's own real probe.
_DISK_ENCRYPTION_CACHE_TTL_SECONDS: Final[float] = 300.0
_disk_encryption_cache_lock = threading.Lock()
_disk_encryption_cache: dict = {"value": None, "at": None}

# ISS-POSTUREPROBEDEDUP-9.13.0-P2-001 (AMD10-149, Maki V15 ruling 2026-10-21): IN-FLIGHT de-duplication.
# The cache above is written only AFTER the probe returns, so a caller arriving while the startup
# warm-up thread was still probing found it empty and ran its OWN second full probe (a first
# `/api/v1/health` measured 5.50-5.99 s in the M7 candidate, 5.47-5.53 s at c116). Exactly one probe is
# now in flight at a time: the caller that finds none becomes the LEADER and runs it; every other
# non-bypass caller is a FOLLOWER and waits on the leader's result instead of starting its own.
#
# A follower waits at most `_INFLIGHT_JOIN_TIMEOUT_SECONDS` (above the longest probe timeout, 8 s on
# Windows) and then answers "unknown" -- an always-acceptable answer (see `_disk_encryption_status`) --
# WITHOUT caching it and WITHOUT starting a second probe, so a hung probe can neither strand a caller
# nor be doubled. A leader whose probe RAISES releases its followers (they answer "unknown") and
# caches nothing; the exception still reaches the leader exactly as before. `bypass_cache=True` (the
# explicit "this instant's real posture" read, `brain doctor`) never joins a flight: it always runs its
# own probe, as it always has.
_INFLIGHT_JOIN_TIMEOUT_SECONDS: Final[float] = 12.0
_inflight_lock = threading.Lock()
_inflight: dict = {"flight": None}


class _Flight:
    """One in-flight probe: followers wait on `done`; `result` is set only by a probe that returned."""

    __slots__ = ("done", "result")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result = "unknown"


def _reset_disk_encryption_cache_for_tests() -> None:
    """Test-only reset hook. The cache above is process-global module
    state; every test that exercises `_disk_encryption_status()`/
    `posture_advisory()` with a mocked probe MUST call this before (and
    after) itself, or a cached value from an earlier test silently makes
    a later test's mock never get invoked at all (see `tests/brain/
    test_posture.py` and `tests/brain/test_posture_cache.py`'s own autouse
    fixtures)."""
    with _disk_encryption_cache_lock:
        _disk_encryption_cache["value"] = None
        _disk_encryption_cache["at"] = None
    with _inflight_lock:
        _inflight["flight"] = None


def _on_cloud_sync_path(data_dir: Path) -> bool:
    p = str(data_dir).lower()
    return any(tok in p for tok in _SYNC_TOKENS)


def _disk_encryption_status(*, bypass_cache: bool = False) -> str:
    """Best-effort OS-disk-encryption probe. Returns 'on'|'off'|'unknown'.
    Never raises; 'unknown' is always an acceptable answer.

    SEC-STATE-9.12.0-001: platform detection deliberately does NOT use
    `platform.system()`/`platform.uname()` -- both share BUG-STATE-001's
    Class-1 exposure, a process-wide result CACHED on the first call
    anywhere in the process (`platform._uname_cache`) that a poisoned
    earlier caller can corrupt for every later caller, including this one,
    even in an unrelated file. Uses the same `os.name`/`sys.platform` idiom
    established as project-wide precedent by that fix
    (`project_state_manager.py`, `attestation.py`): `os.name == "nt"` for
    the Windows-only branch (immune to both the uname cache AND a live
    `sys.platform` monkeypatch), `sys.platform` prefix checks for the
    darwin/linux distinction (cheap, uncached, no I/O).

    ISS-CORTEXFLAPPING-9.13.0-001: the actual OS-level probe below (the
    `try`/`except` block) is expensive (~5s measured on Windows via
    `manage-bde.exe`) and is now guarded by a bounded-TTL cache -- see the
    module-level `_DISK_ENCRYPTION_CACHE_TTL_SECONDS`/`_disk_encryption_
    cache` block comment above for the full rationale. `bypass_cache=True`
    always reaches the real probe below AND deliberately does not write
    its result back into the cache, so an explicit diagnostic read never
    suppresses the next routine call's own real probe.
    """
    if bypass_cache:
        return _probe_disk_encryption_status_uncached()
    return _cached_or_single_flight_probe(force=False)


def _fresh_cached_value() -> "str | None":
    """The cached probe result while it is inside its TTL, else None."""
    with _disk_encryption_cache_lock:
        cached_value = _disk_encryption_cache["value"]
        cached_at = _disk_encryption_cache["at"]
    if (
        cached_value is not None
        and cached_at is not None
        and (time.monotonic() - cached_at) < _DISK_ENCRYPTION_CACHE_TTL_SECONDS
    ):
        return cached_value
    return None


def _cached_or_single_flight_probe(*, force: bool) -> str:
    """The cache-aware path: a fresh cached value, else exactly ONE probe shared by every concurrent caller
    (see the in-flight block comment above). `force=True` skips the cache hit (the keep-warm refresh) but
    still joins a probe that is already running and still writes the cache."""
    if not force:
        cached = _fresh_cached_value()
        if cached is not None:
            return cached
    with _inflight_lock:
        flight = _inflight["flight"]
        leader = flight is None
        if leader:
            flight = _Flight()
            _inflight["flight"] = flight
    if not leader:
        if flight.done.wait(_INFLIGHT_JOIN_TIMEOUT_SECONDS):
            return flight.result
        return "unknown"  # a hung probe: bounded, uncached, and never doubled
    try:
        if not force:
            # Double-checked: a probe may have finished and cleared the flight between our cache check and
            # our becoming the leader; its cached answer must not be probed for again.
            cached = _fresh_cached_value()
            if cached is not None:
                flight.result = cached
                return cached
        result = _probe_disk_encryption_status_uncached()
        with _disk_encryption_cache_lock:
            _disk_encryption_cache["value"] = result
            _disk_encryption_cache["at"] = time.monotonic()
        flight.result = result
        return result
    finally:
        with _inflight_lock:
            if _inflight["flight"] is flight:
                _inflight["flight"] = None
        flight.done.set()


def refresh_disk_encryption_cache() -> str:
    """Re-probe NOW (joining a probe already in flight) and store the answer in the cache, regardless of the
    TTL. The Cortex UI service's keep-warm thread calls it a little before the TTL elapses, so a routine
    `/api/v1/health` never pays the probe inline when the 300 s window turns over. Never raises past a
    probe that itself raises; returns 'on'|'off'|'unknown'."""
    return _cached_or_single_flight_probe(force=True)


def _probe_disk_encryption_status_uncached() -> str:
    """The real, uncached OS-disk-encryption probe -- unchanged logic from
    the pre-caching implementation, extracted verbatim so `_disk_encryption_
    status()` above can wrap it with the TTL cache without altering any of
    its own fail-soft/platform-branch behavior."""
    try:
        if sys.platform == "darwin" and shutil.which("fdesetup"):
            out = subprocess.run(["fdesetup", "status"], capture_output=True, text=True, timeout=5)
            if "On" in out.stdout:
                return "on"
            if "Off" in out.stdout:
                return "off"
        elif os.name == "nt" and shutil.which("manage-bde"):
            # BUG-CORTEXTRIGGER-9.12.0-001: this branch is already gated on
            # os.name == "nt", so subprocess.CREATE_NO_WINDOW (Windows-only
            # constant) is always safe to reference here. Without it,
            # manage-bde.exe -- a console-subsystem child -- pops a new
            # visible console when this runs under a console-less detached
            # parent (cortex_trigger.py via script_coordinator.py's
            # _spawn_detached).
            #
            # CodeRabbit PR#117 round-1 nitpick (verified valid): the actual
            # subprocess.run call must not invoke the bare "manage-bde" name
            # (a writable dir earlier in PATH could shadow the real system
            # binary), matching the fix applied to cortex/crypto.py:134-139
            # and scripts/idgov/identity.py's icacls calls. `shutil.which`
            # is kept as the FEATURE-AVAILABILITY gate only (best-effort:
            # "is manage-bde plausibly installed at all, so it's worth
            # trying"), deliberately independent of the SECURITY-hardened
            # path actually invoked below -- even if `shutil.which` resolved
            # a shadowed/unexpected binary on PATH, the call still only ever
            # executes the trusted, fully-qualified System32 binary.
            manage_bde_exe = os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"), "System32", "manage-bde.exe"
            )
            out = subprocess.run(
                [manage_bde_exe, "-status", "C:"],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            low = out.stdout.lower()
            if "percentage encrypted:  100" in low or "fully encrypted" in low:
                return "on"
            if "fully decrypted" in low or "percentage encrypted:  0" in low:
                return "off"
        elif sys.platform.startswith("linux") and shutil.which("lsblk"):
            out = subprocess.run(["lsblk", "-o", "TYPE"], capture_output=True, text=True, timeout=5)
            if "crypt" in out.stdout:
                return "on"
            # Absence of a 'crypt' row does NOT prove the disk is unencrypted —
            # the device tree may not be visible to lsblk in containers, VMs, or
            # non-root contexts.  Mirror the macOS/Windows fall-through: return
            # 'unknown' rather than 'off' to avoid a false advisory.
            return "unknown"
    except Exception:
        return "unknown"
    return "unknown"


def posture_advisory(data_dir: str | Path, *, bypass_cache: bool = False, probe_disk: bool = True) -> dict:
    """AMD10-102b1 (ISS-CORTEXSTATUSTIMEOUT-9.13.0-001, X5): `probe_disk=False` skips the OS
    disk-encryption probe (`manage-bde`, about 5 s on Windows, paid again by every fresh process because
    the TTL cache below is per process) and reports `disk_encryption: "skipped"`. Only the lifecycle
    trigger's cheap `brain status --no-freshness` gate passes it; every other caller keeps the probe.

    `bypass_cache=True` forces a fresh `_disk_encryption_status()` probe
    (see that function's own docstring) -- wired from `cortex_ui.facade.
    diagnostics.get_posture` (the `brain doctor`-class explicit check) so
    an owner-initiated diagnostic read is never answered from a stale
    cache. `cortex.health.build_status()`'s routine call path leaves this
    at its default (cached) -- see ISS-CORTEXFLAPPING-9.13.0-001."""
    data_dir = Path(data_dir)
    on_sync = _on_cloud_sync_path(data_dir)
    disk = _disk_encryption_status(bypass_cache=bypass_cache) if probe_disk else "skipped"
    advice: list[str] = []
    if on_sync:
        advice.append(
            "Cortex data dir is on a cloud-sync path; OS-disk encryption does NOT protect "
            "synced copies. Enable Cortex encryption-at-rest (brain key set) or move data_dir off the synced folder."
        )
    if disk == "off":
        advice.append("OS-disk encryption appears OFF; enable BitLocker/FileVault/dm-crypt as a baseline.")
    return {
        "data_dir": str(data_dir),
        "on_cloud_sync_path": on_sync,
        "disk_encryption": disk,
        "advice": advice,
    }
