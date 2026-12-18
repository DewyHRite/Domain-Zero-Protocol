"""cortex_ui.service.api.cache -- `GET /api/v1/cache/status` +
`POST /api/v1/cache/clear` (tasks T3.11-T3.14, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 91: "Vault: Indexing
control; Cache; Diagnostics; Storage & budgets ... same dir + facade routes
(`indexing.py`, `cache.py`, `diagnostics.py`, `storage.py` -- wire the 2
unwired storage reads or disclose)").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes), Sec10 (Cache domain:
"statistics and clear").

FACADE ALREADY WIRED -- NO STUB FLIP IN THIS TASK: `cortex_ui/facade/
cache.py::get_cache_status`/`clear_cache` are decorated `@capability("read")`/
`@capability("mutate")` with `wired=True` (that module's own default,
verified directly by reading it -- no `wired=False` appears anywhere in it),
calling the real `cortex.retrieval.run_cache_command` dispatcher. This
task's own job is the missing HTTP route layer.

RESOURCE SHARING (mirrors `release.py`'s own `_get_store()` precedent
exactly, for the identical reason): `CacheRequest` needs only a `Store` (no
`Embedder`), so this route reads `request.app.state.retrieval` -- the SAME
`RetrievalService`/`LazyResolvedResource` instance `create_app()` already
constructs for `/api/v1/retrieval/query` -- rather than constructing an
independent second `Store`. No NEW `cortex_ui.service.app` seam was needed
for this route module at all.

AUTHORIZATION (governing Sec6.3): `get_cache_status` is `read`-class -- only
Gate 0 (owner login) applies, no CSRF token required. `clear_cache` is
`mutate`-class -- Gate 0 + CSRF synchronizer-token gate, via the SAME shared
`cortex_ui.service.authz.authorize()` every other business route uses.

`clear_cache` is NOT destructive-class (verified directly against
`cortex_ui/facade/cache.py`'s own `@capability("mutate")` decorator, not
assumed): clearing the query cache is "ordinarily reversible (rows
regenerate on next query)" per that module's own docstring -- the shared
`DestructiveConfirmModal` (design §3.9) is therefore never composed in for
this action, and no server-side step-up (password) verification is needed
(that duty is scoped to `destructive`/`break_glass`-class capabilities only,
per the standing duty this task's own dispatch brief names). This
determination is grep-checkable against that decorator line directly, not
this route module's own opinion.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_cache.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level for both this
module and its wrapped facade.
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.cache import CacheRequest, clear_cache, get_cache_status
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.api.retrieval import RetrievalService, resolve_store_offloaded
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError
from cortex_ui.service.store_gate import WRITE, hold_for  # AMD10-102a1

__all__ = ["cache_routes"]


async def _get_store(request: Request):
    """AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001): resolves the SAME
    cached `(store, embedder)` resource `retrieval.py::_query` reads, but OFF
    the event loop through the shared, coalesced, bounded
    `retrieval.resolve_store_offloaded()` (one construction for a cold burst
    across cache/diagnostics/research/release). Call only AFTER `authorize()`
    and inside the handler's own `try:`."""
    return await resolve_store_offloaded(request)


async def _cache_status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=get_cache_status)

    try:
        store = await _get_store(request)
        result = get_cache_status(CacheRequest(store=store))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


async def _cache_clear(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3) -- see module
    # docstring's AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=clear_cache)

    try:
        store = await _get_store(request)
        # AMD10-102a1: a short WRITE hold, non-blocking (inline on the loop). A backup, restore or reset
        # in progress refuses it with the holder's label and age.
        with hold_for(request, WRITE, "cache-clear", wait=False):
            result = clear_cache(CacheRequest(store=store))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


def cache_routes() -> "list[Route]":
    """The cache routes this module contributes to `create_app()`, matching
    `release_routes()`'s/`indexing_routes()`'s own `*_routes() ->
    list[Route]` convention."""
    return [
        Route("/api/v1/cache/status", _cache_status, methods=["GET"]),
        Route("/api/v1/cache/clear", _cache_clear, methods=["POST"]),
    ]
