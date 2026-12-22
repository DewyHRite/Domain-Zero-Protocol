"""cortex_ui.service.api.recovery -- `GET /api/v1/recovery/diagnose`, `POST
/api/v1/recovery/repair-high-water` (tasks T3.6-T3.9, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 89). Backs the "Repair
Cortex" (T3.7) Guided Workflow.

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3, Sec10 (Recovery domain: "diagnose, stale-lock
repair, schema-marker repair, high-water repair, finalize").

SCOPE (disclosed, matching this wave's per-workflow narrowing precedent):
"Repair Cortex" wires `diagnose` (`read`, `cortex.recover.probe_state`) for
the Prerequisites/Effects stages plus `repair_high_water` (`destructive`,
`cortex.recover.reset_high_water_action`) as the workflow's one destructive
repair action -- the RISK-RECOVERY-R1-003 escape hatch `brain recover
--reset-high-water` already exposes at the CLI layer, and the single most
common data-intact-gated repair a Guided Workflow user would reach for.
Stale-lock/key-generation-lock clearing (`mutate`-class, lower-stakes
housekeeping with no destructive gate to compose) and the multi-step
schema-marker repair (precheck -> backup -> apply, its own three-call flow
with a distinct journal/artifact model, `cortex.recover.repair_schema_
marker_*`) are deliberately OUT of this route module's scope -- left for a
dedicated future Vault-panel task (mirroring `indexing.py`'s own precedent
of leaving dry-run/freshness for a later Vault wiring task), not folded in
here under schedule pressure.

CAPABILITY-CLASS DETERMINATION (disclosed, verified directly against the
facade's own decorators): `diagnose` is `read`-class
(`@capability("read")`). `repair_high_water` is `destructive`-class
(`@capability("destructive")`) -- Per the standing Megumi duty this task's
dispatch names, `repair_high_water` therefore composes the shared
`DestructiveConfirmModal` on the frontend AND is enforced server-side by
`authz.py`'s own four-gate model, including a REAL `backup_status_checker`
(`cortex_ui.service.api.backup.default_backup_status_checker`).

RESOURCE CONSTRUCTION -- INDEPENDENT, NO CACHED STORE (mirrors `backup.py`'s
own precedent): `diagnose` needs only `data_dir: Path`. `repair_high_water`
additionally needs a live `sqlite3` connection to `brain.db` -- this module
does NOT cache that connection across requests (an open connection holds a
Windows file lock on `brain.db` for its entire lifetime, which would starve
every OTHER route/CLI invocation for the life of the ASGI process); instead
`_open_brain_db()`/`_close_conn_quietly()` open/close a FRESH connection
per-request inside `_repair_high_water()`'s own `try/finally`, mirroring
`brain.py::_recover_cmd`'s own SEC-R1B-P3-001 file-lock-avoidance discipline
verbatim (that CLI wrapper's own comment: "an open SQLite connection holds a
file lock on brain.db, which would block subsequent recovery attempts").

AUTHORIZATION (governing Sec6.3): `diagnose` is `read`-class -- Gate 0 only.
`repair-high-water` is `destructive`-class -- the full four-gate model.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_recovery.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.recovery import DiagnoseRequest, HighWaterRequest, diagnose, repair_high_water
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import LANE_MUTATE, offload_blocking  # AMD10-102a1
from cortex_ui.service.store_gate import REPLACE, check_lock, held_index_lock, hold_for  # AMD10-102a1

__all__ = [
    "RecoveryService",
    "default_recovery_resource_factory",
    "recovery_routes",
]

_DIAGNOSE_PATH = "/api/v1/recovery/diagnose"
_REPAIR_HIGH_WATER_PATH = "/api/v1/recovery/repair-high-water"


def default_recovery_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, dict]]":
    """Builds the lazy `(data_dir, cfg)` closure `RecoveryService` wraps in a
    `LazyResolvedResource`. `cortex`/`paths` are imported INSIDE the returned
    closure, matching every sibling route module's lazy-import discipline."""

    def _build() -> "tuple[Path, dict]":
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        return data_dir, cfg

    return _build


@dataclass
class RecoveryService:
    """Per-app configuration `create_app()` stores at `app.state.recovery`,
    mirroring `BackupService`'s/`EncryptionService`'s own `app.state.*`
    convention."""

    resource: "LazyResolvedResource[tuple[Path, dict]]"


def _open_brain_db(data_dir: Path) -> Any:
    """Duplicated from `brain.py::_open_brain_db` (per-module self-contained-
    helper convention): opens `brain.db` with the encryption key if
    encrypted, otherwise opens plaintext with sqlite-vec. Raises `FileNotFoundError` if
    absent (never silently creates an empty file) -- caller closes the
    returned connection."""
    from cortex import crypto as _crypto
    from cortex.store import Store

    db = data_dir / "brain.db"
    if not db.exists():
        raise FileNotFoundError(f"brain.db not found at {db}")
    try:
        with open(db, "rb") as handle:
            is_encrypted = handle.read(16) != b"SQLite format 3\x00"
    except OSError:
        is_encrypted = False
    if is_encrypted:
        return _crypto.open_encrypted_connection(db, _crypto.resolve_key(data_dir, allow_prompt=False))
    return Store(db).connect()


async def _read_json_body(request: Request) -> dict:
    """Duplicated from every sibling route module's own identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention."""
    try:
        data = await request.json()
    except Exception as exc:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail=f"malformed JSON body: {exc}"
        ) from None
    if not isinstance(data, dict):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="request body must be a JSON object"
        )
    return data


async def _diagnose(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=diagnose)

    service: RecoveryService = request.app.state.recovery
    try:
        data_dir, _cfg = service.resource.resolve()
        result = diagnose(DiagnoseRequest(data_dir=data_dir))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


async def _repair_high_water(request: Request) -> JSONResponse:
    """`POST /api/v1/recovery/repair-high-water` (`destructive`-class). Body
    carries only the three `DestructiveConfirmModal`-sourced gate fields --
    this operation takes no further caller-supplied payload."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: RecoveryService = request.app.state.recovery
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    # Full four-gate model (destructive-class, governing Sec6.3), including
    # the shared REAL backup_status_checker (cortex_ui/service/api/backup.py).
    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=repair_high_water,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)

    try:
        from cortex import recover as _recover
        from cortex.store import SUPPORTED_SCHEMA as _SUPPORTED_SCHEMA

        data_dir, _cfg = service.resource.resolve()

        def _work():
            # AMD10-102a1 (Megumi change 12 / delta item 22): this ran inline on the loop. It now runs in a
            # mutate-lane worker (permit first), takes the store gate's REPLACE (it rewrites the
            # high-water record inside the store) and index.lock, and authorization stays BEFORE the
            # offload (Gates 0-4 above are unchanged).
            conn = None
            try:
                with hold_for(request, REPLACE, "recovery-repair-high-water"), held_index_lock(
                    data_dir, "reset"
                ) as lock_handle:
                    check_lock(lock_handle)  # Megumi finding 2: re-read the token before the rewrite
                    # SEC-R1B-P3-001 file-lock-avoidance discipline (module docstring's RESOURCE
                    # CONSTRUCTION section): a FRESH connection per request, always closed in this
                    # try/finally, never cached across requests.
                    conn = _open_brain_db(data_dir)
                    valid_versions = set(range(1, _SUPPORTED_SCHEMA + 1))
                    return repair_high_water(
                        HighWaterRequest(
                            conn=conn,
                            data_dir=data_dir,
                            smoke=_recover.canonical_smoke(),
                            valid_versions=valid_versions,
                        )
                    )
            finally:
                if conn is not None:
                    conn.close()

        result = await offload_blocking(
            request, LANE_MUTATE, "recovery-repair-high-water", _work,
            what="repair high water", mutate=True,
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


def recovery_routes() -> "list[Route]":
    """The recovery routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_DIAGNOSE_PATH, _diagnose, methods=["GET"]),
        Route(_REPAIR_HIGH_WATER_PATH, _repair_high_water, methods=["POST"]),
    ]
