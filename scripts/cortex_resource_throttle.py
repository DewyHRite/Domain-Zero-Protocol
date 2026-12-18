#!/usr/bin/env python3
"""AMD10-74 Part B (ISS-CORTEXINDEXNOTHROTTLE-9.13.0-001): thread-cap + capped-env +
priority-lowering helpers for Cortex indexing.

Design gap this closes: a measured peer-install session-end incremental index used 645%
of one core and 4.4GB RAM, with no thread cap and no lowered process priority anywhere in
`.protocol-state/brain/` -- expected ML-inference behaviour on a single-project machine,
but a crash risk on a shared multi-install machine (USER-authorized rulings,
`ISS-CORTEXINDEXNOTHROTTLE-9.13.0-001` rev 2, session_20260922_021859):

  1. Thread cap default `max(1, cores // 4)`, configurable per install via
     `protocol.config.yaml::safety.resource_gate.cortex_thread_cap`, fail-safe-to-default
     (loud warning) on a bad configured value.
  2. Scope: every index run (session update/end/transfer AND a manual `brain index`) gets
     the cap + below-normal priority; `query`/`remember` stay uncapped/normal-priority.
  3. Must bound the WHOLE index process tree -- env vars set before any ML/numeric library
     initialises (`OMP_NUM_THREADS`/`MKL_NUM_THREADS`/`OPENBLAS_NUM_THREADS`, plus a
     best-effort `torch.set_num_threads` for any install that happens to have torch
     installed, even though this codebase does not use it today), reaching every spawned
     child process via `env=`; priority lowered via Windows `creationflags`
     (`BELOW_NORMAL_PRIORITY_CLASS`, OR'd into any existing flags -- never overwriting
     `CREATE_NO_WINDOW`) or, on POSIX, a PARENT-side `os.setpriority` on the child pid
     right after `Popen` (AMD10-102c2: no `preexec_fn`, see `lower_child_priority`).

Correction (AMD10-128, `ISS-INDEXPRIORITYNOOP-9.13.0-001`): the IN-PROCESS Windows path
(`lower_own_priority` -> `_set_priority_class_windows`) was a silent no-op on 64-bit Windows from
17c3ee6f (2026-09-22) until AMD10-128 -- default ctypes prototypes truncated the
`GetCurrentProcess()` pseudo-handle, `SetPriorityClass` failed with ERROR_INVALID_HANDLE, and the
mocked unit tests could not see it. The child-process `creationflags` path was never affected.
`tests/test_cortex_resource_throttle.py (AMD10-128 section)` now reads the priority class back from the OS
in real child processes for every path that can run on the host.

This module is SELF-CONTAINED (its own tiny YAML loader and repo-root walk-up, no import
of `resource_gate.py`) because it is loaded via `importlib.util.spec_from_file_location`
from `.protocol-state/brain/cortex_trigger.py` and `.protocol-state/brain/brain.py`, where
`scripts/` is not guaranteed to be on `sys.path` -- see those files' own shim comments
(mirroring `brain.py`'s existing `siem_emit` shim pattern).

Fail-soft posture throughout: any config-read failure (missing file, unreadable path,
malformed YAML, PyYAML unavailable) degrades to the safe default with a warning, never
raises. The OS-calling wrappers (`_set_priority_class_windows`, `_os_nice`) never raise --
priority lowering is best-effort and must never block or fail the index step it protects.
"""
from __future__ import annotations

import os
from typing import Optional

# ---------------------------------------------------------------------------
# Thread cap: arithmetic, validation, config load
# ---------------------------------------------------------------------------


def default_thread_cap(cpu_count: Optional[int] = None) -> int:
    """`max(1, cores // 4)`. `cpu_count=None` resolves via `os.cpu_count()`,
    falling back to 1 if that itself is unknown (`None`)."""
    if cpu_count is None:
        cpu_count = os.cpu_count() or 1
    return max(1, cpu_count // 4)


def validate_cortex_thread_cap(raw, *, cpu_count: Optional[int] = None) -> tuple:
    """Validate a `safety.resource_gate.cortex_thread_cap` value.

    Returns `(effective_cap, warnings)`. `None` (key absent) is the unset case -- default,
    no warning. A non-int (bool explicitly excluded, since `bool` is an `int` subclass in
    Python) or a value `< 1` falls back to the default with a loud, per-value warning. A
    valid positive int is used as-is.
    """
    if raw is None:
        return default_thread_cap(cpu_count), []

    default = default_thread_cap(cpu_count)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default, [
            f"safety.resource_gate.cortex_thread_cap={raw!r} is invalid (must be a "
            f"positive integer); using default {default}"
        ]
    if raw < 1:
        return default, [
            f"safety.resource_gate.cortex_thread_cap={raw!r} is invalid (must be >= 1); "
            f"using default {default}"
        ]
    return raw, []


def _find_repo_root(start: Optional[str] = None) -> str:
    """Walk up from `start` (default: this file's directory) until a
    `protocol.config.yaml` is found. Self-contained duplicate of
    `resource_gate.py::_find_repo_root` -- see module docstring for why this
    module never imports `resource_gate.py`."""
    here = os.path.abspath(start or os.path.dirname(__file__))
    current = here
    while True:
        if os.path.isfile(os.path.join(current, "protocol.config.yaml")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return os.path.abspath(os.path.join(here, ".."))
        current = parent


def load_cortex_throttle_settings(config_path: Optional[str] = None) -> tuple:
    """Read `protocol.config.yaml::safety.resource_gate.cortex_thread_cap` and return
    validated settings. Returns `({"cortex_thread_cap": <effective int>}, warnings)`.

    Fail-soft: a missing/unreadable/malformed config file, or a PyYAML import failure,
    degrades to the default thread cap with NO warning for "file simply doesn't exist /
    section absent" (that is the ordinary unset case), and WITH a warning for a genuine
    read/parse/import failure -- never raises.
    """
    if config_path is None:
        config_path = os.path.join(_find_repo_root(), "protocol.config.yaml")

    default = {"cortex_thread_cap": default_thread_cap()}

    try:
        import yaml  # local import: keep this module importable even if PyYAML is absent
    except ImportError as exc:  # pragma: no cover - exercised only in a broken environment
        return default, [
            f"could not import PyYAML ({exc}); using safe default "
            f"cortex_thread_cap={default['cortex_thread_cap']}"
        ]

    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
    except OSError:
        # Missing/unreadable file is the ordinary "not configured" case -- no warning.
        return default, []
    except Exception as exc:
        return default, [
            f"could not parse {config_path!r} ({exc}); using safe default "
            f"cortex_thread_cap={default['cortex_thread_cap']}"
        ]

    if not isinstance(data, dict):
        return default, []
    safety = data.get("safety")
    if not isinstance(safety, dict):
        return default, []
    gate_cfg = safety.get("resource_gate")
    if not isinstance(gate_cfg, dict):
        return default, []

    raw = gate_cfg.get("cortex_thread_cap")
    cap, warnings = validate_cortex_thread_cap(raw)
    return {"cortex_thread_cap": cap}, warnings


def effective_thread_cap(config_path: Optional[str] = None) -> tuple:
    """Thin convenience wrapper: `(cap, warnings)` combining the load + validate steps
    above for call sites that just want "the number"."""
    settings, warnings = load_cortex_throttle_settings(config_path)
    return settings["cortex_thread_cap"], warnings


# ---------------------------------------------------------------------------
# Capped environment
# ---------------------------------------------------------------------------

ENV_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


def build_capped_env(base_env: dict, thread_cap: int) -> dict:
    """Return a NEW dict: a copy of `base_env` with the three thread-cap env vars set to
    `str(thread_cap)`. `base_env` is never mutated."""
    new_env = dict(base_env)
    for var in ENV_THREAD_VARS:
        new_env[var] = str(thread_cap)
    return new_env


def apply_thread_cap_in_process(thread_cap: int) -> None:
    """Set the three thread-cap env vars directly into `os.environ` (affects THIS process
    and anything it subsequently spawns), then best-effort `torch.set_num_threads` for any
    install that happens to have torch installed (this codebase does not import torch
    anywhere at module level -- confirmed by a repo-wide grep -- so this branch is dead
    code here today, but is the cheap, ruling-mandated defensive line for any other
    install that does)."""
    for var in ENV_THREAD_VARS:
        os.environ[var] = str(thread_cap)
    try:
        import torch  # type: ignore

        torch.set_num_threads(thread_cap)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Priority lowering (Windows / POSIX)
# ---------------------------------------------------------------------------

# Documented Win32 constant (same value `subprocess.BELOW_NORMAL_PRIORITY_CLASS` exposes
# on Windows-only Python builds). Using the raw int here -- not the `subprocess.` attribute
# -- keeps this module importable/testable on POSIX, exactly like
# `cortex_trigger.py::_no_window_kwargs()`'s own `CREATE_NO_WINDOW` handling.
_WINDOWS_BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

_POSIX_NICE_INCREMENT = 10
_POSIX_NICE_CEILING = 19


#: Win32 last-error code of the most recent FAILED `_set_priority_class_windows` call (`None` when
#: the last call succeeded or no call has been made, `-1` when the failure was a Python exception
#: rather than a Win32 error). A diagnostic only -- the function's contract stays "bool, never raises".
_last_windows_error: Optional[int] = None


def _set_priority_class_windows(priority_class: int) -> bool:
    """Thin, directly-patchable wrapper around `kernel32.{GetCurrentProcess,SetPriorityClass}`.
    Never referenced on POSIX. Never raises -- returns False on any failure (the Win32 error code
    of a failed call is left in `_last_windows_error`).

    AMD10-128 (ISS-INDEXPRIORITYNOOP-9.13.0-001): the call is made through a PRIVATE `WinDLL`
    instance with explicit `argtypes`/`restype`. The previous version used the default ctypes
    prototypes of the shared `ctypes.windll.kernel32`, which pass Python ints as 32-bit C ints and
    return `GetCurrentProcess()` as a 32-bit int: on 64-bit Windows the pointer-sized pseudo-handle
    (-1) was handed to `SetPriorityClass` in a mangled form, the call failed with
    ERROR_INVALID_HANDLE (6), and the priority was never lowered. The private instance means these
    prototypes cannot change what any other code sharing `ctypes.windll.kernel32` sees.
    """
    global _last_windows_error
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetPriorityClass.restype = wintypes.BOOL

        handle = kernel32.GetCurrentProcess()
        ctypes.set_last_error(0)  # type: ignore[attr-defined]
        ok = bool(kernel32.SetPriorityClass(handle, priority_class))
        _last_windows_error = None if ok else int(ctypes.get_last_error())  # type: ignore[attr-defined]
        return ok
    except Exception:
        _last_windows_error = -1
        return False


def _os_nice(n: int) -> bool:
    """Thin wrapper around `os.nice(n)`. Never referenced on Windows (`os.nice` does not
    exist there). Never raises -- returns False on any failure."""
    try:
        os.nice(n)
        return True
    except Exception:
        return False


def lower_own_priority(*, system: Optional[str] = None) -> bool:
    """Lower this process's own scheduling priority: Windows
    `BELOW_NORMAL_PRIORITY_CLASS`, POSIX `os.nice(+10)`. `system` lets callers/tests force
    either branch deterministically regardless of the host OS actually running; defaults to
    `platform.system()`. Never raises -- returns False on any failure (best-effort,
    non-fatal, matching this module's fail-soft posture throughout)."""
    if system is None:
        import platform

        system = platform.system()
    try:
        if system == "Windows":
            return _set_priority_class_windows(_WINDOWS_BELOW_NORMAL_PRIORITY_CLASS)
        return _os_nice(_POSIX_NICE_INCREMENT)
    except Exception:
        return False


def _os_lower_pid_priority(pid: int, increment: int) -> bool:
    """Thin wrapper: raise the nice value of process `pid` by `increment` relative to THIS
    process's own (the child inherited it at fork), capped at 19, with `os.setpriority`.
    An unprivileged process may always RAISE a nice value, never lower one, so this needs no
    privilege. Never referenced on Windows (`os.setpriority` does not exist there). Never
    raises -- returns False on any failure."""
    try:
        current = os.getpriority(os.PRIO_PROCESS, 0)
        os.setpriority(os.PRIO_PROCESS, int(pid), min(current + increment, _POSIX_NICE_CEILING))
        return True
    except Exception:
        return False


def lower_child_priority(pid: int, *, system: Optional[str] = None) -> bool:
    """Lower the scheduling priority of an already-spawned CHILD from the PARENT side (POSIX).

    AMD10-102c2 (SEC-CORTEXTHROTTLE-9.13.0-P3-001): this replaces the `preexec_fn` the call
    site used to hand to `subprocess.Popen`. CPython documents `preexec_fn` as unsafe in the
    presence of threads (it runs Python between `fork` and `exec`, where a lock another thread
    held at fork time can deadlock the child), and the Cortex UI service is multi-threaded.
    `os.setpriority` on the child pid right after `Popen` returns puts no Python in the fork
    window; the cost is a gap of microseconds at the inherited priority, and the child's own
    self-lowering (the recorded fact, `cortex.index_admission.apply_to_process`) is unchanged.

    Windows: returns False without calling anything -- there the priority travels in
    `creationflags` (see `priority_popen_overrides`). `system` forces either branch
    (default `platform.system()`). Never raises."""
    if system is None:
        import platform

        system = platform.system()
    try:
        if system == "Windows":
            return False
        return _os_lower_pid_priority(pid, _POSIX_NICE_INCREMENT)
    except Exception:
        return False


def priority_popen_overrides(existing_creationflags: int = 0, *, system: Optional[str] = None) -> tuple:
    """Return `(creationflags, preexec_fn)` to pass as EXPLICIT literal keywords (never via
    a `**dict` unpack) to `subprocess.Popen` when lowering a CHILD's priority.

    Windows: `(existing_creationflags | _WINDOWS_BELOW_NORMAL_PRIORITY_CLASS, None)` -- the
    caller passes in its own existing `creationflags` value (e.g. `_no_window_kwargs()`'s
    `CREATE_NO_WINDOW`) so the two OR together instead of one silently overwriting the
    other. POSIX: `(existing_creationflags, None)` -- since AMD10-102c2 the second element is
    ALWAYS `None` (no `preexec_fn`); the POSIX priority is applied by the parent through
    `lower_child_priority(proc.pid)` right after `Popen`. The tuple shape is kept so the call
    site's literal-keyword structure (below) does not change.

    Both returned values are always SAFE to pass explicitly on the OTHER platform too --
    `creationflags=0` is a documented no-op on POSIX (`subprocess.Popen` only raises for a
    NON-zero value there) and `preexec_fn=None` is `subprocess.Popen`'s own default (it
    raises only for a non-None value on Windows). This lets a call site pass BOTH as
    literal keywords unconditionally, which matters for
    `tests/brain/test_cortex_no_window_creationflags.py`'s AST-based structural guard: it
    requires a literal `creationflags=` keyword (or `**_no_window_kwargs()`) at the call
    site, which a returned **kwargs dict merged in via `**overrides` would NOT satisfy.
    """
    if system is None:
        import platform

        system = platform.system()
    if system == "Windows":
        return existing_creationflags | _WINDOWS_BELOW_NORMAL_PRIORITY_CLASS, None
    return existing_creationflags, None
