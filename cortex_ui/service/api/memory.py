"""cortex_ui.service.api.memory -- POST /api/v1/memory/remember (task T2.4,
v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes -- `mutate` requires Gate
0 + CSRF), Sec10 (Memory domain: "remember with allowed types and
references, distill, seed"), Sec11.1/Sec11.2 (API contract, closed error
taxonomy).

WIRE CONTRACT -- reconciled directly against `frontend/cortex-ui/src/
screens/daily-workspace/dailyWorkspaceTransport.ts`'s own disclosed,
long-standing assumption (that module's `remember()`/
`parseRememberResultPayload`, verified real against `cortex.memory.
build_remember_response()` at the time it was written, task UI-29):
`POST /api/v1/memory/remember` accepts `{text, mem_type, refs?}` and
returns `cortex_ui.facade.memory.remember()`'s own `RememberResult.
response` verbatim -- `{"remembered": <id>, "trust": "untrusted"}`, no
field renaming, no re-shaping. `phase4-route-manifest.json`'s
`dailyWorkspace.remember` entry is flipped `assumed` -> `real` by this same
task (at commit time, not by this module).

AUTHORIZATION (governing Sec6.3): `mutate`-class, gated via `cortex_ui.
service.authz.authorize()` -- the SAME shared gate `retrieval.py`'s/
`graph.py`'s own `_query`/`_entity_query` handlers already use. For
`mutate`, `authorize()` additionally enforces the CSRF synchronizer-token
gate (the `X-CSRF-Token` header, verified against the session's own issued
token -- task T2.2's real issuance channel, `auth.py`'s `_login()`/
`_status()`) BEFORE this route's own business logic ever runs --
`tests/cortex_ui/test_api_memory.py::TestCsrfGating` proves this directly
at the route-integration level, mirroring `tests/cortex_ui/test_authz.py::
TestCsrfPrecedesBusinessLogic`'s own pattern.

`agent` IS NEVER A CLIENT-SUPPLIED FIELD (disclosed trust-boundary
decision, this task's own mandate): `cortex.memory.remember()`'s `agent`
parameter permanently attributes a durable write to a named source.
Letting a browser client assert its own value here would let ANY
authenticated browser session impersonate any other agent identity
(`yuuji`/`megumi`/etc.) in the permanent memory record -- only the SERVER
may assign it. `_parse_remember_body()` below reads exactly `text`/
`mem_type`/`refs` from the request body and NOTHING else -- an `agent` key
present in a crafted request body is simply never looked up, structurally
(matching `cortex_ui.service.authz.capability_class_of()`'s own
never-a-request-parameter precedent).
`REMEMBER_AGENT` (below) is the single, fixed attribution value for every
write this route makes: `"cortex-ui"` -- a disclosed judgment call
(flagged for Megumi review, per this codebase's established practice for a
non-obvious choice), distinguishing browser-control-plane-authored
memories from CLI/resident-agent-authored ones (`brain remember --agent
<name>`; the same underlying `cortex_ui.facade.memory.RememberRequest.
agent` field) without inventing a per-session identity this single-owner
system has no concept of.

STORE/EMBEDDER/MEMORIES_DIR CONSTRUCTION -- mirrors `cortex_ui.service.
api.retrieval`'s own STORE/EMBEDDER CONSTRUCTION section: `default_memory_
resource_factory()` imports `brain.py::_embedder`/`_store` and `cortex.
paths.memories_dir` (the CLI's own reference implementation) directly,
rather than re-deriving construction logic (dimension/model-cache/
encryption-key resolution, memories-directory layout) in a second place --
the same disclosed exception to this codebase's usual "duplicate small
private helpers" convention that `retrieval.py`'s own docstring already
argues for, extended here to a THIRD construction path (store + embedder +
memories_dir, vs. retrieval's store + embedder alone). Unlike
`retrieval.py`'s health-adjacent sibling, this route genuinely NEEDS a real
(non-`None`) embedder -- `cortex.memory.remember()` calls `embedder.
embed(text)` -- so `default_memory_resource_factory()` always obtains
one first (the app's ONE shared Embedder when `create_app()` passes an
`embedder_provider`, ISS-SHAREDEMBEDDER-9.13.0-001; otherwise a standalone
`_cli._embedder()` build), then threads it into `_cli._store()`
(mirrors `_default_health_status_factory()`'s OWN embedder=None
"model-free" choice being the exception, not the rule -- this route is not
that exception).

CACHING: the `(store, embedder, memories_dir)` triple is resolved ONCE per
app on first success and reused (`LazyResolvedResource`, matching
`retrieval.py`'s own rationale -- the `Embedder` carries real model-weight
cost); a failed resolution is never cached, so the next request retries
construction fresh.

DEGRADE PATH: identical shared-handler shape to `retrieval.py`'s own
DEGRADE PATH section -- both the lazy resource resolution AND the
`remember()` facade call are wrapped in the SAME try/except, mapped via
the shared `cortex_ui.service.api.map_cortex_exception_to_error_code()`.
`cortex.memory.remember()` also raises a plain `ValueError` for a few of
its OWN internal invariants (e.g. a detected secret in the memory text) --
this is not a `cortex.errors.CortexError`, so it falls through
`map_cortex_exception_to_error_code()`'s catch-all to `INTERNAL_FAILURE`,
matching this codebase's "every facade/service error path... raises
CortexUIError, never a raw exception past a route boundary" discipline
(this route's own defense-in-depth `mem_type` validation below already
rejects the ONE `ValueError` case (`unsupported memory type`) this route
could otherwise trigger deterministically from a malformed request, so a
`ValueError` reaching this catch in practice means either a race with a
concurrent scope change or a genuinely unexpected internal condition --
either way, never left to propagate raw).

VALIDATION (defense-in-depth, not a spec-literal requirement): `text` a
non-empty string; `mem_type` one of the real closed 4-value set `cortex.
memory.ALLOWED_TYPES` -- imported directly here as the single source of
truth (unlike `retrieval.py`'s own hardcoded `TRUST_LEVELS` duplicate,
`ALLOWED_TYPES` is already a named, public, non-underscore-prefixed
constant with nothing DB-CHECK-constraint-only about it, so importing it
here cannot drift the way a hand-copied trust-level list could); `refs`,
when present, a list of strings (shape-only -- the facade's own `cortex.
memory.validate_refs()` does the real existence/repo-escape checking,
deferring value-level checks to the facade exactly as `retrieval.py`
defers `run_query`'s own internals). Every violation raises
`ErrorCode.VALIDATION_FAILED` -- never a raw `KeyError`/`TypeError`
escaping this module's boundary.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.memory import ALLOWED_TYPES as MEM_TYPES
from cortex_ui.facade.memory import RememberRequest, remember
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import SingleFlight  # SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001
from cortex_ui.service.store_gate import WRITE, hold_for  # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-003)

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "REMEMBER_AGENT",
    "REMEMBER_SINGLEFLIGHT_LIMIT",
    "MemoryService",
    "default_memory_resource_factory",
    "memory_routes",
]

# Disclosed judgment call -- see module docstring's `agent` section. Every
# write this route makes is attributed to this single, fixed value; never
# client-suppliable.
REMEMBER_AGENT: str = "cortex-ui"

# ---------------------------------------------------------------------------
# SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (AMD10-100): `/memory/remember` used to
# resolve `MemoryService.resource` -- which constructs a REAL `Embedder` (model
# load, measured 3.578s unloaded / ~14.5s on a cold download in the
# `_RETRIEVAL_FAST_TIMEOUT_SECONDS` / AMD10-46 derivations) -- and then ran
# `remember()` (an embedding + a SQLite write + a file write) synchronously on
# the event loop. Both now run in ONE closure on an executor thread, bounded
# and shielded, mirroring `retrieval.py::_query`.
#
# WRITE-COALESCING HAZARD (Megumi LOOPBLOCK plan review, binding condition 6):
# `SingleFlight` coalesces concurrent calls with the SAME key onto one
# executor call. `remember()` is a `mutate`: every call mints a NEW, DISTINCT
# memory row, so a content-derived key would hand a second, byte-identical
# concurrent request the FIRST caller's `remembered: <id>` -- a memory id its
# own logical write never created. Every call therefore uses a fresh
# `uuid.uuid4().hex` key (never repeated, so nothing ever coalesces) and gets
# only the semaphore bound + shield + bounded-wait discipline from
# `SingleFlight`. `tests/cortex_ui/test_loopblock_offload.py::
# TestRememberNeverCoalescesDistinctWrites` pins this.
#
# `REMEMBER_SINGLEFLIGHT_LIMIT = 2` is a disclosed judgment call (mirrors
# `RETRIEVAL_SINGLEFLIGHT_LIMIT`), not a load-measured one. The 30.0s ceiling
# reuses `retrieval._RETRIEVAL_FAST_TIMEOUT_SECONDS`'s measured derivation
# (same cold-embedder cost plus one row write) rather than minting an
# unmeasured number. DISCLOSED: on timeout the response is `cortex_degraded`
# but the write is NOT cancelled (shielded, like `forget.py`); a client that
# blindly retries could create a second memory.
# ---------------------------------------------------------------------------
REMEMBER_SINGLEFLIGHT_LIMIT: Final[int] = 2
_MEMORY_FAST_TIMEOUT_SECONDS: Final[float] = 30.0


def default_memory_resource_factory(
    repo_root: "str | Path",
    config: "dict | None",
    embedder_provider: "Callable[[], Any] | None" = None,
) -> "Callable[[], tuple[Any, Any, Path]]":
    """Builds the lazy `(Store, Embedder, memories_dir)` closure
    `MemoryService` wraps in a `LazyResolvedResource`.

    `embedder_provider` (ISS-SHAREDEMBEDDER-9.13.0-001, AMD10-118): when given,
    the Embedder is the app's ONE shared instance (already built by the startup
    prewarm on a real server), so the first remember builds no model of its own.
    `None` keeps the standalone behavior (`brain._embedder()`). `cortex`/`brain` are
    imported INSIDE the returned closure, never at this module's import
    time -- matching `cortex_ui.service.api.retrieval.default_retrieval_
    resource_factory()`'s own lazy-import discipline exactly, so simply
    importing this module (hence calling `create_app()`) never touches the
    real Cortex brain filesystem; only an actual `/api/v1/memory/remember`
    request does. See this module's own docstring's STORE/EMBEDDER/
    MEMORIES_DIR CONSTRUCTION section for why a real (non-`None`) embedder
    is always constructed here, unlike `_default_health_status_factory()`'s
    own `embedder=None` "model-free" choice.
    """

    def _build() -> "tuple[Any, Any, Path]":
        import brain as _cli  # DISCLOSED IMPORT -- see cortex_ui.service.api.retrieval's module docstring
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        embedder = embedder_provider() if embedder_provider is not None else _cli._embedder(repo, cfg)
        store = _cli._store(repo, cfg, embedder, allow_unsafe=False)
        memories_dir = _paths.memories_dir(repo, cfg, allow_unsafe=False)
        return store, embedder, memories_dir

    return _build


@dataclass
class MemoryService:
    """Per-app configuration `create_app()` stores at `app.state.memory`,
    mirroring `RetrievalService`'s/`GraphQueryService`'s own `app.state.*`
    convention. `repo_root` is carried SEPARATELY from the lazily-resolved
    `(store, embedder, memories_dir)` triple (unlike those two sibling
    services): `cortex.memory.remember()` needs `repo_root` itself (for
    `validate_refs()`'s own repo-escape/existence checking of any supplied
    `refs`), not merely to build the `(store, embedder)` pair -- `create_
    app()` threads its own `repo_root` argument straight through here,
    cheaply, with no lazy resolution needed (it is already a plain value,
    never I/O)."""

    resource: "LazyResolvedResource[tuple[Any, Any, Path]]"
    repo_root: Path
    # SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (AMD10-100): bounds concurrent
    # offloaded `remember()` calls; keyed per call (never content) -- see the
    # WRITE-COALESCING HAZARD block above.
    remember_singleflight: SingleFlight


async def _read_json_body(request: Request) -> dict:
    """Deliberately duplicated from `auth.py`'s/`authz.py`'s/`retrieval.
    py`'s identically-named private helper rather than imported -- matches
    those modules' own established precedent of keeping each service
    module's own private helpers self-contained."""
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


def _parse_refs(value: object) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="refs must be a list of strings")
    return value


def _parse_remember_body(body: dict) -> dict:
    """Reads EXACTLY `text`/`mem_type`/`refs` from `body` -- see module
    docstring's `agent` section for why an `agent` key, if present, is
    never looked up here or anywhere else in this module."""
    text = body.get("text")
    if not isinstance(text, str) or not text:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="text is required")

    mem_type = body.get("mem_type")
    if not isinstance(mem_type, str) or mem_type not in MEM_TYPES:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"mem_type must be one of {sorted(MEM_TYPES)}",
        )

    refs = _parse_refs(body.get("refs"))

    return {"text": text, "mem_type": mem_type, "refs": refs}


async def _remember(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 (owner login) + CSRF (mutate-class, governing Sec6.3) -- see
    # module docstring's AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=remember)

    body = await _read_json_body(request)
    parsed = _parse_remember_body(body)

    service: MemoryService = request.app.state.memory

    # `authorize()` above stays on the request coroutine, BEFORE any executor
    # call -- an unauthenticated caller can never trigger construction I/O.
    def _resolve_and_remember() -> dict:
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-003): the WRITE hold is taken HERE,
        # inside the worker, never in the coroutine above. A queued call whose
        # caller timed out or was cancelled never runs, so a token taken before the
        # worker would never be released; taken here it is released in the
        # `finally` of `hold_for`. A backup or restore in progress refuses it with
        # the holder's label and age (`cortex_degraded`).
        with hold_for(request, WRITE, "memory-remember", wait=False):
            store, embedder, memories_dir = service.resource.resolve()
            return remember(
                RememberRequest(
                    repo_root=service.repo_root,
                    text=parsed["text"],
                    mem_type=parsed["mem_type"],
                    agent=REMEMBER_AGENT,  # NEVER client-supplied -- see module docstring
                    store=store,
                    embedder=embedder,
                    memories_dir=memories_dir,
                    refs=parsed["refs"],
                )
            ).response

    try:
        # SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001 (AMD10-116): NO outer
        # `asyncio.shield` around `run()`. `SingleFlight.run` already shields a
        # STARTED write (it runs to completion, the disclosed contract below);
        # the outer shield's only extra effect was keeping a still-QUEUED
        # write alive after its caller timed out, so it executed after the
        # client had been told `cortex_degraded`. A timed-out queued write now
        # leaves no run behind.
        response = await asyncio.wait_for(
            service.remember_singleflight.run(uuid.uuid4().hex, _resolve_and_remember),
            timeout=_MEMORY_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            # Megumi N1(c): word it so it never implies the write did not
            # happen -- a write that had already STARTED still completes.
            detail=(
                f"memory write exceeded the {_MEMORY_FAST_TIMEOUT_SECONDS}s bounded wait; "
                "a write that had already started may still complete"
            ),
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(response)


def memory_routes() -> "list[Route]":
    """The memory route this module contributes to `create_app()`,
    matching `retrieval.py`'s/`graph.py`'s own `*_routes()` ->
    `list[Route]` convention."""
    return [Route("/api/v1/memory/remember", _remember, methods=["POST"])]
