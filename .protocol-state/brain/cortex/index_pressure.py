"""AMD10-147 Step 3 (ISS-INDEXPRESSURECTL-9.13.0-001): the index pressure controller, a pure window hook.

`PressureController` is a ``cortex.ingest.WindowHook`` (``Callable[[WindowInfo], Optional[WindowDecision]]``)
that reads machine headroom through an injected PROBE and, BETWEEN embed windows, steps through
normal -> downshift -> pause, plus a terminal critical stop. It does no I/O of its own: the probe, the clock and
the sleep are injected, so every behaviour is a function of a scripted sequence and is tested that way.

WHAT IT MEASURES: OTHERS' load. ``others = max(0, machine_cpu - own_cpu)`` where ``own_cpu`` is this process's own
CPU share (the probe computes it; an unreadable own share makes ``others`` the whole machine and says so). The
thresholds are the resource gate's own -- ``min_free_ram_gb`` (R) and ``max_cpu_percent`` (C) from
``load_resource_gate_settings`` -- passed in as ``settings``; this module defines no new configuration key and has
no way to switch itself off (CLAUDE.md rule 10e: the gate cannot be disabled, and neither can this).

LEVELS (hysteresis: two consecutive probes to ENTER a worse level, three to leave pause, five to leave downshift):

    normal      nothing.
    downshift   others >= 0.75 C  or  free RAM < 1.25 R     -> the next windows are half the size (never below
                the ingest floor) and each window is followed by a gap equal to the previous window's wall time
                (a 50 percent duty cycle), capped at DUTY_GAP_CAP_S. DISCLOSED: onnxruntime fixes its intra-op
                thread count at session creation and the UI's one shared Embedder is never rebuilt, so
                "downshift concurrency" is realised as DUTY CYCLE, not as a thread change.
    pause       others >= C  or  free RAM < 0.75 R          -> block in steps of at most MAX_STEP_S; nothing is
                held while paused (no transaction, no lock beyond the ones the caller already owns).
    critical    free RAM < 0.5 R on ANY probe (no hysteresis)   -> drop references, stop (reason "pressure").

R stays the resource gate's floor for STARTING a heavy run (that gate is not this module). A RUNNING index pauses
only below 0.75 R: USER ruling 2026-11-03, ISS-PRESSUREPAUSELOWRAM-9.13.0-P2-001 (AMD10-163). The three multiples
of R are the named constants below, in one place; leaving a pause needs the floor plus PAUSE_LEAVE_MARGIN_GB.
    unmeasurable   a probe that cannot be measured after the priming probe is treated as PAUSE (a gate that
                cannot measure is a WAIT, never a pass); past the ceiling the stop is "pressure_unmeasurable".

CEILINGS (USER ruling 2026-10-23, pinned constants, seconds, per EPISODE and per RUN): ui 600/2700, cli 300/900,
lifecycle 60/60, hook 60/60. At a ceiling the run stops (``IndexInterrupted``); flushed windows stay.

PHASES: "discover" PRIMES the probe (no sleep, no raise). Only "window" acts. Every other phase is ignored.

STOPS raise ``cortex.ingest.IndexInterrupted`` with a reason from a closed set: ``pressure``,
``pressure_unmeasurable``, ``cancelled`` (the owner asked during a pause or gap), ``lease_lost``. The
reason strings are fixed; no measured text or path is ever put in an exception.
"""
from __future__ import annotations

import math
import time
import types
from typing import Callable, Optional

from .ingest import MIN_DOWNSHIFT_BATCH_SIZE, IndexInterrupted, WindowDecision, WindowInfo

__all__ = [
    "PROBE_MIN_INTERVAL_S",
    "PROBE_GAP_RESET_S",
    "MAX_STEP_S",
    "DUTY_GAP_CAP_S",
    "ENTER_PROBES",
    "LEAVE_PROBES",
    "LEAVE_PROBES_DOWNSHIFT",
    "CEILINGS",
    "PAUSE_FLOOR_FACTOR",
    "DOWNSHIFT_CEILING_FACTOR",
    "CRITICAL_FACTOR",
    "PAUSE_LEAVE_MARGIN_GB",
    "PressureController",
]

# Multiples of R (the resource gate's min_free_ram_gb). USER ruling 2026-11-03 (ISS-PRESSUREPAUSELOWRAM-9.13.0-P2-001):
# a running index pauses below 0.75 R, downshifts below 1.25 R, and stops at once below 0.5 R. No consumer computes
# these itself: the controller publishes `pause_floor_gb` and the reasons.
PAUSE_FLOOR_FACTOR = 0.75
DOWNSHIFT_CEILING_FACTOR = 1.25
CRITICAL_FACTOR = 0.5
PAUSE_LEAVE_MARGIN_GB = 0.5  # free RAM must clear the pause floor by this much (three probes in a row) to leave pause

PROBE_MIN_INTERVAL_S = 1.0  # at most one probe per second, however often the hook is called
PROBE_GAP_RESET_S = 30.0  # a wall gap longer than this (sleep, hibernate) discards the reading and re-primes
MAX_STEP_S = 1.0  # no single sleep is longer than this, so a stop, a cancel or a heartbeat is never far away
DUTY_GAP_CAP_S = 10.0
ENTER_PROBES = 2
LEAVE_PROBES = 3
LEAVE_PROBES_DOWNSHIFT = 5

#: profile -> (seconds per pause episode, seconds paused per run)
CEILINGS = types.MappingProxyType(
    {
        "ui": (600.0, 2700.0),
        "cli": (300.0, 900.0),
        "lifecycle": (60.0, 60.0),
        "hook": (60.0, 60.0),
    }
)

_SEVERITY = {"normal": 0, "downshift": 1, "pause": 2}
_LOWER = {"pause": "downshift", "downshift": "normal"}


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class PressureController:
    """See the module docstring. One instance per index run (it carries run-scoped state)."""

    def __init__(
        self,
        probe,
        *,
        profile: str,
        settings,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        pulse: Optional[Callable[[], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
        lease_check: Optional[Callable[[], bool]] = None,
        on_state: Optional[Callable[[str], None]] = None,
        ceilings=None,
        payload_sink: Optional[Callable[[dict], None]] = None,
        on_critical: Optional[Callable[[], None]] = None,
    ) -> None:
        table = ceilings if ceilings is not None else CEILINGS
        if profile not in table:
            raise ValueError(f"unknown pressure profile {profile!r}")
        ram_gb = settings["min_free_ram_gb"]
        cpu_pct = settings["max_cpu_percent"]
        if not (_finite(ram_gb) and ram_gb > 0 and _finite(cpu_pct) and 0 < cpu_pct < 100):
            raise ValueError("pressure thresholds must come from validated resource-gate settings")
        self._probe = probe
        self._profile = profile
        self._ram_min = float(ram_gb)
        self._cpu_max = float(cpu_pct)
        self._pause_floor = PAUSE_FLOOR_FACTOR * self._ram_min
        self._downshift_ceiling = DOWNSHIFT_CEILING_FACTOR * self._ram_min
        self._critical_floor = CRITICAL_FACTOR * self._ram_min
        self._reasons: tuple = ()  # what holds the current level (see `_hold_reasons`); sticky while it calms
        self._clock = clock
        self._sleep = sleep
        self._pulse = pulse
        self._cancelled = cancelled
        self._lease_check = lease_check
        self._on_state = on_state
        self._payload_sink = payload_sink
        self._on_critical = on_critical
        self._episode_ceiling, self._run_ceiling = table[profile]
        self.level = "normal"
        self._unmeasurable = False
        self._primed = False
        self._reading = None  # the last VALID reading (None: none yet, or discarded by a gap reset)
        self._last_probe_at: Optional[float] = None
        self._last_lease_poll: Optional[float] = None
        self._last_return: Optional[float] = None
        self._up_streak = 0
        self._up_floor: Optional[str] = None
        self._down_streak = 0
        self._paused_total = 0.0
        self._shrunk_from: Optional[int] = None

    # ------------------------------------------------------------------ the hook

    def __call__(self, info: WindowInfo) -> Optional[WindowDecision]:
        phase = info.phase
        if phase == "discover":
            self._prime()
            return None
        if phase != "window":
            return None
        started = self._clock()
        window_wall = 0.0 if self._last_return is None else max(0.0, started - self._last_return)
        if not self._primed:
            self._prime()
        if self._reading is None:
            self._first_reading()
        else:
            self._probe_if_due()
        self._poll_lease()
        if self._effective_pause():
            self._pause_loop()
        decision = self._decide(info)
        if self.level == "downshift":
            self._gap(min(DUTY_GAP_CAP_S, window_wall))
        self._last_return = self._clock()
        return decision

    # ------------------------------------------------------------------ probing

    def _prime(self) -> None:
        try:
            self._probe.read()  # the first read of a held sampler only sets its baseline
        except Exception:  # noqa: BLE001 - the priming read is best effort by definition
            pass
        self._primed = True
        self._reading = None
        self._last_probe_at = self._clock()

    def _first_reading(self) -> None:
        settle = getattr(self._probe, "settle_s", PROBE_MIN_INTERVAL_S)
        if not _finite(settle) or settle < 0:
            settle = PROBE_MIN_INTERVAL_S
        wait = settle - (self._clock() - self._last_probe_at)
        if wait > 0:
            self._sleep_step(min(wait, MAX_STEP_S))
        self._probe_now()

    def _probe_if_due(self) -> None:
        elapsed = self._clock() - self._last_probe_at
        if elapsed < PROBE_MIN_INTERVAL_S:
            return
        if elapsed > PROBE_GAP_RESET_S:
            self._prime()  # the interval a sampler would now average spans a sleep: discard it, re-prime once
            return
        self._probe_now()

    def _probe_now(self) -> None:
        self._last_probe_at = self._clock()
        try:
            reading = self._probe.read()
        except Exception:  # noqa: BLE001 - a probe that fails is an unmeasurable reading, never a crash
            reading = None
        self._evaluate(reading)

    def _evaluate(self, reading) -> None:
        others = getattr(reading, "others_cpu", None)
        ram = getattr(reading, "free_ram_gb", None)
        usable = (
            reading is not None
            and bool(getattr(reading, "measurable", False))
            and _finite(others)
            and 0 <= others <= 100
            and _finite(ram)
            and ram >= 0
        )
        if not usable:
            if not self._unmeasurable:
                self._up_streak = self._down_streak = 0
                self._up_floor = None
            self._unmeasurable = True
            self._emit(None, "unmeasurable", ("unmeasurable",))
            return
        if self._unmeasurable:
            self._unmeasurable = False
            self._up_streak = self._down_streak = 0
            self._up_floor = None
        self._reading = reading
        if ram < self._critical_floor:
            self._reasons = ("memory",)
            self._emit(reading, "critical", self._reasons)
            if self._on_critical is not None:
                try:
                    self._on_critical()
                except Exception:  # noqa: BLE001 - dropping references is best effort
                    pass
            raise IndexInterrupted("pressure", "free memory is critically low")
        target = self._target(float(others), float(ram))
        self._step_level(target, float(others), float(ram))
        self._reasons = self._hold_reasons(float(others), float(ram))
        self._emit(reading, self.level, self._reasons)

    def _target(self, others: float, ram: float) -> str:
        if others >= self._cpu_max or ram < self._pause_floor:
            return "pause"
        if others >= 0.75 * self._cpu_max or ram < self._downshift_ceiling:
            return "downshift"
        return "normal"

    def _memory_holds(self, level: str, ram: float) -> bool:
        """True while free RAM has not cleared the line that keeps `level` (the same line `_may_leave` tests)."""
        if level == "pause":
            return ram < self._pause_floor + PAUSE_LEAVE_MARGIN_GB
        return ram < self._downshift_ceiling + 0.5

    def _cpu_holds(self, level: str, others: float) -> bool:
        if level == "pause":
            return others >= self._cpu_max - 10
        return others >= 0.75 * self._cpu_max - 10

    def _may_leave(self, level: str, others: float, ram: float) -> bool:
        return not self._memory_holds(level, ram) and not self._cpu_holds(level, others)

    def _hold_reasons(self, others: float, ram: float) -> tuple:
        """Why the controller is at its current level, computed from the SAME lines it uses to enter and leave it, so
        no consumer re-derives them. Empty at normal. While a level is calming (its leave streak has not completed)
        and neither line still holds, the reasons it was held for stay: the level has not changed yet."""
        if self.level == "normal":
            return ()
        held = []
        if self._memory_holds(self.level, ram):
            held.append("memory")
        if self._cpu_holds(self.level, others):
            held.append("cpu")
        return tuple(held) if held else self._reasons

    def _step_level(self, target: str, others: float, ram: float) -> None:
        current = self.level
        if _SEVERITY[target] > _SEVERITY[current]:
            self._down_streak = 0
            self._up_streak += 1
            if self._up_floor is None or _SEVERITY[target] < _SEVERITY[self._up_floor]:
                self._up_floor = target  # a mixed streak enters only the LESS severe level it showed
            if self._up_streak >= ENTER_PROBES:
                self.level = self._up_floor
                self._up_streak = 0
                self._up_floor = None
            return
        self._up_streak = 0
        self._up_floor = None
        if current != "normal" and self._may_leave(current, others, ram):
            self._down_streak += 1
            needed = LEAVE_PROBES if current == "pause" else LEAVE_PROBES_DOWNSHIFT
            if self._down_streak >= needed:
                self.level = _LOWER[current]
                self._down_streak = 0
        else:
            self._down_streak = 0

    # ------------------------------------------------------------------ acting

    def _effective_pause(self) -> bool:
        return self.level == "pause" or self._unmeasurable

    def _pause_loop(self) -> None:
        episode_start = self._clock()
        self._announce("paused")
        try:
            while self._effective_pause():
                if self._cancelled is not None and self._cancelled():
                    raise IndexInterrupted("cancelled")
                elapsed = self._clock() - episode_start
                if elapsed >= self._episode_ceiling or self._paused_total + elapsed >= self._run_ceiling:
                    raise IndexInterrupted(
                        "pressure_unmeasurable" if self._unmeasurable else "pressure",
                        "the pause ceiling was reached",
                    )
                remaining = min(self._episode_ceiling - elapsed, self._run_ceiling - self._paused_total - elapsed)
                self._sleep_step(max(0.0, min(MAX_STEP_S, remaining)))
                self._probe_if_due()
                self._poll_lease()
        finally:
            self._paused_total += max(0.0, self._clock() - episode_start)
        self._announce("normal")

    def _decide(self, info: WindowInfo) -> Optional[WindowDecision]:
        if self.level == "normal":
            if self._shrunk_from is not None:
                restore, self._shrunk_from = self._shrunk_from, None
                return WindowDecision(batch_size=restore)
            return None
        if self._shrunk_from is None:
            self._shrunk_from = int(info.batch_size)
        return WindowDecision(batch_size=max(MIN_DOWNSHIFT_BATCH_SIZE, self._shrunk_from // 2))

    def _gap(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 1e-9:
            if self._cancelled is not None and self._cancelled():
                raise IndexInterrupted("cancelled")
            step = min(MAX_STEP_S, remaining)
            self._sleep_step(step)
            remaining -= step

    def _sleep_step(self, seconds: float) -> None:
        if self._pulse is not None:
            self._pulse()
        self._sleep(seconds)

    def _poll_lease(self) -> None:
        if self._lease_check is None:
            return
        now = self._clock()
        if self._last_lease_poll is not None and now - self._last_lease_poll < PROBE_MIN_INTERVAL_S:
            return
        self._last_lease_poll = now
        try:
            holding = self._lease_check()
        except IndexInterrupted:
            raise
        except Exception:  # noqa: BLE001 - a check that cannot be answered is a lease that cannot be shown held
            holding = False
        if holding is False:
            raise IndexInterrupted("lease_lost", "the host capacity lease is no longer held")

    # ------------------------------------------------------------------ reporting

    def _announce(self, state: str) -> None:
        if self._on_state is not None:
            try:
                self._on_state(state)
            except Exception:  # noqa: BLE001 - status reporting must never stop a run
                pass

    @property
    def pause_floor_gb(self) -> float:
        """The free-RAM line this controller actually pauses at (0.75 R). Consumers show this; they never compute it."""
        return self._pause_floor

    def _emit(self, reading, level: str, reasons: tuple = ()) -> None:
        if self._payload_sink is None:
            return
        payload = {
            "pause_floor_gb": self._pause_floor,
            "reasons": list(reasons),
            "cpu_percent": getattr(reading, "others_cpu", None),
            "machine_cpu": getattr(reading, "machine_cpu", None),
            "own_cpu": getattr(reading, "own_cpu", None),
            "free_ram_gb": getattr(reading, "free_ram_gb", None),
            "max_cpu_percent": self._cpu_max,
            "min_free_ram_gb": self._ram_min,
            "level": level,
        }
        try:
            self._payload_sink(payload)
        except Exception:  # noqa: BLE001
            pass
