"""AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the ONE governed indexing admission boundary.

Toji's 2026-09-30 resource-awareness audit found that the index entry points did not share
admission or thread-budget enforcement: the CLI capped threads but never waited for headroom,
both SessionEnd hooks and ``cortex_trigger`` launched ``brain.py index`` directly, and the Cortex
UI built its Embedder uncapped and called ingestion directly. Several setup failures logged
"proceeding UNTHROTTLED". This module is the single place that decides whether an index RUN may
start, and with what thread budget.

SHAPE
    ``admit_index_run(profile)`` first takes the HOST CAPACITY LEASE (``cortex.index_lease``, AMD10-147: two fixed
    classes, ``bulk`` for ui and cli, ``light`` for lifecycle and hook, capacity one each, per OS user), THEN
    measures the machine with the project's own resource gate
    (``scripts/resource_gate.py`` through ``scripts/resource_gate_wait.py::wait_for_pass`` -- reused,
    never forked), then returns an :class:`IndexGrant` or raises :class:`IndexAdmissionRefused`
    (exit code 75, EX_TEMPFAIL). There is no return value that means "proceed without a grant".
    Callers: the CLI ``index`` command (which the hooks and ``cortex_trigger`` launch, so they are
    covered by construction) and the Cortex UI ``/indexing/rebuild`` route. ``cortex.ingest.index``
    carries a tripwire (:func:`require_grant`) so a future third entry point cannot start work
    without a grant either.

    THE LEASE (AMD10-147, ISS-CAPACITYLEASE-9.13.0-001). The lease is taken BEFORE the gate measures and is
    released on ANY refusal, so a refused run never keeps capacity and a run with no capacity never spends a
    measurement. A grant that is issued carries ``lease_id`` and ``lease_class`` and OWNS its lease until
    :func:`release_grant` (idempotent, by nonce; three callers: the UI job's ``finally``, the route's unused-grant
    ``finally``, the cancelled-before-start callback, plus an exit-stack callback in the CLI). A grant nobody
    consumes (:func:`consume_grant`) frees itself at ``GRANT_TTL_S`` (the lease's unconsumed-grant watchdog), and a
    consume after that returns False: the caller must treat False as a refusal and start nothing. The handle
    registry (``_LEASES``) is separate from ``_ISSUED`` and is NEVER pruned by age (a rebuild job can outlive 2 x
    ``GRANT_TTL_S``); only a release removes an entry. Refusal codes: ``LEASE_BUSY``, ``LEASE_TIMEOUT`` (a
    lifecycle run reports ``LEASE_BUSY`` after its wait, ruling 2026-10-23), ``LEASE_UNAVAILABLE``,
    ``GRANT_LEASE_LOST`` (tripwire), all exit 75, all with fixed wording that carries no path or pid.

PROFILES choose only HOW LONG to wait, never WHETHER to measure: every profile performs at least
one full resource-gate measurement (three spaced samples, worst case governs). A profile can make
admission shorter-lived; none can weaken it.

STATIC THREAD BUDGET (USER ruling 2026-10-06): the budget is the SAME static cap the CLI index has
used since AMD10-74 -- ``safety.resource_gate.cortex_thread_cap`` or ``max(1, cpu_count // 4)`` --
read through ``scripts/cortex_resource_throttle.py::effective_thread_cap`` (it never samples load).
onnxruntime fixes the intra-op thread count at session creation, so the Cortex UI's ONE shared
Embedder session is built with that cap and the ``ui`` grant reports the cap the session actually
has (``cap_source == "session"``), never a fresh recompute that a config edit could desynchronise.

WHAT THE TRIPWIRE DOES AND DOES NOT DO: it stops OMISSION (an entry point that never asked for a
grant) and ACCIDENTAL forgery (a hand-built :class:`IndexGrant` whose nonce this process never
issued). It does NOT stop a hostile in-process caller, who can call :func:`admit_index_run`
themselves, and it is not a cross-process lease (``ISS-CAPACITYLEASE-9.13.0-001``).

NO TEST SEAM, NO ENVIRONMENT READ (AMD10-122 phase 1, Megumi-facing): this module reads NO
environment variable at all. HONEST SCOPE OF THAT STATEMENT (AMD10-147, Megumi Item 8): the lease ROOT is
resolved by ``cortex.paths.host_lease_root()``, the one place ``DZP_CORTEX_LEASE_DIR`` is read (absolute path,
validated like the default, visible on the grant as ``LEASE_ROOT_OVERRIDDEN``); this file never reads it, and
``index_lease`` reads none. The pin below still checks this file for reads. The only way to substitute a gate reading is the ``check_fn`` argument
of :func:`admit_index_run` (a function argument, not ambient state), and the tests of OTHER code that
must run an index without paying for a real 3-sample measurement replace the gate script's
``run_gate_once`` function from the outside (``tests/brain/_dzp_gate_stub/sitecustomize.py``, which lives
in the test tree and is not shipped). A source-pin test (``test_index_admission.py``) fails if this
file ever gains an environment read, and a behaviour test proves that a WAIT stays a refusal under
every override variable this project defines plus the retired seam variable name.

No new ``DZP_ALLOW_*`` override exists. ``DZP_ALLOW_CORTEX_SKIP`` is never read here.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import math
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from . import index_lease
from .errors import CortexError, PytestLeaseIsolationError

__all__ = [
    "PROFILES",
    "REFUSAL_EXIT_CODE",
    "REFUSAL_LINE_PREFIX",
    "LIFECYCLE_WAIT_S",
    "LIFECYCLE_RETRY_S",
    "LIFECYCLE_ASSUMED_MEASUREMENT_WALL_S",
    "GRANT_TTL_S",
    "GATE_MEASURE_FLOOR_S",
    "IndexGrant",
    "IndexAdmissionRefused",
    "CapDecision",
    "admit_index_run",
    "apply_to_process",
    "static_thread_cap",
    "require_grant",
    "release_grant",
    "consume_grant",
    "lease_alive",
    "new_pressure_controller",
    "format_refusal_line",
    "parse_refusal_line",
]

PROFILES = ("cli", "lifecycle", "hook", "ui")

#: sysexits.h EX_TEMPFAIL: "try again later". Distinct from every other Cortex exit code in use.
REFUSAL_EXIT_CODE = 75

#: One machine-readable stderr line per refusal; ``cortex_trigger`` parses it (R6).
REFUSAL_LINE_PREFIX = "[CORTEX:index-admission] REFUSED "

# R1 (Maki AMD10-122 review): the lifecycle profile's wait. The coordinator's cortex-medium
# ceiling is 600 s (script_dependencies.yaml, D95), and the trigger applies NO timeout to its
# child by design; a measured gate takes about 8 s under load. Wait 40 s at 10 s retries: three
# looks, worst case about deadline plus one measurement. The invariant a test pins: worst case
# (deadline + the assumed measurement wall below) is at most 10 percent of the 600 s ceiling.
LIFECYCLE_WAIT_S = 40.0
LIFECYCLE_RETRY_S = 10.0
LIFECYCLE_ASSUMED_MEASUREMENT_WALL_S = 20.0  # Maki M-B: if a loaded wall exceeds this, the value is wrong

#: Freshness tripwire (ingest refuses a grant older than this: a queued job must admit at JOB START, never at
#: submission) AND the unconsumed-grant watchdog of the lease: a grant nobody consumes frees its lease at this age.
GRANT_TTL_S = 300.0

#: A waiting profile shares ONE deadline between the lease wait and the gate, but the gate always gets at least
#: this long after the lease (one Windows measurement is about 3.5 s; 6 s leaves a loaded machine room), so a lease
#: won at second 38 of 40 refuses on the gate's own verdict, never on a deadline the gate could not have met. Worst
#: case 40 + 6 s, inside the pinned 40 + 20 s assumed wall of the 600 s coordinator ceiling.
GATE_MEASURE_FLOOR_S = 6.0

#: Profiles that take exactly ONE measurement and never wait. They do NOT go through
#: ``wait_for_pass``: its deadline contract (AMD10-125) requires a finite deadline > 0 and refuses a
#: PASS that completes after it, which a single multi-second measurement always would.
_SINGLE_MEASUREMENT_PROFILES = ("hook", "ui")

_THROTTLE_MODULE_NAME = "dzp_cortex_resource_throttle_module"  # same name brain.py/cortex_trigger.py register
_GATE_WAIT_MODULE_NAME = "dzp_resource_gate_wait_module"
_ENV_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexGrant:
    profile: str
    thread_cap: int
    cap_source: str  # "throttle" (config key or default formula) | "session" | "fallback_formula"
    priority: str  # "pending" | "below_normal_process" | "not_lowered" | "not_applicable_in_process"
    env_applied: bool
    deadline_s: float
    waited_s: float
    attempts: int
    gate: dict
    reason_codes: tuple
    warnings: tuple
    issued_at: float  # time.monotonic()
    nonce: str
    ttl_s: float = GRANT_TTL_S
    lease_id: str = ""  # the host capacity lease this grant owns ("" for a hand-built grant in a test)
    lease_class: str = ""  # "bulk" | "light"


class IndexAdmissionRefused(CortexError):
    """Admission could not be established. Exit code 75 (EX_TEMPFAIL)."""

    exit_code = REFUSAL_EXIT_CODE

    def __init__(self, reason_codes, detail: str, payload: Optional[dict] = None):
        self.reason_codes = tuple(reason_codes)
        self.detail = detail
        self.payload = dict(payload) if payload else None
        super().__init__(detail)


class CapDecision(NamedTuple):
    cap: int
    source: str
    warnings: tuple
    codes: tuple


# ---------------------------------------------------------------------------
# Grant registry (stops omission and accidental forgery, not a hostile in-process caller)
# ---------------------------------------------------------------------------

_ISSUED: dict = {}  # nonce -> (thread_cap, issued_at monotonic)
_ISSUED_LOCK = threading.Lock()

# SEC-LEASEHANDLEPRUNE-9.13.0-P2-001 (Megumi Item 1): the lease HANDLES live in their own registry, pruned only of
# RELEASED entries and never by age. `_ISSUED` keeps its tripwire meaning and its age prune; if the handle lived there,
# the next admission anywhere in the process would drop a running rebuild job's entry after 2 x GRANT_TTL_S, the job's
# `release_grant` would find nothing, and the handle's heartbeat would keep the lease alive until the process exits.
_LEASES: dict = {}  # nonce -> index_lease.LeaseHandle
_LEASES_LOCK = threading.Lock()


def _register(grant: IndexGrant, lease=None) -> None:
    now = time.monotonic()
    with _ISSUED_LOCK:
        for nonce, (_cap, at) in list(_ISSUED.items()):
            if now - at > 2 * GRANT_TTL_S:
                del _ISSUED[nonce]
        _ISSUED[grant.nonce] = (grant.thread_cap, grant.issued_at)
    if lease is not None:
        with _LEASES_LOCK:
            for nonce, handle in list(_LEASES.items()):
                if handle.released and nonce != grant.nonce:
                    del _LEASES[nonce]  # only a RELEASED handle is ever dropped here, never a live one
            _LEASES[grant.nonce] = lease


def _lease_of(grant):
    nonce = getattr(grant, "nonce", None)
    if not isinstance(nonce, str):
        return None
    with _LEASES_LOCK:
        return _LEASES.get(nonce)


def _is_registered(grant: IndexGrant) -> bool:
    with _ISSUED_LOCK:
        rec = _ISSUED.get(grant.nonce)
    return rec is not None and rec[0] == grant.thread_cap and rec[1] == grant.issued_at


# ---------------------------------------------------------------------------
# Module loading (scripts/ lives outside the brain tree; same shim pattern as brain.py)
# ---------------------------------------------------------------------------


def _install_root() -> Path:
    # cortex/ -> brain/ -> .protocol-state/ -> install root (same as brain.py's ROOT.parent.parent)
    return Path(__file__).resolve().parents[3]


def _load_script_module(name: str, filename: str):
    path = _install_root() / "scripts" / filename
    # SEC-INDEXADMISSION-9.13.0-P3-009: reuse a registered module ONLY when it IS this install's script (the same
    # identity rule brain.py applies to the throttle, ISS-THROTTLEMODULEIDENTITY-9.13.0-001). Any other module under
    # that name (another install, a test double, a stale reload) is replaced by a fresh execution of the real file.
    existing = sys.modules.get(name)
    if existing is not None:
        try:
            if Path(existing.__file__).resolve() == path.resolve():
                return existing
        except Exception:  # noqa: BLE001 - a module with no usable __file__ is simply not reused
            pass
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _load_throttle():
    return _load_script_module(_THROTTLE_MODULE_NAME, "cortex_resource_throttle.py")


def _load_gate_wait():
    return _load_script_module(_GATE_WAIT_MODULE_NAME, "resource_gate_wait.py")


# ---------------------------------------------------------------------------
# Static thread cap
# ---------------------------------------------------------------------------


def _formula_cap() -> int:
    return max(1, (os.cpu_count() or 1) // 4)


def static_thread_cap() -> CapDecision:
    """The one static thread budget: ``effective_thread_cap()``, else the same one-line formula.

    There is never a path with no cap. A bad configured value, an unloadable throttle module and a
    raising cap function are all reported (codes + warnings) and never raised.
    """
    try:
        throttle = _load_throttle()
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        return CapDecision(
            _formula_cap(),
            "fallback_formula",
            (f"cortex_resource_throttle unavailable ({type(exc).__name__}); using max(1, cpu_count // 4)",),
            ("CAP_FALLBACK_FORMULA",),
        )
    try:
        cap, warnings = throttle.effective_thread_cap()
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ValueError(f"invalid cap {cap!r}")
    except Exception as exc:  # noqa: BLE001
        return CapDecision(
            _formula_cap(),
            "fallback_formula",
            (f"effective_thread_cap failed ({type(exc).__name__}); using max(1, cpu_count // 4)",),
            ("CAP_FALLBACK_FORMULA",),
        )
    codes = ("CAP_CONFIG_INVALID_DEFAULTED",) if warnings else ()
    return CapDecision(cap, "throttle", tuple(str(w) for w in warnings), codes)


def _error_payload(exc: BaseException) -> dict:
    return {
        "status": "WAIT",
        "exit_code": 2,
        "unmeasurable": True,
        "reasons": [f"gate error: {type(exc).__name__}"],
        "cpu_percent": None,
        "free_ram_gb": None,
        "min_free_ram_gb": None,
        "max_cpu_percent": None,
        "cpu_metric": "unknown",
        "samples": 0,
        "processes": [],
        "warnings": [],
        "timestamp_utc": "",
        "gate_error": type(exc).__name__,
    }


# ---------------------------------------------------------------------------
# Admission
# ---------------------------------------------------------------------------


def _profile_wait(profile: str, gw) -> tuple:
    """(deadline_s, retry_interval_s) for a WAITING profile; (0.0, 0.0) for a single-measurement one."""
    if profile in _SINGLE_MEASUREMENT_PROFILES:
        return 0.0, 0.0
    if profile == "lifecycle":
        return LIFECYCLE_WAIT_S, LIFECYCLE_RETRY_S
    settings, _warnings = gw.load_retry_settings()
    return float(settings["lifecycle_retry_deadline_s"]), float(settings["lifecycle_retry_interval_s"])


def _is_finite_number(gw, value) -> bool:
    """The gate's own finite-number contract (``resource_gate.is_finite_number``, AMD10-125) when the
    installed gate has it, else the equivalent check; never a different rule."""
    fn = getattr(getattr(gw, "rg", None), "is_finite_number", None)
    if fn is not None:
        return bool(fn(value))
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _gate_summary(payload: Optional[dict]) -> dict:
    payload = payload or {}
    return {
        key: payload.get(key)
        for key in (
            "status",
            "unmeasurable",
            "cpu_percent",
            "free_ram_gb",
            "min_free_ram_gb",
            "max_cpu_percent",
            "reasons",
            "timestamp_utc",
        )
    }


def _stderr_log(message: str) -> None:
    print(f"[CORTEX:index-admission] {message}", file=sys.stderr, flush=True)


def _take_lease(profile, lease_root, single, deadline_s, retry_s, start, clock_fn, sleep_fn, log_fn):
    """Take the host capacity lease for ``profile`` or raise :class:`IndexAdmissionRefused` (exit 75).

    A waiting profile queues until ``start + deadline_s``; ``hook`` and ``ui`` take one try. A root that cannot be
    resolved, created or written is ``LEASE_UNAVAILABLE`` (fail closed, no override). The pytest-isolation error is
    a TEST-ENVIRONMENT defect and propagates unchanged (Megumi Item 7). A lifecycle run that is still without a
    lease after its wait reports ``LEASE_BUSY`` (ruling 2026-10-23); the cli profile keeps ``LEASE_TIMEOUT``."""
    from . import paths as _paths

    overridden = False
    try:
        if lease_root is None:
            root = _paths.host_lease_root()
            overridden = bool(_paths.lease_root_overridden())
        else:
            root = lease_root
    except PytestLeaseIsolationError:
        raise
    except Exception:  # noqa: BLE001 - fixed wording below; the exception text never reaches a refusal
        raise IndexAdmissionRefused(
            ("LEASE_UNAVAILABLE",),
            f"index admission refused (profile {profile}): {index_lease._DETAILS['LEASE_UNAVAILABLE']}; "
            "reason codes: LEASE_UNAVAILABLE",
        ) from None
    try:
        return index_lease.acquire_lease(
            profile,
            root,
            deadline_at=None if single else start + deadline_s,
            retry_s=0.0 if single else retry_s,
            clock_fn=clock_fn,
            sleep_fn=sleep_fn,
            log_fn=log_fn,
            unconsumed_ttl_s=GRANT_TTL_S,
            root_overridden=overridden,
        )
    except index_lease.LeaseRefused as refused:
        code = refused.code
        if code == "LEASE_TIMEOUT" and profile == "lifecycle":
            code = "LEASE_BUSY"
        waited = max(0.0, clock_fn() - start)
        raise IndexAdmissionRefused(
            (code,),
            f"index admission refused (profile {profile}, waited {waited:.0f}s): {index_lease._DETAILS[code]}; "
            f"reason codes: {code}",
        ) from None


def admit_index_run(
    profile: str,
    *,
    check_fn: Optional[Callable[[], dict]] = None,
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    log_fn: Optional[Callable[[str], None]] = None,
    session_cap: Optional[int] = None,
    lease_root=None,
) -> IndexGrant:
    """Take the host capacity lease, measure the machine, and return a grant, or raise :class:`IndexAdmissionRefused`.

    ``session_cap`` (the ``ui`` profile): the thread cap of the Embedder session that will do the
    work, when it already exists. The grant then reports THAT cap (``cap_source == "session"``).
    ``lease_root``: the lease tree's root; default ``cortex.paths.host_lease_root()`` (pure; a test passes its own).
    The seam keywords exist for tests and map onto ``wait_for_pass``'s own injectable parameters.
    """
    if profile not in PROFILES:
        raise IndexAdmissionRefused(("PROFILE_UNKNOWN",), f"unknown admission profile {profile!r}")

    # --- thread budget (never absent) ---
    if session_cap is not None and not isinstance(session_cap, bool) and isinstance(session_cap, int) and session_cap >= 1:
        cap_decision = CapDecision(int(session_cap), "session", (), ())
    else:
        cap_decision = static_thread_cap()

    codes: list = []
    warnings: list = list(cap_decision.warnings)
    codes.extend(cap_decision.codes)

    # --- gate module + settings ---
    try:
        gw = _load_gate_wait()
        gate_config, setting_warnings = gw.rg.load_resource_gate_settings()
    except Exception as exc:  # noqa: BLE001 - refuse, never proceed without a measurement path
        raise IndexAdmissionRefused(
            ("GATE_MODULE_UNAVAILABLE",),
            f"resource gate unavailable ({type(exc).__name__}: {exc}); an index run cannot be admitted without it",
        ) from None
    if setting_warnings:
        warnings.extend(str(w) for w in setting_warnings)
        codes.append("SETTINGS_DEFAULTED")

    single = profile in _SINGLE_MEASUREMENT_PROFILES
    deadline_s, retry_s = _profile_wait(profile, gw)
    if not single and not (
        _is_finite_number(gw, deadline_s) and _is_finite_number(gw, retry_s) and deadline_s > 0 and retry_s > 0
    ):
        raise IndexAdmissionRefused(
            ("GATE_ERROR",), f"non-finite or invalid admission timing (deadline={deadline_s!r}, retry={retry_s!r})"
        )

    if log_fn is None:
        log_fn = _stderr_log

    start = clock_fn()

    # --- the lease FIRST (AMD10-147): no measurement is spent on a run that has no capacity ---
    lease = _take_lease(profile, lease_root, single, deadline_s, retry_s, start, clock_fn, sleep_fn, log_fn)
    try:
        if "LEASE_ROOT_OVERRIDDEN" in lease.reason_codes:
            # Silent success and verified success must not look identical: say so, once per admission (Megumi Item 8).
            try:
                log_fn("host capacity lease root override in effect (DZP_CORTEX_LEASE_DIR): LEASE_ROOT_OVERRIDDEN")
            except Exception:  # noqa: BLE001 - a logging failure must never cost the lease or the run
                pass
        return _measure_and_grant(
            profile, lease, cap_decision, codes, warnings, gw, gate_config, single, deadline_s, retry_s,
            start, check_fn, clock_fn, sleep_fn, log_fn,
        )
    except BaseException:
        lease.release()  # ANY refusal or failure after the lease frees it before it propagates
        raise


def _measure_and_grant(
    profile, lease, cap_decision, codes, warnings, gw, gate_config, single, deadline_s, retry_s,
    start, check_fn, clock_fn, sleep_fn, log_fn,
) -> IndexGrant:
    # A waiting profile shares ONE deadline with the lease wait, but the gate always gets its measurement floor.
    gate_deadline_s = deadline_s
    if not single:
        gate_deadline_s = max(start + deadline_s - clock_fn(), GATE_MEASURE_FLOOR_S)

    # --- the measurement function (the injected ``check_fn``, else the gate's own) ---
    if check_fn is not None:
        raw_check = check_fn
    elif single:
        raw_check = lambda: gw.run_gate_once(gate_config)  # noqa: E731
    else:
        # A WAITING profile hands the gate the absolute deadline and OUR clock, exactly as
        # ``wait_for_pass``'s own default check does (ISS-GATEWAITDEADLINE-9.13.0-001): a measurement
        # that cannot take all of its samples before the deadline is not started, and sampling stops
        # before one that could not finish in time. The deadline is taken just before ``wait_for_pass``'s own
        # start, so it is never later than the one it enforces.
        deadline_at = clock_fn() + gate_deadline_s
        raw_check = lambda: gw.run_gate_once(  # noqa: E731
            gate_config, deadline_at=deadline_at, clock_fn=clock_fn
        )

    gate_errors: list = []
    last_real: list = []  # the most recent attempt that actually measured (ISS-ADMISSIONLASTSAMPLE-9.13.0-001)

    def _safe_check() -> dict:
        try:
            result = raw_check()
        except Exception as exc:  # noqa: BLE001 - a crashing gate is an unmeasurable WAIT, not a pass
            gate_errors.append(type(exc).__name__)
            return _error_payload(exc)
        if isinstance(result, dict) and not result.get("deadline_truncated"):
            last_real[:] = [result]
        return result

    if single:
        payload = _safe_check()
        passed = payload.get("status") == "PASS"
        attempts = 1
    else:
        passed, payload, attempts = gw.wait_for_pass(
            gate_config,
            retry_interval_s=retry_s,
            deadline_s=gate_deadline_s,
            check_fn=_safe_check,
            clock_fn=clock_fn,
            sleep_fn=sleep_fn,
            log_fn=log_fn,
        )
    waited = max(0.0, clock_fn() - start)

    if not passed:
        refuse_codes = []
        if payload.get("deadline_truncated"):
            # The final attempt was cut off by the deadline before taking a sample. If an earlier attempt
            # really measured, THAT is the refusal's reason (never a fabricated PASS, never a hidden breach).
            refuse_codes.append("GATE_FINAL_ATTEMPT_TRUNCATED")
            if last_real:
                payload = last_real[0]
        if gate_errors:
            refuse_codes.append("GATE_ERROR")
        if payload.get("unmeasurable"):
            refuse_codes.append("GATE_WAIT_UNMEASURABLE")
        else:
            refuse_codes.append("GATE_WAIT_THRESHOLD")
        if payload.get("refused_late_pass"):
            refuse_codes.append("GATE_LATE_PASS")  # a PASS that completed after the deadline is never admitted
        if deadline_s > 0:
            refuse_codes.append("GATE_DEADLINE")
        refuse_codes.extend(c for c in codes if c not in refuse_codes)
        summary = _gate_summary(payload)
        measured = (
            f"cpu={summary['cpu_percent']}% (limit {summary['max_cpu_percent']}%), "
            f"free_ram={summary['free_ram_gb']} GB (need {summary['min_free_ram_gb']} GB)"
        )
        raise IndexAdmissionRefused(
            tuple(refuse_codes),
            f"index admission refused (profile {profile}, {attempts} measurement(s), waited {waited:.0f}s): "
            f"{measured}; {'; '.join(str(r) for r in payload.get('reasons') or [])}; "
            f"reason codes: {', '.join(refuse_codes)}",
            summary,
        )

    codes.insert(0, "GATE_PASS")
    codes.extend(c for c in lease.reason_codes if c not in codes)  # LEASE_ROOT_OVERRIDDEN, the Windows verdict codes
    grant = IndexGrant(
        profile=profile,
        thread_cap=cap_decision.cap,
        cap_source=cap_decision.source,
        priority="not_applicable_in_process" if profile == "ui" else "pending",
        env_applied=False,
        deadline_s=deadline_s,
        waited_s=waited,
        attempts=attempts,
        gate=_gate_summary(payload),
        reason_codes=tuple(codes),
        warnings=tuple(warnings),
        issued_at=time.monotonic(),
        nonce=uuid.uuid4().hex,
        lease_id=lease.lease_id,
        lease_class=lease.lease_class,
    )
    _register(grant, lease)
    return grant


def release_grant(grant) -> None:
    """Release the lease a grant owns. Idempotent by nonce, never raises, and a no-op for a hand-built grant or
    one this process never issued. The FIRST release frees the slot; a second release of the same grant frees
    nothing (and can never free a later grant's lease, which has its own nonce)."""
    nonce = getattr(grant, "nonce", None)
    if not isinstance(nonce, str):
        return
    with _LEASES_LOCK:
        handle = _LEASES.pop(nonce, None)
    if handle is not None:
        try:
            handle.release()
        except Exception:  # noqa: BLE001 - a release must never raise into a refusal path
            pass


def consume_grant(grant) -> bool:
    """A run takes ownership of its grant's lease, which cancels the unconsumed-grant watchdog. True while the
    lease is held (and for a grant that never had one); False once the lease is gone (the watchdog freed it): the
    caller MUST treat False as a refusal (``GRANT_LEASE_LOST``) and start no work. Reaching ``require_grant`` is
    not enough: it is skipped for a dry run and a stub embedder."""
    handle = _lease_of(grant)
    if handle is None:
        return not bool(getattr(grant, "lease_id", ""))  # a grant that HAD a lease but lost its entry is lost
    return bool(handle.consume())


def lease_alive(grant) -> bool:
    """True while the grant's lease is held and its slot file still carries its token (a grant with no lease: True)."""
    handle = _lease_of(grant)
    if handle is None:
        return not bool(getattr(grant, "lease_id", ""))
    try:
        handle.check()
    except index_lease.LeaseLost:
        return False
    return True


def new_pressure_controller(
    profile,
    *,
    pulse=None,
    cancelled=None,
    lease_check=None,
    on_state=None,
    payload_sink=None,
    on_critical=None,
):
    """The pressure controller for one index run (AMD10-147, ISS-INDEXPRESSURECTL-9.13.0-001): the gate's own
    thresholds (``load_resource_gate_settings``) and the gate's own headroom probe, so there is no new configuration
    key and no way to switch it off. One per run (it carries run-scoped state). Returns a ``WindowHook``."""
    from .index_pressure import PressureController

    gw = _load_gate_wait()
    gate_config, _warnings = gw.rg.load_resource_gate_settings()
    probe = gw.rg.get_platform_headroom_probe()
    return PressureController(
        probe,
        profile=profile,
        settings=gate_config,
        pulse=pulse,
        cancelled=cancelled,
        lease_check=lease_check,
        on_state=on_state,
        payload_sink=payload_sink,
        on_critical=on_critical,
    )


def apply_to_process(grant: IndexGrant) -> IndexGrant:
    """CLI profiles only: apply the grant's budget to THIS process (the whole index process tree).

    Sets the three thread-cap environment variables and lowers process priority. A priority failure
    is a visible degradation (``PRIORITY_NOT_LOWERED``), not a refusal: priority is a scheduling
    preference, not a bound. Returns an updated grant (same nonce, still registered).
    """
    codes = list(grant.reason_codes)
    warnings = list(grant.warnings)
    lowered = False
    try:
        throttle = _load_throttle()
    except Exception:  # noqa: BLE001
        throttle = None
    if throttle is not None:
        try:
            throttle.apply_thread_cap_in_process(grant.thread_cap)
        except Exception as exc:  # noqa: BLE001
            for var in _ENV_THREAD_VARS:
                os.environ[var] = str(grant.thread_cap)
            warnings.append(f"apply_thread_cap_in_process failed ({type(exc).__name__}); env vars set directly")
        try:
            lowered = bool(throttle.lower_own_priority())
        except Exception:  # noqa: BLE001
            lowered = False
    else:
        for var in _ENV_THREAD_VARS:
            os.environ[var] = str(grant.thread_cap)
    if not lowered:
        codes.append("PRIORITY_NOT_LOWERED")
        warnings.append("process priority could not be lowered; the thread cap still applies")
    return dataclasses.replace(
        grant,
        priority="below_normal_process" if lowered else "not_lowered",
        env_applied=True,
        reason_codes=tuple(codes),
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# Tripwire (cortex.ingest.index)
# ---------------------------------------------------------------------------


def require_grant(embedder, grant, *, dry_run: bool, now: Optional[float] = None) -> None:
    """Refuse to start index WORK without a valid, issued, fresh grant matching the session cap.

    Exempt: a dry run, no embedder (nothing embeds), and an embedder that DECLARES ``stub is True``.
    Anything else -- including an object with no ``stub`` attribute -- needs a grant (R3: the
    exemption is opt-in, not opt-out).
    """
    if dry_run or embedder is None:
        return
    if getattr(embedder, "stub", None) is True:
        return
    if grant is None:
        raise IndexAdmissionRefused(("NO_GRANT",), "index work requires an admission grant (none was passed)")
    if not isinstance(grant, IndexGrant) or not _is_registered(grant):
        raise IndexAdmissionRefused(
            ("GRANT_NOT_ISSUED",), "the admission grant was not issued by admit_index_run in this process"
        )
    current = time.monotonic() if now is None else now
    if current - grant.issued_at > grant.ttl_s:
        raise IndexAdmissionRefused(
            ("GRANT_EXPIRED",),
            f"the admission grant is older than {grant.ttl_s:.0f}s; admit again at the start of the run",
        )
    if getattr(embedder, "threads", None) != grant.thread_cap:
        raise IndexAdmissionRefused(
            ("CAP_MISMATCH",),
            f"embedder session cap {getattr(embedder, 'threads', None)!r} != granted cap {grant.thread_cap}; "
            "an index run never proceeds on an uncapped or differently capped session",
        )
    handle = _lease_of(grant)
    if handle is not None:
        try:
            handle.check()
        except index_lease.LeaseLost:
            raise IndexAdmissionRefused(
                ("GRANT_LEASE_LOST",),
                "the host capacity lease behind this admission grant is no longer held; admit again",
            ) from None


# ---------------------------------------------------------------------------
# Refusal line (machine-readable, parsed by cortex_trigger)
# ---------------------------------------------------------------------------


def format_refusal_line(exc: IndexAdmissionRefused, profile: str) -> str:
    import json

    body = {"profile": profile, "codes": list(exc.reason_codes), "gate": exc.payload or {}}
    return REFUSAL_LINE_PREFIX + json.dumps(body, sort_keys=True, default=str)


def parse_refusal_line(text: str) -> Optional[dict]:
    """Return the dict from the LAST line of ``text`` that STARTS with the refusal prefix, or None.

    SEC-INDEXADMISSION-9.13.0-P3-008: the prefix counts only at the start of a line (the CLI prints the refusal on a
    line of its own), so echoed file text or a warning that merely CONTAINS it is not a refusal. The result is
    normalised exactly as ``cortex_trigger._parse_admission_refusal`` does it (a parity test pins them equal):
    ``codes`` is always a list of strings (anything else becomes ``[]``) and ``gate`` is always a dict."""
    import json

    found = None
    for line in (text or "").splitlines():
        if not line.startswith(REFUSAL_LINE_PREFIX):
            continue
        try:
            parsed = json.loads(line[len(REFUSAL_LINE_PREFIX):])
        except ValueError:
            continue
        if isinstance(parsed, dict):
            codes = parsed.get("codes")
            gate = parsed.get("gate")
            found = {
                **parsed,
                "codes": [str(c) for c in codes] if isinstance(codes, (list, tuple)) else [],
                "gate": gate if isinstance(gate, dict) else {},
            }
    return found
