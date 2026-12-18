"""Facade: Backup domain (governing Sec10 row: list, verify, restore, and
break-glass unverified restore).

Classification follows the Sec10 row's own wording: verify is `read`;
creating a backup is `mutate`; VERIFIED restore is `destructive`
(replacement of the live DB); UNVERIFIED restore is `break_glass` -- the
row names it break-glass explicitly. Wired directly to the
UI-01g-extracted `cortex.recover` functions.

TASKS T3.6-T3.9 EXTENSION (v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 89: "Workflows: Manage
encryption; Repair Cortex; Restore safely; Reset safely ... same dir +
facade routes (`encryption.py`, `recovery.py`, `backup.py`, `reset.py`)"):
`list_backups` is flipped `wired=False -> wired=True` -- it backs the
"Restore safely" workflow's candidate picker (`cortex_ui/service/api/
backup.py::_list_backups`). No `cortex.recover`/`cortex.store` listing
function exists to delegate to (this module's own prior docstring named
listing "CLI-side glue" that "has no extracted backend yet" -- confirmed
correct: `brain.py`'s own `_restore` command takes an explicit `--from
<path>` and never lists candidates itself). Implemented here as thin, pure
directory-listing logic against `Store.backup_db`'s own documented naming
convention (`cortex/store.py::backup_db`'s docstring: `<data_dir>/backups/
brain-<UTC-ISO8601>.db`) -- matching this codebase's convention of small,
genuinely-glue logic living in the facade layer itself when there is no
`cortex.*` domain function to wrap (e.g. `reset.py::check_reset_
confirmation`'s own pure gate-check precedent in this SAME package).
Never raises on a missing/unreadable backups directory (returns an empty
list) -- an owner who has never taken a backup yet is not an error state.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from cortex import recover as _recover

from cortex_ui.service.errors import CortexUIError, ErrorCode

from . import capability, stub_error

_PHASE = "Phase 3 (service/API shell, plan Sec2 Phase 3)"


@dataclass(frozen=True)
class ListBackupsRequest:
    data_dir: Path


@dataclass(frozen=True)
class ListBackupsResult:
    backups: list[dict]


@capability("read")
def list_backups(request: ListBackupsRequest) -> ListBackupsResult:
    """Enumerate `<data_dir>/backups/brain-*.db` candidates, newest first --
    see this module's own TASKS T3.6-T3.9 EXTENSION docstring section for
    the full wiring-determination rationale."""
    backups_dir = Path(request.data_dir) / "backups"
    entries: "list[dict]" = []
    if backups_dir.is_dir():
        for candidate in backups_dir.glob("brain-*.db"):
            try:
                stat_result = candidate.stat()
            except OSError:
                # Vanished between glob() and stat() (e.g. a concurrent
                # retention prune) -- skip rather than fail the whole list.
                continue
            entries.append(
                {
                    "filename": candidate.name,
                    "size_bytes": stat_result.st_size,
                    "modified_at": datetime.fromtimestamp(
                        stat_result.st_mtime, tz=timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    # AMD10-131 (ISS-LEGACYRESTORECONSENT-9.13.0-001): the ONE shared rule
                    # (`cortex.recover.is_legacy_backup`, the same predicate `stage_restore` refuses on), so
                    # the owner is warned BEFORE the restore ceremony and the badge cannot disagree with
                    # the refusal. A manifest too damaged to read is False (consent could not help).
                    "legacy": bool(_recover.is_legacy_backup(candidate)),
                }
            )
    entries.sort(key=lambda entry: entry["modified_at"], reverse=True)
    return ListBackupsResult(backups=entries)


@dataclass(frozen=True)
class CreateBackupRequest:
    db: Path
    data_dir: Path
    retention_count: int = 3
    # ISS-BACKUPFRESHRACE-9.13.0-001 T1 (v9.13.0, A18-3): the LIVE db's
    # SQLCipher key, when the install is encrypted, resolved by the caller
    # (mirroring forget.py::_build_store's SEC-CORTEX-ENC-007 pattern) --
    # threaded through so Store.backup_db() can stamp a real
    # content_generation value into the manifest instead of "" (unknown).
    # SEC-BACKUPREQREPR-9.13.0-P2-001 (Megumi's A18-3 review §3): `repr=False`
    # -- this field carries raw key material (full-database-decryption
    # capability), not a single password. Python's generated __repr__
    # includes every field by default, so an unguarded repr()/str() (an
    # uncaught-exception frame dump, a future debug log line, a generic
    # object-logging utility) would print the key bytes in the clear.
    # Matches this codebase's own established discipline for secret-carrying
    # request dataclasses (see cortex_ui/service/api/session_digest.py's
    # explicit avoidance of dataclasses.asdict()/vars() for the identical
    # class of risk).
    encryption_key: "bytes | None" = field(default=None, repr=False)


@dataclass(frozen=True)
class CreateBackupResult:
    path: "Path | None"


@capability("mutate")
def create_backup(request: CreateBackupRequest) -> CreateBackupResult:
    """Back up the live DB with retention -- cortex.recover.backup_live_db."""
    return CreateBackupResult(
        path=_recover.backup_live_db(
            request.db,
            request.data_dir,
            retention_count=request.retention_count,
            encryption_key=request.encryption_key,
        )
    )


@dataclass(frozen=True)
class VerifyBackupRequest:
    candidate: Path
    data_dir: Path
    is_encrypted: bool


@dataclass(frozen=True)
class VerifyBackupResult:
    report: dict  # carries the SEC-002 verification verdict + exit-code semantics


@capability("read")
def verify_backup(request: VerifyBackupRequest) -> VerifyBackupResult:
    """SEC-002 digest/key/integrity/schema verification --
    cortex.recover.verify_restore_candidate."""
    return VerifyBackupResult(
        report=_recover.verify_restore_candidate(
            request.candidate,
            request.data_dir,
            is_encrypted=request.is_encrypted,
        )
    )


@dataclass(frozen=True)
class RestoreBackupRequest:
    src: Path
    db: Path
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-001): the restore is always the STAGED ATOMIC flow
    # (`cortex.recover.stage_restore` outside any hold, then `commit_staged_restore` inside `hold()`), so
    # `data_dir` is REQUIRED: a request without one raises CortexUIError INTERNAL_FAILURE. `hold` is a
    # zero-argument callable that returns the context manager covering ONLY the swap (the service passes the
    # store gate's REPLACE plus `index.lock` plus the resource invalidation). `pre_swap_check` runs inside it.
    data_dir: "Path | None" = None
    hold: "Callable[[], Any] | None" = field(default=None, compare=False, repr=False)
    pre_swap_check: "Callable[[], None] | None" = field(default=None, compare=False, repr=False)
    allow_legacy: bool = False
    allow_no_epoch: bool = False


@dataclass(frozen=True)
class RestoreBackupResult:
    ok: bool
    report: dict = field(default_factory=dict)


def _require_data_dir(request: RestoreBackupRequest) -> None:
    """Megumi finding 13 (AMD10-102a1 round 1): a restore request must carry `data_dir`, because the staged
    atomic flow needs it. A caller that forgets it gets an error rather than a partial restore. Every
    production caller passes `data_dir`."""
    if request.data_dir is None:
        # ISS-FACADETAXONOMYVALUEERROR-9.13.0-001: a missing data_dir is a caller programming error, not owner
        # input, and the facade boundary allows only typed exceptions (a bare ValueError is outside the taxonomy).
        raise CortexUIError(
            ErrorCode.INTERNAL_FAILURE,
            detail="RestoreBackupRequest.data_dir is required: the restore is the staged atomic flow",
        )


def _staged_restore(request: RestoreBackupRequest, *, verify: bool) -> RestoreBackupResult:
    """The staged atomic restore (AMD10-102a1). Verification is part of staging (digest against the
    manifest, schema gate, full integrity check on the STAGED TEMP), so a verified restore no longer
    needs a separate `verify_backup` call. Raises `cortex.recover.RestoreRefused`; the live file is
    wholly old or wholly new."""
    staged = _recover.stage_restore(
        request.src,
        request.db,
        request.data_dir,
        verify=verify,
        allow_legacy=request.allow_legacy,
        allow_no_epoch=request.allow_no_epoch,
    )
    try:
        hold = request.hold() if request.hold is not None else contextlib.nullcontext()
        with hold:
            report = _recover.commit_staged_restore(
                staged, request.db, request.data_dir, pre_swap_check=request.pre_swap_check
            )
    finally:
        _recover.discard_staged(staged)
    return RestoreBackupResult(ok=True, report=report)


@capability("destructive")
def restore_backup(request: RestoreBackupRequest) -> RestoreBackupResult:
    """VERIFIED restore: replace the live DB with the candidate, staged and verified on a private temp
    and swapped in atomically (`cortex.recover.stage_restore` / `commit_staged_restore`). A request with no
    `data_dir` raises CortexUIError INTERNAL_FAILURE. Nothing is written under `backups/` by a restore, so a
    refused restore cannot prune a backup (AMD10-142, ISS-REFUSEDRESTOREPRUNE-9.13.0-001)."""
    _require_data_dir(request)
    return _staged_restore(request, verify=True)


@capability("break_glass")
def restore_backup_unverified(request: RestoreBackupRequest) -> RestoreBackupResult:
    """UNVERIFIED restore (break-glass per the Sec10 Backup row): the staged flow WITHOUT the digest,
    schema and integrity checks (it still stages, hashes twice and ATTEMPTS the restore epoch); with no
    `data_dir` it raises CortexUIError INTERNAL_FAILURE and does nothing. The Phase-3 authorization layer attaches
    the four break-glass gates to this function's class."""
    _require_data_dir(request)
    return _staged_restore(request, verify=False)
