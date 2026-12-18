#!/usr/bin/env python3
"""AMD10-74 Part B (ISS-CORTEXINDEXNOTHROTTLE-9.13.0-001): bounded retry-then-fail-loudly
wrapper run BEFORE each of the three D83-mandatory session-lifecycle `cortex-medium` steps
(session-update, session-end, session-transfer).

USER ruling (registry rev 2, session_20260922_021859): on a resource-gate WAIT before a
lifecycle index, retry roughly every 30 seconds for up to roughly 10 minutes, then FAIL the
event loudly. The Cortex step stays `required: true` (D83 unchanged).

THIS GATE IS NEVER OVERRIDABLE (AMD10-123, ISS-CORTEXSKIPGATEBYPASS-9.13.0-001, Toji IMPL-002).
`DZP_ALLOW_CORTEX_SKIP` is the break-glass for a FAILED Cortex step on a genuinely
Cortex-unavailable install -- it does not apply to this step. The coordinator
(`.protocol-state/script_coordinator.py`) declares no `override_env` on `resource-gate-wait`
(its loader refuses one on any step another step `requires`), and `cortex-medium`/
`cortex-distill` declare `requires: [resource-gate-wait]`, so when this script fails they are
skipped, not launched. This script NEVER reads that variable and its exit code is unaffected
by it.

DEADLINE CONTRACT (ISS-GATEWAITDEADLINE-9.13.0-001, Toji CODE-001). `deadline_s` is measured on
the injected `clock_fn` from the moment `wait_for_pass()` starts:
  1. START: a check may start only while elapsed <= deadline_s (the boundary check is the last
     attempt); no check starts once elapsed > deadline_s, even after an overshooting sleep.
  2. SLEEP: every sleep is `min(retry_interval_s, remaining)`, so the wait never sleeps past the
     deadline -- a non-divisible interval (30 s into 100 s) ends with a 10 s sleep, and an
     interval longer than the deadline (900 s into 600 s) sleeps exactly the 600 s.
  3. SAMPLING: the default check is given the ABSOLUTE deadline (`deadline_at`). A check that
     could not take all of its required samples before the deadline (3 samples 1 s apart, each over
     its own CPU window, need `gate_check_needed_s()`: 3.5 s on Windows, 2.6 s on POSIX) is NOT
     STARTED -- no sampler call is made and the result is an unmeasurable WAIT --
     and `resource_gate.take_samples()` stops before any sample that could not start in time.
     Neither can produce a PASS on fewer samples than requested. The informational process
     listing is skipped past the deadline.
  4. COMPLETION: a PASS is accepted only if the check COMPLETED at elapsed <= deadline_s. A
     PASS that arrives later is REFUSED: `wait_for_pass()` returns `(False, payload, attempts)`
     with a WAIT payload whose reasons say so, and the exit code is 1 (deadline exceeded).
  5. BOUND: total wall time <= deadline_s plus one sample window (0.5 s on Windows, 0.2 s on
     POSIX), plus the informational process listing when one starts. Reasoning: a sample starts
     only if it can start before the deadline, so the one sample that runs past it is a single
     sampler call that is one CPU window long and spawns no process; once the deadline has
     passed the informational process listing (a PowerShell spawn on Windows, run on a WAIT
     only) is skipped, and a listing can only start while the deadline is still ahead, which
     means no sample crossed it -- the two overruns never add. The coordinator's outer kill
     timer is deadline_s + 60 s, which therefore always leaves the deadline outcome (and its
     report) to this script. (Derived from the code, not measured.)
  6. CLOCK AND ATTEMPT CAP: elapsed time is taken from the FURTHEST time the clock has shown, so
     a clock that jumps backward cannot extend the wait, and `wait_for_pass()` stops after
     `ceil(deadline_s / retry_interval_s) + 2` attempts (the most a correct clock can ever
     produce) so a stalled clock cannot loop forever; that stop is a deadline outcome.
The last sleep is deliberately clamped to the remaining time even though, with a real clock, the
boundary check it leads to can no longer complete in time: the clamp is what guarantees the wait
never sleeps past the deadline, and the idle tail is the price of that guarantee.
Invalid `retry_interval_s` / `deadline_s` (NaN, +/- infinity, <= 0, bool, or a `deadline_s`
above MAX_RETRY_DEADLINE_S = 3600 s in config and CLI) are rejected: `ValueError` in
`wait_for_pass()` (which does not apply the 3600 s cap, so a caller may run a longer bounded
wait), a safe-default fallback with a warning in config, a usage error in the CLI -- never a
loop without a bound.

Reuses `scripts/resource_gate.py`'s tested sampling/evaluation primitives via a plain
same-directory `import resource_gate as rg` (both files live in `scripts/`, so this is an
ordinary import, unlike the cross-directory spec-from-path shim needed from
`.protocol-state/brain/`).

Exit codes:
    0   PASS            -- the resource gate passed within the retry window
    1   DEADLINE EXCEEDED -- the gate never passed before the deadline (including a PASS
                             that arrived after it); the caller (script_coordinator.py)
                             treats this as a required-step failure that no override
                             suppresses
    64  USAGE ERROR      -- bad CLI arguments (sysexits.h EX_USAGE convention, matching
                             resource_gate.py's own convention)
    70  INTERNAL ERROR   -- an unexpected exception while checking (sysexits.h EX_SOFTWARE);
                             fail-closed like every non-zero code, but distinct from 1 so a
                             crash is never reported as "the machine was busy". Callers found
                             (the coordinator's required step, the admission module) treat any
                             non-zero as failure; none depends on the value 1.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Callable, Optional

# Ordinary same-directory import -- this file and resource_gate.py both live in scripts/.
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))
import resource_gate as rg  # noqa: E402

DEFAULT_RETRY_INTERVAL_S = 30.0
DEFAULT_DEADLINE_S = 600.0
# Shared maximum lifecycle deadline (Gojo decision 2026-10-06): the largest `deadline_s` the config
# validator and the `--deadline-s` flag accept. The coordinator's outer kill timer mirrors this
# value; a test there pins that the two agree.
MAX_RETRY_DEADLINE_S = 3600
# SEC-GATEHARDEN-9.13.0-P3-008: floors for the two configured lifecycle settings. A deadline below
# about 2 s can never PASS (no check can fit 3 samples 1 s apart), so the floor is 5 s; an interval
# below 1 s is back-to-back sampling for the whole deadline. The coordinator's resolver mirrors the
# deadline floor (MIN_LIFECYCLE_RETRY_DEADLINE_S); a test there pins that the two agree. These bound
# the CONFIG only: wait_for_pass() and the CLI keep accepting any finite positive value.
MIN_RETRY_INTERVAL_S = 1
MIN_RETRY_DEADLINE_S = 5


# ---------------------------------------------------------------------------
# Reason sanitization (SEC-UNIFIED-002 P2 precedent: log-injection prevention).
# Copy of cortex_trigger.py::_sanitize_reason -- kept as a literal duplicate
# (not a cross-directory import) for the same self-sufficiency reasoning as
# cortex_resource_throttle.py's own module docstring.
# ---------------------------------------------------------------------------


def _sanitize_reason(reason: str) -> str:
    """Strip log-injection characters; enforce max 256-char length."""
    reason = reason.replace("\n", " ").replace("\r", " ").replace("\x00", "")
    return reason[:256]


# ---------------------------------------------------------------------------
# Config: validate_retry_config / load_retry_settings
# ---------------------------------------------------------------------------


def _default_retry_settings() -> dict:
    return {
        "lifecycle_retry_interval_s": DEFAULT_RETRY_INTERVAL_S,
        "lifecycle_retry_deadline_s": DEFAULT_DEADLINE_S,
    }


def validate_retry_config(raw) -> tuple:
    """Validate the `lifecycle_retry_interval_s` / `lifecycle_retry_deadline_s` keys of a
    `safety.resource_gate` mapping. Same fail-safe-to-default, loud-per-field-warning
    posture as `resource_gate.py::validate_resource_gate_config`.

    Returns `(effective_config, warnings)`. A missing section (`raw is None`) is NOT an
    error -- defaults, no warnings. A non-mapping `raw` rejects the whole thing (both keys
    fall back) with one warning. Otherwise each key is validated independently: numeric
    (not bool -- `bool` is an `int` subclass in Python), at or above its floor
    (`MIN_RETRY_INTERVAL_S` / `MIN_RETRY_DEADLINE_S`, SEC-GATEHARDEN-9.13.0-P3-008), else that
    field alone falls back to its own default with its own warning. "Numeric" is the shared
    finite-number contract `resource_gate.is_finite_number` (NaN and +/- infinity rejected,
    ISS-GATENONFINITE-9.13.0-001).
    """
    warnings: list = []
    effective = _default_retry_settings()

    if raw is None:
        return effective, warnings

    if not isinstance(raw, dict):
        warnings.append(
            f"safety.resource_gate lifecycle retry settings are not a mapping ({raw!r}); "
            f"using safe defaults {effective!r}"
        )
        return effective, warnings

    if "lifecycle_retry_interval_s" in raw:
        val = raw["lifecycle_retry_interval_s"]
        if not rg.is_finite_number(val) or val < MIN_RETRY_INTERVAL_S:
            warnings.append(
                f"safety.resource_gate.lifecycle_retry_interval_s={val!r} is invalid "
                f"(must be a finite number no less than {MIN_RETRY_INTERVAL_S}); "
                f"using default {DEFAULT_RETRY_INTERVAL_S}"
            )
        else:
            effective["lifecycle_retry_interval_s"] = float(val)

    if "lifecycle_retry_deadline_s" in raw:
        val = raw["lifecycle_retry_deadline_s"]
        if (
            not rg.is_finite_number(val)
            or val < MIN_RETRY_DEADLINE_S
            or val > MAX_RETRY_DEADLINE_S
        ):
            warnings.append(
                f"safety.resource_gate.lifecycle_retry_deadline_s={val!r} is invalid "
                f"(must be a finite number no less than {MIN_RETRY_DEADLINE_S} and no greater "
                f"than {MAX_RETRY_DEADLINE_S}); using default {DEFAULT_DEADLINE_S}"
            )
        else:
            effective["lifecycle_retry_deadline_s"] = float(val)

    return effective, warnings


def load_retry_settings(config_path: Optional[str] = None) -> tuple:
    """Read `protocol.config.yaml::safety.resource_gate`'s two lifecycle-retry keys and
    return the validated settings. Fail-soft identically to
    `resource_gate.py::load_resource_gate_settings`."""
    if config_path is None:
        config_path = str(Path(rg._find_repo_root()) / "protocol.config.yaml")

    try:
        import yaml  # local import: keep importable even if PyYAML is briefly absent
    except ImportError as exc:  # pragma: no cover - exercised only in a broken environment
        return _default_retry_settings(), [
            f"could not import PyYAML ({exc}); using safe defaults {_default_retry_settings()!r}"
        ]

    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except OSError:
        return _default_retry_settings(), []
    except Exception as exc:
        return _default_retry_settings(), [
            f"could not parse {config_path!r} ({exc}); using safe defaults "
            f"{_default_retry_settings()!r}"
        ]

    safety = data.get("safety") if isinstance(data, dict) else None
    raw_gate = safety.get("resource_gate") if isinstance(safety, dict) else None
    return validate_retry_config(raw_gate)


# ---------------------------------------------------------------------------
# Gate check + bounded retry loop
# ---------------------------------------------------------------------------


def gate_check_needed_s() -> float:
    """The wall time one three-sample gate check needs on this platform: the gaps between the samples plus the
    CPU window of every sample. ISS-RESOURCEGATEDOCS-9.13.0-001: this used to count the gaps alone (2 s), which let a
    check start with 2.5 s left on Windows and then run 1 s past its deadline. 3.5 s on Windows, 2.6 s on POSIX."""
    return (
        (rg.DEFAULT_NUM_SAMPLES - 1) * rg.DEFAULT_SAMPLE_INTERVAL_S
        + rg.DEFAULT_NUM_SAMPLES * rg.cpu_sample_window_s()
    )


def run_gate_once(
    gate_config: dict,
    *,
    deadline_at: Optional[float] = None,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict:
    """One resource-gate check, delegating to resource_gate.py's tested primitives.

    `deadline_at` / `clock_fn` (additive keyword-only, ISS-GATEWAITDEADLINE-9.13.0-001): when a
    deadline is given, a check that cannot take all its samples before it is not started, sampling
    stops before a sample that could not start in time (an unmeasurable WAIT, never a PASS) and the
    informational process listing is skipped once the deadline has passed. Called without them
    it behaves exactly as before.
    """
    cpu_sampler, ram_sampler = rg.get_platform_samplers()
    needed_s = gate_check_needed_s()
    not_started = False
    if deadline_at is not None and clock_fn() + needed_s > deadline_at:
        not_started = True
        # SEC-GATEHARDEN-9.13.0-P3-006: this check cannot take all of its samples before the
        # deadline, so it is not started at all (no sampler call). Unmeasurable WAIT, never PASS.
        readings = [
            rg.SampleReading(cpu_percent=None, free_ram_gb=None)
            for _ in range(rg.DEFAULT_NUM_SAMPLES)
        ]
    elif deadline_at is None:
        readings = rg.take_samples(cpu_sampler, ram_sampler)
    else:
        readings = rg.take_samples(
            cpu_sampler, ram_sampler, deadline_at=deadline_at, clock_fn=clock_fn
        )
    result = rg.evaluate(readings, gate_config["min_free_ram_gb"], gate_config["max_cpu_percent"])
    if result.status == "PASS" or (deadline_at is not None and clock_fn() >= deadline_at):
        # A PASS never pays for the informational process listing (AMD10-102c1: on Windows it is a
        # PowerShell spawn and a WAIT diagnostic only); past the deadline it is skipped as before.
        processes: list = []
    else:
        processes = rg.list_relevant_processes()
    payload = rg.build_payload(result, gate_config, readings, processes, [])
    if not_started:
        # ISS-ADMISSIONLASTSAMPLE-9.13.0-001: label the empty attempt so a caller never mistakes it for a
        # machine that could not be measured. Still WAIT (unmeasurable); never a PASS.
        payload["deadline_truncated"] = True
        payload["reasons"] = list(payload.get("reasons") or []) + [
            "no samples were taken: the deadline left no room for a full check (not a measurement failure)"
        ]
    return payload


def _late_pass_refused(payload: dict, elapsed: float, deadline_s: float) -> dict:
    """The payload returned when a PASS completed after the deadline: a WAIT that says why
    (the original PASS evidence is kept under `refused_late_pass`)."""
    refused = dict(payload)
    refused["status"] = "WAIT"
    refused["exit_code"] = 1
    refused["refused_late_pass"] = {
        "original_status": payload.get("status"),
        "elapsed_s": elapsed,
        "deadline_s": deadline_s,
    }
    refused["reasons"] = list(payload.get("reasons") or []) + [
        f"PASS completed at {elapsed:.1f}s, after the {deadline_s:.1f}s deadline -- refused "
        "(a PASS after the deadline is never admitted)"
    ]
    return refused


def wait_for_pass(
    gate_config: dict,
    *,
    retry_interval_s: float,
    deadline_s: float,
    check_fn: Optional[Callable[[], dict]] = None,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    log_fn: Optional[Callable[[str], None]] = None,
) -> tuple:
    """Retry the resource gate until it PASSes or `deadline_s` elapses, under the module
    docstring's DEADLINE CONTRACT: checks start only while elapsed <= deadline; every sleep is
    clamped to the remaining time; a PASS that completes after the deadline is refused.
    Never sleeps after a PASS. Returns `(passed, last_payload, attempts)`.

    Raises `ValueError` for a `retry_interval_s` / `deadline_s` that is not a finite positive
    number (NaN, +/- infinity, <= 0, bool): the bound this function promises cannot hold
    without them. Signature is unchanged; `run_gate_once` is additionally handed the absolute
    deadline and `clock_fn` when no `check_fn` is injected.
    """
    for name, value in (("retry_interval_s", retry_interval_s), ("deadline_s", deadline_s)):
        if not rg.is_finite_number(value) or value <= 0:
            raise ValueError(f"{name}={value!r} must be a finite number > 0")

    if log_fn is None:
        log_fn = lambda msg: print(msg, file=sys.stderr)  # noqa: E731

    start = clock_fn()
    if check_fn is None:
        # `start` is bound before the first call; the lambda resolves it at call time.
        check_fn = lambda: run_gate_once(  # noqa: E731
            gate_config, deadline_at=start + deadline_s, clock_fn=clock_fn
        )

    # Contract item 6: elapsed time uses the FURTHEST time the clock has shown (a backward jump
    # cannot extend the wait), and the attempt count is capped at what a correct clock can
    # produce (a stalled clock cannot loop forever).
    furthest = start

    def _now() -> float:
        nonlocal furthest
        furthest = max(furthest, clock_fn())
        return furthest

    ratio = deadline_s / retry_interval_s
    max_attempts = (math.ceil(ratio) if math.isfinite(ratio) and ratio < 10**9 else 10**9) + 2

    attempts = 0
    payload: dict = {}
    while True:
        if attempts and _now() - start > deadline_s:
            # A sleep overshot the deadline: no check may START after it (contract item 1).
            return False, payload, attempts
        if attempts >= max_attempts:
            capped = dict(payload)
            capped["status"] = "WAIT"
            capped["exit_code"] = 1
            capped["reasons"] = list(payload.get("reasons") or []) + [
                f"stopped after {attempts} attempts (the most a correct clock allows for a "
                f"{deadline_s:g}s deadline at a {retry_interval_s:g}s interval) -- the clock "
                "did not advance as expected"
            ]
            return False, capped, attempts
        attempts += 1
        payload = check_fn()
        elapsed = _now() - start
        if payload.get("status") == "PASS":
            if elapsed <= deadline_s:
                return True, payload, attempts
            return False, _late_pass_refused(payload, elapsed, deadline_s), attempts

        if elapsed >= deadline_s:
            return False, payload, attempts

        remaining = deadline_s - elapsed
        sleep_s = min(retry_interval_s, remaining)
        try:
            summary = rg.render_human_summary(payload)
        except Exception:
            summary = str(payload)
        log_fn(
            f"[resource-gate-wait] attempt {attempts}: {summary} "
            f"(elapsed {elapsed:.0f}s / deadline {deadline_s:.0f}s -- retrying in "
            f"{sleep_s:.0f}s)"
        )
        sleep_fn(sleep_s)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

EXIT_PASS = 0
EXIT_DEADLINE_EXCEEDED = 1
EXIT_USAGE_ERROR = 64  # sysexits.h EX_USAGE convention, matching resource_gate.py.
EXIT_INTERNAL_ERROR = 70  # sysexits.h EX_SOFTWARE: an unexpected crash, never "deadline exceeded".


class _UsageErrorArgumentParser(argparse.ArgumentParser):
    """An argparse-level parse failure (e.g. `--retry-interval-s=abc`) exits with the same
    `EXIT_USAGE_ERROR` used for post-parse validation errors in `main()`, so 0/1 stay
    reserved for real gate-wait outcomes -- mirrors resource_gate.py's own
    `_UsageErrorArgumentParser`."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE_ERROR, f"{self.prog}: error: {message}\n")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = _UsageErrorArgumentParser(
        prog="resource_gate_wait.py",
        description=(
            "Bounded retry-then-fail-loudly wrapper around resource_gate.py: retries "
            "roughly every 30s for up to roughly 10 minutes, then fails loudly. Run "
            "before a session-lifecycle Cortex index step."
        ),
    )
    parser.add_argument(
        "--reason",
        default="unspecified",
        help="informational only -- which lifecycle event is waiting (e.g. session-update)",
    )
    parser.add_argument(
        "--retry-interval-s", type=float, default=None,
        help=f"seconds between retries (default: config value, or {DEFAULT_RETRY_INTERVAL_S})",
    )
    parser.add_argument(
        "--deadline-s", type=float, default=None,
        help=f"total seconds to retry before failing (default: config value, or {DEFAULT_DEADLINE_S})",
    )
    parser.add_argument("--config", default=None, help="path to protocol.config.yaml (default: auto-discovered repo root)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON instead of the human summary")
    return parser


def main(argv: Optional[list] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.retry_interval_s is not None and (
        not rg.is_finite_number(args.retry_interval_s) or args.retry_interval_s <= 0
    ):
        print(
            f"error: --retry-interval-s must be a finite number > 0 (got {args.retry_interval_s})",
            file=sys.stderr,
        )
        return EXIT_USAGE_ERROR
    if args.deadline_s is not None and (
        not rg.is_finite_number(args.deadline_s)
        or args.deadline_s <= 0
        or args.deadline_s > MAX_RETRY_DEADLINE_S
    ):
        print(
            f"error: --deadline-s must be a finite number > 0 and <= {MAX_RETRY_DEADLINE_S} "
            f"(got {args.deadline_s})",
            file=sys.stderr,
        )
        return EXIT_USAGE_ERROR

    reason = _sanitize_reason(args.reason)

    retry_settings, retry_warnings = load_retry_settings(args.config)
    for warning in retry_warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    retry_interval_s = args.retry_interval_s if args.retry_interval_s is not None else retry_settings["lifecycle_retry_interval_s"]
    deadline_s = args.deadline_s if args.deadline_s is not None else retry_settings["lifecycle_retry_deadline_s"]

    gate_config, gate_warnings = rg.load_resource_gate_settings(args.config)
    for warning in gate_warnings:
        print(f"WARNING: {warning}", file=sys.stderr)

    try:
        passed, payload, attempts = wait_for_pass(
            gate_config, retry_interval_s=retry_interval_s, deadline_s=deadline_s
        )
    except Exception as exc:  # noqa: BLE001 - any crash must fail closed AND say it was a crash
        print(
            f"[resource-gate-wait] INTERNAL ERROR while checking the gate "
            f"({type(exc).__name__}: {exc}) -- fail-closed, this is NOT a deadline outcome "
            f"-- reason={reason}",
            file=sys.stderr,
        )
        return EXIT_INTERNAL_ERROR

    if args.json:
        print(json.dumps({"status": payload.get("status"), "attempts": attempts, "gate": payload}))
    elif passed:
        print(f"[resource-gate-wait] PASS after {attempts} attempt(s) -- reason={reason}")
    else:
        late = payload.get("refused_late_pass")
        if late:
            print(
                f"[resource-gate-wait] the last check PASSED at {late.get('elapsed_s', 0):.0f}s, "
                f"after the deadline ({late.get('deadline_s', deadline_s):.0f}s) -- refused; a "
                "PASS after the deadline is never admitted.",
                file=sys.stderr,
            )
        print(
            f"[resource-gate-wait] DEADLINE EXCEEDED after {attempts} attempt(s), "
            f"~{deadline_s:.0f}s -- reason={reason}. This gate is never overridable: "
            "DZP_ALLOW_CORTEX_SKIP does not apply to a failed resource admission, and the "
            "dependent Cortex steps are not launched (they require this gate). The Cortex "
            "step remains required: true (D83 unchanged). Fix the cause (a busy machine) "
            "and re-run.",
            file=sys.stderr,
        )

    return EXIT_PASS if passed else EXIT_DEADLINE_EXCEEDED


if __name__ == "__main__":
    sys.exit(main())
