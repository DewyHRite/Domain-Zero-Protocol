#!/usr/bin/env python3
"""AMD10-74 (ISS-RESOURCEGATE-9.13.0-001 follow-on): mechanical preflight resource gate.

Run this before ANY heavy operation (whole-tree test union, full test root, Playwright
project run, WSL/POSIX run, release-gate reproducibility run, candidate-tree commit
measurement, session-lifecycle Cortex index) instead of eyeballing a task manager. See
`protocol/skills/gojo/roe-and-tiers.md` "SYSTEM-RESOURCE AWARENESS" for the full rationale
and evidence this gate implements.

GATE RULE (cannot be disabled): PASS requires free RAM >= `min_free_ram_gb` (default 6 GB)
AND CPU < `max_cpu_percent` (default 60%), where CPU is measured ONLY as `% Processor Time`
semantics -- Windows: the non-idle share of kernel plus user time between two `GetSystemTimes`
readings (`WindowsCpuSampler`: a private, explicitly typed `kernel32` call that spawns no process
and has no locale-dependent name or number format, so it keeps the locale independence of
SEC-RESOURCEGATE-9.13.0-P1-001 and replaces the earlier CIM/PowerShell sampler whose per-sample
variance and process spawn SEC-RESOURCEGATE-9.13.0-P2-007 recorded; it is the same "Processor
Time" metric family as the classic `\\Processor(_Total)\\% Processor Time` PDH path, not the
forbidden families named below); Linux: idle-derived from `/proc/stat`; macOS (Darwin, which has no `/proc`):
`/usr/bin/top` for CPU and `/usr/bin/vm_stat` for free RAM (standard library only, not verified on a real Mac in
this repository's own runs -- see the Darwin section below) -- taken over at least
3 samples spaced at least 1 second apart, with a REQUIRED QUORUM: every requested sample must
succeed, or that metric is unmeasurable (SEC-RESOURCEGATE-9.13.0-P2-003 -- a partial success
is not trusted, since sampler failures are not independent of the load condition this gate
exists to detect). The MAXIMUM (worst) CPU reading and the MINIMUM (worst) free-RAM reading
across samples both govern the decision (SEC-RESOURCEGATE-9.13.0-P2-004 -- one shared,
worst-case-wins risk posture for both metrics, so a genuine spike is never diluted by idle
neighbors). This module NEVER consults `Win32_Processor.LoadPercentage` or
`% Processor Utility` as a gating metric: both are frequency/turbo-scaled on modern CPUs and
read materially higher than actual load (measured on the reference machine in the same
window: Processor Time 50-55%, LoadPercentage 73%, Processor Utility 107-112%) -- a gate
wired to either can hold a machine that is genuinely inside threshold, or wave through one
that is not.

PROCESSOR GROUPS (CODE-GATEPROCGROUPS-9.13.0-P2-001): `GetSystemTimes` covers only one processor
group, so on a host with more than one active group the Windows CPU sampler REFUSES to measure
(exit 2, unmeasurable, with a stderr diagnostic) rather than report a partial reading as machine CPU.

If free RAM or CPU cannot be measured by any available method, the gate FAILS (treated as
WAIT), never PASSES -- an unmeasurable metric is not evidence of availability.

Exit codes:
    0   PASS
    1   WAIT   (measured successfully; a threshold was not met)
    2   WAIT   (cannot measure at least one metric by any available method, or quorum was not
                met -- also a WAIT, never a PASS; distinguished from exit code 1 so a caller
                can tell the two WAIT causes apart)
    64  USAGE ERROR (bad CLI arguments, e.g. `--samples` below 3 or non-numeric -- distinct
                from both WAIT codes above so an automated caller never mistakes a
                mis-invocation for an actual gate decision; SEC-RESOURCEGATE-9.13.0-P3-002)

Configuration: `protocol.config.yaml::safety.resource_gate` (`min_free_ram_gb`,
`max_cpu_percent`, `cpu_metric` -- only `"processor_time"` is permitted). Any attempt to
disable the gate, an out-of-range/non-numeric threshold, or a forbidden `cpu_metric` is
rejected loudly on stderr and replaced with the safe defaults below -- see
`validate_resource_gate_config()`. A missing `safety.resource_gate` section is NOT an error;
it simply means the defaults apply.

NON-FINITE NUMBERS (ISS-GATENONFINITE-9.13.0-001, Toji SEC-001): NaN and +/- infinity are
rejected at every boundary through ONE validator, `is_finite_number()` -- config thresholds
(fall back to the safe defaults with a warning), the `--interval` CLI value (usage error),
`take_samples()`'s interval, and telemetry readings (a non-finite reading counts as a failed
sample, so the metric is unmeasurable: WAIT, never PASS). `evaluate()` also fails closed on a
non-finite threshold passed programmatically: WAIT with exit code 2, naming the bad threshold
while still reporting the other resource's WAIT reason. The same range rules the config
validator applies (RAM threshold > 0, CPU threshold > 0 and < 100) are applied in `evaluate()`
too, and a finite but impossible TELEMETRY reading (CPU outside 0..100, negative free RAM) is a
failed sample (SEC-GATEHARDEN-9.13.0-P3-001/-002). `--interval` is bounded to 1..60 seconds and
`--samples` to 3..30; larger values are usage errors (SEC-GATEHARDEN-9.13.0-P3-006).

No network access. No filesystem writes. Output is stdout (the result) and stderr
(warnings) only. The process-inventory listing (python/node/test-runner processes, by
command line, when cheaply available) is PURELY INFORMATIONAL -- it is never part of the
gating decision, and this module never terminates another process. It is also a WAIT
DIAGNOSTIC (AMD10-102c1): on Windows it is a PowerShell spawn, so it runs only when the result
is not a PASS; a PASS measurement spawns no process at all and reports `processes: []`. Command lines in that
listing are REDACTED (path-stripped, token-scrubbed, length-bounded) before being returned or
printed -- never the raw command line -- since another project's or session's process could
legitimately carry secrets or full local paths in its arguments
(SEC-RESOURCEGATE-9.13.0-P2-006).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------

DEFAULT_MIN_FREE_RAM_GB = 6.0
DEFAULT_MAX_CPU_PERCENT = 60.0
DEFAULT_CPU_METRIC = "processor_time"
# Sampling shape (SEC-GATEHARDEN-9.13.0-P3-006): the defaults `take_samples()` uses, and the
# upper bounds the CLI and `take_samples()` enforce so a mistyped `--interval 1e300` is a usage
# error, never an OverflowError traceback or an hours-long sleep.
DEFAULT_NUM_SAMPLES = 3
DEFAULT_SAMPLE_INTERVAL_S = 1.0
MAX_SAMPLE_INTERVAL_S = 60.0
MAX_SAMPLES = 30
# The ONLY permitted cpu_metric value. Deliberately excludes the two rejected WMI/perf-counter
# alternatives named in the module docstring above (both read materially higher than actual
# load on modern CPUs, per the measured evidence there) -- neither is ever a valid gating
# metric, see validate_resource_gate_config()'s rejection message below for the exact wording.
_ALLOWED_CPU_METRICS = {"processor_time"}


def is_finite_number(value) -> bool:
    """THE one finite-number contract for this gate and its wait wrapper
    (ISS-GATENONFINITE-9.13.0-001, Toji SEC-001, CWE-20): True only for a real `int`/`float`
    that is finite -- NOT a `bool` (an `int` subclass), NOT NaN, NOT +/- infinity, and not an
    integer too large to be a float at all. Ordered comparisons alone (`val <= 0`,
    `val >= 100`) are all False for NaN, so a NaN setting slipped through every range check and
    later made `reading >= NaN` False -- silently dropping that resource's WAIT reason. Every
    config, CLI and telemetry boundary of `resource_gate.py` and `resource_gate_wait.py`
    validates through THIS function; the range rules (> 0, < 100, ...) stay where they were
    and apply on top of it."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


# The ONE set of range rules (SEC-GATEHARDEN-9.13.0-P3-001/-002). The config validator and
# `evaluate()` both apply them, so the "gate cannot be disabled" invariant does not live in the
# config path alone: a threshold `evaluate()` is handed directly is held to the same rules.
def is_valid_min_free_ram_gb(value) -> bool:
    return is_finite_number(value) and value > 0


def is_valid_max_cpu_percent(value) -> bool:
    return is_finite_number(value) and 0 < value < 100


def _is_valid_cpu_reading(value) -> bool:
    """A real CPU percentage reading: finite and within 0..100 inclusive."""
    return is_finite_number(value) and 0 <= value <= 100


def _is_valid_ram_reading(value) -> bool:
    """A real free-RAM reading: finite and not negative."""
    return is_finite_number(value) and value >= 0


def _default_config() -> dict:
    return {
        "min_free_ram_gb": DEFAULT_MIN_FREE_RAM_GB,
        "max_cpu_percent": DEFAULT_MAX_CPU_PERCENT,
        "cpu_metric": DEFAULT_CPU_METRIC,
    }


def validate_resource_gate_config(raw) -> tuple[dict, list[str]]:
    """Validate a `safety.resource_gate` config mapping.

    Returns ``(effective_config, warnings)``. ``effective_config`` always has all three keys
    populated with a VALID value -- either the caller's value (if valid) or the safe default
    (if invalid, missing, or an attempt to disable the gate). The gate can never be disabled:
    an explicit ``enabled: false`` (or any other falsy/disabling spelling of that key) causes
    the ENTIRE mapping to be rejected and replaced with the safe defaults, never partially
    honored. Any other single bad field falls back to ITS OWN default only -- rejection is
    loud (a warning string is always returned) and per-field, so an otherwise-valid sibling
    key is not punished for a neighbor's mistake.

    A missing section (``raw is None``) is NOT an error -- it simply means "no override was
    configured," so it returns the defaults with an EMPTY warnings list.
    """
    warnings: list[str] = []
    effective = _default_config()

    if raw is None:
        return effective, warnings

    if not isinstance(raw, dict):
        warnings.append(
            f"safety.resource_gate is not a mapping ({raw!r}); using safe defaults "
            f"{effective!r}"
        )
        return effective, warnings

    if raw.get("enabled") is False:
        warnings.append(
            "safety.resource_gate.enabled=false is REJECTED -- this gate cannot be disabled; "
            f"using safe defaults {effective!r}"
        )
        return effective, warnings

    # min_free_ram_gb: must be a finite real number (not bool) and strictly positive.
    if "min_free_ram_gb" in raw:
        val = raw["min_free_ram_gb"]
        if not is_valid_min_free_ram_gb(val):
            warnings.append(
                f"safety.resource_gate.min_free_ram_gb={val!r} is invalid (must be a finite, "
                f"positive number); using default {DEFAULT_MIN_FREE_RAM_GB}"
            )
        else:
            effective["min_free_ram_gb"] = float(val)

    # max_cpu_percent: must be a finite real number (not bool), strictly between 0 and 100 exclusive.
    # A value >= 100 would make the gate a permanent no-op (CPU can never reach 100%+), so it
    # is treated identically to any other disable attempt: rejected.
    if "max_cpu_percent" in raw:
        val = raw["max_cpu_percent"]
        if not is_valid_max_cpu_percent(val):
            warnings.append(
                f"safety.resource_gate.max_cpu_percent={val!r} is invalid (must be a finite "
                f"number > 0 and < 100 -- a value >= 100 would disable the gate); using default "
                f"{DEFAULT_MAX_CPU_PERCENT}"
            )
        else:
            effective["max_cpu_percent"] = float(val)

    # cpu_metric: only "processor_time" (case-insensitive) is permitted.
    if "cpu_metric" in raw:
        val = raw["cpu_metric"]
        normalized = val.strip().lower() if isinstance(val, str) else None
        if normalized not in _ALLOWED_CPU_METRICS:
            warnings.append(
                f"safety.resource_gate.cpu_metric={val!r} is invalid or forbidden (only "
                f"{sorted(_ALLOWED_CPU_METRICS)!r} permitted -- LoadPercentage/Processor "
                f"Utility are never allowed as the gating metric); using default "
                f"{DEFAULT_CPU_METRIC!r}"
            )
        else:
            effective["cpu_metric"] = normalized

    return effective, warnings


def _find_repo_root(start: Optional[str] = None) -> str:
    here = os.path.abspath(start or os.path.dirname(__file__))
    current = here
    while True:
        if os.path.isfile(os.path.join(current, "protocol.config.yaml")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return os.path.abspath(os.path.join(here, ".."))
        current = parent


def load_resource_gate_settings(config_path: Optional[str] = None) -> tuple[dict, list[str]]:
    """Read `protocol.config.yaml::safety.resource_gate` and return the validated settings."""
    if config_path is None:
        config_path = os.path.join(_find_repo_root(), "protocol.config.yaml")

    try:
        import yaml  # local import: keep module importable even if PyYAML is briefly absent
    except ImportError as exc:  # pragma: no cover - exercised only in a broken environment
        return _default_config(), [
            f"could not import PyYAML ({exc}); using safe defaults {_default_config()!r}"
        ]

    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except OSError as exc:
        return _default_config(), [
            f"could not read {config_path!r} ({exc}); using safe defaults {_default_config()!r}"
        ]

    safety = data.get("safety") if isinstance(data, dict) else None
    raw_gate = safety.get("resource_gate") if isinstance(safety, dict) else None
    return validate_resource_gate_config(raw_gate)


# ---------------------------------------------------------------------------
# Sampling: readings, take_samples, evaluate
# ---------------------------------------------------------------------------


@dataclass
class SampleReading:
    cpu_percent: Optional[float]
    free_ram_gb: Optional[float]


@dataclass
class GateResult:
    status: str  # "PASS" or "WAIT"
    exit_code: int  # 0, 1, or 2
    unmeasurable: bool
    reasons: list = field(default_factory=list)
    cpu_percent: Optional[float] = None
    free_ram_gb: Optional[float] = None


def take_samples(
    cpu_sampler: Callable[[], Optional[float]],
    ram_sampler: Callable[[], Optional[float]],
    num_samples: int = 3,
    interval_s: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    deadline_at: Optional[float] = None,
    clock_fn: Callable[[], float] = time.monotonic,
) -> list:
    """Take `num_samples` (>=3) CPU/RAM readings, sleeping `interval_s` BETWEEN samples.

    Per the ROE spec: "at least 3 samples spaced at least 1 second apart" -- 3 samples taken
    in the same instant can all catch one idle moment and pass a genuinely loaded machine.

    `interval_s` must be a finite number (ISS-GATENONFINITE-9.13.0-001): NaN would skip the
    spacing guarantee's own `>= 1.0` check upstream and infinity would sleep forever.

    `deadline_at` (additive, ISS-GATEWAITDEADLINE-9.13.0-001): an absolute time on `clock_fn`'s
    clock. If the next sample could not even START before it (now + `interval_s` would pass
    it), sampling STOPS there -- the missing samples are recorded as failed readings, so
    `evaluate()` fails the quorum and the result is an unmeasurable WAIT, never a PASS built on
    fewer samples than requested. No sleep is taken toward a deadline that cannot be met. A
    single in-flight sampler call is not interruptible here; it is bounded by one sample window
    (0.5 s on Windows, 0.2 s on POSIX; see resource_gate_wait.py's DEADLINE CONTRACT).
    """
    if not is_finite_number(interval_s) or not 0 <= interval_s <= MAX_SAMPLE_INTERVAL_S:
        raise ValueError(
            f"interval_s={interval_s!r} must be a finite number between 0 and "
            f"{MAX_SAMPLE_INTERVAL_S} (NaN, infinity and larger values are rejected)"
        )
    if num_samples > MAX_SAMPLES:
        raise ValueError(f"num_samples={num_samples} exceeds the maximum of {MAX_SAMPLES}")
    if num_samples < 3:
        raise ValueError(
            f"num_samples={num_samples} is below the minimum of 3 required samples "
            "(3 samples in the same instant can all catch one idle moment and pass a "
            "genuinely loaded machine)"
        )
    readings = []
    for i in range(num_samples):
        cpu = cpu_sampler()
        ram = ram_sampler()
        readings.append(SampleReading(cpu_percent=cpu, free_ram_gb=ram))
        if i < num_samples - 1:
            if deadline_at is not None and clock_fn() + interval_s > deadline_at:
                readings.extend(
                    SampleReading(cpu_percent=None, free_ram_gb=None)
                    for _ in range(num_samples - len(readings))
                )
                break
            sleep_fn(interval_s)
    return readings


def evaluate(readings: list, min_free_ram_gb: float, max_cpu_percent: float) -> GateResult:
    """Decide PASS/WAIT from a list of `SampleReading`.

    QUORUM (SEC-RESOURCEGATE-9.13.0-P2-003, Megumi Finding 2): a metric is "unmeasurable"
    (WAIT, exit code 2) unless EVERY requested sample for that metric succeeded. A partial
    success (e.g. 1 of 3) is NOT trusted, even though it is a real reading -- a sampler call
    (originally a spawned `powershell.exe` child, now a direct API read) can be slower or fail
    on a severely CPU-starved machine, so sampler failures are not independent of the very
    condition this gate exists to detect: a
    machine could plausibly fail most sampler invocations under contention while one
    happens to land during a locally-idle instant, producing a false PASS built on a single
    surviving sample where the full requested count was asked for. Requiring full quorum
    keeps the ">=3 spaced samples" anti-flap guarantee intact under partial sampler failure,
    not just under full success.

    AGGREGATION (SEC-RESOURCEGATE-9.13.0-P2-004, Megumi Finding 3): CPU uses the MAXIMUM
    (worst observed) reading across samples, matching RAM's worst-case-wins (minimum) posture.
    Averaging CPU would let a genuine spike be diluted by idle neighbors (two idle readings and
    one at 95% average to well under a 60% threshold and would incorrectly PASS) -- the same
    class of failure the ">=3 spaced samples" design exists to prevent, just inverted. Both
    metrics now share one risk posture: the single worst reading governs the decision.
    """
    # ISS-GATENONFINITE-9.13.0-001 (Toji SEC-001): a non-finite TELEMETRY reading (NaN or
    # +/- infinity) is not a measurement -- it is treated exactly like a failed sample, so the
    # quorum below makes the metric unmeasurable (WAIT, exit 2). (`max([nan, 5, 5])` is NaN and
    # `NaN >= threshold` is False, which used to let that sample read as "no CPU problem".)
    #
    # SEC-GATEHARDEN-9.13.0-P3-002: a finite but IMPOSSIBLE reading (CPU below 0 or above 100,
    # negative free RAM) is not a measurement either -- it is a failed sample, never a value the
    # decision is built on.
    cpu_values = [r.cpu_percent for r in readings if _is_valid_cpu_reading(r.cpu_percent)]
    ram_values = [r.free_ram_gb for r in readings if _is_valid_ram_reading(r.free_ram_gb)]

    # The thresholds get the same contract AND the config validator's own range rules
    # (SEC-GATEHARDEN-9.13.0-P3-001). A non-finite threshold can never be satisfied or violated
    # meaningfully (`reading >= NaN` is always False), and a finite out-of-range one (RAM <= 0,
    # CPU <= 0 or >= 100) would disable the gate, so neither may PASS and neither may silently
    # drop the OTHER resource's WAIT reason: report it, still evaluate the valid threshold, and
    # fail closed (unmeasurable WAIT, exit 2).
    ram_threshold_ok = is_valid_min_free_ram_gb(min_free_ram_gb)
    cpu_threshold_ok = is_valid_max_cpu_percent(max_cpu_percent)
    threshold_problems = []
    if not ram_threshold_ok:
        threshold_problems.append(
            f"free-RAM threshold {min_free_ram_gb!r} is invalid (must be a finite number > 0) "
            "-- gate cannot decide"
        )
    if not cpu_threshold_ok:
        threshold_problems.append(
            f"cpu threshold {max_cpu_percent!r} is invalid (must be a finite number > 0 and "
            "< 100) -- gate cannot decide"
        )

    # Quorum: ALL requested samples for a metric must have succeeded.
    cpu_unmeasurable = len(cpu_values) < len(readings)
    ram_unmeasurable = len(ram_values) < len(readings)

    if cpu_unmeasurable or ram_unmeasurable:
        reasons = list(threshold_problems)
        if cpu_unmeasurable:
            reasons.append(
                f"cpu could not be measured on every requested sample "
                f"({len(cpu_values)}/{len(readings)} succeeded -- quorum requires "
                f"{len(readings)}/{len(readings)})"
            )
        if ram_unmeasurable:
            reasons.append(
                f"free ram could not be measured on every requested sample "
                f"({len(ram_values)}/{len(readings)} succeeded -- quorum requires "
                f"{len(readings)}/{len(readings)})"
            )
        return GateResult(
            status="WAIT",
            exit_code=2,
            unmeasurable=True,
            reasons=reasons,
            cpu_percent=None,
            free_ram_gb=None,
        )

    max_cpu = max(cpu_values)
    min_ram = min(ram_values)

    reasons = list(threshold_problems)
    if cpu_threshold_ok and max_cpu >= max_cpu_percent:
        reasons.append(f"cpu {max_cpu:.1f}% >= threshold {max_cpu_percent:.1f}%")
    if ram_threshold_ok and min_ram < min_free_ram_gb:
        reasons.append(f"free RAM {min_ram:.2f} GB < threshold {min_free_ram_gb:.2f} GB")

    if threshold_problems:
        return GateResult(
            status="WAIT",
            exit_code=2,
            unmeasurable=True,
            reasons=reasons,
            cpu_percent=None,
            free_ram_gb=None,
        )

    if reasons:
        return GateResult(
            status="WAIT",
            exit_code=1,
            unmeasurable=False,
            reasons=reasons,
            cpu_percent=max_cpu,
            free_ram_gb=min_ram,
        )

    return GateResult(
        status="PASS",
        exit_code=0,
        unmeasurable=False,
        reasons=[],
        cpu_percent=max_cpu,
        free_ram_gb=min_ram,
    )


# ---------------------------------------------------------------------------
# Pure /proc parsing helpers (POSIX) -- string-in, value-out, no file/OS access
# ---------------------------------------------------------------------------


def _parse_proc_stat_cpu_line(line: str) -> tuple:
    """Parse a `/proc/stat` aggregate `cpu  ...` line into `(idle, total)` jiffies."""
    parts = line.split()
    if not parts or parts[0] != "cpu":
        raise ValueError(f"not a /proc/stat aggregate cpu line: {line!r}")
    fields = [int(x) for x in parts[1:]]
    # user nice system idle iowait irq softirq steal guest guest_nice (guest fields already
    # counted inside user/nice on modern kernels; standard idle-delta technique ignores that
    # subtlety, consistent with e.g. `mpstat`/`top`'s own approach).
    idle = fields[3] if len(fields) > 3 else 0
    total = sum(fields)
    return idle, total


def _compute_cpu_percent_from_deltas(
    idle1: int, total1: int, idle2: int, total2: int
) -> Optional[float]:
    """Compute %CPU busy from two cumulative (idle, total) snapshots. Returns None if undefined: no time
    elapsed (a zero total delta cannot yield a percentage), or an IMPOSSIBLE delta -- idle time that went
    backwards or grew by more than the total did. SEC-RESOURCEGATE-9.13.0-P3-003: such a pair used to be clamped
    to a legal-looking 0 percent, which a controller reads as "the machine is idle"; a pair no real machine can
    produce is now unmeasurable (fail closed), never a number."""
    delta_total = total2 - total1
    if delta_total <= 0:
        return None
    delta_idle = idle2 - idle1
    if delta_idle < 0 or delta_idle > delta_total:
        return None
    busy_fraction = 1.0 - (delta_idle / delta_total)
    return max(0.0, min(100.0, busy_fraction * 100.0))  # the clamp only absorbs float rounding at the ends


def _parse_meminfo_available_kb(text: str) -> Optional[int]:
    """Parse `/proc/meminfo` text, preferring `MemAvailable`, falling back to
    `MemFree + Buffers + Cached` on older kernels that lack `MemAvailable`. Returns None if
    neither is present (nothing usable could be measured)."""
    fields = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        rest = rest.strip()
        if rest.endswith("kB"):
            rest = rest[:-2].strip()
        try:
            fields[name.strip()] = int(rest.split()[0]) if rest.split() else None
        except (ValueError, IndexError):
            continue

    if fields.get("MemAvailable") is not None:
        return fields["MemAvailable"]

    free_kb = fields.get("MemFree")
    buffers_kb = fields.get("Buffers")
    cached_kb = fields.get("Cached")
    if free_kb is not None and buffers_kb is not None and cached_kb is not None:
        return free_kb + buffers_kb + cached_kb

    return None


# ---------------------------------------------------------------------------
# Real platform samplers (Windows / POSIX)
# ---------------------------------------------------------------------------

# Windows CPU sampler (SEC-RESOURCEGATE-9.13.0-P2-007, AMD10-102c1): GetSystemTimes, no process.
#
# `GetSystemTimes(idle, kernel, user)` returns three CUMULATIVE FILETIME counters (100 ns ticks);
# kernel time INCLUDES idle time, so over any window the busy share is
# `1 - idle_delta / (kernel_delta + user_delta)` -- the same "Processor Time" metric family the
# gate mandates, with no counter path, no display string and no number formatting (so no locale
# can change it). It replaces the earlier CIM sampler, which spawned a PowerShell process for
# every sample (15 s timeout) and showed much higher sample-to-sample variance.
DEFAULT_CPU_WINDOW_S = 0.5
#: SEC-RESOURCEGATE-9.13.0-P3-004: two `since_last()` reads closer together than this measure noise, not load.
MIN_SINCE_LAST_ELAPSED_S = 0.25
#: The POSIX per-sample window `_sample_cpu_percent_posix` uses (its own `interval_s` default).
POSIX_CPU_WINDOW_S = 0.2
# Diagnostics already printed by THIS process (CODE-GATEPROCGROUPS-9.13.0-P2-001 follow-up): the
# gate builds a fresh sampler per measurement, so a per-instance flag would repeat the same
# warning on every gate call of a long-running caller. Keyed by the diagnostic text.
_PRINTED_DIAGNOSTICS = set()
MAX_CPU_WINDOW_S = 10.0


def _valid_system_times_reading(reading):
    """A `(idle, kernel, user)` tuple of three non-negative real ints (bool excluded), or None."""
    if not isinstance(reading, (tuple, list)) or len(reading) != 3:
        return None
    if not all(type(x) is int and x >= 0 for x in reading):
        return None
    return (reading[0], reading[1], reading[2])


class WindowsCpuSampler:
    """CPU busy share from `GetSystemTimes`, with PER-INSTANCE state only.

    No module-level or class-level "last reading": admission can run on several threads and the
    gate can be called from several places, and interleaved callers sharing one baseline would
    compute deltas over milliseconds and produce noise. Each instance owns its baseline.

    Processor-group guard (CODE-GATEPROCGROUPS-9.13.0-P2-001): `GetSystemTimes` covers only one
    processor group, so every `read()` first requires the host to be provably a single group
    (`group_count_fn`, default `GetActiveProcessorGroupCount`); more than one group, or an
    unreadable count, refuses (returns None, sets `diagnostic`), so the gate exits 2.

    * `sample()`  -- a fresh window: read, sleep `window_s`, read, return the busy percentage.
      The gate builds a fresh instance and gives each of its spaced samples a 0.5 s window.
    * `read()` / `since_last()` -- the held-instance pattern the pressure control uses:
      keep ONE instance, call `since_last()` for the busy share since this instance's previous
      reading (microseconds, no sleep). The first `since_last()` only primes the baseline. A call
      closer than `min_elapsed_s` (default `MIN_SINCE_LAST_ELAPSED_S`) to the baseline returns None
      WITHOUT moving the baseline, so a later call measures the longer interval; an impossible delta
      is None (SEC-RESOURCEGATE-9.13.0-P3-003); the read-and-swap of the baseline is under a lock, so
      two threads can never both take the same previous reading (SEC-RESOURCEGATE-9.13.0-P3-004).

    Fail closed: any API failure, malformed or non-monotonic reading, or zero elapsed time
    returns None (unmeasurable), never a guessed number. The kernel32 handle is a PRIVATE
    `WinDLL` with explicit `argtypes`/`restype` -- an untyped shared `windll.kernel32` call
    silently misbehaves on 64-bit Windows (the lesson of the priority-class fix,
    ISS-INDEXPRIORITYNOOP-9.13.0-001). `times_fn` / `sleep_fn` are injection seams for tests.
    """

    def __init__(
        self,
        window_s=DEFAULT_CPU_WINDOW_S,
        sleep_fn=time.sleep,
        times_fn=None,
        group_count_fn=None,
        clock_fn=time.monotonic,
        min_elapsed_s=MIN_SINCE_LAST_ELAPSED_S,
    ):
        if not is_finite_number(window_s) or not 0 < window_s <= MAX_CPU_WINDOW_S:
            raise ValueError(
                f"window_s={window_s!r} must be a finite number > 0 and <= {MAX_CPU_WINDOW_S}"
            )
        if not is_finite_number(min_elapsed_s) or min_elapsed_s < 0:
            raise ValueError(f"min_elapsed_s={min_elapsed_s!r} must be a finite number >= 0")
        self.window_s = float(window_s)
        self._sleep_fn = sleep_fn
        self._clock_fn = clock_fn
        self._min_elapsed_s = float(min_elapsed_s)
        self._lock = threading.Lock()
        self._baseline_at = None
        self._last = None
        self._dll = None
        self._get_system_times = None
        self._filetime_type = None
        self._times_fn = times_fn
        self._group_count_fn = group_count_fn
        self._get_group_count = None
        # Set (and printed once to stderr) when this sampler refuses to measure because the host
        # is not a single processor group. None while the sampler is able to measure.
        self.diagnostic = None
        if times_fn is None:
            self._load_kernel32()
            self._times_fn = self._read_times
            if group_count_fn is None:
                self._group_count_fn = self._active_group_count

    def _load_kernel32(self):
        """Build the private typed kernel32 binding. Windows only; elsewhere (or on any failure)
        the sampler simply stays unmeasurable."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            dll = ctypes.WinDLL("kernel32", use_last_error=True)
            fn = dll.GetSystemTimes
            fn.argtypes = [
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
            ]
            fn.restype = wintypes.BOOL
            group_fn = dll.GetActiveProcessorGroupCount
            group_fn.argtypes = []
            group_fn.restype = wintypes.WORD
        except Exception:
            self._dll = None
            self._get_system_times = None
            self._get_group_count = None
            return
        self._dll = dll
        self._get_system_times = fn
        self._get_group_count = group_fn
        self._filetime_type = wintypes.FILETIME

    def _active_group_count(self):
        """Number of active processor groups via kernel32 `GetActiveProcessorGroupCount` (typed,
        private WinDLL), or None where the call is unavailable (non-Windows, load failure)."""
        if self._get_group_count is None:
            return None
        return int(self._get_group_count())

    def _single_group_or_refuse(self):
        """True only when the host is PROVABLY a single processor group.

        CODE-GATEPROCGROUPS-9.13.0-P2-001: `GetSystemTimes` covers only the calling thread's
        primary processor group on a host with more than 64 logical processors, so on a
        multi-group host its delta is a partial, possibly idle-looking reading of a busy
        machine. Option (b), fail closed: more than one group, or a group count that cannot be
        read or is not a positive int, makes the sampler unmeasurable (gate exit 2) with an
        actionable diagnostic -- never a number. With no group-count seam (injected `times_fn`
        only) the topology is taken as one group, which is today's behaviour."""
        if self._group_count_fn is None:
            return True
        try:
            count = self._group_count_fn()
        except Exception:
            count = None
        if type(count) is int and count == 1:
            return True
        if type(count) is int and count > 1:
            self.diagnostic = (
                f"CPU is unmeasurable: this host has {count} active processor groups and "
                "GetSystemTimes covers only one processor group, so a single-group reading "
                "would not be machine-wide CPU. The resource gate refuses to report a partial "
                "figure (exit 2 = unmeasurable, treated as WAIT). Check CPU load by another "
                "means, or ask the maintainer for a group-aware sampler."
            )
        elif count is None and sys.platform != "win32":
            self.diagnostic = (
                "CPU is unmeasurable: the Windows processor-group API is not available on this "
                "platform, so the Windows sampler cannot measure here. Treated as unmeasurable "
                "(exit 2), never as a reading."
            )
        else:
            self.diagnostic = (
                f"CPU is unmeasurable: the active processor group count could not be read "
                f"({count!r}), so the host cannot be shown to be a single processor group. "
                "Treated as unmeasurable (exit 2), never as a reading."
            )
        if self.diagnostic not in _PRINTED_DIAGNOSTICS:
            _PRINTED_DIAGNOSTICS.add(self.diagnostic)
            print(f"WARNING: {self.diagnostic}", file=sys.stderr)
        return False

    def _read_times(self):
        """One raw `(idle, kernel, user)` reading in 100 ns ticks, or None if the call failed."""
        if self._get_system_times is None:
            return None
        import ctypes

        idle = self._filetime_type()
        kernel = self._filetime_type()
        user = self._filetime_type()
        if not self._get_system_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None

        def ticks(ft):
            return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

        return (ticks(idle), ticks(kernel), ticks(user))

    @property
    def baseline_at(self):
        """The `clock_fn` time of this instance's current baseline reading, or None when it has none. It moves
        only when the baseline does (a `since_last()` skipped for the elapsed floor leaves it alone)."""
        return self._baseline_at

    def _read_locked(self):
        if not self._single_group_or_refuse():
            self._last = None
            self._baseline_at = None
            return None
        try:
            reading = _valid_system_times_reading(self._times_fn())
        except Exception:
            reading = None
        self._last = reading
        self._baseline_at = self._clock_fn() if reading is not None else None
        return reading

    def read(self):
        """Take a reading and make it THIS instance's baseline. Returns it, or None on failure
        (the baseline is cleared, so a later `since_last()` cannot span a failed read)."""
        with self._lock:
            return self._read_locked()

    def _since_last(self, enforce_floor):
        with self._lock:
            previous = self._last
            if enforce_floor and previous is not None and self._baseline_at is not None:
                if self._clock_fn() - self._baseline_at < self._min_elapsed_s:
                    return None  # too soon to be a measurement: the baseline stays where it is
            current = self._read_locked()
            if previous is None or current is None:
                return None
            idle1, total1 = previous[0], previous[1] + previous[2]
            idle2, total2 = current[0], current[1] + current[2]
            if idle2 < idle1 or total2 < total1:
                return None
            return _compute_cpu_percent_from_deltas(idle1, total1, idle2, total2)

    def since_last(self):
        """Busy percentage since this instance's previous reading, advancing the baseline.
        None if there was no previous reading, either read failed, time did not advance, the delta is
        impossible, or the previous reading is younger than the elapsed floor (then nothing advances)."""
        return self._since_last(True)

    def sample(self):
        """One CPU sample over a fresh `window_s` window (two readings). The window IS the interval, so the
        elapsed floor does not apply."""
        if self.read() is None:
            return None
        self._sleep_fn(self.window_s)
        return self._since_last(False)


def _win32_global_memory_status_ex() -> Optional[int]:
    """Thin wrapper around the raw `GlobalMemoryStatusEx` Win32 API call (ctypes), isolated so
    it can be replaced entirely in tests without requiring `ctypes.windll` to exist (absent on
    POSIX) (SEC-RESOURCEGATE-9.13.0-P2-005). Returns available physical bytes, or `None` if
    the API call itself reports failure."""
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
        return None
    return stat.ullAvailPhys


def _sample_free_ram_gb_windows() -> Optional[float]:
    """Free physical RAM in GB via `GlobalMemoryStatusEx` (Win32 API, ctypes)."""
    try:
        avail_bytes = _win32_global_memory_status_ex()
    except Exception:
        return None
    if avail_bytes is None:
        return None
    return avail_bytes / (1024.0**3)


def _read_proc_stat_line() -> str:
    """Thin, directly-patchable wrapper around the one `/proc/stat` read this sampler makes
    (SEC-RESOURCEGATE-9.13.0-P2-005)."""
    with open("/proc/stat", "r", encoding="utf-8") as fh:
        return fh.readline()


def _sample_cpu_percent_posix(interval_s: float = 0.2, sleep_fn=time.sleep) -> Optional[float]:
    """One CPU sample via two closely-spaced `/proc/stat` reads (idle-delta technique).

    This function is itself ONE of the outer `take_samples()` spaced samples -- its own
    internal interval is short (default 0.2s) purely to compute a single instantaneous
    percentage; the outer loop still takes >=3 of these, spaced >=1s apart.
    """
    try:
        first_line = _read_proc_stat_line()
        idle1, total1 = _parse_proc_stat_cpu_line(first_line)
        sleep_fn(interval_s)
        second_line = _read_proc_stat_line()
        idle2, total2 = _parse_proc_stat_cpu_line(second_line)
        return _compute_cpu_percent_from_deltas(idle1, total1, idle2, total2)
    except (OSError, ValueError):
        return None


class PosixCpuSampler:
    """Held-instance POSIX twin of `WindowsCpuSampler` over the `/proc/stat` aggregate line: `since_last()` is the
    busy share since this instance's previous reading, with the same elapsed floor, impossible-delta refusal and
    locked baseline. Any unreadable or malformed line is None (the baseline is then cleared). `read_line_fn` and
    `clock_fn` are injection seams."""

    def __init__(self, read_line_fn=None, clock_fn=time.monotonic, min_elapsed_s=MIN_SINCE_LAST_ELAPSED_S):
        if not is_finite_number(min_elapsed_s) or min_elapsed_s < 0:
            raise ValueError(f"min_elapsed_s={min_elapsed_s!r} must be a finite number >= 0")
        self._read_line_fn = read_line_fn
        self._clock_fn = clock_fn
        self._min_elapsed_s = float(min_elapsed_s)
        self._lock = threading.Lock()
        self._last = None
        self._baseline_at = None

    @property
    def baseline_at(self):
        return self._baseline_at

    def _read_locked(self):
        try:
            line = (self._read_line_fn or _read_proc_stat_line)()
            reading = _parse_proc_stat_cpu_line(line)
        except (OSError, ValueError, TypeError):
            reading = None
        self._last = reading
        self._baseline_at = self._clock_fn() if reading is not None else None
        return reading

    def read(self):
        with self._lock:
            return self._read_locked()

    def since_last(self):
        with self._lock:
            previous = self._last
            if previous is not None and self._baseline_at is not None:
                if self._clock_fn() - self._baseline_at < self._min_elapsed_s:
                    return None
            current = self._read_locked()
            if previous is None or current is None:
                return None
            return _compute_cpu_percent_from_deltas(previous[0], previous[1], current[0], current[1])


def _read_proc_meminfo_text() -> str:
    """Thin, directly-patchable wrapper around the one `/proc/meminfo` read this sampler makes
    (SEC-RESOURCEGATE-9.13.0-P2-005)."""
    with open("/proc/meminfo", "r", encoding="utf-8") as fh:
        return fh.read()


def _sample_free_ram_gb_posix() -> Optional[float]:
    try:
        text = _read_proc_meminfo_text()
        kb = _parse_meminfo_available_kb(text)
        if kb is None:
            return None
        return kb / (1024.0**2)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# macOS (Darwin) samplers. Darwin has no /proc, so without these the gate could never measure anything on a Mac
# and answered WAIT for ever, which blocked the required session update, end and transfer steps (Megumi PR #121
# finding 42). Standard library only: `/usr/bin/vm_stat` for free RAM and `/usr/bin/top` for CPU, both called by
# absolute path with a timeout and `LC_ALL=C` so the text is not localized. A sample that cannot be taken or parsed
# is None, so an unmeasurable machine is still WAIT, never PASS.
#
# VERIFICATION DISCLOSURE: no real Mac was used. The parsers are tested against captured-format sample output
# written from the documented `vm_stat` / `top -l` layouts (tests/test_resource_gate_darwin.py).
# ---------------------------------------------------------------------------

DARWIN_VM_STAT = "/usr/bin/vm_stat"
DARWIN_TOP = "/usr/bin/top"
#: `top -l 2 -n 0 -s 1`: two samples one second apart, no process rows. The first sample is the average since boot;
#: only the LAST "CPU usage" line (the second sample, over that one second) is the live reading.
DARWIN_CPU_WINDOW_S = 1.0
_DARWIN_COMMAND_TIMEOUT_S = 15.0

_VM_STAT_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
_VM_STAT_PAGES_RE = re.compile(r"^\s*Pages ([A-Za-z ]+?):\s+(\d+)\.?\s*$", re.MULTILINE)
_TOP_CPU_RE = re.compile(r"CPU usage:.*?(\d+(?:\.\d+)?)%\s*idle", re.IGNORECASE)


def _run_darwin_command(argv: list) -> str:
    """Run one fixed `/usr/bin` tool and return its stdout. Raises OSError on any failure (missing tool, timeout,
    non-zero exit) so every caller degrades to an unmeasurable sample. Thin and directly patchable in tests."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_DARWIN_COMMAND_TIMEOUT_S,
            check=False,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError(f"{argv[0]} failed: {type(exc).__name__}") from None
    if proc.returncode != 0:
        raise OSError(f"{argv[0]} exited with status {proc.returncode}")
    return proc.stdout


def _parse_vm_stat_free_gb(text: str) -> Optional[float]:
    """Free RAM in GiB from `vm_stat` output: (free + inactive + speculative + purgeable pages) x the page size the
    header line states. Any of the five numbers missing is None (never a guess)."""
    page = _VM_STAT_PAGE_SIZE_RE.search(text or "")
    if page is None:
        return None
    pages = {name.strip().lower(): int(count) for name, count in _VM_STAT_PAGES_RE.findall(text)}
    try:
        total = sum(pages[name] for name in ("free", "inactive", "speculative", "purgeable"))
    except KeyError:
        return None
    gb = total * int(page.group(1)) / (1024.0**3)
    return gb if _is_valid_ram_reading(gb) else None


def _parse_top_cpu_percent(text: str) -> Optional[float]:
    """Busy CPU percent from `top -l 2` output: 100 minus the idle share on the LAST "CPU usage" line."""
    matches = _TOP_CPU_RE.findall(text or "")
    if not matches:
        return None
    busy = 100.0 - float(matches[-1])
    return busy if _is_valid_cpu_reading(busy) else None


def _sample_free_ram_gb_darwin() -> Optional[float]:
    try:
        return _parse_vm_stat_free_gb(_run_darwin_command([DARWIN_VM_STAT]))
    except (OSError, ValueError):
        return None


def _sample_cpu_percent_darwin() -> Optional[float]:
    try:
        return _parse_top_cpu_percent(_run_darwin_command([DARWIN_TOP, "-l", "2", "-n", "0", "-s", "1"]))
    except (OSError, ValueError):
        return None


class DarwinCpuSampler:
    """Held-instance macOS CPU sampler with the `since_last()` / `baseline_at` shape `HeadroomProbe` uses. Each
    `since_last()` runs one `top -l 2 -s 1` (about a second) and returns the busy share over that second, so it is
    measurable from the first call and `baseline_at` moves on every successful read. LIMIT: the probe divides this
    process's own CPU time by the wall time BETWEEN reads, which on macOS is longer than top's one-second window,
    so the own share is under-counted and `others_cpu` errs high (the safe direction: more WAIT, never less).
    `run_fn` and `clock_fn` are injection seams."""

    def __init__(self, run_fn=None, clock_fn=time.monotonic):
        self._run_fn = run_fn
        self._clock_fn = clock_fn
        self._lock = threading.Lock()
        self._baseline_at = None

    @property
    def baseline_at(self):
        return self._baseline_at

    def since_last(self):
        with self._lock:
            try:
                text = (self._run_fn or _run_darwin_command)([DARWIN_TOP, "-l", "2", "-n", "0", "-s", "1"])
                reading = _parse_top_cpu_percent(text)
            except (OSError, ValueError, TypeError):
                reading = None
            self._baseline_at = self._clock_fn() if reading is not None else None
            return reading


def cpu_sample_window_s() -> float:
    """The wall time of ONE CPU sample on this platform: 0.5 s on Windows (`WindowsCpuSampler`'s window), 0.2 s
    elsewhere (`_sample_cpu_percent_posix`'s interval). A three-sample gate check therefore needs
    `2 * DEFAULT_SAMPLE_INTERVAL_S + 3 * cpu_sample_window_s()` seconds: 3.5 s on Windows, 2.6 s on POSIX."""
    system = platform.system()
    if system == "Windows":
        return DEFAULT_CPU_WINDOW_S
    return DARWIN_CPU_WINDOW_S if system == "Darwin" else POSIX_CPU_WINDOW_S


@dataclass(frozen=True)
class ProbeReading:
    """One headroom reading. `others_cpu` is `max(0, machine_cpu - own_cpu)` when this process's own CPU share was
    readable, else the machine total (`own_readable` False). `measurable` is True only when CPU and RAM both read
    as valid numbers; a reading that is not measurable carries no numbers a caller may act on."""

    machine_cpu: Optional[float]
    own_cpu: Optional[float]
    others_cpu: Optional[float]
    free_ram_gb: Optional[float]
    measurable: bool
    own_readable: bool


class HeadroomProbe:
    """Machine headroom for a pressure controller: machine CPU from a held sampler's `since_last()`, this process's
    own CPU from `time.process_time()` over the SAME interval (so a run does not mistake its own load for a peer's),
    and free RAM. `read()` never raises. The first read primes both baselines and is not measurable.

    The own-CPU baseline moves only when the sampler's baseline does (`baseline_at` changes), so a sampler read that
    was skipped for the elapsed floor cannot put the two measurements on different intervals. `settle_s` is how long
    a controller should wait after priming before its first reading is meaningful."""

    settle_s = 1.0

    def __init__(self, cpu_sampler, *, ram_fn, clock_fn=time.monotonic, process_time_fn=time.process_time,
                 cpu_count_fn=os.cpu_count):
        self._cpu = cpu_sampler
        self._ram_fn = ram_fn
        self._clock_fn = clock_fn
        self._process_time_fn = process_time_fn
        self._cpu_count_fn = cpu_count_fn
        self._pt_base = None

    def _process_time(self):
        try:
            value = self._process_time_fn()
        except Exception:
            return None
        return float(value) if is_finite_number(value) and value >= 0 else None

    def read(self) -> ProbeReading:
        before = getattr(self._cpu, "baseline_at", None)
        try:
            machine = self._cpu.since_last()
        except Exception:
            machine = None
        after = getattr(self._cpu, "baseline_at", None)
        pt_now = self._process_time()
        own = None
        if after is None:
            self._pt_base = None
        elif before is None or after != before:  # the sampler's baseline moved: move ours with it
            if before is not None and machine is not None and pt_now is not None and self._pt_base is not None:
                wall = after - before
                try:
                    ncpu = self._cpu_count_fn()
                except Exception:
                    ncpu = None
                if wall > 0 and isinstance(ncpu, int) and not isinstance(ncpu, bool) and ncpu > 0:
                    own = max(0.0, min(100.0, (pt_now - self._pt_base) / wall / ncpu * 100.0))
            self._pt_base = pt_now
        try:
            ram = self._ram_fn()
        except Exception:
            ram = None
        cpu_ok = _is_valid_cpu_reading(machine)
        ram_ok = _is_valid_ram_reading(ram)
        if not (cpu_ok and ram_ok):
            return ProbeReading(
                machine_cpu=machine if cpu_ok else None,
                own_cpu=None,
                others_cpu=None,
                free_ram_gb=ram if ram_ok else None,
                measurable=False,
                own_readable=False,
            )
        others = max(0.0, machine - own) if own is not None else float(machine)
        return ProbeReading(
            machine_cpu=float(machine),
            own_cpu=own,
            others_cpu=others,
            free_ram_gb=float(ram),
            measurable=True,
            own_readable=own is not None,
        )


def get_platform_headroom_probe() -> HeadroomProbe:
    """A FRESH `HeadroomProbe` for the running platform (its samplers hold per-instance state)."""
    if platform.system() == "Windows":
        return HeadroomProbe(WindowsCpuSampler(window_s=DEFAULT_CPU_WINDOW_S), ram_fn=_sample_free_ram_gb_windows)
    if platform.system() == "Darwin":
        return HeadroomProbe(DarwinCpuSampler(), ram_fn=_sample_free_ram_gb_darwin)
    return HeadroomProbe(PosixCpuSampler(), ram_fn=_sample_free_ram_gb_posix)


def get_platform_samplers():
    """Return `(cpu_sampler, ram_sampler)` callables for the running platform.

    On Windows the CPU sampler is a FRESH `WindowsCpuSampler` per call (per-instance state, so
    concurrent gate measurements never share a baseline); each of its samples uses a 0.5 s
    window, so a three-sample gate measurement takes about 3.5 s wall."""
    if platform.system() == "Windows":
        return WindowsCpuSampler(window_s=DEFAULT_CPU_WINDOW_S).sample, _sample_free_ram_gb_windows
    if platform.system() == "Darwin":
        return _sample_cpu_percent_darwin, _sample_free_ram_gb_darwin
    return _sample_cpu_percent_posix, _sample_free_ram_gb_posix


# ---------------------------------------------------------------------------
# Process inventory (informational only -- NEVER gates, NEVER kills)
# ---------------------------------------------------------------------------

_RELEVANT_PROCESS_NAMES_WINDOWS = ("python.exe", "pythonw.exe", "node.exe")
_RELEVANT_PROCESS_SUBSTRINGS_POSIX = ("python", "node", "pytest")

# SEC-RESOURCEGATE-9.13.0-P2-006 (Megumi AMD10-74 review Finding 5, then a residual-gap
# re-review): a raw command line can legitimately carry secrets (API keys, tokens, connection
# strings passed as CLI arguments) or full local filesystem paths (which embed the OS username
# and directory structure). This gate's own process inventory spans EVERY matching process on
# the machine, including other projects' and other sessions', so the redaction below is not
# optional hardening -- it is the only thing standing between this informational feature and
# exactly the kind of over-sharing the ROE's own cross-project communication rules forbid
# ("secrets or credentials," "full local filesystem paths," "any other project internals").
#
# Remediation pass 2 (Megumi re-review, same id): the first pass only redacted the
# `key=value`-joined shape. Two demonstrated shapes survived VERBATIM and are now also closed:
#   (1) space-separated flag/value pairs (`--token XYZ`, `-p hunter2`) -- argparse's own
#       default `add_argument("--token")` shape, which this very module's own
#       `build_arg_parser()` uses, is exactly this convention.
#   (2) URI-embedded credentials (`scheme://user:pass@host`, including the blank-username
#       `scheme://:pass@host` form) -- carries no secret KEYWORD at all, so it needed its own,
#       independent pattern rather than an extension of the keyword regex.
# AMD10-102c2 (SEC-RESOURCEGATE-9.13.0-P2-008, Megumi AMD10-102 Tier 3 design review item 8): the two
# passes above patched a whitespace tokenizer with keyword regexes, which is the LEAKY shape -- every new
# secret shape needed another pattern (quoted multi-word values split on whitespace, underscore-joined
# names such as AUTH_TOKEN= defeated the leading word boundary, Authorization/Bearer header text was not in
# the vocabulary at all). The redaction is now STRUCTURAL and fails closed:
#
#   * the command line is split by a quote-aware tokenizer (a quoted value is ONE token);
#   * the program token is reduced to its basename;
#   * flag names (`--name`, `-x`, `/x`, `NAME=`, `Header-Name:`) are KEPT -- but only when they are short
#     (at most `_MAX_NAME_LEN` characters) and, for `NAME=`, environment-variable shaped with a real value
#     after the `=`; a padded base64/base32 blob is `blob==` to the tokenizer, so a name that is too long,
#     oddly shaped or followed by nothing but `=` is replaced WHOLESALE (AMD10-102c2 round 1, finding A);
#   * every VALUE -- attached (`--name=v`, `-xv`, `/x:v`, `NAME=v`) or following a bare flag -- is replaced
#     by `<redacted>`, with three narrow exceptions that can carry no credential by shape: a 1-5 digit number
#     after a flag/variable on the port-like allowlist (`--port 8080`, `--workers 4`; finding D), a module name
#     after `-m` when the program is Python or the Python launcher (finding B), and a URL (below);
#   * a bare positional is kept only when it matches a strict harmless shape (a script/config file name
#     with a known extension, or a word on a short runner/subcommand allowlist); anything else is replaced;
#   * a URL keeps its scheme and host only: userinfo becomes `<redacted>@`, and path, query and fragment
#     become `/<path>` (a webhook path or `?token=` query is a secret carrier too). The host is kept only for
#     the schemes in `_URL_HOST_SCHEMES` and only when it is a host (optionally with a numeric port); a URL
#     with any other scheme, or with an at-sign after the first `/`, `?` or `#`, is rendered without it
#     (finding C);
#   * any token that is not recognised is replaced -- there is no pattern a secret can avoid by being
#     shaped differently.
_MAX_REDACTED_TOKENS = 8
_REDACTED = "<redacted>"

# A flag/variable/header NAME containing any of these is treated as secret-bearing: even a numeric or URL
# value after it is replaced. Substring match, case-insensitive; over-matching only costs detail.
_SECRET_NAME_PARTS = (
    "key", "token", "secret", "pass", "pwd", "cred", "auth", "bearer", "cookie", "session",
    "sig", "pin", "otp", "private", "salt", "hash", "cert", "dsn",
)

# `--name`, `-x...`, `/x...`: group `rest` is whatever follows the name.
_FLAG_RE = re.compile(r"\A(?P<lead>--|-|/)(?P<name>[A-Za-z?][A-Za-z0-9_-]*)(?P<rest>.*)\Z", re.DOTALL)
# `NAME=value` (environment-assignment / `key=value` shape).
_ASSIGN_RE = re.compile(r"\A(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)=(?P<value>.*)\Z", re.DOTALL)
# `Header-Name:` as its own token (the value is the next token).
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9-]*:\Z")
_URL_RE = re.compile(r"\A(?P<scheme>[A-Za-z][A-Za-z0-9+.-]{0,31})://(?P<after>.*)\Z", re.DOTALL)
# A host (a name, or a bracketed IPv6 literal) with an optional NUMERIC port: a secret in the port position
# (`https://host:SECRET/`) is not a host and is replaced.
_HOST_RE = re.compile(r"\A(?:\[[0-9A-Fa-f:.]{2,45}\]|[A-Za-z0-9._-]{1,255})(?::[0-9]{1,5})?\Z")
_PROGRAM_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,63}\Z")
_MODULE_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_.]{0,63}\Z")
_PORT_LIKE_RE = re.compile(r"\A[0-9]{1,5}\Z")

# AMD10-102c2 round 1 (Megumi finding A): the longest flag / header / assignment NAME that is ever echoed,
# and the only shape an assignment NAME may have (an environment-variable name).
_MAX_NAME_LEN = 64
_ENV_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,63}\Z")

# AMD10-102c2 round 2 (Megumi finding A2): a bare token that starts with `/` or `--` and whose body is
# letters, digits, `_` and `-` is parsed as an option NAME, and the 64-character cap does not bound a
# secret (a 44-character base64 secret that starts with `/` fits under it). Two narrow rules close it:
#   * a DISPLAYED option name is at most `_MAX_OPTION_NAME_LEN` characters (the longest real inventory
#     flags, such as --experimental-require-module, are under 30);
#   * a name that mixes both letter cases with a digit, or carries more than `_MAX_OPTION_CAPITALS`
#     capital letters, is random text, not an option (real names are lower kebab/snake or camelCase with
#     a handful of capitals and no digit between cases); it is replaced, never shown.
# Residual, stated: a random alphanumeric name with no digit and four or fewer capitals is still shown.
# Estimated for uniformly random letters/digits: about 5 in 100 million at 31 characters, roughly 3 percent
# at 12 characters, and it grows as the name shortens (a short token carries little entropy, and the leak
# also needs the secret to start with `/` or `--` as a bare argument).
_MAX_OPTION_NAME_LEN = 32
_MAX_OPTION_CAPITALS = 4

# AMD10-102c2 round 3 (SEC-RESOURCEGATE-9.13.0-P3-005): a token of the shape `Name:` is shown only when
# `Name` is on this short list of real HTTP header names (compared case-insensitively). Any other
# colon-ending token -- a random secret-shaped one included -- is replaced; its following token is still
# treated as its value. Over-redacting a custom header name costs detail, never a secret.
_KNOWN_HEADER_NAMES = frozenset(
    {
        "authorization", "proxy-authorization", "content-type", "content-length", "accept",
        "accept-encoding", "accept-language", "user-agent", "cookie", "set-cookie", "x-api-key",
        "host", "origin", "referer",
    }
)

# AMD10-102c2 round 3 (SEC-RESOURCEGATE-9.13.0-P3-006): after a SECRET-NAMED or single-letter bare flag the
# next token is its value whatever its first character, except a token that cannot carry a secret: the
# end-of-options marker `--`, a two-character `-x` option, or `--word` for a word on this list of common
# value-less flags (so `--token --verbose` and `pytest -q -x` still read). Every other dash-led token --
# including any `--` token with a body -- is that flag's value and is replaced.
_KNOWN_BARE_FLAG_WORDS = frozenset(
    {"verbose", "quiet", "debug", "help", "version", "force", "silent", "dry-run", "no-color", "watch", "reload"}
)


def _is_displayable_option_name(name: str) -> bool:
    if len(name) > _MAX_OPTION_NAME_LEN:
        return False
    uppers = sum(1 for ch in name if ch.isupper())
    has_lower = any(ch.islower() for ch in name)
    if has_lower and uppers:
        if any(ch.isdigit() for ch in name) or uppers > _MAX_OPTION_CAPITALS:
            return False
    return True

# AMD10-102c2 round 1 (finding B): `-m MODULE` is kept only when the program is Python or the Python
# launcher (`python`, `python3`, `python3.12`, `pythonw`, `py`, `pyw`, each with an optional `.exe`). For
# any other program `-m` may mean "message" or "mac" and its word may be a credential.
_PYTHON_PROGRAM_RE = re.compile(r"\A(?:python[w]?[0-9]*(?:\.[0-9]+)*|pyw?)(?:\.exe)?\Z", re.IGNORECASE)

# AMD10-102c2 round 1 (finding C): the schemes whose HOST is shown. http/https/ws/wss are what the
# inventory's dev servers and test runners talk to; postgres/postgresql/redis/rediss stay because the
# pass-2 tests (`test_uri_embedded_credentials_*`) pin that a database URL's host remains visible while its
# userinfo is replaced. Any other scheme is rendered as `<redacted>` (its "host" can be a token).
_URL_HOST_SCHEMES = frozenset({"http", "https", "ws", "wss", "postgres", "postgresql", "redis", "rediss"})

# AMD10-102c2 round 1 (finding D): 1-5 digit values are kept only after these (lower-cased, `-`/`.` folded
# to `_`) flag or variable names -- the port/size/count/time knobs that appear in the process inventory
# (uvicorn, vitest, pytest, playwright and this gate's own --samples/--interval). Every other name
# redacts its digits: a PIN or SMS code under `--code`, `--verify`, `--number` is a credential.
_NUMERIC_VALUE_NAMES = frozenset(
    {
        "port", "workers", "maxworkers", "max_workers", "threads", "max_threads", "jobs", "processes",
        "concurrency", "timeout", "testtimeout", "retries", "interval", "samples", "count", "limit",
        "level", "verbose", "maxfail",
    }
)
_HARMLESS_FILE_RE = re.compile(
    r"\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,63}\.(?:py|pyw|js|mjs|cjs|ts|tsx|jsx|exe|sh|ps1|cmd|bat|jar|"
    r"json|yaml|yml|toml|cfg|ini|md|txt)\Z",
    re.IGNORECASE,
)
_HARMLESS_WORDS = frozenset(
    {
        "pytest", "py.test", "vitest", "jest", "mocha", "unittest", "playwright", "npm", "npx", "pnpm",
        "yarn", "node", "python", "python3", "pip", "uvicorn", "tsc", "vite", "run", "test", "tests",
        "build", "dev", "start", "install", "ci", "lint", "exec", "check", "status", "index", "query",
        "serve", "watch", "coverage",
    }
)


def _split_cmdline(cmdline: str) -> list:
    """Quote-aware split on whitespace. A `"` or `'` opens a quoted run that ends at the SAME quote
    character; whitespace inside it does not split, and the quote characters stay in the token (they
    are stripped later). No backslash escapes are interpreted (Windows paths). An unterminated quote
    swallows the rest of the line into one token, which can only hide MORE."""
    tokens: list = []
    buf: list = []
    quote = None
    for ch in cmdline:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def _strip_outer_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    return token


def _is_secret_name(name: str) -> bool:
    lowered = name.lower()
    return any(part in lowered for part in _SECRET_NAME_PARTS)


def _cannot_carry_a_secret(token: str) -> bool:
    """True for a dash-led token that is safe to treat as the NEXT FLAG (not as the value) after a secret-named
    or single-letter bare flag: `--`, a two-character `-x` option, or `--word` for a known value-less flag."""
    if token == "--":
        return True
    if len(token) == 2 and token[0] == "-" and token[1].isascii() and token[1].isalpha():
        return True
    return token.startswith("--") and token[2:].lower() in _KNOWN_BARE_FLAG_WORDS


def _basename(token: str) -> str:
    return re.split(r"[\\/]", token)[-1]


def _render_url(token: str) -> Optional[str]:
    """`scheme://host[:port]` only; userinfo -> `<redacted>@`; any path/query/fragment -> `/<path>`.
    Returns None when `token` is not URL-shaped.

    AMD10-102c2 round 1 (finding C): the host is shown only for a scheme in `_URL_HOST_SCHEMES` (any
    other scheme renders as `<redacted>`), and the authority is delimited by the FIRST `/`, `?` or `#`.
    An at-sign AFTER that delimiter is not userinfo -- it is either a path/query secret carrier or a
    password with an unencoded `/` -- so the host is not trusted and is replaced (fail closed)."""
    match = _URL_RE.match(token)
    if not match:
        return None
    scheme = match.group("scheme")
    if scheme.lower() not in _URL_HOST_SCHEMES:
        return _REDACTED
    after = match.group("after")
    delimiter = re.search(r"[/?#]", after)
    cut = delimiter.start() if delimiter else len(after)
    authority, tail = after[:cut], after[cut:]
    rendered = scheme + "://"
    if "@" in tail:
        return rendered + _REDACTED + "/<path>"
    has_userinfo = "@" in authority
    host = authority.rsplit("@", 1)[1] if has_userinfo else authority
    if has_userinfo:
        rendered += _REDACTED + "@"
    rendered += host if _HOST_RE.match(host) else _REDACTED
    if tail not in ("", "/"):
        rendered += "/<path>"
    return rendered


def _is_numeric_value_name(name: str) -> bool:
    return name.lower().replace("-", "_").replace(".", "_") in _NUMERIC_VALUE_NAMES


def _harmless_positional(token: str) -> Optional[str]:
    """A bare positional kept verbatim only if it matches a strict harmless shape: the BASENAME of a
    script/config file name with a known extension, or a word on the runner/subcommand allowlist."""
    base = _basename(token)
    if _HARMLESS_FILE_RE.match(base):
        return base
    if token.lower() in _HARMLESS_WORDS:
        return token
    return None


def _render_value(value: str, lead: str, name: str, python_family: bool = False) -> str:
    """Render the VALUE belonging to flag/variable/header `name` (`lead` is `--`, `-`, `/` or empty).
    The default is `<redacted>`; see the block comment above for the narrow exceptions.
    `python_family` is True only when the program token is Python or the Python launcher."""
    if python_family and lead == "-" and name == "m" and _MODULE_RE.match(value):
        return value
    if len(name) == 1 or _is_secret_name(name):
        return _REDACTED
    if "://" in value:
        rendered_url = _render_url(value)
        return rendered_url if rendered_url is not None else _REDACTED
    if _PORT_LIKE_RE.match(value):
        return value if _is_numeric_value_name(name) else _REDACTED
    return _harmless_positional(value) or _REDACTED


def _render_token(token: str, python_family: bool = False):
    """Return `(rendered, pending)` for one non-program token that is not itself the value of a
    preceding flag. `pending` is `(lead, name)` when the token is a bare flag/header whose next token
    is its value, else None."""
    if token in ("-", "--"):
        return token, None
    if "://" in token[:40]:
        rendered_url = _render_url(token)
        if rendered_url is not None:
            return rendered_url, None

    match = _FLAG_RE.match(token)
    # AMD10-102c2 round 2 (finding A2): the slash lead is an option only when bare (`/q`) or colon-joined
    # (`/p:value`). `/name=value` and `/name==` (a padded base64 blob that starts with a slash) are not
    # Windows option forms and fall through to the replaced-positional path.
    if match and not (match.group("lead") == "/" and match.group("rest")[:1] not in ("", ":")):
        lead = match.group("lead")
        if lead == "-":
            # Single dash: exactly one letter is the option; whatever follows is its glued value
            # (`-phunter2`, `-Dkey=v`, `-p=v`). A cluster such as `-vv` is therefore shown as
            # `-v<redacted>` -- lossy, never leaky.
            name = token[1]
            rest = token[2:]
            if rest == "":
                return token, (lead, name)
            value = rest[1:] if rest[0] == "=" else rest
            sep = "=" if rest[0] == "=" else ""
            return f"-{name}{sep}{_render_value(value, lead, name, python_family) if sep else _REDACTED}", None
        name = match.group("name")
        rest = match.group("rest")
        if len(name) > _MAX_NAME_LEN or not _is_displayable_option_name(name):
            # AMD10-102c2 round 1 (finding A): a long double-dash token is not a flag name worth showing.
            # Round 2 (finding A2): nor is a short one that looks like random text (see the predicate).
            return _REDACTED, None
        if rest == "":
            return f"{lead}{name}", (lead, name)
        if rest[0] in "=:":
            return f"{lead}{name}{rest[0]}{_render_value(rest[1:], lead, name, python_family) if rest[1:] else ''}", None
        return f"{lead}{name}{_REDACTED}", None

    assign = _ASSIGN_RE.match(token)
    if assign:
        name = assign.group("name")
        value = assign.group("value")
        # AMD10-102c2 round 1 (finding A): a padded base64/base32 blob is `NAME=` + padding to the
        # tokenizer, so the NAME is shown only if it is environment-variable shaped AND the text after the
        # first `=` is a real value (neither empty nor only `=`). Anything else is replaced wholesale.
        if _ENV_NAME_RE.match(name) and value.strip("=") != "":
            return f"{name}={_render_value(value, '', name, python_family)}", None
        return _REDACTED, None

    if _HEADER_NAME_RE.match(token):
        if token[:-1].lower() in _KNOWN_HEADER_NAMES:
            return token, ("", token[:-1])
        # AMD10-102c2 round 3 (P3-005): any other colon-ending token is replaced, and the token after it is
        # still its value (a one-letter pending name is treated as secret-named).
        return _REDACTED, ("", "x")

    return _harmless_positional(token) or _REDACTED, None


def _redact_cmdline(cmdline) -> Optional[str]:
    """Return a short, STRUCTURALLY redacted summary of a process command line -- NEVER the raw
    command line (SEC-RESOURCEGATE-9.13.0-P2-006, widened by -P2-008). Program basename and flag names
    survive; every value is replaced by `<redacted>` except the narrow harmless shapes listed in the
    block comment above (a number after a port-like flag name, a `-m` module name of a Python program,
    an allowlisted URL scheme and host, a known script/config file name, a runner/subcommand word);
    a flag/header/assignment NAME longer than `_MAX_NAME_LEN`, an assignment with a non-env-var name or no
    real value, a colon-ending token that is
    not a known header name, and anything else not recognised is replaced. A bare flag's FOLLOWING token is
    its value unless that token itself starts with `-` (so `--port --verbose` leaves `--verbose` alone); after
    a secret-named or single-letter flag the following token is its value whatever it starts with, except
    `--`, a two-character `-x` option and a known value-less `--word` (so `--token --verbose` still reads). The summary is BOUNDED to the first
    `_MAX_REDACTED_TOKENS` tokens (with a trailing `...` marker) so a long argument list never survives
    verbatim."""
    if not cmdline or not isinstance(cmdline, str):
        return None
    raw_tokens = _split_cmdline(cmdline)
    if not raw_tokens:
        return None

    rendered_tokens: list = []
    pending = None
    python_family = False
    for index, raw in enumerate(raw_tokens):
        token = _strip_outer_quotes(raw)
        if index == 0:
            base = _basename(token)
            rendered_tokens.append(base if _PROGRAM_RE.match(base) else _REDACTED)
            python_family = bool(_PYTHON_PROGRAM_RE.match(base))
            continue
        if pending is not None:
            lead, name = pending
            if len(name) == 1 or _is_secret_name(name):
                is_value = not (token.startswith("-") and len(token) > 1 and _cannot_carry_a_secret(token))
            else:
                is_value = not (token.startswith("-") and len(token) > 1)
        else:
            is_value = False
        if is_value:
            lead, name = pending
            pending = None
            rendered_tokens.append(_render_value(token, lead, name, python_family))
            continue
        pending = None
        rendered, pending = _render_token(token, python_family)
        rendered_tokens.append(rendered)

    bounded = rendered_tokens[:_MAX_REDACTED_TOKENS]
    summary = " ".join(bounded)
    if len(rendered_tokens) > _MAX_REDACTED_TOKENS:
        summary += " ..."
    return summary


def list_relevant_processes() -> list:
    """Best-effort list of running python/node/test-runner processes, by REDACTED command-line
    summary and start time -- NEVER used to gate, and this function NEVER terminates anything.
    Returns an empty list on any failure (this is informational only, per the ROE's
    process-inventory rule, and must never crash the gate)."""
    try:
        if platform.system() == "Windows":
            return _list_relevant_processes_windows()
        return _list_relevant_processes_posix()
    except Exception:
        return []


def _run_windows_process_list_command() -> "subprocess.CompletedProcess":
    """Thin, directly-patchable wrapper around the one `subprocess.run` call this lister makes
    (SEC-RESOURCEGATE-9.13.0-P2-005)."""
    filter_clause = " OR ".join(
        f"Name='{name}'" for name in _RELEVANT_PROCESS_NAMES_WINDOWS
    )
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        f"Get-CimInstance Win32_Process -Filter \"{filter_clause}\" | "
        "Select-Object ProcessId,Name,CommandLine,CreationDate | ConvertTo-Json -Compress",
    ]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15)


def _list_relevant_processes_windows() -> list:
    try:
        completed = _run_windows_process_list_command()
        if completed.returncode != 0 or not completed.stdout.strip():
            return []
        data = json.loads(completed.stdout)
        if isinstance(data, dict):
            data = [data]
        return [
            {
                "pid": entry.get("ProcessId"),
                "name": entry.get("Name"),
                "cmdline": _redact_cmdline(entry.get("CommandLine")),
                "start_time": entry.get("CreationDate"),
            }
            for entry in data
        ]
    except Exception:
        return []


def _run_posix_process_list_command() -> "subprocess.CompletedProcess":
    """Thin, directly-patchable wrapper around the one `subprocess.run` call this lister makes
    (SEC-RESOURCEGATE-9.13.0-P2-005)."""
    return subprocess.run(
        ["ps", "-eo", "pid,lstart,comm,args"],
        capture_output=True,
        text=True,
        timeout=15,
    )


# `ps -eo pid,lstart,comm,args` row: pid, then lstart as five fields (`Mon Jan  1 12:00:00 2026`), then comm, then args.
_PS_ROW_RE = re.compile(r"\A\s*\d+\s+\S+\s+\S+\s+\d+\s+[0-9:]+\s+\d{4}\s+(?P<rest>.*)\Z", re.DOTALL)


def _posix_ps_command(line: str) -> str:
    """The command part of one `ps -eo pid,lstart,comm,args` row (AMD10-102c2): drop pid, the five
    `lstart` fields and the `comm` column so the redaction budget is spent on the ARGUMENTS, not on
    the timestamp. A row that does not have that shape is returned whole (the redaction then
    over-redacts it, never under-redacts it)."""
    match = _PS_ROW_RE.match(line)
    if not match:
        return line.strip()
    rest = match.group("rest").strip()
    pieces = rest.split(None, 1)
    return pieces[1] if len(pieces) == 2 else rest


def _list_relevant_processes_posix() -> list:
    try:
        completed = _run_posix_process_list_command()
        if completed.returncode != 0:
            return []
        results = []
        lines = completed.stdout.splitlines()[1:]  # skip header
        for line in lines:
            lowered = line.lower()
            if any(sub in lowered for sub in _RELEVANT_PROCESS_SUBSTRINGS_POSIX):
                parts = line.split(None, 1)
                pid = parts[0] if parts else None
                results.append(
                    {"pid": pid, "name": None, "cmdline": _redact_cmdline(_posix_ps_command(line)), "start_time": None}
                )
        return results
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Output: payload + human summary
# ---------------------------------------------------------------------------


def build_payload(
    result: GateResult,
    config: dict,
    readings: list,
    processes: list,
    warnings: list,
) -> dict:
    return {
        "status": result.status,
        "exit_code": result.exit_code,
        "unmeasurable": result.unmeasurable,
        "reasons": list(result.reasons),
        "cpu_percent": result.cpu_percent,
        "free_ram_gb": result.free_ram_gb,
        "min_free_ram_gb": config["min_free_ram_gb"],
        "max_cpu_percent": config["max_cpu_percent"],
        "cpu_metric": config["cpu_metric"],
        "samples": len(readings),
        "processes": processes,
        "warnings": list(warnings),
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }


def render_human_summary(payload: dict) -> str:
    if payload["unmeasurable"]:
        return (
            f"[{payload['status']}-UNMEASURABLE] cannot measure at least one metric by any "
            f"available method ({'; '.join(payload['reasons'])}) -- treated as WAIT, never "
            "PASS (see --json for detail)"
        )
    cpu = payload["cpu_percent"]
    ram = payload["free_ram_gb"]
    base = (
        f"[{payload['status']}] cpu={cpu:.1f}% (<{payload['max_cpu_percent']:.1f}%) "
        f"free_ram={ram:.2f}GB (>={payload['min_free_ram_gb']:.2f}GB) "
        f"samples={payload['samples']} metric={payload['cpu_metric']}"
    )
    if payload["reasons"]:
        base += " -- " + "; ".join(payload["reasons"])
    return base


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

# Exit codes (SEC-RESOURCEGATE-9.13.0-P3-002, Megumi AMD10-74 review Finding 6): 0/1/2 are
# reserved EXCLUSIVELY for actual gate decisions (see the module docstring's "Exit codes"
# table). A CLI usage error (bad `--samples`/`--interval`, or argparse's own parse failure)
# gets its OWN distinct code so an automated caller can never mistake a mis-invocation for a
# real WAIT/unmeasurable decision.
EXIT_PASS = 0
EXIT_WAIT_THRESHOLD = 1
EXIT_WAIT_UNMEASURABLE = 2
EXIT_USAGE_ERROR = 64  # sysexits.h EX_USAGE convention.


class _UsageErrorArgumentParser(argparse.ArgumentParser):
    """`argparse`'s own default usage-error exit code (2) collides with this module's
    documented WAIT-unmeasurable exit code (also 2) -- override `error()` so an argparse-level
    parse failure (e.g. `--samples=abc`) exits with the same distinct `EXIT_USAGE_ERROR` used
    for post-parse validation errors in `main()`, keeping 0/1/2 reserved for gate decisions."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE_ERROR, f"{self.prog}: error: {message}\n")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = _UsageErrorArgumentParser(
        prog="resource_gate.py",
        description=(
            "Preflight resource gate: PASS/WAIT before any heavy run. Never disableable; "
            "thresholds are configurable via protocol.config.yaml::safety.resource_gate."
        ),
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of the one-line human summary")
    parser.add_argument("--config", default=None, help="path to protocol.config.yaml (default: auto-discovered repo root)")
    parser.add_argument("--samples", type=int, default=3, help="number of spaced samples to take (minimum 3, default 3)")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between samples (default 1.0, minimum effectively 1.0 per spec)")
    return parser


def main(argv: Optional[list] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.samples > MAX_SAMPLES:
        print(
            f"error: --samples must be <= {MAX_SAMPLES} (got {args.samples})",
            file=sys.stderr,
        )
        return EXIT_USAGE_ERROR
    if args.samples < 3:
        print(
            f"error: --samples must be >= 3 (got {args.samples}) -- 3 samples in the same "
            "instant can all catch one idle moment and pass a genuinely loaded machine",
            file=sys.stderr,
        )
        return EXIT_USAGE_ERROR
    if (
        not is_finite_number(args.interval)
        or args.interval < 1.0
        or args.interval > MAX_SAMPLE_INTERVAL_S
    ):
        print(
            f"error: --interval must be a finite number between 1.0 and "
            f"{MAX_SAMPLE_INTERVAL_S} seconds (got {args.interval})",
            file=sys.stderr,
        )
        return EXIT_USAGE_ERROR

    config, warnings = load_resource_gate_settings(args.config)
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)

    cpu_sampler, ram_sampler = get_platform_samplers()
    readings = take_samples(cpu_sampler, ram_sampler, num_samples=args.samples, interval_s=args.interval)
    result = evaluate(readings, config["min_free_ram_gb"], config["max_cpu_percent"])
    # The process inventory is a WAIT diagnostic (on Windows a PowerShell spawn): a PASS never
    # pays for it. The `processes` field stays in the payload, empty.
    processes = list_relevant_processes() if result.status != "PASS" else []

    payload = build_payload(result, config, readings, processes, warnings)

    if args.json:
        print(json.dumps(payload))
    else:
        print(render_human_summary(payload))

    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
