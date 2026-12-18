"""Facade: Recovery domain (governing Sec10 row: diagnose, stale-lock
repair, schema-marker repair, high-water repair, finalize).

Classification (function-level, documented judgment):
- diagnose / escrow verification / schema-marker precheck: `read`.
- stale-lock and key-generation-lock clearing, finalize, and the
  schema-marker BACKUP step: `mutate` (reversible housekeeping).
- schema-marker APPLY and high-water reset: `destructive` -- both rewrite
  security-relevant on-disk markers (high-water weakens rollback
  detection; the marker mutation rewrites the DB's schema identity), a
  "change with significant recovery cost" per Sec6.3.

Wired directly to the UI-01f-extracted `cortex.recover` functions.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cortex import recover as _recover

from . import capability


@dataclass(frozen=True)
class DiagnoseRequest:
    data_dir: Path


@dataclass(frozen=True)
class ReportResult:
    report: dict


@capability("read")
def diagnose(request: DiagnoseRequest) -> ReportResult:
    """Probe recovery state -- cortex.recover.probe_state."""
    return ReportResult(report=_recover.probe_state(request.data_dir))


@dataclass(frozen=True)
class StaleLockRequest:
    data_dir: Path
    ttl_seconds: int = 900


@dataclass(frozen=True)
class StaleLockResult:
    cleared: bool
    detail: str


@capability("mutate")
def repair_stale_lock(request: StaleLockRequest) -> StaleLockResult:
    """Clear a stale index lock -- cortex.recover.clear_stale_lock."""
    cleared, detail = _recover.clear_stale_lock(
        request.data_dir, ttl_seconds=request.ttl_seconds
    )
    return StaleLockResult(cleared=cleared, detail=detail)


@dataclass(frozen=True)
class KeyGenLockRequest:
    data_dir: Path


@capability("mutate")
def clear_key_generation_lock(request: KeyGenLockRequest) -> ReportResult:
    """Clear the key-generation lock -- cortex.recover.clear_key_gen_lock."""
    return ReportResult(report=_recover.clear_key_gen_lock(request.data_dir))


@dataclass(frozen=True)
class HighWaterRequest:
    conn: Any  # sqlite3 connection
    data_dir: Path
    smoke: Any
    valid_versions: Any


@capability("destructive")
def repair_high_water(request: HighWaterRequest) -> ReportResult:
    """Reset the high-water rollback marker -- cortex.recover.reset_high_water_action."""
    return ReportResult(
        report=_recover.reset_high_water_action(
            request.conn,
            request.data_dir,
            smoke=request.smoke,
            valid_versions=request.valid_versions,
        )
    )


@dataclass(frozen=True)
class SchemaMarkerPrecheckRequest:
    conn: Any
    data_dir: Path
    journal: Any  # cortex.recover.RecoveryJournal
    op_id: str
    valid_versions: Any


@capability("read")
def repair_schema_marker_precheck(request: SchemaMarkerPrecheckRequest) -> ReportResult:
    """Schema-marker repair precheck -- cortex.recover.repair_schema_marker_precheck."""
    return ReportResult(
        report=_recover.repair_schema_marker_precheck(
            request.conn,
            request.data_dir,
            request.journal,
            request.op_id,
            valid_versions=request.valid_versions,
        )
    )


@dataclass(frozen=True)
class SchemaMarkerBackupRequest:
    data_dir: Path
    db: Path
    journal: Any  # cortex.recover.RecoveryJournal
    op_id: str
    supported_schema: Any
    encrypted: bool


@dataclass(frozen=True)
class BackupPathResult:
    path: Path


@capability("mutate")
def repair_schema_marker_backup(request: SchemaMarkerBackupRequest) -> BackupPathResult:
    """Backup step of the schema-marker repair -- cortex.recover.repair_schema_marker_backup."""
    return BackupPathResult(
        path=_recover.repair_schema_marker_backup(
            request.data_dir,
            request.db,
            request.journal,
            request.op_id,
            supported_schema=request.supported_schema,
            encrypted=request.encrypted,
        )
    )


@dataclass(frozen=True)
class SchemaMarkerApplyRequest:
    conn: Any
    journal: Any  # cortex.recover.RecoveryJournal
    op_id: str
    supported_schema: Any


@capability("destructive")
def repair_schema_marker_apply(request: SchemaMarkerApplyRequest) -> ReportResult:
    """Apply the schema-marker mutation -- cortex.recover.repair_schema_marker_mutate."""
    return ReportResult(
        report=_recover.repair_schema_marker_mutate(
            request.conn,
            request.journal,
            request.op_id,
            supported_schema=request.supported_schema,
        )
    )


@dataclass(frozen=True)
class FinalizeRequest:
    data_dir: Path
    artifacts: Any
    escrow_verified: bool


@capability("mutate")
def finalize_recovery(request: FinalizeRequest) -> ReportResult:
    """Finalize a recovery flow -- cortex.recover.finalize."""
    return ReportResult(
        report=_recover.finalize(
            request.data_dir,
            artifacts=request.artifacts,
            escrow_verified=request.escrow_verified,
        )
    )


@dataclass(frozen=True)
class EscrowVerifyRequest:
    data_dir: Path
    binding: dict


@capability("read")
def verify_escrow(request: EscrowVerifyRequest) -> ReportResult:
    """Verify escrow self-containment -- cortex.recover.verify_escrow_self_containment."""
    return ReportResult(
        report=_recover.verify_escrow_self_containment(
            request.data_dir, request.binding
        )
    )
