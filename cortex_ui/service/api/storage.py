"""cortex_ui.service.api.storage -- `POST /api/v1/storage/compact`,
`GET /api/v1/storage/budgets`, `GET /api/v1/storage/eviction-preview`
(tasks T3.11-T3.14, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-
full-ship, plan row 91: "Vault: Indexing control; Cache; Diagnostics;
Storage & budgets (budgets via `effective_preferences` keys, no new table)
... same dir + facade routes (`indexing.py`, `cache.py`, `diagnostics.py`,
`storage.py` -- wire the 2 unwired storage reads or disclose)").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3, Sec10 (Storage domain: "budgets, eviction
preview/result, compact").

FACADE STATUS: `compact` was ALREADY real+wired (`@capability("mutate")`,
verified directly by reading `cortex_ui/facade/storage.py` -- no stub flip
needed for it). `get_budgets`/`preview_eviction` were the 2 named unwired
`read`-class stubs -- THIS SAME task flips both to `wired=True`, real
(`tests/cortex_ui/test_facade_storage.py` proves that wiring directly; see
that facade module's own docstring WIRING DETERMINATION section for the
disclosed "sourced from `cfg`, not a new `effective_preferences` allowlist
key" reasoning -- this route module's own job is only the missing HTTP
layer around all three, not re-deriving that determination).

RESOURCE CONSTRUCTION -- INDEPENDENT, mirrors `indexing.py`'s own precedent
exactly, for the identical reason: `CompactRequest`/`BudgetsRequest`/
`EvictionPreviewRequest` all need `cfg`/`repo` directly (not merely
`store`), so this module builds its OWN `(store, embedder, repo, cfg)`
4-tuple via the SAME `brain._embedder`/`brain._store` lazy-import pattern
`indexing.py`'s own `default_indexing_resource_factory()` already
established -- duplicated here (not imported/reused), per this codebase's
own "each route module owns its resource factory" precedent (`indexing.py`
does not reuse `retrieval.py`'s own factory either, for the same reason).
`embedder` is constructed but genuinely unused by any of the three handlers
below (compact/budgets/eviction-preview all operate on `store` alone) --
kept in the tuple shape anyway, matching `indexing.py`'s own established
4-tuple convention exactly rather than inventing a differently-shaped
resource for this one module.

`allow_unsafe` is NEVER client-controlled for `/compact` (disclosed,
matching this codebase's "never trust the client for a security-sensitive
toggle" discipline, and directly answering `BUG-CORTEXALLOWUNSAFE-9.13.0-001`'s
own concern about `allow_unsafe` consistency) -- always `False` from this
route; `dry_run` IS client-controlled (compact's own `dry_run` flag serves
the non-destructive preview case through the SAME domain function, per
`cortex_ui/facade/storage.py`'s own module docstring).

CAPABILITY-CLASS DETERMINATION (disclosed, wording corrected 2026-08-18 --
SEC-CORTEXUI-9.13.0-033, Megumi review, T3.6-T3.9 rider A): `compact` is
`mutate`-class, NOT `destructive`/`break_glass` -- "ordinarily reversible"
per that facade module's own docstring. Compact deletes provably-orphaned
content rows (zero surviving `content_refs` -- already unreachable via any
live query path) and then VACUUMs to reclaim space; nothing a user could
currently retrieve is removed. The shared `DestructiveConfirmModal` (design
§3.9) is therefore never composed in for this action, and no server-side
step-up (password) verification is needed (that duty is scoped to
`destructive`/`break_glass`-class capabilities only).

AUTHORIZATION (governing Sec6.3): `compact` is `mutate`-class -- Gate 0 +
CSRF. `get_budgets`/`preview_eviction` are `read`-class -- Gate 0 only.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_storage.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.storage import (
    BudgetsRequest,
    CompactRequest,
    EvictionPreviewRequest,
    compact,
    get_budgets,
    preview_eviction,
)
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import SingleFlight  # SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001
from cortex_ui.service.store_gate import READ, REPLACE, check_lock, held_index_lock, hold_for  # AMD10-102a1

__all__ = [
    "STORAGE_SINGLEFLIGHT_LIMIT",
    "StorageService",
    "default_storage_resource_factory",
    "storage_routes",
]


def default_storage_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Any, Path, dict]]":
    """Builds the lazy `(Store, repo_root, cfg)` closure `StorageService`
    wraps in a `LazyResolvedResource`. `cortex`/`brain` are imported INSIDE the
    returned closure, never at this module's import time.

    SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (AMD10-100): this used to build a
    `(Store, Embedder, repo_root, cfg)` 4-tuple, constructing a REAL
    `Embedder` (model load / possible download) that all three handlers
    immediately discarded (`_embedder`) -- confirmed by direct read of
    `cortex_ui/facade/storage.py`: `CompactRequest` / `BudgetsRequest` /
    `EvictionPreviewRequest` never carry an embedder, and the `brain compact`
    CLI itself is a model-free command. The Embedder is dropped entirely: the
    Store is built with `embedder=None` (dimension from `cfg`, the same
    "model-free" construction `_default_health_status_factory()` and
    `default_freshness_resource_factory()` use). The resource stays CACHED
    (`Store` is a per-operation connection factory, safe to share across
    executor threads; `LazyResolvedResource` is now thread-safe) and is
    resolved off the event loop by the handlers below."""

    def _build() -> "tuple[Any, Path, dict]":
        import brain as _cli  # DISCLOSED IMPORT -- see retrieval.py's own module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        store = _cli._store(repo, cfg, None, allow_unsafe=False)
        return store, repo, cfg

    return _build


# ---------------------------------------------------------------------------
# SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (AMD10-100): bounded-wait executor
# offload for all three storage routes, mirroring `indexing.py::_freshness`
# and `retrieval.py::_query` exactly. Resource resolution AND the facade call
# run in ONE closure on an executor thread, coalesced through `SingleFlight`,
# shielded, bounded.
#
# KEYS: `/budgets` and `/eviction-preview` are parameterless pure reads, one
# fixed key each. `/compact` keys on `("compact", dry_run)`: a dry-run preview
# and a real compact return DIFFERENT report shapes, so coalescing one under
# the other would hand a caller the wrong shape; two identical `dry_run=X`
# calls coalescing onto one physical compaction is safe (compact is
# idempotent for a repeated identical request -- the same end state).
#
# `STORAGE_SINGLEFLIGHT_LIMIT = 2` and the 30.0s ceiling are disclosed
# judgment calls, not load measurements: 2 mirrors `RETRIEVAL_/GRAPH_/FORGET_
# SINGLEFLIGHT_LIMIT`; 30.0s mirrors `_FORGET_FAST_TIMEOUT_SECONDS`
# (a mutate with a background-completing tail). DISCLOSED: a real (non-dry-run)
# compact that outlives the ceiling returns `cortex_degraded` while the
# VACUUM keeps running to completion in the background (shielded).
# ---------------------------------------------------------------------------
STORAGE_SINGLEFLIGHT_LIMIT: Final[int] = 2
_STORAGE_FAST_TIMEOUT_SECONDS: Final[float] = 30.0


@dataclass
class StorageService:
    """Per-app configuration `create_app()` stores at `app.state.storage`,
    mirroring `IndexingService`'s own `app.state.*` convention.
    `singleflight` (AMD10-100): one instance per app, shared by the three
    routes under per-route keys (see the block comment above)."""

    resource: "LazyResolvedResource[tuple[Any, Path, dict]]"
    singleflight: SingleFlight


async def _offload(service: StorageService, key: "tuple | str", fn: "Callable[[], Any]") -> Any:
    """Runs `fn` (resolve + facade call) on an executor thread, coalesced by
    `key`, shielded, bounded by `_STORAGE_FAST_TIMEOUT_SECONDS`. MUST be called
    only AFTER `authorize()` (Gate 0), never before."""
    # SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001 (AMD10-116): no outer
    # `asyncio.shield` -- a STARTED call is already shielded inside
    # `SingleFlight.run`; a still-QUEUED `compact` whose caller timed out must
    # leave no run behind instead of vacuuming after `cortex_degraded`.
    try:
        return await asyncio.wait_for(
            service.singleflight.run(key, fn),
            timeout=_STORAGE_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            # Megumi N1(c): a compact that had already STARTED still completes.
            detail=(
                f"storage operation exceeded the {_STORAGE_FAST_TIMEOUT_SECONDS}s bounded wait; "
                "an operation that had already started may still complete"
            ),
        ) from None


def _parse_compact_body(body: dict) -> bool:
    """`dry_run` is client-controlled (compact's own non-destructive preview
    path); `allow_unsafe`, if present in the body, is silently IGNORED --
    see module docstring's own paragraph on why."""
    dry_run = body.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="dry_run must be a bool")
    return dry_run


async def _read_json_body(request: Request) -> dict:
    """Duplicated from every sibling route module's own identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention. An EMPTY body is tolerated (returns
    `{}`) since `/compact`'s own `dry_run` field is optional."""
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = await request.json()
    except Exception as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"malformed JSON body: {exc}") from None
    if not isinstance(data, dict):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="request body must be a JSON object")
    return data


async def _compact(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=compact)

    body = await _read_json_body(request)
    dry_run = _parse_compact_body(body)

    service: StorageService = request.app.state.storage

    def _resolve_and_compact() -> dict:
        if dry_run:
            # SEC-COMPACTPREVIEWHOLD-9.13.0-P3-001 (AMD10-159, Toji 2026-10-23 SEC-TOJI-305): a preview "mutates
            # nothing" but is NOT memory-only -- `Store.compact(dry_run=True)` initialises the schema, opens a
            # connection and takes BEGIN IMMEDIATE (rolled back) -- so it holds the store for its whole life, like any
            # real store read. A non-blocking READ is taken HERE, in the worker and BEFORE the store is constructed,
            # and kept through the connection close: a restore (or any REPLACE) that is already running refuses the
            # preview (`cortex_degraded`, nothing constructed or opened); a preview already running is DRAINED by
            # the REPLACE that arrives afterwards, which waits for it (a worker is attached so the hold keeps
            # counting however long the preview runs). The route's own authorization only PEEKED the gate.
            with hold_for(request, READ, "storage-compact-preview", wait=False) as preview_token:
                worker = preview_token.attach_worker() if preview_token is not None else None
                try:
                    store, repo, cfg = service.resource.resolve()
                    return compact(
                        CompactRequest(repo=repo, cfg=cfg, store=store, dry_run=True, allow_unsafe=False)
                    ).report
                finally:
                    if worker is not None:
                        worker.done()
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-004, Megumi change 7): a real compact rewrites the store
        # (VACUUM), so it holds REPLACE and index.lock itself, taken here INSIDE the worker. Compact
        # used to abort on its OWN lock (`aborted_lock_held`) the moment the UI also held index.lock;
        # `lock_held_by_caller=True` tells it the caller owns the lock, so it runs to completion.
        #
        # SEC-COMPACTPREVIEWHOLD-9.13.0-P3-001: REPLACE is taken BEFORE the store is constructed (the resource is
        # resolved under it), then `index.lock` (the total order is lane permit, gate, index.lock). `data_dir`
        # needs only `repo`/`cfg`, which come out of the same resolve.
        from cortex import paths as _paths

        with hold_for(request, REPLACE, "storage-compact"):
            store, repo, cfg = service.resource.resolve()
            data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
            with held_index_lock(data_dir, "compact") as lock_handle:
                check_lock(lock_handle)  # Megumi finding 2: the token is re-read right before the VACUUM
                return compact(
                    CompactRequest(
                        repo=repo, cfg=cfg, store=store, dry_run=False, allow_unsafe=False,
                        lock_held_by_caller=True,
                    )
                ).report

    try:
        report = await _offload(service, ("compact", dry_run), _resolve_and_compact)
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": report})


async def _budgets(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_budgets)

    service: StorageService = request.app.state.storage

    def _resolve_and_get_budgets() -> dict:
        store, _repo, cfg = service.resource.resolve()
        return get_budgets(BudgetsRequest(store=store, cfg=cfg)).budgets

    try:
        budgets = await _offload(service, "budgets", _resolve_and_get_budgets)
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"budgets": budgets})


async def _eviction_preview(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=preview_eviction)

    service: StorageService = request.app.state.storage

    def _resolve_and_preview() -> dict:
        store, _repo, cfg = service.resource.resolve()
        return preview_eviction(EvictionPreviewRequest(store=store, cfg=cfg)).preview

    try:
        preview = await _offload(service, "eviction_preview", _resolve_and_preview)
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"preview": preview})


def storage_routes() -> "list[Route]":
    """The storage routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route("/api/v1/storage/compact", _compact, methods=["POST"]),
        Route("/api/v1/storage/budgets", _budgets, methods=["GET"]),
        Route("/api/v1/storage/eviction-preview", _eviction_preview, methods=["GET"]),
    ]
