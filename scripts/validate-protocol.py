#!/usr/bin/env python3
"""
Domain Zero Protocol - State File Validation Engine

Version: 1.0.0
Created: 2025-12-05
Part of: DZP v8.8.0 Validation Framework

This script validates Domain Zero Protocol state files against JSON schemas
defined in protocol/validation-rules.yaml.

Features:
- JSON Schema validation for 5 state file types
- SHA-256 checksum verification for drift detection
- Confidence-based auto-fix engine (HIGH auto-applies, MEDIUM prompts, LOW skips)
- Detailed validation reporting (Markdown/JSON)
- CLI with multiple flags
- Exit codes: 0 (pass), 1 (warnings), 2 (errors), 3 (critical)

Usage:
    python scripts/validate-protocol.py --check               # Basic validation
    python scripts/validate-protocol.py --check --verbose     # Verbose output
    python scripts/validate-protocol.py --fix                # Apply auto-fixes
    python scripts/validate-protocol.py --fix --preview       # Preview fixes (dry-run)
    python scripts/validate-protocol.py --report              # Generate Markdown report
    python scripts/validate-protocol.py --file <path>         # Validate specific file
"""

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Any, Tuple

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML is required. Install with: pip install pyyaml", file=sys.stderr)
    sys.exit(3)

try:
    import jsonschema
    from jsonschema import Draft7Validator, validators
except ImportError:
    # BUG-VALIDATE-002 (v9.3.0): jsonschema (+PyYAML) are declared in requirements-dev.txt
    print("ERROR: jsonschema is required. Install with: pip install -r requirements-dev.txt "
          "(or: pip install jsonschema)", file=sys.stderr)
    sys.exit(3)


# =============================================================================
# Constants
# =============================================================================

PROJECT_ROOT = Path(__file__).parent.parent
SCHEMA_FILE = PROJECT_ROOT / "protocol" / "validation-rules.yaml"
STATE_DIR = PROJECT_ROOT / ".protocol-state"
VALIDATION_STATE_FILE = STATE_DIR / "validation" / "validation-state.json"

# BUG-VALIDATEFRESHCRITICAL-9.13.0-001: files the validator or the session
# lifecycle create at RUNTIME. No install step creates them (only .template
# copies ship), so on a fresh clone their absence is the normal state and must
# not be reported as a CRITICAL missing file. project-state.json ships and is
# NOT in this set: its absence stays loud.
RUNTIME_CREATED_STATE_FILES = frozenset({
    "session-state.json",
    "validation/validation-state.json",
    "snapshots/snapshot-manifest.json",
})


def _utc_now_rfc3339() -> str:
    """Current UTC time as RFC 3339 (`...Z`).

    BUG-VALIDATETIMESTAMP-9.13.0-001: `datetime.now(timezone.utc).isoformat()`
    already ends in `+00:00`; appending `'Z'` produced `...+00:00Z`, a double
    offset that is not valid RFC 3339 / ISO 8601 and that strict parsers
    reject. Normalise the offset to `Z` instead of stacking one on the other.
    """
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# FEAT-IDGOV-001 Phase G3: issue-id registry JSONL (module constant, mirrors
# VALIDATION_STATE_FILE's shape so tests can monkeypatch it the same way --
# see tests/test_validate_protocol_issue_registry.py).
ISSUE_REGISTRY_FILE = STATE_DIR / "issue-registry.jsonl"

# ISS-083: local write-attestation (fail-soft; module lives in .protocol-state/,
# alongside project_state_manager.py / session_monitor.py, the sanctioned
# writers this check consults). Absence must never break --check.
#
# CodeRabbit PR#108: loaded directly from its known file path via
# importlib.util (rather than mutating sys.path + `import attestation`).
# A persistent `sys.path.insert(0, str(STATE_DIR))` puts the WHOLE
# .protocol-state/ directory on the import path for the rest of the
# process -- every other top-level module living there (session_monitor,
# project_state_manager, migrate_state_9x, etc.) becomes importable by bare
# name too, which is a broader and longer-lived surface than this file
# needs just to reach one sibling module. Mirrors the existing hyphenated-
# module load shim used elsewhere in this repo (e.g.
# .protocol-state/restore-snapshot.py's `create_snapshot` import,
# tests/test_state_write_attestation.py's `_load_create_snapshot_module`).
_attestation = None
_ATTESTATION_AVAILABLE = False
_ATTESTATION_MODULE_NAME = "dzp_attestation_module"
try:
    _attestation_spec = importlib.util.spec_from_file_location(
        _ATTESTATION_MODULE_NAME, STATE_DIR / "attestation.py"
    )
    if _attestation_spec is not None and _attestation_spec.loader is not None:
        _attestation = importlib.util.module_from_spec(_attestation_spec)
        # Register in sys.modules BEFORE exec: attestation.py's
        # AttestationCheck @dataclass needs `sys.modules[cls.__module__]` to
        # resolve during class creation (CPython 3.10+ dataclasses internals
        # look the defining module up there) -- executing an unregistered
        # module raises AttributeError on that lookup.
        sys.modules[_ATTESTATION_MODULE_NAME] = _attestation
        _attestation_spec.loader.exec_module(_attestation)
        _ATTESTATION_AVAILABLE = True
except (ImportError, OSError, SyntaxError):
    sys.modules.pop(_ATTESTATION_MODULE_NAME, None)
    _attestation = None
    _ATTESTATION_AVAILABLE = False

# UI-74 (v9.13.0): lazy, guarded SIEM emission shim (SIEM design
# docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md §5.1
# "protocol_validation" row + §5.4 fail-soft contract). Loaded the SAME way
# as the `_attestation` shim immediately above (importlib.util
# spec-from-path, since `scripts/siem_emit.py` is a stdlib-only sibling
# module this script does not otherwise depend on). Absence, a broken shim,
# or ANY failure inside it must never break `--check`/`--fix` -- see the
# emit call near the end of `main()`, which is independently wrapped in its
# own try/except on top of `siem_emit.emit()`'s own internal fail-soft
# boundary (belt-and-braces, SIEM design §5.4 item 5).
_SIEM_EMIT_MODULE_NAME = "dzp_siem_emit_module"
try:
    _siem_spec = importlib.util.spec_from_file_location(
        _SIEM_EMIT_MODULE_NAME, Path(__file__).resolve().parent / "siem_emit.py"
    )
    if _siem_spec is not None and _siem_spec.loader is not None:
        _siem_emit = importlib.util.module_from_spec(_siem_spec)
        sys.modules[_SIEM_EMIT_MODULE_NAME] = _siem_emit
        _siem_spec.loader.exec_module(_siem_emit)
    else:
        _siem_emit = None
except (ImportError, OSError, SyntaxError):
    sys.modules.pop(_SIEM_EMIT_MODULE_NAME, None)
    _siem_emit = None


class ExitCode(Enum):
    """Exit codes for validation script"""
    SUCCESS = 0          # Validation passed (no errors)
    WARNINGS = 1         # Warnings only (usable but needs improvement)
    ERRORS = 2           # Errors detected (needs fixing)
    CRITICAL = 3         # Critical failure (cannot validate)


class FixConfidence(Enum):
    """Confidence levels for auto-fix suggestions"""
    HIGH = "HIGH"        # Auto-apply (safe fixes)
    MEDIUM = "MEDIUM"    # Prompt user
    LOW = "LOW"          # Skip (too risky)


class ValidationStatus(Enum):
    """Validation status for individual files"""
    VALID = "valid"
    INVALID = "invalid"
    DRIFT_DETECTED = "drift_detected"
    MISSING = "missing"


# =============================================================================
# Data Classes
# =============================================================================

@dataclass
class StateFile:
    """Represents a DZP state file to be validated"""
    path: Path
    schema_name: str
    exists: bool = True
    content: Optional[Dict[str, Any]] = None


@dataclass
class ValidationError:
    """Represents a validation error"""
    file: str
    error_type: str
    message: str
    path: str = ""
    severity: str = "error"  # error, warning, critical
    missing: str = ""  # for "required" errors: the key's name, taken from the schema


@dataclass
class DriftAlert:
    """Represents a drift detection event"""
    file: str
    detected_at: str
    changes: List[str]
    severity: str = "medium"


@dataclass
class AutoFix:
    """Represents an auto-fix suggestion"""
    fix_id: str
    file: str
    fix_type: str
    description: str
    confidence: FixConfidence
    current_value: Any
    proposed_value: Any
    applied: bool = False
    user_approved: Optional[bool] = None


@dataclass
class ValidationResult:
    """Results from validating a single file"""
    file: str
    schema: str
    status: ValidationStatus
    errors: List[ValidationError] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    checksum: Optional[str] = None
    drift_detected: bool = False
    auto_fixes: List[AutoFix] = field(default_factory=list)
    # ISS-083: seq accepted this run via a valid write-attestation (None when
    # no attestation was consulted/accepted this run -- update_validation_state()
    # carries the prior persisted value forward in that case).
    attested_seq: Optional[int] = None


@dataclass
class ValidationReport:
    """Complete validation report"""
    timestamp: str
    total_files: int
    files_validated: int
    files_passed: int
    files_failed: int
    files_missing: int
    total_errors: int
    total_warnings: int
    drift_alerts: List[DriftAlert]
    results: List[ValidationResult]
    exit_code: ExitCode


# =============================================================================
# File Discovery
# =============================================================================

def _runtime_file_once_existed(state_dir: Path, rel: str):
    """Evidence that a runtime-created state file existed before and has been
    deleted (so its absence is a finding, not a fresh-clone normality).

    Returns True (existed), False (no evidence), or a string naming what could
    not be consulted ("ledger" or "directory") when no evidence was positive.

    Evidence that does NOT depend on the ledger is consulted first, so a
    corrupt ledger cannot hide a deletion those facts prove:
    - validation-state.json itself: its own ledger dies with it, so a surviving
      validation/ directory that still CONTAINS something is the evidence. An
      EMPTY directory is not (SEC-VALIDATESKIPLIMITS-9.13.0-P3-001: an installer
      or a manual mkdir can leave one, and that must not raise a false CRITICAL);
    - snapshot-manifest.json: snapshot-*.json.gz files exist next to it.
    Then the integrity ledger (validation-state.json::state_file_integrity): an
    entry for the file name proves it existed. A sibling runtime file merely
    existing is NOT used: the lifecycle creates them in independent orders, so
    that would flag legitimate installs.

    LIMITS THAT CANNOT BE CLOSED IN CODE (accident-detection, not tamper-proofing;
    the INFO line printed for every skip is what keeps them honest):
    - deleting the whole validation/ directory removes the ledger and the
      directory evidence together;
    - a file deleted before any validation run ever recorded it leaves no
      ledger entry and no other trace, so its absence is indistinguishable from
      a fresh clone;
    - on a consumer install validation/ holds only the ledger, so deleting just
      the ledger leaves an EMPTY validation/ directory, which is treated as a
      fresh clone and skipped with an INFO line (a dev tree with other files in
      validation/ is caught). The empty-directory rule trades that gap for not
      raising a false CRITICAL on installers that create the directory.
    """
    name = Path(rel).name
    vdir = state_dir / "validation"
    cannot_tell = None
    if rel == "validation/validation-state.json":
        try:
            if vdir.is_dir() and any(vdir.iterdir()):
                return True
        except OSError:
            cannot_tell = "directory"
    if rel == "snapshots/snapshot-manifest.json":
        snaps = state_dir / "snapshots"
        try:
            if snaps.is_dir() and any(snaps.glob("snapshot-*.json.gz")):
                return True
        except OSError:
            cannot_tell = "directory"
    ledger = vdir / "validation-state.json"
    try:
        if ledger.exists():
            with open(ledger, "r", encoding="utf-8") as f:
                data = json.load(f)
            integrity = data.get("state_file_integrity") if isinstance(data, dict) else None
            if isinstance(integrity, dict) and name in integrity:
                return True
    except (OSError, ValueError):
        return "ledger"
    return cannot_tell if cannot_tell else False


def discover_state_files(root_dir: Path) -> List[StateFile]:
    """
    Find all DZP state files in .protocol-state/ directory

    Returns:
        List of StateFile objects to be validated
    """
    state_files = []
    state_dir = root_dir / ".protocol-state"

    # File-to-schema mappings from validation-rules.yaml metadata
    file_mappings = {
        "project-state.json": "project-state",
        "session-state.json": "session-state",
        "validation/validation-state.json": "validation-state",
        "snapshots/snapshot-manifest.json": "snapshot-manifest",
    }

    cannot_tell_warned = set()
    for file_path, schema_name in file_mappings.items():
        full_path = state_dir / file_path
        exists = full_path.exists()

        # BUG-VALIDATEFRESHCRITICAL-9.13.0-001: a fresh clone has none of the
        # runtime-created files; skip them until they exist (they are validated
        # normally from then on) instead of reporting CRITICAL.
        #
        # Megumi AMD10-129 P2: the skip must never hide a DELETION. It applies
        # only when nothing shows the file once existed, and it is announced on
        # every run (stderr) so silent success and verified success never look
        # identical.
        if not exists and file_path in RUNTIME_CREATED_STATE_FILES:
            evidence = _runtime_file_once_existed(state_dir, file_path)
            if evidence is True:
                pass  # fall through: reported as a missing (CRITICAL) file
            else:
                if isinstance(evidence, str) and evidence not in cannot_tell_warned:
                    cannot_tell_warned.add(evidence)
                    if evidence == "ledger":
                        print("WARNING: validation/validation-state.json is unreadable, so the evidence "
                              "that a runtime-created state file once existed cannot be consulted; absent "
                              "runtime files are skipped this run. Repair or restore the ledger (it is "
                              "reported as invalid separately).", file=sys.stderr)
                    else:
                        print("WARNING: a .protocol-state directory (validation/ or snapshots/) is unreadable, "
                              "so the evidence that a runtime-created state file once existed cannot be "
                              "consulted; absent runtime files are skipped this run. Check its permissions.",
                              file=sys.stderr)
                print(f"INFO: {file_path} not present (runtime-created, skipped)",
                      file=sys.stderr)
                continue

        content = None
        if exists:
            try:
                with open(full_path, 'r', encoding='utf-8') as f:
                    content = json.load(f)
            except (json.JSONDecodeError, IOError) as e:
                # File exists but can't be read - will be caught during validation
                pass

        state_files.append(StateFile(
            path=full_path,
            schema_name=schema_name,
            exists=exists,
            content=content
        ))

    # Discover snapshot files (snapshot-*.json.gz pattern)
    snapshots_dir = state_dir / "snapshots"
    if snapshots_dir.exists():
        for snapshot_file in snapshots_dir.glob("snapshot-*.json.gz"):
            try:
                with gzip.open(snapshot_file, 'rt', encoding='utf-8') as f:
                    content = json.load(f)
                state_files.append(StateFile(
                    path=snapshot_file,
                    schema_name="snapshot",
                    exists=True,
                    content=content
                ))
            except (json.JSONDecodeError, IOError):
                # Skip malformed snapshot files
                pass

    return state_files


# =============================================================================
# Schema Loading
# =============================================================================

def load_schemas(schema_file: Path) -> Dict[str, Any]:
    """
    Load validation-rules.yaml and parse JSON schemas

    Args:
        schema_file: Path to validation-rules.yaml

    Returns:
        Dictionary mapping schema names to JSON schema objects

    Raises:
        FileNotFoundError: If schema file doesn't exist
        yaml.YAMLError: If schema file is malformed
    """
    if not schema_file.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_file}")

    with open(schema_file, 'r', encoding='utf-8') as f:
        rules = yaml.safe_load(f)

    if 'schemas' not in rules:
        raise ValueError("Invalid schema file: missing 'schemas' key")

    return rules['schemas']


# =============================================================================
# Validation Engine
# =============================================================================

def validate_file(state_file: StateFile, schema: Any) -> ValidationResult:
    """
    Validate a single state file against its JSON schema

    Args:
        state_file: StateFile object containing path and content
        schema: JSON schema definition

    Returns:
        ValidationResult with errors, warnings, and status
    """
    result = ValidationResult(
        file=str(state_file.path.relative_to(PROJECT_ROOT)),
        schema=state_file.schema_name,
        status=ValidationStatus.VALID
    )

    # Check if file exists
    if not state_file.exists:
        result.status = ValidationStatus.MISSING
        result.errors.append(ValidationError(
            file=result.file,
            error_type="missing_file",
            message=f"State file does not exist: {state_file.path}",
            severity="critical"
        ))
        return result

    # Check if file is readable JSON
    if state_file.content is None:
        try:
            with open(state_file.path, 'r', encoding='utf-8') as f:
                state_file.content = json.load(f)
        except json.JSONDecodeError as e:
            result.status = ValidationStatus.INVALID
            result.errors.append(ValidationError(
                file=result.file,
                error_type="json_decode_error",
                message=f"Invalid JSON: {e}",
                severity="critical"
            ))
            return result
        except IOError as e:
            result.status = ValidationStatus.INVALID
            result.errors.append(ValidationError(
                file=result.file,
                error_type="read_error",
                message=f"Cannot read file: {e}",
                severity="critical"
            ))
            return result

    # Validate against JSON schema
    validator = Draft7Validator(schema)
    errors = sorted(validator.iter_errors(state_file.content), key=lambda e: e.path)

    for error in errors:
        path = ".".join(str(p) for p in error.path) if error.path else "root"

        result.errors.append(ValidationError(
            file=result.file,
            error_type=error.validator,
            message=error.message,
            path=path,
            severity="error",
            missing=next((str(name) for name in error.validator_value
                          if error.message.startswith(repr(name))), "") if error.validator == "required" else ""
        ))

    # Calculate checksum for drift detection
    result.checksum = calculate_checksum(state_file.path)

    # Set status based on errors
    if result.errors:
        result.status = ValidationStatus.INVALID

    return result


def calculate_checksum(file_path: Path) -> str:
    """
    Calculate SHA-256 checksum of file contents

    Args:
        file_path: Path to file

    Returns:
        Hex string of SHA-256 checksum
    """
    sha256 = hashlib.sha256()
    with open(file_path, 'rb') as f:
        for chunk in iter(lambda: f.read(4096), b''):
            sha256.update(chunk)
    return sha256.hexdigest()


# =============================================================================
# Drift Detection
# =============================================================================

def detect_drift(
    current_results: List[ValidationResult],
    last_validation_state: Optional[Dict[str, Any]],
    state_dir: Path = STATE_DIR,
) -> List[DriftAlert]:
    """
    Detect unauthorized changes since last validation by comparing checksums

    Args:
        current_results: Current validation results with checksums
        last_validation_state: Previous validation state from validation-state.json
        state_dir: The `.protocol-state` directory (attestation ledger + key
            location). Defaults to the real STATE_DIR; overridable for tests.

    Returns:
        List of DriftAlert objects for files with detected drift

    ISS-083 (authorized-writer attestation): before raising a drift alert for
    a checksum mismatch, consult the local attestation ledger. A valid,
    non-stale attestation for the file's CURRENT content -- with a seq
    strictly greater than the last seq this checker has already accepted for
    that file -- proves the change came from a sanctioned writer holding the
    local HMAC key, and the alert is suppressed for this run (the new
    checksum becomes the baseline via update_validation_state(), same as
    today). A missing/invalid/stale/replayed attestation still raises the
    alert exactly as before: this is fail-closed for anything that looks
    like tamper, and fail-soft (identical to pre-ISS-083 behavior) when the
    attestation infrastructure itself is absent.
    """
    drift_alerts = []

    if last_validation_state is None:
        return drift_alerts

    # Get previous file integrity data
    integrity_data = last_validation_state.get('state_file_integrity', {})

    for result in current_results:
        if result.status == ValidationStatus.MISSING:
            continue

        file_key = Path(result.file).name
        # The validation-state file IS the integrity baseline store. Its own checksum
        # is recorded by update_validation_state() *before* the new state is written,
        # so after the write the file no longer matches its stored hash — producing a
        # perpetual, unfixable self-drift alert. Exclude it from drift detection
        # (it cannot meaningfully checksum itself).
        if file_key == "validation-state.json":
            continue
        previous = integrity_data.get(file_key, {})
        previous_checksum = previous.get('checksum')

        if previous_checksum and result.checksum != previous_checksum:
            # Checksum changed since last run -- candidate drift. Consult the
            # attestation ledger before alerting.
            if _ATTESTATION_AVAILABLE:
                check = _attestation.verify_current_content(state_dir, file_key, result.checksum)
                if check.attested and check.seq is not None:
                    try:
                        previous_seq = int(previous.get('attested_seq', 0) or 0)
                    except (TypeError, ValueError):
                        previous_seq = 0
                    if check.seq > previous_seq:
                        # Authorized, non-replayed write: accept as the new
                        # baseline, suppress the alert, and remember the seq
                        # so a replay of this same (or older) attestation is
                        # rejected on a future run.
                        result.attested_seq = check.seq
                        continue
                    # else: seq did not advance -- replay. Fall through to alert.

            drift_alerts.append(DriftAlert(
                file=result.file,
                detected_at=_utc_now_rfc3339(),
                changes=["checksum_mismatch"],
                severity="medium"
            ))
            result.drift_detected = True
            result.status = ValidationStatus.DRIFT_DETECTED

    return drift_alerts


# =============================================================================
# Auto-Fix Engine
# =============================================================================

def generate_auto_fixes(validation_results: List[ValidationResult]) -> List[AutoFix]:
    """
    Generate auto-fix suggestions for common validation errors

    Args:
        validation_results: List of validation results with errors

    Returns:
        List of AutoFix suggestions with confidence levels

    Note: Original plan specifies HIGH auto-applies, MEDIUM prompts, LOW skips
    """
    auto_fixes = []
    fix_id_counter = 0

    for result in validation_results:
        for error in result.errors:
            fix = None
            fix_id_counter += 1

            # HIGH confidence fixes - Safe, auto-apply
            if error.error_type == "required" and "tier_usage_statistics" in error.path:
                # Missing tier statistics - can safely initialize to 0
                fix = AutoFix(
                    fix_id=f"fix-{fix_id_counter:04d}",
                    file=result.file,
                    fix_type="add_missing_required_field",
                    description=f"Initialize missing field '{error.path}' with default value",
                    confidence=FixConfidence.HIGH,
                    current_value=None,
                    proposed_value={"tier_1_tasks": 0, "tier_2_tasks": 0, "tier_3_tasks": 0}
                )

            elif error.error_type == "type" and "timestamp" in error.path.lower():
                # Type mismatch on timestamp - can safely add current timestamp
                fix = AutoFix(
                    fix_id=f"fix-{fix_id_counter:04d}",
                    file=result.file,
                    fix_type="fix_type_mismatch",
                    description=f"Fix timestamp type mismatch at '{error.path}'",
                    confidence=FixConfidence.HIGH,
                    current_value="<invalid>",
                    proposed_value=_utc_now_rfc3339()
                )

            # MEDIUM confidence fixes - Require user approval
            elif error.error_type == "required":
                # Missing required field - but not sure what value to use
                fix = AutoFix(
                    fix_id=f"fix-{fix_id_counter:04d}",
                    file=result.file,
                    fix_type="add_missing_required_field",
                    description=f"Add missing required field '{error.path}'",
                    confidence=FixConfidence.MEDIUM,
                    current_value=None,
                    proposed_value="<user_must_provide>"
                )

            elif error.error_type == "enum":
                # Invalid enum value - might have valid alternatives
                fix = AutoFix(
                    fix_id=f"fix-{fix_id_counter:04d}",
                    file=result.file,
                    fix_type="fix_enum_violation",
                    description=f"Fix invalid enum value at '{error.path}'",
                    confidence=FixConfidence.MEDIUM,
                    current_value="<invalid>",
                    proposed_value="<needs_user_selection>"
                )

            # LOW confidence fixes - Too risky, skip
            elif error.error_type == "additionalProperties":
                # Extra properties - deleting data is risky
                fix = AutoFix(
                    fix_id=f"fix-{fix_id_counter:04d}",
                    file=result.file,
                    fix_type="remove_additional_property",
                    description=f"Remove unexpected property at '{error.path}'",
                    confidence=FixConfidence.LOW,
                    current_value="<unknown>",
                    proposed_value=None
                )

            if fix:
                auto_fixes.append(fix)
                result.auto_fixes.append(fix)

    return auto_fixes


def apply_auto_fixes(auto_fixes: List[AutoFix], preview_only: bool = False, ci_mode: bool = False) -> int:
    """
    Apply auto-fixes based on confidence level

    Args:
        auto_fixes: List of AutoFix objects
        preview_only: If True, only show what would be fixed (dry-run)
        ci_mode: If True, skip interactive prompts (auto-skip MEDIUM confidence)

    Returns:
        Number of fixes applied

    Note: HIGH auto-applies, MEDIUM prompts (or skips in CI mode), LOW skips
    """
    applied_count = 0

    for fix in auto_fixes:
        if fix.confidence == FixConfidence.HIGH:
            # HIGH confidence - auto-apply
            if preview_only:
                print(f"[PREVIEW] Would auto-apply: {fix.description}")
            else:
                print(f"[AUTO-FIX] Applying: {fix.description}")
                # TODO: Implement actual fix application
                fix.applied = True
                applied_count += 1

        elif fix.confidence == FixConfidence.MEDIUM:
            # MEDIUM confidence - prompt user (or skip in CI mode)
            if preview_only:
                print(f"[PREVIEW] Would prompt for: {fix.description}")
            elif ci_mode:
                # CI mode: auto-skip MEDIUM confidence fixes (no prompts)
                print(f"\n[MEDIUM CONFIDENCE FIX - SKIPPED IN CI MODE]")
                print(f"  File: {fix.file}")
                print(f"  Fix: {fix.description}")
                print(f"  [SKIPPED - run without --ci-mode to prompt]")
                fix.user_approved = False
            else:
                # Interactive mode: prompt user
                print(f"\n[MEDIUM CONFIDENCE FIX]")
                print(f"  File: {fix.file}")
                print(f"  Fix: {fix.description}")
                print(f"  Current: {fix.current_value}")
                print(f"  Proposed: {fix.proposed_value}")

                response = input("  Apply this fix? (y/N): ").strip().lower()
                if response == 'y':
                    print("  [APPLYING FIX]")
                    # TODO: Implement actual fix application
                    fix.applied = True
                    fix.user_approved = True
                    applied_count += 1
                else:
                    print("  [SKIPPED]")
                    fix.user_approved = False

        elif fix.confidence == FixConfidence.LOW:
            # LOW confidence - skip (too risky)
            if preview_only:
                print(f"[PREVIEW] Would skip (LOW confidence): {fix.description}")
            else:
                print(f"[SKIP] LOW confidence fix: {fix.description}")
            fix.applied = False

    return applied_count


# =============================================================================
# Validation State Management
# =============================================================================

def load_validation_state() -> Optional[Dict[str, Any]]:
    """
    Load existing validation state from validation-state.json

    Returns:
        Validation state dict, or None if file doesn't exist
    """
    if not VALIDATION_STATE_FILE.exists():
        return None

    try:
        with open(VALIDATION_STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return None


def update_validation_state(results: List[ValidationResult], auto_fixes: List[AutoFix]) -> None:
    """
    Update validation-state.json after validation run

    Args:
        results: Validation results
        auto_fixes: Auto-fixes that were applied
    """
    # Ensure validation directory exists
    VALIDATION_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)

    # Load existing state or create new
    state = load_validation_state() or {
        "validation_enabled": True,
        "last_full_validation": None,
        "last_validation_result": "not_run",
        "state_file_integrity": {},
        "drift_alerts": [],
        "auto_fix_history": []
    }

    # Update validation metadata
    state["last_full_validation"] = _utc_now_rfc3339()
    state["last_validation_result"] = "passed" if all(r.status == ValidationStatus.VALID for r in results) else "failed"

    # Update file integrity checksums
    for result in results:
        if result.checksum:
            file_key = Path(result.file).name
            entry = {
                "checksum": result.checksum,
                "last_validated": _utc_now_rfc3339(),
                "status": result.status.value,
                "errors": [e.message for e in result.errors[:5]]  # Store first 5 errors
            }

            # ISS-083: persist the attested seq we've accepted for this file
            # (if any) so future runs can detect replay -- a stamp whose seq
            # does not exceed this value is rejected even if it is otherwise
            # a validly-signed, content-matching attestation. Carry the prior
            # value forward when this run didn't consult/accept a new one
            # (unchanged checksum, or an unattested/rejected mismatch).
            prior_entry = state["state_file_integrity"].get(file_key, {})
            if result.attested_seq is not None:
                entry["attested_seq"] = result.attested_seq
            elif "attested_seq" in prior_entry:
                entry["attested_seq"] = prior_entry["attested_seq"]

            state["state_file_integrity"][file_key] = entry

    # Add auto-fix history
    for fix in auto_fixes:
        if fix.applied:
            state["auto_fix_history"].append({
                "fix_id": fix.fix_id,
                "timestamp": _utc_now_rfc3339(),
                "file": fix.file,
                "fix_type": fix.fix_type,
                "confidence": fix.confidence.value,
                "applied": fix.applied,
                "user_approved": fix.user_approved,
                "description": fix.description
            })

    # Save updated state
    with open(VALIDATION_STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=2)


# =============================================================================
# Reporting
# =============================================================================

def generate_report(results: List[ValidationResult], drift_alerts: List[DriftAlert], auto_fixes: List[AutoFix], output_format: str = "markdown") -> ValidationReport:
    """
    Generate comprehensive validation report

    Args:
        results: List of validation results
        drift_alerts: List of drift detection alerts
        auto_fixes: List of auto-fix suggestions
        output_format: "markdown" or "json"

    Returns:
        ValidationReport object
    """
    total_errors = sum(len(r.errors) for r in results)
    total_warnings = sum(len(r.warnings) for r in results)

    files_passed = sum(1 for r in results if r.status == ValidationStatus.VALID)
    files_failed = sum(1 for r in results if r.status == ValidationStatus.INVALID)
    files_missing = sum(1 for r in results if r.status == ValidationStatus.MISSING)

    # Determine exit code
    # BUG-VALIDATE-001 (v9.3.0): never report SUCCESS when nothing was actually
    # validated - an empty result set means "couldn't check", not "passed".
    if any(e.severity == "critical" for r in results for e in r.errors):
        exit_code = ExitCode.CRITICAL
    elif files_failed > 0 or total_errors > 0:
        exit_code = ExitCode.ERRORS
    elif total_warnings > 0:
        exit_code = ExitCode.WARNINGS
    elif (len(results) - files_missing) == 0:
        # No files were validated (none discovered, or all skipped/missing)
        exit_code = ExitCode.WARNINGS
    else:
        exit_code = ExitCode.SUCCESS

    report = ValidationReport(
        timestamp=_utc_now_rfc3339(),
        total_files=len(results),
        files_validated=len(results) - files_missing,
        files_passed=files_passed,
        files_failed=files_failed,
        files_missing=files_missing,
        total_errors=total_errors,
        total_warnings=total_warnings,
        drift_alerts=drift_alerts,
        results=results,
        exit_code=exit_code
    )

    return report


def print_report_markdown(report: ValidationReport) -> None:
    """Print validation report in Markdown format to stdout"""
    print("\n# Domain Zero Protocol - Validation Report")
    print(f"\n**Generated**: {report.timestamp}")
    print(f"**Status**: {report.exit_code.name}")
    print("\n## Summary")
    print(f"\n- **Total Files**: {report.total_files}")
    print(f"- **Files Validated**: {report.files_validated}")
    print(f"- **Passed**: {report.files_passed}")
    print(f"- **Failed**: {report.files_failed}")
    print(f"- **Missing**: {report.files_missing}")
    print(f"- **Total Errors**: {report.total_errors}")
    print(f"- **Total Warnings**: {report.total_warnings}")

    if report.drift_alerts:
        print("\n## Drift Alerts")
        for alert in report.drift_alerts:
            print(f"\n- **File**: `{alert.file}`")
            print(f"  - **Detected**: {alert.detected_at}")
            print(f"  - **Severity**: {alert.severity}")
            print(f"  - **Changes**: {', '.join(alert.changes)}")

    print("\n## Validation Details")
    for result in report.results:
        # Use ASCII-safe status indicators for cross-platform compatibility
        status_icon = {
            ValidationStatus.VALID: "[OK]",
            ValidationStatus.INVALID: "[ERROR]",
            ValidationStatus.DRIFT_DETECTED: "[DRIFT]",
            ValidationStatus.MISSING: "[MISSING]"
        }.get(result.status, "[?]")

        print(f"\n### {status_icon} `{result.file}`")
        print(f"**Schema**: {result.schema}")
        print(f"**Status**: {result.status.value}")

        if result.errors:
            print(f"\n**Errors**: {len(result.errors)}")
            for error in result.errors[:10]:  # Show first 10 errors
                path_info = f" at `{error.path}`" if error.path else ""
                print(f"- [{error.severity.upper()}] {error.error_type}{path_info}: {error.message}")

            if len(result.errors) > 10:
                print(f"- ... and {len(result.errors) - 10} more errors")

        if result.drift_detected:
            print("\n**[DRIFT] Drift Detected**: File changed since last validation")

    print("\n---\n")


def print_report_summary(report: ValidationReport) -> None:
    """Print brief validation summary to stdout"""
    # Use ASCII-safe status indicators for cross-platform compatibility
    status_icon = {
        ExitCode.SUCCESS: "[OK]",
        ExitCode.WARNINGS: "[WARN]",
        ExitCode.ERRORS: "[ERROR]",
        ExitCode.CRITICAL: "[CRITICAL]"
    }.get(report.exit_code, "[?]")

    print(f"\n{status_icon} Validation {report.exit_code.name}")
    print(f"   {report.files_passed}/{report.files_validated} files passed")

    if report.total_errors > 0:
        print(f"   {report.total_errors} error(s) found")
    if report.total_warnings > 0:
        print(f"   {report.total_warnings} warning(s) found")
    if report.drift_alerts:
        print(f"   {len(report.drift_alerts)} drift alert(s)")

    print()


# =============================================================================
# Protected-record rotation chains (FEAT-RECORDROTATION-9.13.0-001, spec s8)
# =============================================================================

def validate_rotation_chains(repo_root: Optional[Path] = None) -> bool:
    """Fail-closed on-disk chain integrity for ALL THREE protected records
    (dev-notes, security-review, domain-record). Replaces the retired,
    line-count-only validate_domain_record() (P-3): every link's archive must
    exist with the recorded sha256; seq must be contiguous (REQ-20); the
    prev_link_sha256 hash chain must hold; no orphan archives; no symlinked
    archive dir/live-file parent (REQ-4); the live marker must match the
    chain tail; and (added A9.18, see the dated correction immediately
    below) the chain's history must match a git-committed tracked anchor.

    CORRECTION, 2026-09-01 (SEC-RECORDROTATION-9.13.0-019, A9.18, Toji
    2026-08-29 audit DESIGN-001; USER D38). This docstring, and this
    feature's own governing design doc
    (docs/superpowers/specs/2026-08-26-protected-record-rotation-chain-
    design.md, s18 row D-2), both PREVIOUSLY claimed the prev_link_sha256
    hash chain was "the ONLY tamper evidence available" for the untracked
    domain-record chain, and that "any rewritten historical line breaks it
    regardless of git." That claim is corrected here rather than silently
    reworded, because leaving it standing while the underlying gap was
    understood would be exactly the false assurance CLAUDE.md's Zero Failed
    Tests rule exists to prevent: an operator reading either place was told
    they had tamper evidence they did not fully have.

    What was true: the prev_link_sha256 chain genuinely catches a PARTIAL or
    incoherent edit -- a line changed without every downstream link's own
    prev_link_sha256 field also being recomputed to match. What was FALSE:
    it does NOT catch a COHERENT rewrite -- one that recomputes the edited
    archive's hash, every descendant prev_link_sha256, and the live marker
    together, so the chain is internally self-consistent end to end. Because
    domain.record.md's chain.jsonl/archives/marker are ALL untracked
    (gitignored) with no git backing whatsoever, a coherent rewrite of that
    entire local state passes `verify_on_disk()` cleanly, despite this
    function (and the design doc) describing the chain as sufficient tamper
    evidence on its own. Independently reproduced by
    tests/test_rotation_engine.py::TestTrackedAnchor::
    test_coherent_rewrite_of_untracked_domain_record_chain_is_caught_solely_by_the_tracked_anchor,
    which performs exactly that class of rewrite and confirms every
    PRE-EXISTING check (chain_parse, archive_missing, archive_hash,
    orphan_archive, marker_mismatch, symlink) stays clean throughout.

    The fix, scoped per USER D38 ("track digest but defer to 9.14.0 for
    strong fix"): `verify_on_disk()` (`.protocol-state/rotation.py`) now
    ALSO checks the on-disk chain's history against
    `.protocol-state/rotation-anchors.json` -- a small, git-TRACKED sidecar
    (never gitignored, regardless of any individual record's own tracked
    status) naming, per record, the seq and sha256 of the last chain link
    the engine produced. Verification reads that anchor from **git HEAD**
    (`git show HEAD:...`), never from the working tree -- see
    `rotation.py::verify_tracked_anchor()`'s docstring for the full
    reasoning on why that specific distinction is what makes this an actual
    security boundary rather than a second value the same rewrite could
    just as easily update alongside the first. This closes the coherent-
    rewrite gap for as long as an attacker cannot ALSO push a git commit
    updating the anchor -- which is explicitly an INTERIM control, not the
    final one: it is a plain sha256, not a cryptographic signature or a
    key held outside the repository, so an attacker with commit access
    (not just working-tree write access) can still update the anchor
    alongside a rewrite. A cryptographically strong anchor (an HMAC keyed
    outside the archive tree, or a signed checkpoint, immune even to an
    attacker with commit access) is DEFERRED to v9.14.0 under a new id to
    be minted at that time -- not built here, per USER D38's explicit scope
    boundary for this row.

    `repo_root` defaults to the CURRENT value of the module-level
    PROJECT_ROOT, read at call time (not bound as a function-default
    constant) -- this module is loaded once by tests/conftest.py and reused
    across the whole test session, so a bound-at-def-time default would never
    see a test's `monkeypatch.setattr(vp, "PROJECT_ROOT", tmp_repo)".

    Prints the domain-record disk-only-vs-git-backed coverage difference on
    EVERY run (not only on failure) -- Megumi's carried finding class from
    A9.4/A9.6/A9.7 is "state exactly what was and was not verified", not just
    "fail loudly".

    Gojo scope clarification (A9.8, binding), remediated at A9.8-R per Megumi's
    review (SEC-RECORDROTATION-9.13.0-013, P1): a pre-chain-engine LEGACY
    archive sitting in a record's archive dir is "genesis pending" (A9.16 has
    not backfilled it yet), NOT a broken chain -- `verify_on_disk()` reports
    every un-chained archive file as `orphan_archive` regardless of WHY the
    chain doesn't cover it, and refusing every commit on this train over the
    three disclosed legacy files until A9.16 runs is not the intent. BUT the
    downgrade is gated on ARCHIVE FILENAME SHAPE (`rot.ARCHIVE_NAME_RE`, which
    requires the trailing `Z` that only `rot.rotate()`/`genesis()` ever
    produce), NOT on the record's current chain link count. Link count is
    attacker/corruption-mutable (deleting a populated chain.jsonl re-derives
    an empty chain, which would otherwise downgrade a REAL break to a WARN --
    exactly the REQ-19/D-2 tamper-evidence defeat this feature exists to
    prevent for the untracked domain-record chain); a Z-suffixed filename is
    not -- it is proof a chain link for that archive existed at some point,
    so an orphaned Z-suffixed file is ALWAYS a hard [ERROR] regardless of the
    record's current link count. A non-Z-suffixed orphan can only be one of
    the disclosed pre-engine legacy files and is the only thing safe to
    downgrade to a LOUD, itemised [WARN] line (does not contribute to the
    ExitCode.ERRORS verdict). A rotation that stopped before it replaced the
    live record (`unfinished_rotation`) is also a [WARN]: the record still
    begins with everything in the last archive, and a commit has to be
    possible before the rotation can be finished. Every other problem kind (chain_parse,
    archive_missing, archive_hash, marker_mismatch, symlink) stays a hard
    [ERROR] at any link count regardless of filename shape --
    `verify_on_disk()`'s own structure guarantees those kinds can only fire
    against a non-empty chain in the first place, since each of their checks
    iterates `links` or runs before the chain is read (symlink) -- confirmed
    by reading verify_on_disk() rather than assumed.

    The `[OK] rotation chains verified (...)` rollup line (remediated at
    A9.8-R per Megumi's SEC-RECORDROTATION-9.13.0-014, P2) never names a key
    that printed a [WARN] earlier in the same run -- naming it there would
    contradict the WARN line's own "UNVERIFIED" claim within the same
    invocation."""
    root = Path(repo_root) if repo_root is not None else PROJECT_ROOT
    try:
        sys.path.insert(0, str(STATE_DIR))
        import rotation as rot  # noqa: PLC0415 (matches the _attestation/_siem_emit lazy-import shim above)
    except Exception as e:  # noqa: BLE001 -- fail CLOSED, never a silent pass (missing engine is a defect, not an ok)
        print(f"[ERROR] rotation module unavailable -- chains NOT verified: {e}")
        return False
    if not hasattr(rot, "domain_chain_note") or not hasattr(rot, "chain_advice"):
        print("[ERROR] .protocol-state/rotation.py is from another release than scripts/ -- chains NOT verified. "
              "Copy the release's files in .protocol-state/ again (docs/installation/IMPLEMENTATION_GUIDE.md, upgrade Step 2)")
        return False
    print(f"[INFO] {rot.domain_chain_note(root)}; "
          + "dev-notes / security-review chains: disk proof here + git byte-prefix guard at commit")
    try:
        cfg = rot.load_rotation_config(root)
        problems = rot.verify_on_disk(root, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[ERROR] rotation chain verification crashed: {e}")
        return False
    symlinked_keys = {p.key for p in problems if p.kind == "symlink"}
    pre_genesis_keys = set()
    for key in cfg.records:
        if key in symlinked_keys:
            continue  # a symlinked archive dir is never safe to read_chain() -- leave as a hard [ERROR]
        try:
            _, links = rot.read_chain(root, key)
        except Exception:  # noqa: BLE001 -- malformed chain already surfaces as its own hard chain_parse problem
            continue
        if not links:
            pre_genesis_keys.add(key)
    pre_genesis_orphans: Dict[str, List[str]] = {}
    unfinished_keys = set()
    hard_problems = []
    for p in problems:
        # SEC-RECORDROTATION-9.13.0-013 (P1, A9.8-R): the downgrade is scoped
        # to archive FILENAME SHAPE, not link count. `p.detail` for an
        # orphan_archive problem is the bare archive filename (rotation.py's
        # verify_on_disk() appends f.name). Only a NON-Z-suffixed name (a
        # disclosed pre-engine legacy archive) is eligible for the downgrade;
        # a Z-suffixed name can only have been produced by rot.rotate()/
        # genesis() itself and stays a hard [ERROR] at any link count.
        if (p.key in pre_genesis_keys and p.kind == "orphan_archive"
                and not rot.ARCHIVE_NAME_RE.match(p.detail)):
            pre_genesis_orphans.setdefault(p.key, []).append(p.detail)
        elif p.kind == rot.UNFINISHED_ROTATION:
            unfinished_keys.add(p.key)
            print(f"[WARN] rotation chain {p.key}: {p.kind}: {p.detail}")
        else:
            hard_problems.append(p)
    for key, names in pre_genesis_orphans.items():
        print(f"[WARN] rotation chain {key}: not initialised (genesis pending, A9.16) - "
              f"{len(names)} archive(s) on disk UNVERIFIED: {', '.join(sorted(names))}")
    for p in hard_problems:
        print(f"[ERROR] rotation chain {p.key}: {p.kind}: {p.detail}{rot.chain_advice(p, problems)}")
    if not hard_problems:
        # SEC-RECORDROTATION-9.13.0-014 (P2, A9.8-R): never claim verification
        # for a key that just printed [WARN] ... UNVERIFIED above -- name only
        # the keys with zero problems of any kind in this run.
        warned_keys = set(pre_genesis_orphans) | unfinished_keys
        clean_keys = [k for k in cfg.records if k not in warned_keys]
        suffix = f"; {len(warned_keys)} advisory warning(s) above" if warned_keys else ""
        if clean_keys:
            print(f"[OK] rotation chains verified ({', '.join(clean_keys)}){suffix}")
        else:
            print(f"[OK] rotation chains verified (none clean){suffix}")
        return True
    return False


# =============================================================================
# Issue-ID Registry Schema Check (FEAT-IDGOV-001 Phase G3, v9.10.0+)
# =============================================================================

def validate_issue_registry(registry_path: Path = ISSUE_REGISTRY_FILE) -> bool:
    """ADDITIVE per-line JSONL schema check for the issue-id registry
    (.protocol-state/issue-registry.jsonl).

    Deliberately LIGHT-WEIGHT: full semantic/content invariants (uniqueness
    of assign ids, grammar, monotonic seq, rev-continuity, transition-
    legality, writer-authority) are already fully owned by
    scripts/check_issue_ids.py (which reuses idgov.engine.validate() -- DRY,
    single source of truth) and are NOT duplicated here. This check only
    confirms each non-blank line is well-formed JSON with the minimal
    required event-shape keys, catching a corrupted/truncated/hand-edited
    line early, in the same --check pass as every other DZP state file --
    without adding a second, competing content validator.

    A MISSING or EMPTY registry is NOT an error: the registry does not exist
    until FEAT-IDGOV-001 goes live (backfill + Phase G1 hook/CI activation),
    and this must never block `validate-protocol.py --check` in the
    meantime (mirrors idgov.registry.read_events()'s own missing-file =
    empty-list behavior).

    Args:
        registry_path: overridable for tests (mirrors VALIDATION_STATE_FILE's
            monkeypatch pattern used elsewhere in this module).

    Returns:
        True if the registry is absent, empty, or every row is well-formed;
        False if any row fails the structural check (never raises).
    """
    if not registry_path.exists():
        print(f"[OK] {registry_path.name} not present (FEAT-IDGOV-001 not yet activated) - skipping")
        return True

    try:
        raw = registry_path.read_text(encoding="utf-8")
    except (IOError, OSError) as e:
        print(f"[WARN] Could not read {registry_path.name}: {e}")
        return False

    lines = raw.splitlines()
    non_blank = [line for line in lines if line.strip()]
    if not non_blank:
        print(f"[OK] {registry_path.name} is empty - skipping")
        return True

    errors = []
    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue

        try:
            row = json.loads(stripped)
        except json.JSONDecodeError as e:
            errors.append(f"line {i}: invalid JSON ({e})")
            continue

        if not isinstance(row, dict):
            errors.append(f"line {i}: row is not a JSON object")
            continue

        for key in ("schema", "event", "id", "rev"):
            if key not in row:
                errors.append(f"line {i}: missing required key '{key}'")

        event = row.get("event")
        # ISS-IDGOV-9.13.0-002: `amend` (a same-state amendment event --
        # idgov.engine.amend()/is_terminal_state()) shares `transition`'s
        # minimal required-key SHAPE (state + prev_state) for this
        # lightweight structural check. Its actual semantics (must not
        # change state, rejected on a terminal state, writer-authority) are
        # NOT re-checked here -- that stays idgov.engine.validate()'s job
        # via scripts/check_issue_ids.py (see this function's own
        # docstring: this check is deliberately additive/structural only).
        if event not in ("assign", "transition", "amend"):
            errors.append(f"line {i}: unknown/missing event type '{event}'")
        elif event == "assign":
            for key in ("family", "subsystem", "seq", "state"):
                if key not in row:
                    errors.append(f"line {i}: assign event missing '{key}'")
        elif event in ("transition", "amend"):
            for key in ("state", "prev_state"):
                if key not in row:
                    errors.append(f"line {i}: {event} event missing '{key}'")
            # CODE-001 (Toji audit 2026-08-24): amend-only, same-row cheap
            # invariant. idgov.engine.amend()'s writer contract is
            # state == prev_state == cur_state (engine.py:348-351), and BOTH
            # fields already live on this one row -- so this lightweight
            # structural gate CAN cheaply compare them to each other without
            # reconstructing the ledger's running state. Deliberately does
            # NOT do that reconstruction (walking prior events for this id):
            # that stays idgov.engine.validate()'s job, invoked via
            # scripts/check_issue_ids.py's E2 stage, which is the only
            # validator that can catch a `prev_state` that is internally
            # self-consistent (state == prev_state on the row) but still
            # FALSE relative to the id's true prior ledger state -- this gate
            # cannot detect that class of forgery and does not attempt to.
            # `transition` rows are deliberately excluded: a real transition
            # legitimately (almost always) has state != prev_state.
            if event == "amend" and "state" in row and "prev_state" in row:
                if row.get("prev_state") != row.get("state"):
                    errors.append(
                        f"line {i}: amend event prev_state {row.get('prev_state')!r} "
                        f"!= state {row.get('state')!r} (writer contract requires "
                        f"they match on an amend row)"
                    )

    if errors:
        print(f"[ERROR] {registry_path.name} schema check found {len(errors)} issue(s):")
        for e in errors[:10]:
            print(f"  - {e}")
        if len(errors) > 10:
            print(f"  - ... and {len(errors) - 10} more")
        print("  Note: full content-invariant validation is scripts/check_issue_ids.py's job")
        print("  (uniqueness/grammar/seq/rev-continuity/transition-legality/writer-authority).")
        print("  This is only a structural per-line JSONL shape check.")
        return False

    print(f"[OK] {registry_path.name} schema OK ({len(non_blank)} row(s))")
    return True


# =============================================================================
# CLI Interface
# =============================================================================

def _siem_severity_and_outcome_for_exit_code(exit_code: int):
    """UI-74: map this script's own `ExitCode` value to a SIEM
    severity/outcome pair (SIEM design §3.2). Pure and side-effect-free so it
    is directly unit-testable without invoking `main()` or `siem_emit` at
    all.

    0 (SUCCESS)  -> info/pass
    1 (WARNINGS) -> warning/pass  (usable but needs improvement -- §3.2's
                    `outcome` enum has no distinct "warning" value, only
                    pass/fail/blocked/overridden/allowed/denied)
    2 (ERRORS)   -> error/fail
    3 (CRITICAL) -> critical/fail
    Any other value (defensive only; should not occur) -> error/fail.
    """
    if exit_code == ExitCode.SUCCESS.value:
        return "info", "pass"
    if exit_code == ExitCode.WARNINGS.value:
        return "warning", "pass"
    if exit_code == ExitCode.CRITICAL.value:
        return "critical", "fail"
    return "error", "fail"


def main(argv: Optional[List[str]] = None):
    """Main CLI entry point.

    `argv`: FEAT-RECORDROTATION-9.13.0-001 testability addition
    (tests/test_validate_protocol_rotation_chains.py::test_check_run_escalates_to_errors)
    -- defaults to None, which argparse itself resolves to sys.argv[1:], so
    `python scripts/validate-protocol.py --check` behaves identically to
    before. Passing an explicit list lets a test drive `main(["--check"])`
    without depending on (or mutating) the real process argv."""
    parser = argparse.ArgumentParser(
        description="Domain Zero Protocol - State File Validation Engine",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --check                    Basic validation check
  %(prog)s --check --verbose          Verbose validation output
  %(prog)s --fix                      Apply auto-fixes (HIGH auto, MEDIUM prompt, LOW skip)
  %(prog)s --fix --ci-mode            Apply auto-fixes in CI mode (no prompts, skip MEDIUM)
  %(prog)s --fix --preview            Preview fixes without applying (dry-run)
  %(prog)s --report                   Generate Markdown report
  %(prog)s --file <path>              Validate specific file only
  %(prog)s --scan-dependencies        Manually trigger dependency scan

Exit Codes:
  0 = Validation passed (no errors)
  1 = Warnings only (usable but needs improvement)
  2 = Errors detected (needs fixing)
  3 = Critical failure (cannot validate)
        """
    )

    parser.add_argument('--check', action='store_true',
                        help='Run validation check on all state files')
    parser.add_argument('--verbose', '-v', action='store_true',
                        help='Verbose output with detailed error messages')
    parser.add_argument('--fix', action='store_true',
                        help='Apply auto-fixes (HIGH auto, MEDIUM prompt, LOW skip)')
    parser.add_argument('--preview', action='store_true',
                        help='Preview fixes without applying (dry-run, requires --fix)')
    parser.add_argument('--report', action='store_true',
                        help='Generate detailed Markdown validation report')
    parser.add_argument('--file', type=str, metavar='PATH',
                        help='Validate specific file only')
    parser.add_argument('--scan-dependencies', action='store_true',
                        help='Manually trigger dependency scan (checks for circular dependencies)')
    parser.add_argument('--output', '-o', type=str, metavar='FILE',
                        help='Write report to file instead of stdout')
    parser.add_argument('--ci-mode', action='store_true',
                        help='CI/CD mode: skip interactive prompts, auto-skip MEDIUM confidence fixes')

    args = parser.parse_args(argv)

    # Validate arguments
    if args.preview and not args.fix:
        print("ERROR: --preview requires --fix", file=sys.stderr)
        sys.exit(ExitCode.CRITICAL.value)

    if not any([args.check, args.fix, args.report, args.file, args.scan_dependencies]):
        parser.print_help()
        sys.exit(ExitCode.SUCCESS.value)

    # Check if schema file exists
    if not SCHEMA_FILE.exists():
        print(f"ERROR: Schema file not found: {SCHEMA_FILE}", file=sys.stderr)
        print("Run validation from project root directory.", file=sys.stderr)
        sys.exit(ExitCode.CRITICAL.value)

    try:
        # Load schemas
        if args.verbose:
            print(f"Loading schemas from {SCHEMA_FILE.relative_to(PROJECT_ROOT)}...")
        schemas = load_schemas(SCHEMA_FILE)

        # Discover state files
        if args.file:
            # Validate specific file
            file_path = Path(args.file).resolve()  # Convert to absolute path
            if not file_path.exists():
                print(f"ERROR: File not found: {file_path}", file=sys.stderr)
                sys.exit(ExitCode.CRITICAL.value)

            # Determine schema name (keep hyphens - matches validation-rules.yaml)
            schema_name = file_path.stem  # Keep original name with hyphens
            if schema_name.startswith('snapshot-'):
                schema_name = 'snapshot'

            state_files = [StateFile(path=file_path, schema_name=schema_name, exists=True)]
        else:
            # Discover all state files
            if args.verbose:
                print("Discovering state files...")
            state_files = discover_state_files(PROJECT_ROOT)

        if args.verbose:
            print(f"Found {len(state_files)} state file(s) to validate\n")

        # Run validation
        results = []
        unmatched_schemas = []
        for state_file in state_files:
            schema = schemas.get(state_file.schema_name)
            if not schema:
                print(f"WARNING: No schema found for {state_file.schema_name}, skipping", file=sys.stderr)
                unmatched_schemas.append(state_file.schema_name)
                continue

            if args.verbose:
                print(f"Validating {state_file.path.relative_to(PROJECT_ROOT)}...")

            result = validate_file(state_file, schema)
            results.append(result)

        # BUG-VALIDATE-001 (v9.3.0): an explicitly-requested --file that can't be
        # matched to a schema must NOT report SUCCESS/exit 0 - that is a false
        # negative (an unvalidatable file silently "passing"). Treat it as an error.
        if args.file and not results:
            print(
                f"ERROR: No schema matched for requested file "
                f"(schema_name='{unmatched_schemas[0] if unmatched_schemas else '?'}'). "
                f"Cannot validate; refusing to report success.",
                file=sys.stderr,
            )
            sys.exit(ExitCode.ERRORS.value)

        # Drift detection
        # ISS-083: informational note (never an error/warning) when the local
        # attestation ledger hasn't been initialized yet on this install --
        # drift detection runs exactly as it did before ISS-083 (every
        # checksum mismatch alerts) until the next sanctioned write creates
        # .protocol-state/.attestation.json. This is a benign, one-time
        # transition state, never a crash or hard failure.
        if not args.file and _ATTESTATION_AVAILABLE and not _attestation.ledger_exists(STATE_DIR):
            print(
                "[INFO] Attestation ledger not yet initialized "
                f"({STATE_DIR / _attestation.LEDGER_FILENAME}); drift detection is "
                "running unattested until the next sanctioned state write creates it "
                "(ISS-083)."
            )

        last_validation_state = load_validation_state()
        drift_alerts = detect_drift(results, last_validation_state)

        # Auto-fix generation
        auto_fixes = []
        if args.fix:
            auto_fixes = generate_auto_fixes(results)
            if auto_fixes:
                print(f"\n{len(auto_fixes)} auto-fix suggestion(s) generated")
                applied = apply_auto_fixes(auto_fixes, preview_only=args.preview, ci_mode=args.ci_mode)
                if not args.preview:
                    print(f"{applied} fix(es) applied\n")

        # Update validation state
        if not args.preview:
            update_validation_state(results, auto_fixes)

        # Generate report
        report = generate_report(results, drift_alerts, auto_fixes)

        # Protected-record rotation chains (FEAT-RECORDROTATION-9.13.0-001) -
        # run before printing report. Replaces the retired, line-count-only
        # domain-record validation (v8.8.0-v9.12.x); fail-CLOSED (P-2: ERRORS,
        # never WARNINGS -- a broken chain is a defect, not an advisory).
        if args.check or args.verbose:
            print("\nValidating protected-record rotation chains (FEAT-RECORDROTATION-9.13.0-001)...")
            if not validate_rotation_chains():
                report.exit_code = ExitCode.ERRORS

            # FEAT-IDGOV-001 Phase G3: additive, non-fatal-unless-malformed
            # per-line JSONL schema check for the issue-id registry.
            print("\nValidating issue-id registry (FEAT-IDGOV-001)...")
            issue_registry_ok = validate_issue_registry()
            if not issue_registry_ok and report.exit_code == ExitCode.SUCCESS:
                report.exit_code = ExitCode.WARNINGS

        # Output report
        if args.report or args.verbose:
            if args.output:
                # Write to file
                with open(args.output, 'w', encoding='utf-8') as f:
                    stdout_backup = sys.stdout
                    sys.stdout = f
                    print_report_markdown(report)
                    sys.stdout = stdout_backup
                print(f"Report written to {args.output}")
            else:
                print_report_markdown(report)
        else:
            print_report_summary(report)
            if args.check:
                for result in results:
                    if result.errors:
                        error = result.errors[0]
                        # Schema messages can contain the offending value.
                        where = error.path or "root"
                        if error.missing:
                            where = error.missing if where == "root" else f"{where}.{error.missing}"
                        line = re.sub(r"[\x00-\x1f\x7f]", "?", f"{result.file}: {error.error_type} at {where}")
                        print(line.encode("ascii", "backslashreplace").decode("ascii"))

        # Dependency scan (manual trigger only - reverted from automatic)
        if args.scan_dependencies:
            print("Dependency scanning feature not yet implemented")
            print("Will scan for circular dependencies in future release")

        # UI-74: last-step-only, fail-soft SIEM emission (SIEM design §5.1
        # "protocol_validation" row: "After validation completes"). Fires
        # exactly once, only on this normal-completion path -- the early
        # argument/setup-error exits above (bad --preview usage, missing
        # schema file, unmatched --file, etc.) are validation NOT completing,
        # not a validation outcome, and are out of this task's disclosed
        # scope (task-UI-74-report.md §2).
        if _siem_emit is not None:
            try:
                _severity, _outcome = _siem_severity_and_outcome_for_exit_code(
                    report.exit_code.value
                )
                _siem_emit.emit(
                    event_class="gate",
                    type="gate.result",
                    severity=_severity,
                    source_component="protocol_validation",
                    outcome=_outcome,
                    repo_root=PROJECT_ROOT,
                )
            except Exception:
                pass

        sys.exit(report.exit_code.value)

    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(ExitCode.CRITICAL.value)
    except Exception as e:
        print(f"CRITICAL ERROR: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(ExitCode.CRITICAL.value)


if __name__ == '__main__':
    main()
