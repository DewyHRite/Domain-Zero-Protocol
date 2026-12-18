"""cortex_ui.service.api.encryption -- `GET /api/v1/encryption/key-status`,
`POST /api/v1/encryption/key` (tasks T3.6-T3.9, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 89). Backs the "Manage
encryption" (T3.6) Guided Workflow.

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3, Sec10 (Encryption domain: "key status, set,
export, recover; encrypt check, execute, rollback, and gated purge").

SCOPE (disclosed, matching this wave's per-workflow narrowing precedent --
see `cortex_ui/facade/encryption.py`'s own module docstring "Phase-3
follow-up work" note): "Manage encryption" wires `set_key` (`destructive`) --
the operation the workflow's own name most directly names (setting/rotating
the Cortex encryption passphrase) -- plus its natural `read`-class companion,
`get_key_status`, for the Prerequisites/Effects stages. Key export (raw or
wrapped) and key recovery are `break_glass`-class (Sec6.3 names "key... or
equivalent authority" in that class verbatim) and the encrypt-migration
PLAN/execute/rollback/purge sequence is its own multi-step flow with a
distinct job-manager execution model (`cortex_ui/facade/encryption.py`'s own
docstring: "the facade never spawns processes... actual execution belongs to
the Phase-3 job manager") -- both are deliberately OUT of this route module's
scope, left for a dedicated future task rather than folded in here under
schedule pressure.

CAPABILITY-CLASS DETERMINATION (disclosed, verified directly against the
facade's own decorators): `get_key_status` is `read`-class
(`@capability("read")`). `set_key` is `destructive`-class
(`@capability("destructive")`, SEC-CORTEXUI-9.13.0-001 reclassification --
see that facade module's own docstring for the full 2026-08-10
live-keyring-clobber-incident rationale this reclassification answers).
Per the standing Megumi duty this task's dispatch names, `set_key` therefore
composes the shared `DestructiveConfirmModal` on the frontend AND is
enforced server-side by `authz.py`'s own four-gate model, including a REAL
`backup_status_checker` (`cortex_ui.service.api.backup.
default_backup_status_checker`, this SAME wave's one shared implementation --
see that module's own docstring).

RESOURCE CONSTRUCTION -- INDEPENDENT, NO STORE (mirrors `backup.py`'s own
precedent): `get_key_status`/`set_key` both need `data_dir: Path`/`cfg: dict`
directly -- neither needs a `Store`/`Embedder`, so this module's own lazy
resource is a bare `(data_dir, cfg)` pair, never constructing a `Store`.

AUTHORIZATION (governing Sec6.3): `key-status` is `read`-class -- Gate 0
only. `key` (POST, set) is `destructive`-class -- the full four-gate model.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_encryption.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.encryption import KeySetRequest, KeyStatusRequest, get_key_status, set_key
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import LANE_MUTATE, offload_blocking  # AMD10-102a1
from cortex_ui.service.store_gate import REPLACE, check_lock, held_index_lock, hold_for  # AMD10-102a1

__all__ = [
    "EncryptionService",
    "default_encryption_resource_factory",
    "encryption_routes",
]

_KEY_STATUS_PATH = "/api/v1/encryption/key-status"
_KEY_SET_PATH = "/api/v1/encryption/key"


def default_encryption_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, dict]]":
    """Builds the lazy `(data_dir, cfg)` closure `EncryptionService` wraps in
    a `LazyResolvedResource`. `cortex`/`paths` are imported INSIDE the
    returned closure, matching every sibling route module's lazy-import
    discipline."""

    def _build() -> "tuple[Path, dict]":
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        return data_dir, cfg

    return _build


@dataclass
class EncryptionService:
    """Per-app configuration `create_app()` stores at `app.state.encryption`,
    mirroring `BackupService`'s own `app.state.*` convention."""

    resource: "LazyResolvedResource[tuple[Path, dict]]"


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


async def _key_status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_key_status)

    service: EncryptionService = request.app.state.encryption
    try:
        data_dir, cfg = service.resource.resolve()
        result = get_key_status(KeyStatusRequest(data_dir=data_dir, cfg=cfg))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"status": result.status})


async def _set_key(request: Request) -> JSONResponse:
    """`POST /api/v1/encryption/key` (`destructive`-class). Body carries the
    three `DestructiveConfirmModal`-sourced gate fields PLUS `passphrase`
    (the operation-specific payload) -- `authz.parse_destructive_
    confirmation()` reads only its own three keys and silently ignores
    `passphrase`."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: EncryptionService = request.app.state.encryption
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    # Full four-gate model (destructive-class, governing Sec6.3), including
    # the shared REAL backup_status_checker (cortex_ui/service/api/backup.py).
    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=set_key,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)
    passphrase = body.get("passphrase")
    if not isinstance(passphrase, str) or not passphrase:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="passphrase is required")

    try:
        data_dir, _cfg = service.resource.resolve()
        # AMD10-7-R (SEC-CORTEXUI-9.13.0-001 closure, Megumi 2026-09-01 review):
        # overwrite_confirmed=True is hardcoded here, never read from the
        # request body, mirroring cortex_ui/service/api/reset.py's own
        # `FactoryResetRequest(..., acknowledged=True)` precedent at its
        # `_reset_factory` route handler exactly. By this point `authorize()`
        # above has already run the full four-gate destructive model (fresh
        # password, step-up, typed consequence, current-backup ack) -- the
        # same confirmation `ManageEncryptionWorkflow.tsx`'s own
        # `DestructiveConfirmModal` ("SET KEY" phrase, backup ack, step-up)
        # collects before ever reaching this handler. The facade's own
        # overwrite_confirmed guard (AMD10-7) therefore still protects any
        # DIRECT facade caller that bypasses this route and its authorize()
        # gate entirely (see tests/cortex_ui/test_facade_encryption.py);
        # this route is not such a caller -- it IS the gate.
        def _work():
            # AMD10-102a1 (delta item 22, Maki 8c): the key derivation ran INLINE on the loop before. It
            # now runs in a mutate-lane worker (permit first), under the store gate's REPLACE (a key
            # change under an open store invalidates every cached store) and index.lock; authorization
            # stays before the offload. The resources are invalidated afterwards so no cached Store keeps
            # the old key.
            with hold_for(request, REPLACE, "encryption-set-key"), held_index_lock(data_dir, "reset") as lock_handle:
                try:
                    check_lock(lock_handle)  # Megumi finding 2: re-read the token before the key is changed
                    return set_key(
                        KeySetRequest(data_dir=data_dir, passphrase=passphrase, overwrite_confirmed=True)
                    )
                finally:
                    invalidate = getattr(request.app.state, "invalidate_store_state", None)
                    if invalidate is not None:
                        invalidate()

        result = await offload_blocking(
            request, LANE_MUTATE, "encryption-set-key", _work, what="set encryption key", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"ok": result.ok})


def encryption_routes() -> "list[Route]":
    """The encryption routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_KEY_STATUS_PATH, _key_status, methods=["GET"]),
        Route(_KEY_SET_PATH, _set_key, methods=["POST"]),
    ]
