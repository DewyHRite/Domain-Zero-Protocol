"""Facade: Health domain (governing Sec10 row: status, capability
availability, schema status, encryption status, model/cache state, storage
use, backup freshness, index freshness).

All operations are observations -- capability class `read` throughout.
Wired directly to the UI-01a-extracted `cortex.health` functions.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cortex import health as _health

from . import capability


@dataclass(frozen=True)
class StatusRequest:
    repo: Path
    cfg: dict
    store: Any  # cortex.store.Store
    allow_unsafe: bool = False
    # ISS-FACADENOFRESHNESS-9.13.0-P3-001 (Gojo decision, AMD10-145): the two cheap forms `brain status` offers,
    # under the CLI's own flag names so the parity suite compares them with no CLI-only exclusion.
    no_freshness: bool = False
    no_posture_probe: bool = False


@dataclass(frozen=True)
class StatusResult:
    status: dict


@capability("read")
def get_status(request: StatusRequest) -> StatusResult:
    """Full `brain status` payload (schema/encryption/model/storage/backup/
    index freshness in one dict) -- cortex.health.build_status."""
    return StatusResult(
        status=_health.build_status(
            request.repo,
            request.cfg,
            request.store,
            allow_unsafe=request.allow_unsafe,
            freshness=not request.no_freshness,
            posture_probe=not request.no_posture_probe,
        )
    )


@dataclass(frozen=True)
class StorageStatusRequest:
    cfg: dict
    store: Any  # cortex.store.Store


@dataclass(frozen=True)
class StorageStatusResult:
    storage: dict


@capability("read")
def get_storage_status(request: StorageStatusRequest) -> StorageStatusResult:
    """Storage-use sub-report -- cortex.health.build_storage_status."""
    return StorageStatusResult(
        storage=_health.build_storage_status(request.cfg, request.store)
    )


@dataclass(frozen=True)
class BackupInfoRequest:
    data_dir: Path


@dataclass(frozen=True)
class BackupInfoResult:
    backup: dict


@capability("read")
def get_backup_info(request: BackupInfoRequest) -> BackupInfoResult:
    """Backup-freshness sub-report -- cortex.health.get_backup_info."""
    return BackupInfoResult(backup=_health.get_backup_info(request.data_dir))


@dataclass(frozen=True)
class AvailabilityRequest:
    data_dir: Path


@dataclass(frozen=True)
class AvailabilityResult:
    availability: str


@capability("read")
def get_availability(request: AvailabilityRequest) -> AvailabilityResult:
    """Capability-availability signal -- cortex.health.compute_availability_status."""
    return AvailabilityResult(
        availability=_health.compute_availability_status(request.data_dir)
    )
