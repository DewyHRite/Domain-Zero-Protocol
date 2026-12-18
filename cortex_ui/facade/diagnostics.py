"""Facade: Diagnostics domain (governing Sec10 row: doctor, deduplicate,
security/posture, integrity, statistics).

All report-builders -- `read` throughout (the dedup REPORT observes; an
actual dedup mutation is not an extracted operation today). Wired directly
to `cortex.diagnostics` (UI-01c), `cortex.posture`, and
`cortex.store.integrity_report`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cortex import diagnostics as _diagnostics
from cortex import posture as _posture
from cortex import store as _store

from . import capability


@dataclass(frozen=True)
class StoreRequest:
    store: Any  # cortex.store.Store


@dataclass(frozen=True)
class ReportResult:
    report: dict


@capability("read")
def run_doctor(request: StoreRequest) -> ReportResult:
    """Doctor health report -- cortex.diagnostics.build_doctor_report."""
    return ReportResult(report=_diagnostics.build_doctor_report(request.store))


@capability("read")
def run_dedup_report(request: StoreRequest) -> ReportResult:
    """Duplicate-chunk report (observation only) --
    cortex.diagnostics.build_dedup_report."""
    return ReportResult(report=_diagnostics.build_dedup_report(request.store))


@capability("read")
def get_integrity_report(request: StoreRequest) -> ReportResult:
    """Store integrity report -- cortex.store.integrity_report."""
    return ReportResult(report=_store.integrity_report(request.store))


@dataclass(frozen=True)
class PostureRequest:
    data_dir: Path


@capability("read")
def get_posture(request: PostureRequest) -> ReportResult:
    """Encryption/security posture advisory -- cortex.posture.posture_advisory.

    ISS-CORTEXFLAPPING-9.13.0-001: this is the explicit, owner-initiated
    diagnostic read (`brain doctor`-class), so it always bypasses
    `posture_advisory()`'s bounded-TTL disk-encryption cache -- an owner
    asking for posture right now must never be answered from a stale
    cached probe. `cortex.health.build_status()`'s routine health-poll
    call path is the one that stays cached (see `posture.py`'s own
    module-level cache comment)."""
    return ReportResult(report=_posture.posture_advisory(request.data_dir, bypass_cache=True))
