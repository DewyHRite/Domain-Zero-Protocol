#!/usr/bin/env python3
"""DZP script orchestration coordinator.

Runs named lifecycle events from .protocol-state/script_dependencies.yaml and
stores compact results in project-state.json::script_orchestration.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError as exc:  # pragma: no cover - environment configuration
    raise SystemExit("PyYAML is required to load script_dependencies.yaml") from exc

STATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = STATE_DIR.parent
DEFAULT_REGISTRY = STATE_DIR / "script_dependencies.yaml"
PROJECT_STATE = STATE_DIR / "project-state.json"
MAX_EVENTS = 50
OUTPUT_LIMIT = 500

# v9.10.2 item-5 carried note: detached-log rotation. The rolling detached-step
# log (see the BUG-CORTEX-008 R5 note below) previously grew unbounded. A
# simple single-backup, size-based rotation (mirrors the well-understood
# logging.handlers.RotatingFileHandler scheme) caps it at roughly 2x this
# threshold: when the live log exceeds DETACHED_LOG_MAX_BYTES, it is renamed
# to a ".1" backup (overwriting any prior backup) before the new entry is
# appended. No daemon/scheduler is introduced -- rotation is checked inline,
# synchronously, at the start of each detached spawn (DZP stays no-daemon).
DETACHED_LOG_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
DETACHED_LOG_BACKUP_SUFFIX = ".1"

# BUG-CORTEX-008 R5 (2026-07-18, Sukuna): detached-step logging. A `detach: true`
# step's child process is launched fully independent of the coordinator (see
# ScriptCoordinator._spawn_detached) and outlives it; its stdout/stderr cannot be
# captured synchronously, so they are appended to a rolling log instead
# (instance attributes self.log_dir / self.detached_log, derived from each
# coordinator's own state_dir -- see __init__ -- so a coordinator constructed
# against a custom repo_root, e.g. in tests, never writes into the real repo).
# Gitignored (`.protocol-state/logs/` — never committed; see .gitignore).

# BUG-TESTORDER-9.13.0-001 (P2): a bare membership check here is not
# sufficient -- if some OTHER already-collected module has ALSO
# unconditionally inserted a DIFFERENT ".protocol-state" directory (e.g. the
# checked-in `distro/.protocol-state/` packaging snapshot, which lacks
# newer methods like `ProjectStateManager.get_train_tracking()`) ahead of
# this one, `str(STATE_DIR) not in sys.path` is still False (canonical is
# still a MEMBER, just no longer first) and this guard silently no-ops,
# leaving the wrong directory to win `from project_state_manager import
# ...` below. Checking POSITION 0 specifically (not mere membership)
# re-asserts canonical precedence every time this module loads, matching
# the safe, unconditional-insert convention used everywhere else in this
# repository's own `.protocol-state` bootstrap sites.
if not sys.path or sys.path[0] != str(STATE_DIR):
    sys.path.insert(0, str(STATE_DIR))

try:
    from project_state_manager import ProjectStateManager
except ImportError:  # pragma: no cover - fallback tested through direct JSON path
    ProjectStateManager = None  # type: ignore[assignment]

# UI-74 (v9.13.0): lazy, guarded SIEM emission shim (SIEM design
# docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md §5.1
# "release_gate" row + §5.4 fail-soft contract). Same importlib.util
# spec-from-path pattern used elsewhere in this repo for hyphen-free sibling
# modules that must not become a hard import dependency (e.g. the
# `_attestation` shim in scripts/validate-protocol.py). `scripts/siem_emit.py`
# is a stdlib-only module one directory up from this file's own location.
# Absence, or ANY failure while loading it, must never affect coordinator
# behavior -- `_siem_emit` is simply `None` in that case, and every call site
# below (`_emit_release_gate_siem_event`) checks for that and additionally
# wraps its own `emit()` call in a try/except (belt-and-braces on top of
# `emit()`'s own internal fail-soft boundary, SIEM design §5.4 item 5).
_SIEM_EMIT_MODULE_NAME = "dzp_siem_emit_module"
try:
    import importlib.util as _ilu

    _siem_spec = _ilu.spec_from_file_location(
        _SIEM_EMIT_MODULE_NAME, REPO_ROOT / "scripts" / "siem_emit.py"
    )
    if _siem_spec is not None and _siem_spec.loader is not None:
        _siem_emit = _ilu.module_from_spec(_siem_spec)
        sys.modules[_SIEM_EMIT_MODULE_NAME] = _siem_emit
        _siem_spec.loader.exec_module(_siem_emit)
    else:
        _siem_emit = None  # type: ignore[assignment]
except Exception:  # pragma: no cover - defensive; see module docstring above
    sys.modules.pop(_SIEM_EMIT_MODULE_NAME, None)
    _siem_emit = None  # type: ignore[assignment]

# UI-74: the two `script_dependencies.yaml` events that constitute a
# "release gate" run per SIEM design §5.1's `release_gate` row ("Runs as:
# dzp-publish / CI process"). No other event (session-update, session-end,
# ts-complete, pre-protected-edit, ...) emits a `release_gate` event.
#: ISS-GATEWAITDEADLINE-9.13.0-001 / ISS-GATENONFINITE-9.13.0-001: upper bound
#: (seconds) for protocol.config.yaml's safety.resource_gate.lifecycle_retry_deadline_s.
#: Must equal scripts/resource_gate_wait.py's MAX_RETRY_DEADLINE_S.
MAX_LIFECYCLE_RETRY_DEADLINE_S = 3600
#: SEC-GATEHARDEN-9.13.0-P3-008: lower bound (seconds) for the same key. A deadline below about 2 s
#: can never PASS (no check fits 3 samples 1 s apart). Must equal scripts/resource_gate_wait.py's
#: MIN_RETRY_DEADLINE_S (pinned by a test that reads both).
MIN_LIFECYCLE_RETRY_DEADLINE_S = 5


def _is_valid_gate_deadline(value: Any) -> bool:
    """True for a finite number, >= MIN_LIFECYCLE_RETRY_DEADLINE_S and <= MAX_LIFECYCLE_RETRY_DEADLINE_S.
    bool is rejected (an int subclass); an int too large for a float is rejected
    rather than letting OverflowError escape."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        as_float = float(value)
    except OverflowError:
        return False
    return (
        math.isfinite(as_float)
        and MIN_LIFECYCLE_RETRY_DEADLINE_S <= as_float <= MAX_LIFECYCLE_RETRY_DEADLINE_S
    )


_RELEASE_GATE_EVENTS = frozenset({"pre-release", "pre-publish"})

#: ISS-COORDSKIPFIELD-9.13.0-001 (AMD10-145): the line cortex_trigger.py prints on stderr for each distinct
#: non-success index outcome (the lifecycle cortex-medium step runs without --json). A closed set: any other
#: value, and a marker that is not at the start of a line, is ignored. (`start_stop_unconfirmed`,
#: ISS-BELOWNORMALCHILDSTART-9.13.0-001: the index child missed its start wait AND the stop could not be confirmed.)
#: SEC-OUTCOMELINEFORGE-9.13.0-P3-001 (AMD10-145 round 2): it is read ONLY from the step that runs cortex_trigger.py
#: (`_is_trigger_command`), and the trigger prefixes every relayed child stderr line, so text a child or another
#: step prints cannot forge the field.
_INDEX_OUTCOME_LINE_RE = re.compile(
    r"^\[CORTEX-TRIGGER:index-outcome\] (skipped_lock_held|lock_lost|start_timeout|start_stop_unconfirmed)[ \t]*$",
    re.MULTILINE,
)
_TRIGGER_SCRIPT_NAME = "cortex_trigger.py"


def _safe_print(*args: Any, file: Any = None, sep: str = " ", end: str = "\n") -> None:
    """ISS-COORDPRINTCRASH-9.13.0-001: print exactly like the builtin, but
    never let the destination stream's codec raise UnicodeEncodeError.

    A step's captured stdout can legitimately contain any character its own
    process wrote (e.g. create-snapshot.py's U+2705, ISS-SNAPSHOTCHARMAP-
    9.13.0-001) -- passthrough_stdout steps print it verbatim, untruncated.
    On a real Windows console whose active code page is cp1252 (PYTHONUTF8
    unset), the builtin `print()` raises for any such character. That raise
    happens AFTER `_record_result()` has already persisted this event's
    outcome (see `run_event()`: `_record_result()` runs strictly before
    `_print_result()`), so a print failure here was turning an
    already-succeeded, already-recorded event into an uncaught exception
    that `dzp.py` reported as exit 3 "Unexpected error" -- a print failure
    must never become an event failure.

    Falls back to writing codec-safe replacement bytes directly to the
    stream's raw `.buffer` (bypassing the failing text-mode encoder,
    matching the standard `errors="replace"` recovery pattern), or -- for a
    stream with no `.buffer` (e.g. a test double / io.StringIO standing in
    for stdout) -- writes back a string that IS guaranteed encodable in the
    stream's own declared codec. Either way, nothing is ever silently
    swallowed: unencodable characters are replaced (the standard `?`/`�`
    -style substitution), never dropped, and every other character prints
    unchanged.
    """
    stream = file if file is not None else sys.stdout
    text = sep.join(str(arg) for arg in args) + end
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        safe_bytes = text.encode(encoding, errors="replace")
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            buffer.write(safe_bytes)
        else:
            stream.write(safe_bytes.decode(encoding, errors="replace"))


class RegistryError(Exception):
    """Raised when the orchestration registry is invalid."""


def rel_is_distro(target: Path, coordinator) -> bool:
    try:
        rel = target.resolve().relative_to(coordinator.repo_root).as_posix()
    except ValueError:
        return False
    return rel.startswith(coordinator._DISTRO_MAINTAINER_ONLY_PREFIX)


class ScriptCoordinator:
    """Load event definitions, run steps, and record compact outcomes."""

    def __init__(
        self,
        repo_root: Path | str = REPO_ROOT,
        registry_path: Path | str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.state_dir = self.repo_root / ".protocol-state"
        self.registry_path = (
            Path(registry_path).resolve()
            if registry_path is not None
            else self.state_dir / "script_dependencies.yaml"
        )
        self.project_state_path = self.state_dir / "project-state.json"
        # BUG-CORTEX-008 R5: derived from THIS instance's state_dir (not the
        # module-level STATE_DIR/LOG_DIR constants, which are bound to the real
        # repo) so a coordinator constructed against a custom repo_root (e.g. in
        # tests) writes its detached-step log under that same tree.
        self.log_dir = self.state_dir / "logs"
        self.detached_log = self.log_dir / "cortex-detached.log"
        # v9.10.2 item-5 carried note: instance attribute (not just the module
        # constant) so tests can override it to a small value without writing
        # multi-megabyte fixtures.
        self._detached_log_max_bytes = DETACHED_LOG_MAX_BYTES
        # ISS-CORTEXCEILINGTUNABLE-9.13.0-001 (AMD15-2, USER ruling D119):
        # lazily-populated, per-instance cache for protocol.config.yaml (see
        # _load_protocol_config()) -- read at most once per coordinator
        # instance rather than once per cortex-medium step lookup.
        self._protocol_config_cache: dict[str, Any] | None = None

    def _load_protocol_config(self) -> dict[str, Any]:
        """Best-effort load of `protocol.config.yaml` from this coordinator's
        repo root, cached for the life of this instance.

        ISS-CORTEXCEILINGTUNABLE-9.13.0-001 (AMD15-2, USER ruling D119): this
        is a FAIL-SOFT config read, not enforcement -- a missing, unreadable,
        or malformed `protocol.config.yaml` simply means "no override found"
        (the YAML `timeout_seconds` value holds), exactly like every other
        `protocol.config.yaml`-driven advisory in this repo. It must never
        raise, and it must never be confused with the separate fail-CLOSED
        `_resolve_step_timeout()` validation below, which DOES raise when the
        config key is present but invalid -- a config file that fails to
        parse at all carries no such value to validate in the first place.
        """
        if self._protocol_config_cache is not None:
            return self._protocol_config_cache
        config_path = self.repo_root / "protocol.config.yaml"
        try:
            with config_path.open("r", encoding="utf-8") as handle:
                data = yaml.safe_load(handle)
            self._protocol_config_cache = data if isinstance(data, dict) else {}
        except Exception:
            self._protocol_config_cache = {}
        return self._protocol_config_cache

    def _resolve_step_timeout(self, step: dict[str, Any], defaults: dict[str, Any]) -> Any:
        """Resolve one step's effective `timeout_seconds`.

        ISS-CORTEXCEILINGTUNABLE-9.13.0-001 (USER ruling D119, AMD15-2; scope
        corrected AMD15-2-R per Sukuna F1): for a step literally named
        `cortex-medium` AND marked `required: true` ONLY -- the three
        D83-mandatory session-lifecycle steps (session-update, session-end,
        session-transfer) -- `protocol.config.yaml`'s
        `cortex.index_timeout_seconds` (if present) OVERRIDES the YAML step's
        own `timeout_seconds` -- letting a per-install ceiling be tuned
        without touching the FEAT-REQ-001-protected `script_dependencies.yaml`.
        The best-effort `ts-complete` `cortex-medium` step (`required: false`)
        and every OTHER step (including `cortex-high`, `cortex-low`, etc.)
        is unaffected by that key -- neither D119's own
        ruling text ("the required cortex-medium step ceiling...") nor
        ISS-CORTEXCEILINGTUNABLE-9.13.0-001's own `location` field (which
        names only the three required sites) authorized touching ts-complete.
        Matched on the `required` boolean, not a hardcoded event-name list, so
        a future `cortex-medium` step of either kind is scoped correctly
        without this method needing to know event names at all. Absent the
        config key (file missing, malformed, no `cortex:` section, or the
        section present without this key), the YAML value is returned
        unchanged -- fallback-preserving, per `protocol/skills/brain.md`'s
        "Config keys (wired)" note.

        AMD10-99 (ISS-RECALLTIMEOUTLOAD-9.13.0-001): a step literally named
        `cortex-recall` AND marked `required: true` (session-start's
        D83-mandatory recall) likewise honors `cortex.recall_timeout_seconds`
        -- same validation (integer >= 1, bool rejected, fail loud) and the
        same fallback-preserving absent-key posture. It is a SEPARATE key from
        `index_timeout_seconds`: each moves only its own step. The advisory
        pre-protected-edit `cortex-recall` (`required: false`) is unaffected.

        The return value is intentionally NOT re-validated here for the
        plain-YAML path -- callers (`load_registry()`'s
        per-step loop and `_run_step()`) already apply the same generic
        `isinstance(timeout, int) and timeout >= 1` check to whatever this
        method returns, so a bad YAML value is still caught by that existing
        check. A bad CONFIGURED OVERRIDE, however, is validated HERE and
        raises immediately with a specific message -- a typo'd config value
        must never be silently treated as "not configured" and fall back to
        the YAML default, which would hide the mistake instead of surfacing
        it (fail LOUD, per the row's own brief). Note (SEC-CORTEXTRIGGER-
        9.13.0-P2-002, AMD15-2-R): `bool` is a subclass of `int` in Python, so
        `isinstance(override, int)` alone would silently accept
        `index_timeout_seconds: true` as `1` -- `bool` is excluded explicitly
        below so a boolean value fails loudly like any other bad value.
        """
        yaml_timeout = step.get("timeout_seconds", defaults.get("timeout_seconds", 30))

        # AMD10-74 Part B (ISS-CORTEXINDEXNOTHROTTLE-9.13.0-001): for a step
        # literally named 'resource-gate-wait' AND marked required: true --
        # the new bounded-retry gate-wait step run before each lifecycle
        # cortex-medium step -- protocol.config.yaml's
        # safety.resource_gate.lifecycle_retry_deadline_s (if present and
        # valid) OVERRIDES this step's own YAML timeout_seconds, with 60s of
        # headroom over the script's own internal retry deadline so the
        # coordinator-level kill timer and resource_gate_wait.py's internal
        # deadline cannot drift out of sync when an install tunes
        # lifecycle_retry_deadline_s. Absent the key (file missing,
        # malformed, no safety.resource_gate section, or the section present
        # without this key), the YAML value is returned unchanged --
        # fallback-preserving, matching cortex-medium's own posture below. A
        # PRESENT but invalid value is validated HERE and raises immediately
        # (fail loud, same posture as cortex-medium's override) -- bool is
        # excluded explicitly since it is an int subclass in Python.
        if step.get("name") == "resource-gate-wait" and step.get("required"):
            _gate_cfg = self._load_protocol_config().get("safety")
            _gate_cfg = _gate_cfg.get("resource_gate") if isinstance(_gate_cfg, dict) else None
            if isinstance(_gate_cfg, dict) and "lifecycle_retry_deadline_s" in _gate_cfg:
                _deadline = _gate_cfg.get("lifecycle_retry_deadline_s")
                # ISS-GATENONFINITE-9.13.0-001 (coordinator side): NaN slipped past
                # `<= 0`, and inf/NaN made int() raise a raw OverflowError/
                # ValueError out of load_registry(); refuse any non-finite value
                # with the same RegistryError as every other bad value.
                # A bare math.isfinite() raises OverflowError on an int such as
                # 10**400, and a finite 1e300 makes subprocess.run(timeout=...)
                # itself raise OverflowError -- so the value is also capped at
                # MAX_LIFECYCLE_RETRY_DEADLINE_S (the shared cap Gojo set; the same
                # value as resource_gate_wait.py's MAX_RETRY_DEADLINE_S, pinned by
                # a test that reads both).
                if not _is_valid_gate_deadline(_deadline):
                    raise RegistryError(
                        "protocol.config.yaml "
                        "'safety.resource_gate.lifecycle_retry_deadline_s' must be a "
                        f"finite positive number (got {_deadline!r})"
                        f" no less than {MIN_LIFECYCLE_RETRY_DEADLINE_S}"
                        f" and no greater than {MAX_LIFECYCLE_RETRY_DEADLINE_S}"
                    )
                # ISS-GATEWAITDEADLINE-9.13.0-001: round UP (truncation made 600.9
                # into 600, shorter than the gate's own deadline). The +60 s outer
                # timer leaves the deadline outcome to resource_gate_wait.py, whose
                # DEADLINE CONTRACT bounds its own overrun to about 15 s
                # (SEC-GATEHARDEN-9.13.0-P3-007: corrected from an older, larger figure).
                return math.ceil(_deadline) + 60
            return yaml_timeout

        # AMD10-99 (ISS-RECALLTIMEOUTLOAD-9.13.0-001): for a step literally
        # named 'cortex-recall' AND marked required: true -- session-start's
        # D83-mandatory recall -- protocol.config.yaml's
        # cortex.recall_timeout_seconds (if present) OVERRIDES this step's own
        # YAML timeout_seconds. The recall's cost scales with machine load (a
        # peer project's index pushed a ~23s run past the old fixed 60s), and
        # the only escape from a false timeout was DZP_ALLOW_CORTEX_SKIP,
        # which skips recall entirely -- so the ceiling is now tunable per
        # install. Scoped on the `required` boolean, exactly like the
        # cortex-medium branch below: pre-protected-edit's advisory
        # cortex-recall (required: false, 30s) is unaffected. Absent the key
        # (file missing, malformed, no cortex section, or the section present
        # without this key) the YAML value is returned unchanged -- fallback-
        # preserving. A PRESENT but invalid value raises immediately (fail
        # loud); bool is excluded explicitly since it is an int subclass.
        # D83 is untouched: the step stays required + --strict and
        # DZP_ALLOW_CORTEX_SKIP stays the only bypass.
        if step.get("name") == "cortex-recall" and step.get("required"):
            _recall_cfg = self._load_protocol_config().get("cortex")
            if not isinstance(_recall_cfg, dict) or "recall_timeout_seconds" not in _recall_cfg:
                return yaml_timeout
            _recall_override = _recall_cfg.get("recall_timeout_seconds")
            if (
                not isinstance(_recall_override, int)
                or isinstance(_recall_override, bool)
                or _recall_override < 1
            ):
                raise RegistryError(
                    "protocol.config.yaml 'cortex.recall_timeout_seconds' must be an "
                    f"integer >= 1 (got {_recall_override!r})"
                )
            return _recall_override

        # Scope: ONLY a step literally named 'cortex-medium' AND marked
        # required: true -- the three D83-mandatory session-lifecycle steps
        # (session-update, session-end, session-transfer). ts-complete's
        # best-effort cortex-medium step (required: false) is deliberately
        # excluded: neither D119's own ruling text ("the required
        # cortex-medium step ceiling") nor ISS-CORTEXCEILINGTUNABLE-9.13.0-001's
        # own location field (which names only the three required sites)
        # authorized touching it. Matched on the `required` boolean, not a
        # hardcoded event-name list, so a future cortex-medium step of
        # either kind is scoped correctly without this method needing to
        # know event names at all.
        if step.get("name") != "cortex-medium" or not step.get("required"):
            return yaml_timeout
        cortex_cfg = self._load_protocol_config().get("cortex")
        if not isinstance(cortex_cfg, dict) or "index_timeout_seconds" not in cortex_cfg:
            return yaml_timeout
        override = cortex_cfg.get("index_timeout_seconds")
        if not isinstance(override, int) or isinstance(override, bool) or override < 1:
            raise RegistryError(
                "protocol.config.yaml 'cortex.index_timeout_seconds' must be an "
                f"integer >= 1 (got {override!r})"
            )
        return override

    def load_registry(self) -> dict[str, Any]:
        """Load and validate the YAML event registry."""
        if not self.registry_path.exists():
            raise RegistryError(f"Registry not found: {self._display(self.registry_path)}")
        if self.registry_path.is_symlink():
            raise RegistryError(f"Registry cannot be a symlink: {self._display(self.registry_path)}")

        with self.registry_path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)

        if not isinstance(data, dict):
            raise RegistryError("Registry root must be a mapping")

        # v9.10.2 item-5 carried note: 'defaults' (if present at all) must
        # itself be a mapping. Previously an unvalidated non-mapping (e.g. a
        # YAML list) crashed with a raw AttributeError at the per-step
        # timeout-default lookup below ('list' object has no attribute 'get'),
        # deep inside this method rather than as a clear diagnostic.
        defaults = data.get("defaults", {})
        if not isinstance(defaults, dict):
            raise RegistryError("Registry 'defaults' must be a mapping")

        events = data.get("events")
        if not isinstance(events, dict) or not events:
            raise RegistryError("Registry must define a non-empty events mapping")

        for event_name, event_cfg in events.items():
            if not isinstance(event_cfg, dict):
                raise RegistryError(f"Event {event_name!r} must be a mapping")
            steps = event_cfg.get("steps")
            if not isinstance(steps, list) or not steps:
                raise RegistryError(f"Event {event_name!r} must define at least one step")
            # IMPL-001: collects every (index, name) pair where this event's
            # step sets 'terminal_validator: true' -- validated as a separate
            # pass AFTER the per-step loop below (see after the loop) so
            # "more than one configured" is reported as its own diagnosis
            # instead of being masked by whichever offending step the
            # per-step loop happens to reach first.
            terminal_validator_hits: list[tuple[int, str]] = []
            # AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001): names of the steps
            # already seen in this event (earlier indexes only) -- what a later
            # step's `requires` may legally name -- and, per prerequisite name,
            # the dependent that requires it (for the no-override_env guard
            # enforced after this loop).
            seen_step_names: list[str] = []
            required_by: dict[str, str] = {}
            for index, step in enumerate(steps, start=1):
                if not isinstance(step, dict):
                    raise RegistryError(f"Event {event_name!r} step {index} must be a mapping")
                command = step.get("command")
                if not isinstance(command, list) or not command:
                    raise RegistryError(f"Event {event_name!r} step {index} needs a command list")
                if not all(isinstance(part, str) for part in command):
                    raise RegistryError(f"Event {event_name!r} step {index} command parts must be strings")
                # ISS-CORTEXCEILINGTUNABLE-9.13.0-001 (AMD15-2, USER ruling
                # D119): routed through _resolve_step_timeout() so a
                # 'cortex-medium' step's protocol.config.yaml override is
                # validated at LOAD time too, not just when the step actually
                # runs -- a bad override fails loudly here, before any event
                # is ever executed. (AMD10-99: the same seam also validates the
                # required 'cortex-recall' step's cortex.recall_timeout_seconds.)
                timeout = self._resolve_step_timeout(step, defaults)
                if not isinstance(timeout, int) or timeout < 1:
                    raise RegistryError(f"Event {event_name!r} step {index} has invalid timeout_seconds")
                # v9.10.2 item-5 carried note: per-step 'env' (if present) must
                # be a mapping. Previously an unvalidated non-mapping crashed
                # later, inside _run_step()'s `.items()` call, with a raw
                # AttributeError surfacing from a completely different method
                # than the one that loaded (and should have rejected) it.
                env = step.get("env", {})
                if not isinstance(env, dict):
                    raise RegistryError(
                        f"Event {event_name!r} step {index} 'env' must be a mapping"
                    )
                # A14-1 (FEAT-CORTEXMANDATORY-9.13.0-001, USER ruling D83,
                # 2026-09-06): a step may declare a break-glass
                # `override_env: "SOME_ENV_VAR_NAME"` -- consulted ONLY at
                # run_event() time, ONLY when the step has just failed AND
                # that failure would otherwise block/fail this event (see
                # the step-loop override check below). Consistent with the
                # existing `protected_documents.override_env` config key
                # (CLAUDE.md's DZP_ALLOW_* override registry) -- same shape,
                # same "named env var, checked in code, never silent" idea.
                # Validated here (load time) so a malformed value fails
                # loudly at registry-load rather than silently evaluating
                # falsy (or crashing os.environ.get()) deep inside a run.
                override_env = step.get("override_env")
                if override_env is not None and (
                    not isinstance(override_env, str) or not override_env.strip()
                ):
                    raise RegistryError(
                        f"Event {event_name!r} step {index} 'override_env' must be a "
                        "non-empty string (an environment variable name)"
                    )
                # SEC-COORDREQUIRES-9.13.0-P3-005 (Megumi Tier 3 r2): the guard
                # after this loop refuses `override_env` only on a step another
                # step `requires`. A hand-edited registry could drop `requires`
                # from the dependents and keep `override_env` on a step named
                # resource-gate-wait, and the gate would stop gating. Refuse it
                # BY NAME as well, so the no-bypass rule holds for any registry,
                # not only the shipped one. (Same literal as the name test in
                # _resolve_step_timeout() above.)
                if step.get("name") == "resource-gate-wait" and override_env is not None:
                    raise RegistryError(
                        f"Event {event_name!r} step 'resource-gate-wait' (index {index}) "
                        "cannot declare 'override_env' whether or not another step "
                        "'requires' it: an override would suppress the failure the "
                        "resource-admission gate exists to enforce "
                        "(SEC-COORDREQUIRES-9.13.0-P3-005)"
                    )
                # SEC-TRANSFER-9.11.0-009 (P3, CWE-693): `non_blocking: true`
                # silently and completely neuters `required: true` at
                # run_event() time (`step_required = False if non_blocking
                # else required`) -- a step declaring BOTH is contradictory
                # config and, before this guard, loaded without complaint on
                # ANY event, not just session-transfer. Reject it here, fail
                # closed at LOAD time, rather than relying on a single
                # event-specific regression test to catch a future mistaken
                # or tampered combination. Checked against the EXPLICIT
                # values only (`required is True`) -- a step where
                # `required` is simply absent (defaulted later from the
                # event's fail_soft setting) or explicitly `false` is not
                # this contradiction and must load exactly as before.
                # AMD10-53 (R6): 'passthrough_stdout' (if present) must be a
                # boolean -- same fail-loud-at-load-time posture as the
                # 'env'/'override_env' checks above, rather than silently
                # coercing a truthy-but-wrong value (e.g. the string "yes")
                # at run time.
                passthrough_stdout = step.get("passthrough_stdout")
                if passthrough_stdout is not None and not isinstance(passthrough_stdout, bool):
                    raise RegistryError(
                        f"Event {event_name!r} step {index} 'passthrough_stdout' must be a boolean"
                    )
                if step.get("required") is True and step.get("non_blocking") is True:
                    step_label = step.get("name", f"#{index}")
                    raise RegistryError(
                        f"Event {event_name!r} step {step_label!r} (index {index}) cannot set "
                        "both 'required: true' and 'non_blocking: true' -- non_blocking "
                        "silently neuters required, which is almost certainly a "
                        "configuration mistake (SEC-TRANSFER-9.11.0-009)"
                    )
                # IMPL-001 (Toji audit 2026-07-30): 'terminal_validator: true'
                # opts a step OUT of the main step loop entirely -- run_event()
                # instead runs it AFTER _record_result() has persisted this
                # event's own outcome to project-state.json (see run_event()
                # for the full rationale: _record_result()'s own save is
                # ALWAYS the true last project-state.json mutation of any
                # event, so a step meant to describe the "terminal" state must
                # run after that save, not before it -- no matter where it
                # sits in the configured step list). Just record the hit here;
                # validated as a whole-event pass below.
                if step.get("terminal_validator") is True:
                    terminal_validator_hits.append((index, step.get("name", f"#{index}")))

                # AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001, Toji finding
                # IMPL-002): `requires: [<step name>, ...]` declares that this
                # step may be LAUNCHED only if every named step, run earlier in
                # THIS event, finished with a raw success (or a successful
                # detach). Enforced at run_event() time on the step's RAW
                # status -- an override_env can never turn a failed prerequisite
                # into a launch of its dependent. Validated here so a malformed
                # or unsatisfiable declaration fails loudly at load time rather
                # than silently never gating anything.
                requires = step.get("requires")
                step_label = step.get("name", f"#{index}")
                if requires is not None:
                    if (
                        not isinstance(requires, list)
                        or not requires
                        or not all(isinstance(item, str) and item.strip() for item in requires)
                    ):
                        raise RegistryError(
                            f"Event {event_name!r} step {step_label!r} (index {index}) "
                            "'requires' must be a non-empty list of step names (strings)"
                        )
                    if step.get("terminal_validator") is True:
                        raise RegistryError(
                            f"Event {event_name!r} step {step_label!r} (index {index}) cannot "
                            "combine 'requires' with 'terminal_validator: true' -- a terminal "
                            "validator runs outside the gated step loop"
                        )
                    for prerequisite in requires:
                        if prerequisite not in seen_step_names:
                            raise RegistryError(
                                f"Event {event_name!r} step {step_label!r} (index {index}) "
                                f"'requires' names {prerequisite!r}, which is not an EARLIER "
                                "step of the same event (a step can only require a step that "
                                "runs before it, never itself or a later one)"
                            )
                        required_by.setdefault(prerequisite, str(step_label))
                if isinstance(step.get("name"), str):
                    seen_step_names.append(step["name"])

            # AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001): a step that another
            # step `requires` exists to GATE that step. If it could also carry an
            # `override_env`, the override would suppress its failure and the gate
            # would stop gating -- exactly the defect Toji IMPL-002 found in the
            # three resource-gate-wait steps. Refuse the combination at load time,
            # so the property is enforced by the registry loader, not by a comment.
            for gate_step in steps:
                gate_name = gate_step.get("name")
                if not (isinstance(gate_name, str) and gate_name in required_by):
                    continue
                if gate_step.get("override_env") is not None:
                    raise RegistryError(
                        f"Event {event_name!r} step {gate_name!r} is a prerequisite of step "
                        f"{required_by[gate_name]!r} (via 'requires') and therefore cannot "
                        "declare 'override_env': an override would suppress the failure the "
                        "prerequisite exists to enforce (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001)"
                    )
                # SEC-COORDREQUIRES-9.13.0-P2-001 (Megumi Tier 3 F1): a prerequisite
                # must be a step whose failure ALWAYS fails the event. If it were
                # optional (`required` not explicitly true) or `non_blocking`, its
                # failure would not fail the event; the dependent would be skipped
                # and the dependent's own override_env would clear ITS failure flag,
                # so the event would report success -- a failed admission laundered
                # into an event-level success. Only an EXPLICIT `required: true`
                # counts (an absent key defaults from the event's fail_soft setting,
                # which a future edit could silently flip).
                if gate_step.get("non_blocking"):
                    raise RegistryError(
                        f"Event {event_name!r} step {gate_name!r} is a prerequisite of step "
                        f"{required_by[gate_name]!r} (via 'requires') and therefore cannot "
                        "be 'non_blocking': its failure must always fail the event "
                        "(SEC-COORDREQUIRES-9.13.0-P2-001)"
                    )
                if gate_step.get("required") is not True:
                    raise RegistryError(
                        f"Event {event_name!r} step {gate_name!r} is a prerequisite of step "
                        f"{required_by[gate_name]!r} (via 'requires') and therefore must "
                        "declare 'required: true': a prerequisite whose failure does not "
                        "fail the event would let a dependent's override report success "
                        "after a failed prerequisite (SEC-COORDREQUIRES-9.13.0-P2-001)"
                    )
                # SEC-COORDREQUIRES-9.13.0-P3-001 (Megumi Tier 3 F2): a detached step
                # reports status "launched" the moment it is spawned. That proves a
                # process started, not that it finished or passed, so it can never
                # genuinely gate anything.
                if gate_step.get("detach"):
                    raise RegistryError(
                        f"Event {event_name!r} step {gate_name!r} is a prerequisite of step "
                        f"{required_by[gate_name]!r} (via 'requires') and therefore cannot "
                        "be 'detach: true': a detached step only proves it was spawned, "
                        "never that it finished or passed (SEC-COORDREQUIRES-9.13.0-P3-001)"
                    )

            # IMPL-001: two invariants enforced here, at LOAD time, rather
            # than left to silently do the wrong thing at runtime:
            #   1. at most one 'terminal_validator: true' step per event
            #      (there is only one "after record" execution slot);
            #   2. it must be that event's LAST configured step (anything
            #      else would make "terminal" a lie about ordering intent,
            #      even though only the flagged step is actually deferred).
            # A terminal_validator step can never affect the event's
            # recorded success/failure (it runs after that decision is
            # already made and saved), so combining it with `required: true`
            # is rejected as a misleading contradiction, mirroring the
            # non_blocking+required guard above.
            if len(terminal_validator_hits) > 1:
                names = ", ".join(repr(name) for _, name in terminal_validator_hits)
                raise RegistryError(
                    f"Event {event_name!r} defines more than one 'terminal_validator: true' "
                    f"step ({names}) -- at most one is allowed per event (IMPL-001)"
                )
            if terminal_validator_hits:
                index, step_label = terminal_validator_hits[0]
                if index != len(steps):
                    raise RegistryError(
                        f"Event {event_name!r} step {step_label!r} (index {index} of "
                        f"{len(steps)}) sets 'terminal_validator: true' but is not the "
                        "event's LAST step -- a terminal validator must be the final "
                        "configured step (IMPL-001)"
                    )
                validator_step = steps[index - 1]
                if validator_step.get("required") is True:
                    raise RegistryError(
                        f"Event {event_name!r} step {step_label!r} cannot combine "
                        "'terminal_validator: true' with 'required: true' -- a terminal "
                        "validator runs AFTER the event's result is already recorded and "
                        "can never affect success/failure, so 'required: true' is "
                        "misleading (IMPL-001)"
                    )
        return data

    def run_event(
        self,
        event_name: str,
        *,
        strict: bool = False,
        dry_run: bool = False,
        json_output: bool = False,
    ) -> int:
        """Run one registry event and return a process-style exit code."""
        started_at = self._now()
        registry = self.load_registry()
        events = registry["events"]
        if event_name not in events:
            raise RegistryError(f"Unknown event: {event_name}")

        defaults = registry.get("defaults", {}) if isinstance(registry.get("defaults"), dict) else {}
        event_cfg = events[event_name]
        event_fail_soft = bool(event_cfg.get("fail_soft", defaults.get("fail_soft", True)))
        fail_closed = strict or not event_fail_soft
        all_steps = event_cfg["steps"]

        # IMPL-001 (Toji audit 2026-07-30): a step opts in as this event's
        # SOLE terminal validator via `terminal_validator: true`
        # (load_registry() guarantees at most one per event, and that it is
        # the event's LAST configured step). That step is excluded from the
        # main loop below and is instead run AFTER self._record_result()
        # has persisted this event's own outcome to project-state.json --
        # closing the gap where the coordinator's own bookkeeping write was
        # itself always the true last project-state.json mutation of any
        # event, occurring AFTER a step that was supposed to describe the
        # terminal state. See the finding for the full reproduction:
        # validation-state.json recorded a project-state.json checksum/seq
        # that the coordinator's own post-loop _record_result() call
        # immediately superseded, regardless of step order.
        terminal_validator_step = None
        steps: list[dict[str, Any]] = []
        for step in all_steps:
            if step.get("terminal_validator") is True:
                terminal_validator_step = step
            else:
                steps.append(step)

        results: list[dict[str, Any]] = []
        success = True
        # A14-1 (FEAT-CORTEXMANDATORY-9.13.0-001, USER ruling D83, 2026-09-06):
        # per-event evidence trail of every break-glass override that fired
        # this run -- persisted into project-state.json::script_orchestration
        # via _event_summary() so a human/Toji reading orchestration history
        # can see an override fired without grepping stderr logs.
        overrides_used: list[dict[str, str]] = []
        # AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001): per step name, whether
        # EVERY execution of that name this event finished with a RAW success --
        # the raw status, never the override-adjusted `failed` below, so an
        # override can never satisfy a `requires`.
        step_ok_by_name: dict[str, bool] = {}

        for step in steps:
            unmet = self._unmet_requirements(step, step_ok_by_name)
            if unmet:
                # The prerequisite did not pass: the step is NOT LAUNCHED. This
                # is checked before anything else and on the raw outcome, so it
                # holds for fail-soft events (no loop break) and regardless of
                # any override_env on the prerequisite or on this step.
                step_result = self._skipped_step_result(step, unmet)
            else:
                step_result = self._dry_step_result(step) if dry_run else self._run_step(step, defaults)
            results.append(step_result)
            step_name_key = str(step.get("name") or step["command"][0])
            step_ok_by_name[step_name_key] = (
                step_ok_by_name.get(step_name_key, True)
                and step_result["status"] in ("success", "launched")
            )
            required = bool(step.get("required", not event_fail_soft))
            # DESIGN-001 (Toji audit 2026-07-29): a step may opt out of the
            # EVENT-level fail-closed policy entirely via `non_blocking: true`.
            # Without this, an event-level `fail_soft: false` makes even a
            # `required: false` optional-tail step both break the loop AND
            # mark the whole event failed -- the step's own `required` flag
            # cannot preserve an optional failure under a fail-closed event
            # (see script_dependencies.yaml's session-transfer event: this is
            # exactly what made cortex-medium/cortex-distill/validation-refresh
            # fail-closed in practice despite being documented as optional).
            # `non_blocking` is opt-in per step and changes NOTHING for any
            # step that does not set it -- existing events/tests are
            # unaffected. `--strict` is an explicit, stronger CLI override and
            # always wins over `non_blocking` (belt-and-braces semantics
            # unchanged for events that document `--strict` as a stricter
            # invocation mode).
            non_blocking = bool(step.get("non_blocking", False)) and not strict
            step_fail_closed = False if non_blocking else fail_closed
            step_required = False if non_blocking else required
            # BUG-CORTEX-008 R5: "launched" (a detach: true step that was
            # successfully spawned off-path) is a SUCCESS outcome — the step
            # returned immediately by design, not because it failed. Only the
            # spawn itself failing (status "failure", see _run_detached_step)
            # counts against the event.
            failed = step_result["status"] not in ("success", "launched")
            # A14-1 (FEAT-CORTEXMANDATORY-9.13.0-001, USER ruling D83,
            # 2026-09-06): a step's `override_env` (validated at
            # load_registry() time -- see the RegistryError guard above) is
            # consulted ONLY here, ONLY on an actual failure. This is the
            # SINGLE choke point every session-lifecycle event already runs
            # through, so pointing `override_env` at a different name in the
            # yaml cannot silently change behavior without someone actually
            # setting that named env var. Firing the override converts this
            # step's failure into a recorded, loud, non-blocking pass: it can
            # no longer mark the event failed or trigger a fail-closed break,
            # but the raw step status/exit_code are left untouched (only the
            # EVENT-level consequence of the failure is suppressed) so the
            # evidence of what actually happened is never lost.
            override_env = step.get("override_env")
            if unmet:
                # AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001): a step that was
                # SKIPPED because a prerequisite did not pass is never "degraded
                # to a pass" the way a failed Cortex step is. With the step's
                # override_env set, the operator's authorization to skip the
                # Cortex work is recorded loudly (stderr + overrides_used + the
                # step result), but the PREREQUISITE's own failure is untouched
                # and still fails the event -- the override cannot suppress a
                # failed resource admission. Without the override the skipped
                # step is itself a failure of the event.
                failed = True
                if override_env and os.environ.get(override_env, "").strip() == "1":
                    failed = False
                    step_result["override_used"] = True
                    step_result["override_env"] = override_env
                    step_result["warning"] = (
                        f"step not launched: prerequisite {', '.join(unmet)} did not pass; "
                        f"{override_env}=1 authorizes skipping this step but does NOT "
                        "suppress the prerequisite's failure"
                    )
                    overrides_used.append(
                        {
                            "step": step.get("name", "?"),
                            "override_env": override_env,
                            "reason": "prerequisite-unmet:" + ",".join(unmet),
                        }
                    )
                    print(
                        f"OVERRIDE: event {event_name!r} step {step.get('name', '?')!r} "
                        f"NOT LAUNCHED: prerequisite {', '.join(unmet)} did not pass and "
                        f"{override_env}=1 is set, so this step is skipped. The override "
                        "does NOT bypass a failed resource admission: the prerequisite's "
                        "failure still fails this event "
                        "(ISS-CORTEXSKIPGATEBYPASS-9.13.0-001)",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"[SCRIPT-COORDINATOR] event {event_name!r} step "
                        f"{step.get('name', '?')!r} NOT LAUNCHED: prerequisite "
                        f"{', '.join(unmet)} did not pass. No override bypasses a failed "
                        "prerequisite; fix the cause (e.g. a busy machine) and re-run.",
                        file=sys.stderr,
                    )
            elif failed and override_env and os.environ.get(override_env, "").strip() == "1":
                failed = False
                step_result["override_used"] = True
                step_result["override_env"] = override_env
                step_result["warning"] = (
                    f"step failed but {override_env}=1 is set; degraded to a "
                    "recorded, non-blocking pass (D83 break-glass, "
                    "FEAT-CORTEXMANDATORY-9.13.0-001)"
                )
                overrides_used.append({"step": step.get("name", "?"), "override_env": override_env})
                print(
                    f"OVERRIDE: event {event_name!r} step {step.get('name', '?')!r} "
                    f"failed but {override_env}=1 is set; degrading to a loud, "
                    "non-blocking pass (D83 break-glass, FEAT-CORTEXMANDATORY-9.13.0-001)",
                    file=sys.stderr,
                )
            if failed and (step_fail_closed or step_required):
                success = False
                # SEC-RECALLDENSEDL-9.13.0-P2-001 (Megumi Finding B,
                # remediating AMD10-53): a step that declares override_env
                # but was NOT overridden above (the "if failed and
                # override_env and ...== '1'" branch did not fire), and
                # whose failure is about to actually block/fail this event,
                # should name that break-glass explicitly rather than
                # leaving the operator to discover it by reading source or
                # CLAUDE.md's override registry -- the SAME "name it
                # instead of hiding it" idea cortex_trigger.py's own
                # 'status'-step message already applies one layer down,
                # generalized here to this single choke point so it
                # benefits every override_env-bearing step (cortex-recall
                # included), not just this one failure mode.
                if override_env and not step_result.get("override_used") and not unmet:
                    print(
                        f"[SCRIPT-COORDINATOR] event {event_name!r} step "
                        f"{step.get('name', '?')!r} failed "
                        f"({step_result.get('status', '?')}) and is "
                        "required/fail-closed. If this is a genuinely "
                        "Cortex-unavailable install, the break-glass for "
                        f"THIS single invocation is: set {override_env}=1 "
                        "(per-command, never globally or in CI) -- see "
                        "CLAUDE.md's override registry.",
                        file=sys.stderr,
                    )
                if step_fail_closed:
                    break
            elif failed:
                step_result["warning"] = (
                    "optional step failed under fail-soft event"
                    if not non_blocking
                    else "non_blocking step failed; does not affect overall event status"
                )

        result = {
            "event": event_name,
            "started_at": started_at,
            "finished_at": self._now(),
            "success": success,
            "status": "success" if success else "failure",
            "fail_soft": event_fail_soft,
            "strict": strict,
            "dry_run": dry_run,
            "steps": results,
            "overrides_used": overrides_used,
        }
        # ISS-COORDSKIPFIELD-9.13.0-001: the skipped/failed index outcome as its OWN event-level field (the first
        # step that reported one), present only when a step reported one.
        for _step_result in results:
            if _step_result.get("index_outcome"):
                result["index_outcome"] = _step_result["index_outcome"]
                break

        if not dry_run:
            self._record_result(result)

        if terminal_validator_step is not None:
            # Runs strictly AFTER self._record_result() above -- this is the
            # entire fix. Its result is appended to `result["steps"]` ONLY
            # for this call's printed/returned output (operator visibility);
            # it is never persisted via a second _record_result() call, since
            # doing so would just reproduce the exact post-record mutation
            # this ordering exists to close. Its outcome can therefore never
            # retroactively change `success`/`status` above -- a failure
            # here only WARNS loudly, per Toji's explicit recommendation
            # that a failing terminal validator must never fail an
            # already-completed event.
            validator_result = (
                self._dry_step_result(terminal_validator_step)
                if dry_run
                else self._run_step(terminal_validator_step, defaults)
            )
            validator_failed = validator_result["status"] not in ("success", "launched")
            if validator_failed:
                validator_result["warning"] = (
                    "terminal validator step failed; it runs AFTER this event's own "
                    "result was recorded (IMPL-001) and therefore can never affect "
                    "this event's recorded success/status -- investigate separately"
                )
                print(
                    f"WARNING: event {event_name!r} terminal validator step "
                    f"{validator_result['name']!r} failed (status="
                    f"{validator_result['status']!r}); this does not affect the "
                    "already-recorded event outcome (IMPL-001)",
                    file=sys.stderr,
                )
            result["steps"].append(validator_result)

        self._print_result(result, as_json=json_output)

        # UI-74: last-step-only, fail-soft SIEM emission. Fires strictly
        # AFTER _record_result() (and the terminal_validator step, if any)
        # -- the true last actions of this event -- and ONLY for a genuine
        # (non-dry-run) run of a release-gate event. See
        # _emit_release_gate_siem_event()'s own docstring for the
        # orchestration-verdict-vs-per-check design rationale.
        if not dry_run and event_name in _RELEASE_GATE_EVENTS:
            self._emit_release_gate_siem_event(event_name, success)

        return 0 if success else 1

    def _emit_release_gate_siem_event(self, event_name: str, success: bool) -> None:
        """UI-74: emit ONE `gate.result` SIEM event describing THIS RUN's own
        aggregate verdict for a release-gate event (SIEM design §5.1
        `release_gate` row: "After each pre-release/pre-publish gate step").

        DESIGN CHOICE, DISCLOSED (task-UI-74-report.md §2): one event per gate
        RUN, not one event per individual step (`validate-protocol`,
        `assert-version`, `check-notice-presence`, ...). Every step already
        has its own pass/fail outcome captured in
        `project-state.json::script_orchestration` (via `_record_result()`,
        called just before this method), and at least one step
        (`validate-protocol.py`) is itself an independently-wired
        `protocol_validation` SIEM emitter. Re-emitting each step a second
        time from here would be per-check spam against a SIEM feed whose
        whole point is a small number of high-signal events -- the
        ORCHESTRATION layer's own terminal verdict (this method) IS
        `release_gate`'s "gate result" per SIEM design §5.1's own framing
        ("Runs as: dzp-publish / CI process" -- this coordinator, via
        `dzp.py event pre-release`/`pre-publish`, literally is that process).

        Called ONLY for `event_name in _RELEASE_GATE_EVENTS`, ONLY on a
        genuine (non-dry-run) run, and ONLY after `_record_result()` has
        already persisted this run's own outcome -- an emission failure here
        must never be able to affect what gets recorded. Never raises: wraps
        the call in its own try/except on top of `siem_emit.emit()`'s
        internal fail-soft boundary (SIEM design §5.4), so even a call-site
        failure (e.g. a test/patch that replaces `emit` itself with a raiser,
        bypassing `emit()`'s own catch) can never propagate into
        `run_event()`'s return value.
        """
        if _siem_emit is None:
            return
        try:
            _siem_emit.emit(
                event_class="gate",
                type="gate.result",
                severity="info" if success else "error",
                source_component="release_gate",
                outcome="pass" if success else "fail",
                repo_root=self.repo_root,
            )
        except Exception:
            pass

    def status(self, *, json_output: bool = False) -> int:
        """Print coordinator registry and last-run status."""
        registry_ok = True
        registry_error = None
        try:
            registry = self.load_registry()
        except Exception as exc:  # noqa: BLE001 - status should report all registry failures
            registry_ok = False
            registry_error = str(exc)
            registry = {"events": {}}

        state = self._load_project_state()
        orchestration = state.get("script_orchestration", {})
        payload = {
            "registry_ok": registry_ok,
            "registry_error": registry_error,
            "registry": self._display(self.registry_path),
            "events": sorted(registry.get("events", {}).keys()),
            "last_event": orchestration.get("last_event"),
            "last_updated": orchestration.get("last_updated"),
            "last_status_by_event": orchestration.get("last_status_by_event", {}),
        }
        if json_output:
            print(json.dumps(payload, indent=2))
        else:
            print(f"registry: {'ok' if registry_ok else 'error'} ({payload['registry']})")
            if registry_error:
                print(f"error: {registry_error}")
            print("events: " + ", ".join(payload["events"]))
            print(f"last_event: {payload['last_event'] or 'none'}")
        return 0 if registry_ok else 1

    def doctor(self, *, json_output: bool = False) -> int:
        """Validate registry shape and command targets."""
        checks: list[str] = []
        warnings: list[str] = []
        errors: list[str] = []

        try:
            registry = self.load_registry()
            checks.append(f"registry loaded: {self._display(self.registry_path)}")
        except Exception as exc:  # noqa: BLE001
            registry = {"events": {}}
            errors.append(str(exc))

        if not self.project_state_path.exists():
            errors.append(f"missing state file: {self._display(self.project_state_path)}")
        else:
            checks.append(f"state file present: {self._display(self.project_state_path)}")

        for event_name, event_cfg in registry.get("events", {}).items():
            for step in event_cfg.get("steps", []):
                command = step["command"]
                target = self._command_target(command)
                if target is None:
                    continue
                if not target.exists():
                    if self._is_unshipped_maintainer_target(target):
                        # BUG-DOCTORCONSUMERNOISE-9.13.0-001: scripts/distro/** is
                        # maintainer-only tooling that is intentionally never
                        # shipped. On a consumer install (no scripts/distro/
                        # directory at all) a step targeting it is an expected
                        # absence, not a defect. A maintainer tree (directory
                        # present) with a missing file stays an error below.
                        checks.append(
                            f"{event_name}/{step.get('name', command[0])}: "
                            f"maintainer-only, not shipped ({self._display(target)})"
                        )
                    else:
                        note = ""
                        if self._maintainer_assumed and rel_is_distro(target, self):
                            note = (" (git could not answer, so this install was assumed to be a "
                                    "maintainer tree; run doctor where git works to confirm)")
                        errors.append(f"{event_name}/{step.get('name', command[0])}: missing {self._display(target)}{note}")
                elif not self._is_inside_repo(target):
                    errors.append(f"{event_name}/{step.get('name', command[0])}: target escapes repo")
                else:
                    checks.append(f"{event_name}/{step.get('name', command[0])}: {self._display(target)}")

        if os.environ.get("DZP_AGENT", "").lower() == "gojo":
            warnings.append("DZP_AGENT=gojo is advisory only; it is not used as an authorization boundary")

        warnings.extend(self._commit_msg_hook_findings())

        payload = {
            "status": "error" if errors else ("warning" if warnings else "ok"),
            "checks": checks,
            "warnings": warnings,
            "errors": errors,
        }
        if json_output:
            print(json.dumps(payload, indent=2))
        else:
            print(f"doctor: {payload['status']}")
            for item in checks:
                print(f"ok: {item}")
            for item in warnings:
                print(f"warning: {item}")
            for item in errors:
                print(f"error: {item}")
        return 1 if errors else 0

    def _commit_msg_hook_findings(self) -> list[str]:
        """AMD10-133 (ISS-COMMITMSGRESULT-9.13.0-001, Sukuna: 'nothing verifies
        commit-msg is installed'): on a MAINTAINER tree only, report when the
        commit-message result-trace hook is not installed in this clone's hooks
        directory, or is stale against scripts/git-hooks/commit-msg. The hook
        source is pruned from published distributions, so a consumer install
        (no source) reports nothing. Warnings only -- never fails doctor."""
        src = self.repo_root / "scripts" / "git-hooks" / "commit-msg"
        if not src.is_file() or not self._has_maintainer_marker():
            return []
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.repo_root), "rev-parse", "--path-format=absolute",
                 "--git-path", "hooks/commit-msg"],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return ["commit-msg result-trace hook: could not ask git where hooks live, so install state is UNKNOWN"]
        if proc.returncode != 0 or not proc.stdout.strip():
            return ["commit-msg result-trace hook: not a git work tree, so install state is UNKNOWN"]
        dest = Path(proc.stdout.strip())
        fix = "run scripts/install-git-hooks.sh (or .ps1) to install it"
        if not dest.is_file():
            return [f"commit-msg result-trace hook is not installed ({dest}); quoted test results in commit messages are NOT being traced -- {fix}"]
        try:
            want = src.read_bytes().replace(b"\r\n", b"\n")
            have = dest.read_bytes().replace(b"\r\n", b"\n")
        except OSError as exc:
            return [f"commit-msg result-trace hook: could not read it ({exc}); install state is UNKNOWN"]
        if want != have:
            return [f"commit-msg result-trace hook is stale against scripts/git-hooks/commit-msg ({dest}) -- {fix}"]
        return []

    # P2-b (Megumi Tier-3 bundle review, v9.10.1): scripts/distro/** is
    # intentionally maintainer-only tooling that never ships in the public
    # distro (see scripts/distro/distro.gitignore + publish-manifest.yaml).
    # Used by _missing_script_diagnostic() to distinguish that specific,
    # documented case from any other missing script.
    _DISTRO_MAINTAINER_ONLY_PREFIX = "scripts/distro/"

    def _is_unshipped_maintainer_target(self, target: Path) -> bool:
        """True when `target` is a missing scripts/distro/** path on an install
        that has no scripts/distro/ directory at all (a consumer install; the
        directory is maintainer-only and never ships). False for every other
        missing path, including a missing file inside an existing
        scripts/distro/ (a real defect on a maintainer tree)."""
        try:
            rel = target.resolve().relative_to(self.repo_root).as_posix()
        except ValueError:
            return False
        if not rel.startswith(self._DISTRO_MAINTAINER_ONLY_PREFIX):
            return False
        return not self._has_maintainer_marker()

    _MAINTAINER_MARKER = "scripts/distro/publish-manifest.yaml"
    # Set when git could not answer on a git checkout and maintainer was ASSUMED
    # (so the doctor error can say so instead of looking like a plain missing file).
    _maintainer_assumed = False

    def _has_maintainer_marker(self) -> bool:
        """BUG-DOCTORDISTROBOUNDARY-9.13.0-001: positive evidence that this is the
        maintainer (dev) tree, not a consumer install. The marker is the same one
        the pre-commit hook's bug-report intake gate uses: scripts/distro/
        publish-manifest.yaml, git-tracked dev tooling that a genuine consumer
        install never receives. Absence of scripts/distro/ alone proves nothing,
        because a maintainer tree that lost the directory would then look like a
        consumer, so the marker is looked up in two places that fail differently:
        the working-tree file, and git's index (which survives the directory being
        deleted). If git cannot answer but this is a git checkout, assume
        maintainer (loud) rather than consumer (quiet)."""
        if (self.repo_root / self._MAINTAINER_MARKER).is_file():
            return True
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.repo_root), "ls-files", "--", self._MAINTAINER_MARKER],
                capture_output=True, text=True, timeout=10,
            )
            if proc.returncode == 0:
                return bool(proc.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            pass
        if (self.repo_root / ".git").exists():
            self._maintainer_assumed = True
            return True
        return False

    def _missing_script_diagnostic(self, command: list[str]) -> str | None:
        """Return a clear diagnostic message if `command` targets a script
        path that does not exist on disk, or None if the target exists (or
        the command has no resolvable file target at all, e.g. a bare `-c`
        inline script — subprocess handles that exactly as before).

        Without this check, `pre-release`/`pre-publish` running
        scripts/distro/assert_version.py or check_version_stamps.py on a
        consumer install (where scripts/distro/** is deliberately unshipped)
        hit subprocess.run() launching a REAL Python interpreter against a
        nonexistent script path — surfacing Python's own raw "can't open
        file ... No such file or directory" as the failure. That is
        undiagnosable for a consumer with no way to know this tooling is
        intentionally absent. Fail-closed semantics are UNCHANGED by this
        helper — the caller (_run_step) still reports "failure"; only the
        message differs, and only for a genuinely missing target.
        """
        target = self._command_target(command)
        if target is None or target.exists():
            return None
        try:
            rel = target.resolve().relative_to(self.repo_root).as_posix()
        except ValueError:
            rel = str(target)
        if rel.startswith(self._DISTRO_MAINTAINER_ONLY_PREFIX):
            return (
                f"maintainer-only tooling not present in this install: {rel} "
                "(scripts/distro/** is intentionally unshipped in the public "
                "DZP distro — see scripts/distro/publish-manifest.yaml). This "
                "event is documented as maintainer-only; see AI_INSTRUCTIONS.md."
            )
        return f"script not found: {rel}"

    def _run_step(self, step: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
        name = str(step.get("name") or step["command"][0])
        command = self._normalize_command(step["command"])

        # P2-b: a step targeting a script that does not exist on disk fails
        # with a clear diagnostic instead of a raw subprocess file-not-found
        # error. The step still FAILS either way (fail-closed preserved) —
        # a dev checkout where the script genuinely exists is unaffected.
        missing_diagnostic = self._missing_script_diagnostic(command)
        if missing_diagnostic is not None:
            return {
                "name": name,
                "command": self._display_command(command),
                "status": "failure",
                "exit_code": None,
                "duration_seconds": 0.0,
                "stdout": "",
                "stderr": missing_diagnostic,
            }

        # BUG-CORTEX-008 R5 (2026-07-18): a `detach: true` step short-circuits to
        # a fire-and-forget spawn instead of the blocking subprocess.run(timeout=)
        # path below. This is what removes embedding-delta-bound Cortex re-index
        # steps from the session-lifecycle critical path — see
        # _run_detached_step()/_spawn_detached() and the step's `timeout_seconds`
        # comment in script_dependencies.yaml (kept as the detach-DISABLED
        # fallback, i.e. only consulted if `detach` is ever removed/false).
        if step.get("detach"):
            return self._run_detached_step(name, command)

        # ISS-CORTEXCEILINGTUNABLE-9.13.0-001 (AMD15-2, USER ruling D119): a
        # 'cortex-medium' step's applied timeout honors
        # protocol.config.yaml's cortex.index_timeout_seconds override, if
        # configured -- see _resolve_step_timeout()'s docstring. (AMD10-99: the
        # required 'cortex-recall' step likewise honors
        # cortex.recall_timeout_seconds.)
        timeout = int(self._resolve_step_timeout(step, defaults))
        env = os.environ.copy()
        for key, value in step.get("env", {}).items():
            env[str(key)] = str(value)

        # Force UTF-8 on both the child's stdout/stderr pipe (PYTHONUTF8=1 makes
        # the child's own I/O layer use UTF-8 instead of the OS default, e.g.
        # cp1252 on Windows) AND our capture side (encoding= / errors=).
        env.setdefault("PYTHONUTF8", "1")
        # AMD10-53 (R6, ISS-COORDOUTPUTDROP-9.13.0-001): a step may opt out of
        # the OUTPUT_LIMIT truncation for its own captured stdout via
        # `passthrough_stdout: true` -- both the printed (non-JSON) form and
        # the persisted-in-THIS-dict --json form read from the SAME `stdout`
        # value, so exempting it here covers both without a second code path.
        # stderr is NEVER exempted (out of this row's scope; truncation there
        # is unchanged). project-state.json's persisted summary
        # (_event_summary(), below) never includes stdout at all regardless
        # of this flag -- confirmed unaffected by this change.
        passthrough_stdout = bool(step.get("passthrough_stdout", False))
        started = time.monotonic()
        try:
            proc = subprocess.run(
                command,
                cwd=self.repo_root,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
            status = "success" if proc.returncode == 0 else "failure"
            step_result = {
                "name": name,
                "command": self._display_command(command),
                "status": status,
                "exit_code": proc.returncode,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout": self._compact(proc.stdout, passthrough=passthrough_stdout),
                "stderr": self._compact(proc.stderr),
            }
            # ISS-COORDSKIPFIELD-9.13.0-001: read from the RAW stderr, before the output limit can cut the line.
            # SEC-OUTCOMELINEFORGE-9.13.0-P3-001: and only for the step that runs cortex_trigger.py.
            outcome_match = (
                _INDEX_OUTCOME_LINE_RE.search(proc.stderr or "") if self._is_trigger_command(command) else None
            )
            if outcome_match:
                step_result["index_outcome"] = outcome_match.group(1)
            return step_result
        except subprocess.TimeoutExpired as exc:
            return {
                "name": name,
                "command": self._display_command(command),
                "status": "timeout",
                "exit_code": None,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout": self._compact(exc.stdout, passthrough=passthrough_stdout),
                "stderr": self._compact(exc.stderr),
                "timeout_seconds": timeout,
            }

    def _run_detached_step(self, name: str, command: list[str]) -> dict[str, Any]:
        """BUG-CORTEX-008 R5 (2026-07-18): launch `command` fully detached from the
        coordinator process and return immediately with status "launched"
        (exit_code None) instead of blocking on subprocess.run(timeout=...).

        Root cause this closes: the pre-R5 synchronous `cortex-high`/`cortex-medium`
        Cortex re-index steps at session-end/session-update are embedding-DELTA-
        bound (not corpus-size-bound), so the ONE run immediately after a heavy
        session's largest content delta chronically blew even a generously raised
        timeout — independent of --level. Detaching removes the step from the
        session-lifecycle critical path entirely rather than racing a bigger
        timeout budget. See internal-docs/Patch Report/Bug Report/
        BUG-CORTEX-008-sessionend-high-rebuild-timeout-2026-07-13.md §11.

        Single-flight safety: this adds NO new concurrency hazard. Cortex's own
        index.lock (cortex/store.py, mtime-TTL self-healing per v9.4.1) already
        serializes concurrent index runs — a detached step racing a still-running
        prior detached run, or a synchronous `cortex-high --strict` release gate,
        simply observes the lock via Cortex's existing lock semantics (skip/wait),
        exactly as two ordinary sequential invocations would.

        Scope discipline: only `detach: true` steps take this path (opt-in per
        step in script_dependencies.yaml — currently session-end.cortex-medium and
        session-update.cortex-medium). The `cortex-high --strict` gates in
        pre-release/pre-publish/post-migration/post-rotation are deliberately NOT
        detached — those are infrequent, user-initiated gates where a synchronous,
        must-complete rebuild is the correct (and desired fail-closed) behavior.
        """
        started = time.monotonic()
        try:
            self._spawn_detached(command, name)
            return {
                "name": name,
                "command": self._display_command(command),
                "status": "launched",
                "exit_code": None,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout": "",
                "stderr": "",
                "detached": True,
                "log_file": self._display(self.detached_log),
            }
        except OSError as exc:
            # Spawn itself failed (e.g. interpreter/script missing) — this is a
            # genuine failure, distinct from "launched successfully and running
            # off-path". Reported as "failure" so required:true/fail-closed
            # events still catch it; the detach steps in script_dependencies.yaml
            # are required: false (fail-soft), so this degrades gracefully.
            return {
                "name": name,
                "command": self._display_command(command),
                "status": "failure",
                "exit_code": None,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout": "",
                "stderr": f"detach launch failed: {exc}",
            }

    def _rotate_detached_log_if_needed(self) -> None:
        """v9.10.2 item-5 carried note: single-backup, size-based rotation for
        the rolling detached-step log (`.protocol-state/logs/cortex-detached.log`).

        Every `detach: true` step (currently session-update/session-end's
        cortex-medium, BUG-CORTEX-008 R5) appends to this one file forever;
        without a cap it grows unbounded over the life of a repo. When the
        live log exceeds `self._detached_log_max_bytes`, it is renamed to a
        single `.1` backup (overwriting any prior backup) before the caller
        appends its new entry -- mirroring the well-understood
        `logging.handlers.RotatingFileHandler(backupCount=1)` scheme, with no
        daemon/scheduler involved (checked inline at each detached spawn).

        Fail-soft by design: ANY error here (permissions, a concurrent writer
        holding the file open on Windows, etc.) is swallowed. A rotation
        failure must never block a detached spawn -- avoiding exactly that
        kind of blocking is the entire point of detaching a step in the first
        place. On failure, the coordinator simply keeps appending to the
        oversized file until a future spawn's rotation attempt succeeds.
        """
        try:
            if not self.detached_log.exists():
                return
            if self.detached_log.stat().st_size <= self._detached_log_max_bytes:
                return
            backup = self.detached_log.with_suffix(
                self.detached_log.suffix + DETACHED_LOG_BACKUP_SUFFIX
            )
            if backup.exists():
                backup.unlink()
            self.detached_log.replace(backup)
        except OSError:
            pass

    def _spawn_detached(self, command: list[str], name: str) -> None:
        """Launch `command` as a fully detached child process that survives this
        coordinator process's exit (BUG-CORTEX-008 R5, 2026-07-18).

        Platform detachment:
          - Windows: CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS so the child is
            not part of the coordinator's console/process group and is not killed
            when the coordinator (or its parent shell) exits.
          - POSIX: start_new_session=True (setsid) for the equivalent detachment.

        stdin is DEVNULL (no interactive input possible/expected). stdout+stderr
        are appended to the gitignored rolling log DETACHED_LOG so failures
        remain observable even though the coordinator no longer waits on the
        child. The log file handle is opened, written to (a timestamped header),
        and closed in this method; the child receives its own duplicated file
        descriptor at process-creation time (standard subprocess.Popen behavior),
        so closing our copy afterward does not affect the child's ability to keep
        writing to it.
        """
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._rotate_detached_log_if_needed()
        env = os.environ.copy()
        env.setdefault("PYTHONUTF8", "1")
        kwargs: dict[str, Any] = {
            "cwd": self.repo_root,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            )
        else:
            kwargs["start_new_session"] = True

        with open(self.detached_log, "a", encoding="utf-8") as log_file:
            log_file.write(f"\n=== {self._now()} :: {name} :: {' '.join(command)} ===\n")
            log_file.flush()
            subprocess.Popen(command, stdout=log_file, stderr=subprocess.STDOUT, **kwargs)

    @staticmethod
    def _unmet_requirements(step: dict[str, Any], step_ok_by_name: dict[str, bool]) -> list[str]:
        """AMD10-123 (ISS-CORTEXSKIPGATEBYPASS-9.13.0-001): names from this step's
        `requires` that did NOT finish with a raw success earlier in this event --
        failed, timed out, or were themselves skipped. A name with no recorded
        result counts as unmet (fail closed). Empty list means the step may launch."""
        requires = step.get("requires")
        if not requires:
            return []
        return [name for name in requires if not step_ok_by_name.get(name, False)]

    def _skipped_step_result(self, step: dict[str, Any], unmet: list[str]) -> dict[str, Any]:
        """Result for a step that was NOT launched because a `requires` prerequisite
        did not pass. status "skipped" is never "success"/"launched", so it can
        never satisfy a further `requires` and is recorded as a non-pass."""
        command = self._normalize_command(step["command"])
        reason = "prerequisite did not pass: " + ", ".join(unmet)
        return {
            "name": str(step.get("name") or step["command"][0]),
            "command": self._display_command(command),
            "status": "skipped",
            "exit_code": None,
            "duration_seconds": 0.0,
            "stdout": "",
            "stderr": "",
            "skipped_reason": reason,
        }

    def _dry_step_result(self, step: dict[str, Any]) -> dict[str, Any]:
        command = self._normalize_command(step["command"])
        return {
            "name": str(step.get("name") or step["command"][0]),
            "command": self._display_command(command),
            "status": "success",
            "exit_code": 0,
            "dry_run": True,
            "stdout": "",
            "stderr": "",
        }

    def _normalize_command(self, command: list[str]) -> list[str]:
        if command[0] in {"python", "python3"}:
            return [sys.executable] + command[1:]
        return command

    def _is_trigger_command(self, command: list[str]) -> bool:
        """True when `command` runs cortex_trigger.py (the only producer of the index-outcome line). Same
        normalisation as every other command check, so `python <path>` and an absolute interpreter path both match."""
        try:
            target = self._command_target(command)
        except (OSError, ValueError, IndexError):
            return False
        return target is not None and target.name == _TRIGGER_SCRIPT_NAME

    def _command_target(self, command: list[str]) -> Path | None:
        normalized = self._normalize_command(command)
        if not normalized:
            return None
        if Path(normalized[0]).resolve() == Path(sys.executable).resolve() and len(normalized) > 1:
            candidate = Path(normalized[1])
        else:
            candidate = Path(normalized[0])
        if candidate.is_absolute():
            return candidate.resolve()
        if candidate.suffix:
            return (self.repo_root / candidate).resolve()
        return None

    def _record_result(self, result: dict[str, Any]) -> None:
        state = self._load_project_state()
        orchestration = state.setdefault("script_orchestration", {})
        orchestration["_schema_version"] = 1
        orchestration["last_updated"] = result["finished_at"]
        orchestration["last_event"] = result["event"]
        event_summary = self._event_summary(result)
        events = orchestration.setdefault("events", [])
        if not isinstance(events, list):
            events = []
            orchestration["events"] = events
        events.append(event_summary)
        del events[:-MAX_EVENTS]
        by_event = orchestration.setdefault("last_status_by_event", {})
        if not isinstance(by_event, dict):
            by_event = {}
            orchestration["last_status_by_event"] = by_event
        by_event[result["event"]] = event_summary
        self._save_project_state(state)

    def _event_summary(self, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "event": result["event"],
            "finished_at": result["finished_at"],
            "success": result["success"],
            "status": result["status"],
            "fail_soft": result["fail_soft"],
            "steps": [
                {
                    "name": step["name"],
                    "status": step["status"],
                    "exit_code": step["exit_code"],
                    "duration_seconds": step.get("duration_seconds"),
                    **(
                        {"override_used": True, "override_env": step["override_env"]}
                        if step.get("override_used")
                        else {}
                    ),
                    # AMD10-123: why a step was not launched (status "skipped").
                    **(
                        {"skipped_reason": step["skipped_reason"]}
                        if step.get("skipped_reason")
                        else {}
                    ),
                    # ISS-COORDSKIPFIELD-9.13.0-001: the step's own skipped/failed index outcome.
                    **(
                        {"index_outcome": step["index_outcome"]}
                        if step.get("index_outcome")
                        else {}
                    ),
                }
                for step in result["steps"]
            ],
            # A14-1 (FEAT-CORTEXMANDATORY-9.13.0-001): event-level evidence
            # trail of every break-glass override that fired this run.
            "overrides_used": result.get("overrides_used", []),
            # ISS-COORDSKIPFIELD-9.13.0-001: event-level skipped/failed index outcome (absent when none).
            **({"index_outcome": result["index_outcome"]} if result.get("index_outcome") else {}),
        }

    def _load_project_state(self) -> dict[str, Any]:
        if ProjectStateManager is not None and self.project_state_path.exists():
            return ProjectStateManager(self.repo_root).load_project_state()
        if not self.project_state_path.exists():
            return {}
        with self.project_state_path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def _save_project_state(self, state: dict[str, Any]) -> None:
        if ProjectStateManager is not None:
            ProjectStateManager(self.repo_root).save_project_state(state)
            return
        self.project_state_path.parent.mkdir(parents=True, exist_ok=True)
        with self.project_state_path.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
            handle.write("\n")

    def _print_result(self, result: dict[str, Any], *, as_json: bool, stream: Any = None) -> None:
        """Print this event's result. `stream` defaults to `sys.stdout` (the
        real invocation path); tests may pass a fake stream directly to
        exercise encoding-failure recovery without monkeypatching global
        state. Every print goes through `_safe_print()`
        (ISS-COORDPRINTCRASH-9.13.0-001): a destination-codec encoding
        failure here must never raise, because it runs strictly AFTER
        `_record_result()` has already persisted this event's outcome --
        see `run_event()`."""
        if as_json:
            _safe_print(json.dumps(result, indent=2), file=stream)
            return
        _safe_print(f"event {result['event']}: {result['status']}", file=stream)
        for step in result["steps"]:
            _safe_print(f"  {step['name']}: {step['status']} ({step['exit_code']})", file=stream)
            # AMD10-53 (R6, ISS-COORDOUTPUTDROP-9.13.0-001): print each step's
            # own captured stdout beneath its status line -- previously this
            # method printed ONLY the status line, so a session-start recall's
            # actual output never reached the invoking agent in non-JSON mode
            # at all (Sukuna's diagnosis finding 2). Indented for readability;
            # a step with no captured stdout (empty string, e.g. a detached
            # step) prints nothing extra.
            stdout = step.get("stdout")
            if stdout:
                for line in stdout.splitlines():
                    _safe_print(f"    {line}", file=stream)

    def _display_command(self, command: list[str]) -> list[str]:
        display = []
        for part in command:
            path = Path(part)
            if path.is_absolute() and self._is_inside_repo(path):
                display.append(self._display(path))
            else:
                display.append(part)
        return display

    def _display(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self.repo_root)).replace("\\", "/")
        except ValueError:
            return str(path).replace("\\", "/")

    def _is_inside_repo(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.repo_root)
            return True
        except ValueError:
            return False

    def _compact(self, value: str | bytes | None, *, passthrough: bool = False) -> str:
        """AMD10-53 (R6): `passthrough=True` skips the OUTPUT_LIMIT
        truncation entirely (still strips leading/trailing whitespace) --
        used ONLY for a step's own `passthrough_stdout: true` yaml flag.
        Default unchanged for every existing caller (stderr, and stdout on
        every step that does not opt in)."""
        if value is None:
            return ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        value = value.strip()
        if passthrough or len(value) <= OUTPUT_LIMIT:
            return value
        return value[:OUTPUT_LIMIT] + "...[truncated]"

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DZP script orchestration coordinator")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY), help="Path to script dependency registry")
    sub = parser.add_subparsers(dest="command", required=True)

    event = sub.add_parser("event", help="Run a lifecycle event")
    event.add_argument("event_name")
    event.add_argument("--strict", action="store_true", help="Treat the event as fail-closed")
    event.add_argument("--dry-run", action="store_true", help="Show steps without executing")
    event.add_argument("--json", action="store_true", help="Print JSON result")

    status = sub.add_parser("status", help="Show registry and last event status")
    status.add_argument("--json", action="store_true")

    doctor = sub.add_parser("doctor", help="Validate coordinator setup")
    doctor.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    coordinator = ScriptCoordinator(registry_path=args.registry)
    try:
        if args.command == "event":
            return coordinator.run_event(
                args.event_name,
                strict=args.strict,
                dry_run=args.dry_run,
                json_output=args.json,
            )
        if args.command == "status":
            return coordinator.status(json_output=args.json)
        if args.command == "doctor":
            return coordinator.doctor(json_output=args.json)
    except RegistryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
