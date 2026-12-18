"""cortex_ui.service.api.diagnostics -- `GET /api/v1/diagnostics/doctor`,
`GET /api/v1/diagnostics/dedup`, `GET /api/v1/diagnostics/integrity`,
`GET /api/v1/diagnostics/posture` (tasks T3.11-T3.14, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 91: "Vault: Indexing
control; Cache; Diagnostics; Storage & budgets ... same dir + facade routes
(`indexing.py`, `cache.py`, `diagnostics.py`, `storage.py` -- wire the 2
unwired storage reads or disclose)").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3, Sec10 (Diagnostics domain: "doctor,
deduplicate, security/posture, integrity, statistics").

FACADE ALREADY WIRED -- NO STUB FLIP IN THIS TASK: all four `cortex_ui/
facade/diagnostics.py` functions are `@capability("read")` with
`wired=True` (that module's own default, verified directly by reading it --
"All report-builders -- `read` throughout"), calling the real `cortex.
diagnostics`/`cortex.posture`/`cortex.store.integrity_report` domain
functions.

RESOURCE SHARING (three of four routes -- doctor/dedup/integrity, mirrors
`cache.py`'s own `_get_store()` precedent exactly): `StoreRequest` needs
only a `Store`, so these three routes read `request.app.state.retrieval` --
the SAME `RetrievalService`/`LazyResolvedResource` instance `create_app()`
already constructs for `/api/v1/retrieval/query` -- rather than
constructing an independent second `Store`.

POSTURE'S OWN INDEPENDENT RESOURCE (disclosed divergence): `get_posture`
needs a `data_dir: Path` instead (`cortex_ui/facade/diagnostics.py::
PostureRequest`) -- `cortex.paths.data_dir(repo_root, cfg)` is a cheap, pure
path computation (no filesystem I/O, no model weights), so this module adds
its OWN small, independent, lazily-resolved seam
(`diagnostics_data_dir_factory` -> `app.state.diagnostics`, a
`LazyResolvedResource[Path]`) rather than reusing `retrieval`'s `(store,
embedder)` pair (which carries no `Path` at all) or building a full
`(store, embedder, repo, cfg)` 4-tuple like `indexing.py`/`storage.py` do
(this route needs only the ONE derived `Path`, not the whole tuple) --
matching this codebase's own "resource shape follows what the route
actually needs" precedent (`indexing.py`'s own module docstring RESOURCE
CONSTRUCTION section states the same principle for its own divergence from
`release.py`).

AUTHORIZATION (governing Sec6.3): all four `read`-class -- only Gate 0
(owner login) applies; no CSRF token required for any of them.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_diagnostics.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.diagnostics import PostureRequest, StoreRequest, get_integrity_report, get_posture, run_dedup_report, run_doctor
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.api.retrieval import RetrievalService, resolve_store_offloaded
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError
from cortex_ui.service.singleflight import LANE_DIAGNOSTICS, LANE_POSTURE, offload_blocking

__all__ = [
    "DiagnosticsService",
    "default_diagnostics_data_dir_factory",
    "diagnostics_routes",
]


def default_diagnostics_data_dir_factory(repo_root: "str | Path", config: "dict | None") -> "Callable[[], Path]":
    """Builds the lazy `Path` closure `DiagnosticsService` wraps in a
    `LazyResolvedResource` -- `cortex.paths` is imported INSIDE the returned
    closure, never at this module's import time, matching every sibling
    route module's own lazy-import discipline exactly."""

    def _build() -> Path:
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _paths.data_dir(repo, cfg)

    return _build


class DiagnosticsService:
    """Per-app configuration `create_app()` stores at `app.state.
    diagnostics`, mirroring `IndexingService`'s own `app.state.*`
    convention -- see this module's own docstring POSTURE'S OWN INDEPENDENT
    RESOURCE section for why this wraps a bare `Path`, not a 4-tuple."""

    def __init__(self, resource: "LazyResolvedResource[Path]") -> None:
        self.resource = resource


async def _get_store(request: Request):
    """AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001): resolves the SAME
    cached `(store, embedder)` resource `retrieval.py::_query` reads, but OFF
    the event loop through the shared, coalesced, bounded
    `retrieval.resolve_store_offloaded()` (one construction for a cold burst
    across cache/diagnostics/research/release). Call only AFTER `authorize()`
    and inside the handler's own `try:`."""
    return await resolve_store_offloaded(request)


async def _doctor(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=run_doctor)
    try:
        store = await _get_store(request)
        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki L5): full-table COUNT /
        # GROUP BY scans and the engine-hash file walk -- off the loop.
        result = await offload_blocking(
            request,
            LANE_DIAGNOSTICS,
            "doctor",
            lambda: run_doctor(StoreRequest(store=store)),
            what="diagnostics doctor",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    return JSONResponse({"report": result.report})


async def _dedup(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=run_dedup_report)
    try:
        store = await _get_store(request)
        result = await offload_blocking(
            request,
            LANE_DIAGNOSTICS,
            "dedup",
            lambda: run_dedup_report(StoreRequest(store=store)),
            what="diagnostics dedup",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    return JSONResponse({"report": result.report})


async def _integrity(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_integrity_report)
    try:
        store = await _get_store(request)
        result = await offload_blocking(
            request,
            LANE_DIAGNOSTICS,
            "integrity",
            lambda: get_integrity_report(StoreRequest(store=store)),
            what="diagnostics integrity",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    return JSONResponse({"report": result.report})


async def _posture(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_posture)
    try:
        service: DiagnosticsService = request.app.state.diagnostics
        data_dir = service.resource.resolve()  # a cheap bare Path: stays on the loop
        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki L4): `get_posture` forces a
        # fresh `manage-bde` subprocess (timeout 8 s, cache deliberately bypassed).
        # Its OWN lane (ISS-POSTURELANE-9.13.0-001): a slow probe never delays a
        # scan and a scan backlog never delays it.
        result = await offload_blocking(
            request,
            LANE_POSTURE,
            "posture",
            lambda: get_posture(PostureRequest(data_dir=data_dir)),
            what="diagnostics posture",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    return JSONResponse({"report": result.report})


def diagnostics_routes() -> "list[Route]":
    """The diagnostics routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route("/api/v1/diagnostics/doctor", _doctor, methods=["GET"]),
        Route("/api/v1/diagnostics/dedup", _dedup, methods=["GET"]),
        Route("/api/v1/diagnostics/integrity", _integrity, methods=["GET"]),
        Route("/api/v1/diagnostics/posture", _posture, methods=["GET"]),
    ]
