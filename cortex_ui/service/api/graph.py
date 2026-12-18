"""cortex_ui.service.api.graph -- POST /api/v1/graph/query (task
IMPL-CORTEXUIREAD-9.13.0-001, v9.13.0 Phase 4 read-slice).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes), Sec10 (Graph domain),
Sec11.1/Sec11.2 (API contract, closed error taxonomy).

WIRE CONTRACT -- reconciled directly against `frontend/cortex-ui/src/
screens/knowledge-graph/graphTransport.ts`'s own disclosed, long-standing
assumption (that module's own header, verified real against
`cortex.graph.query_open_by_type()`'s `cols` list and `cortex.release.
run_entity_query()`'s inline SQL at the time it was written): `POST
/api/v1/graph/query` accepts `{entity_type, trust?, limit?, show_edges?}`
and returns `cortex_ui.facade.graph.entity_query()`'s own `GraphOpResult.
result` dict VERBATIM as the JSON body -- `{"cmd": "query", "entity_type":
..., "entities": [...], "edges"?: [...]}` -- no further envelope wrapping,
matching that module's own disclosed assumption that "the wire body IS
that inner dict's own keys, not a further-nested `{"result": {...}}`
envelope." The `"cmd"` key is a CLI-rendering artifact
`graphTransport.ts`'s own parser already documents it does not read or
require. `phase4-route-manifest.json`'s `knowledgeGraph.entityQuery` entry
is flipped `assumed` -> `real` by this same task.

AUTHORIZATION (governing Sec6.3): `read`-class (`cortex_ui.facade.graph.
entity_query`'s own `@capability("read")`), gated via the SAME `cortex_ui.
service.authz.authorize()` `retrieval.py`'s sibling route uses -- Gate 0
(owner login) only, no CSRF, matching `graphTransport.ts`'s own header note
("no CSRF seam: entity_query is read-class").

ENVELOPE DIVERGENCE FOUND AND RESOLVED, BACKEND-SIDE (task brief: "prefer
fixing the BACKEND to match the disclosed frontend contract"):
`graphTransport.ts`'s real, disclosed `EntityQueryRequest.trust?:
readonly TrustLevel[]` sends a LIST of trust levels (or omits the field
entirely) -- but `cortex_ui.facade.graph.EntityQueryRequest.trust` is a
single REQUIRED `str` field. Reading `cortex.release.run_entity_query()`'s
own real body directly (`.protocol-state/brain/cortex/release.py`) shows
this is not actually a type mismatch: that function does
`trust_list = [t.strip() for t in trust.split(",") if t.strip()]` --
the facade's `trust` parameter is a COMMA-JOINED STRING encoding of the
exact same list the frontend already sends, not a genuinely different
data model. This route therefore ADAPTS server-side: `_parse_entity_query_
body()` accepts the frontend's real list (or defaults to all three trust
levels when omitted, mirroring `retrieval.py`'s own default) and joins it
with `","` before constructing the facade's `EntityQueryRequest` -- the
frontend needed NO change, since its own request shape was always the
correct, disclosed one; only this NEW backend route needed to bridge the
one real divergence between "what the frontend sends" and "what the
facade's own parameter type literally is."

`install_id` is NEVER read from the request body and is always passed as
`None` to the facade (no filter) -- `graphTransport.ts`'s own header
already discloses this exact posture ("install_id is NEVER an outbound
HTTP request field this module sends... assumed to derive install scope
from the authenticated session server-side"); no such session-linked
install-scope derivation mechanism exists anywhere in this codebase yet,
so `None` (no filter) is both the honest current behavior AND what a
session with no known install would need to fall back to regardless.

STORE CONSTRUCTION -- graph queries need ONLY a `Store`, never an
`Embedder` (`entity_query` is a SQL filter/listing operation, no vector
search -- see `graphTransport.ts`'s own "entity search is filter/browse,
not free-text search" SCOPE NOTE). `default_graph_store_factory()` below
therefore calls `brain._store(repo, cfg, embedder=None, ...)` directly --
the SAME "model-free command" construction path `brain.py`'s own `status`/
`doctor`/`dedup`/`export`/`reset` commands use, per that function's own
docstring, avoiding ANY model-weight load cost for a route that has no use
for one. See `retrieval.py`'s own module docstring for the full DISCLOSED
IMPORT rationale (importing `brain._store`/`brain._embedder` directly
rather than re-deriving security-sensitive construction logic) -- the same
reasoning applies here verbatim, not repeated in full.

CACHING / DEGRADE PATH: identical pattern to `retrieval.py` --
`GraphQueryService.resource` (`LazyResolvedResource`) caches a successfully
resolved `Store` (cheap to reconstruct on its own, but consistent with the
sibling module's own "cache once, retry after failure" shape rather than
inventing a different one for no reason); both resolution and the
`entity_query()` call itself are wrapped in one `try/except`, mapped via
the shared `cortex_ui.service.api.map_cortex_exception_to_error_code()`.

VALIDATION (defense-in-depth): `entity_type` required, must be one of the
REAL 8-value closed set (`cortex_entities.entity_type`'s CHECK constraint,
the SAME set `graphTransport.ts::GRAPH_ENTITY_TYPES` already validates
client-side); `trust`, when present, a non-empty list of strings each in
the real 3-value closed set; `limit`, when present, an integer in
`[1, MAX_ENTITY_QUERY_LIMIT]` (disclosed judgment call, mirrors `cortex_ui.
service.api.MAX_PAGE_SIZE`'s own precedent, deliberately smaller here since
an entity-listing page is a lighter operation than the shell's generic
pagination scaffold accounts for); `show_edges`, when present, a boolean.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.graph import EntityQueryRequest, EntityTypeCountsRequest, entity_query, entity_type_counts
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import SingleFlight  # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "MAX_ENTITY_QUERY_LIMIT",
    "MAX_RESPONSE_EDGES",
    "ENTITY_TYPES",
    "TRUST_LEVELS",
    "GRAPH_SINGLEFLIGHT_LIMIT",
    "GraphQueryService",
    "default_graph_store_factory",
    "graph_routes",
]

# Disclosed judgment call -- see module docstring's VALIDATION section.
MAX_ENTITY_QUERY_LIMIT: int = 200

# SEC-UIDESIGN-9.13.0-013 remediation (Megumi Tier-2 finding 2, P2,
# CWE-770/A04): `MAX_ENTITY_QUERY_LIMIT` bounds the REQUEST's `limit`
# parameter -- and therefore the `entities` array -- but `run_entity_
# query()`'s own batched edges SQL (`.protocol-state/brain/cortex/
# release.py`, `SELECT ... FROM cortex_edges WHERE from_entity_id IN
# (...)`) has NO `LIMIT` clause of its own: the `edges` array returned when
# `show_edges=True` is bounded only by however many outbound edges the
# (<=200) returned entities happen to have, which this route's own
# `limit` parameter does NOT constrain. This is a RESPONSE-level bound
# (distinct from `MAX_ENTITY_QUERY_LIMIT`'s REQUEST-level one), enforced
# in `_entity_query()` by truncating the real `edges` array to this many
# entries BEFORE it is ever serialized into the JSON response -- "impose a
# response-level entities/edges maximum server-side ahead of the full-
# array parse," per -013's own recorded requirement, never relying on
# `graphTransport.ts`'s/`GraphCanvas.tsx`'s/`GraphTable.tsx`'s existing
# downstream render caps (the exact gap -013 named). Disclosed judgment
# call, no spec-mandated ceiling: 1000 is generous for this project's real
# usage (a personal, single-owner local knowledge graph, per Megumi's own
# "practical severity" framing) while still being a hard, response-size
# bound rather than unbounded growth. Truncation (not refusal) was chosen
# deliberately: it directly bounds response size/parse cost (the actual
# CWE-770 concern) without requiring the client to retry a differently-
# shaped request, and is silently forward-compatible with
# `graphTransport.ts`'s existing parser either way (which reads `entities`/
# `edges` by key and does not itself reject a shorter-than-expected array).
MAX_RESPONSE_EDGES: int = 1000

# REAL, verified against `cortex_entities.entity_type`'s CHECK constraint
# (`.protocol-state/brain/cortex/store.py`) -- the SAME set
# `graphTransport.ts::GRAPH_ENTITY_TYPES` already validates client-side.
ENTITY_TYPES = frozenset(
    {"Decision", "SEC-ID", "WorkItem", "Version", "File", "Blocker", "Release", "Lesson"}
)

# REAL, same 3-value closed set as `retrieval.py::TRUST_LEVELS`.
TRUST_LEVELS = frozenset({"trusted", "semi", "untrusted"})
_DEFAULT_TRUST_LEVELS = ("trusted", "semi", "untrusted")

# SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-001 remediation (ISS-HYBRIDRECALL-9.13.0-001
# dispatch, Megumi finding, 2026-09-09): bounded-wait executor offload,
# mirroring `retrieval.py::_RETRIEVAL_FAST_TIMEOUT_SECONDS` and `cortex_ui.
# service.app._health()`'s own already-reviewed pattern -- see either of
# those for the full design rationale this duplicates rather than imports
# (per-module self-contained-helper convention, `retrieval.py`'s own
# `_read_json_body` precedent). Graph entity queries are a SQL filter/
# listing operation (module docstring's STORE CONSTRUCTION section --
# never a vector search), lighter than `retrieval.py`'s own hybrid/vector
# queries; not independently timed by this task's own measurement pass
# (that pass targeted the ACTUAL reported symptom, `retrieval.py`'s hybrid
# recall), so this reuses `retrieval.py`'s own reasoned bound rather than
# inventing a second, unmeasured number for a lighter operation -- a
# disclosed judgment call, flagged for Megumi review.
_GRAPH_FAST_TIMEOUT_SECONDS: Final[float] = 30.0

# ---------------------------------------------------------------------------
# SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002 remediation (ISS-HYBRIDRECALL-9.13.0-
# 001 dispatch, Megumi finding 2, 2026-09-09): single-flight coalescing via
# the new shared `cortex_ui.service.singleflight.SingleFlight` primitive --
# see that module's own docstring for the full design, and `retrieval.py`'s
# identical `_RETRIEVAL_SINGLEFLIGHT_LIMIT` for the sibling reasoning this
# mirrors. `_entity_query()` below keys its call by a stable, normalized
# tuple of `_parse_entity_query_body()`'s own parsed parameters.
#
# `GRAPH_SINGLEFLIGHT_LIMIT = 2` reuses `retrieval.py`'s own reasoned bound
# rather than inventing a second, unmeasured number for this lighter SQL
# filter/listing operation -- the SAME disclosed judgment call this file's
# own `_GRAPH_FAST_TIMEOUT_SECONDS` above already made for its timeout,
# flagged for Megumi review the same way.
GRAPH_SINGLEFLIGHT_LIMIT: Final[int] = 2


def _entity_query_singleflight_key(parsed: dict) -> tuple:
    """Normalizes `_parse_entity_query_body()`'s output into a stable,
    hashable key. `trust` is a comma-joined string by the time it reaches
    here (module docstring's ENVELOPE DIVERGENCE note), but the JOIN ORDER
    is not itself significant: `run_entity_query()` (`.protocol-state/brain/
    cortex/release.py`) consumes `trust` only as an unordered SQL `IN (...)`
    set-membership filter, so `trust=["trusted","semi"]` and
    `trust=["semi","trusted"]` are the SAME logical request. The tokens are
    therefore sorted before keying -- mirroring `retrieval.py`'s own sorted-
    trust `_query_singleflight_key`/`_input_singleflight_key` sibling
    helpers -- so two requests differing only in client-supplied trust-array
    order still coalesce onto ONE `entity_query()` call
    (SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-004)."""
    trust_tokens = tuple(sorted(parsed["trust"].split(",")))
    return (
        "entity_query",
        parsed["entity_type"],
        trust_tokens,
        parsed["limit"],
        parsed["show_edges"],
    )


def _entity_type_counts_singleflight_key(parsed: dict) -> tuple:
    """ISS-WORKSPACECOLLECTIONS-9.13.0-001: mirrors
    `_entity_query_singleflight_key`'s own sorted-trust-tuple normalization
    exactly (SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-004 class fix) -- `trust`
    reaches here as a comma-joined string (module docstring's ENVELOPE
    DIVERGENCE note), and `run_entity_type_counts()`
    (`.protocol-state/brain/cortex/release.py`) consumes it only as an
    unordered SQL `IN (...)` set-membership filter via
    `count_open_by_type()`, so two requests differing only in client-supplied
    trust-array order must coalesce onto ONE `entity_type_counts()` call."""
    trust_tokens = tuple(sorted(parsed["trust"].split(",")))
    return ("entity_type_counts", trust_tokens)


def default_graph_store_factory(repo_root: "str | Path", config: "dict | None") -> "Callable[[], Any]":
    """Builds the lazy `Store`-only closure `GraphQueryService` wraps in a
    `LazyResolvedResource`. See module docstring's STORE CONSTRUCTION
    section for why no `Embedder` is ever built here, and `retrieval.py`'s
    own module docstring for the full DISCLOSED IMPORT rationale this
    mirrors."""

    def _build() -> Any:
        import brain as _cli  # DISCLOSED IMPORT -- see retrieval.py's module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _cli._store(repo, cfg, None, allow_unsafe=False)

    return _build


@dataclass
class GraphQueryService:
    """Per-app configuration `create_app()` stores at `app.state.graph`,
    mirroring `RetrievalService`'s own `app.state.retrieval` convention.

    `singleflight` (SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002): one
    `SingleFlight` instance, constructed per-app by `create_app()` (never
    shared across apps -- every independent test app gets its own
    coalescing/bounding state).

    `counts_singleflight` (ISS-WORKSPACECOLLECTIONS-9.13.0-001): a SEPARATE
    `SingleFlight` instance for `/api/v1/graph/counts`, own budget,
    independent of `singleflight` (the `/api/v1/graph/query` route's own) --
    matches the established "one `SingleFlight` per route" convention
    `RetrievalService.query_singleflight`/`.input_singleflight` already set,
    so a slow `entity_query` call in flight never coalesces with, or blocks,
    a concurrent `entity_type_counts` call."""

    resource: LazyResolvedResource
    singleflight: SingleFlight
    counts_singleflight: SingleFlight


async def _read_json_body(request: Request) -> dict:
    """Deliberately duplicated -- see `retrieval.py`'s identical helper's
    own docstring for the established per-module self-containment
    precedent this follows."""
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


def _parse_entity_query_body(body: dict) -> dict:
    entity_type = body.get("entity_type")
    if not isinstance(entity_type, str) or entity_type not in ENTITY_TYPES:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="entity_type is required and must be a known entity type",
        )

    trust_raw = body.get("trust")
    if trust_raw is None:
        trust_list = list(_DEFAULT_TRUST_LEVELS)
    else:
        if not isinstance(trust_raw, list) or not trust_raw or not all(isinstance(v, str) for v in trust_raw):
            raise CortexUIError(
                ErrorCode.VALIDATION_FAILED, detail="trust must be a non-empty list of strings"
            )
        for item in trust_raw:
            if item not in TRUST_LEVELS:
                raise CortexUIError(
                    ErrorCode.VALIDATION_FAILED, detail=f"trust contains an unrecognized value: {item}"
                )
        trust_list = trust_raw

    limit = body.get("limit", 50)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_ENTITY_QUERY_LIMIT):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"limit must be an integer between 1 and {MAX_ENTITY_QUERY_LIMIT}",
        )

    show_edges = body.get("show_edges", False)
    if not isinstance(show_edges, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="show_edges must be a boolean")

    return {
        "entity_type": entity_type,
        # ENVELOPE DIVERGENCE, resolved server-side -- see module docstring.
        "trust": ",".join(trust_list),
        "limit": limit,
        "show_edges": show_edges,
    }


def _parse_counts_body(body: dict) -> dict:
    """ISS-WORKSPACECOLLECTIONS-9.13.0-001: mirrors
    `_parse_entity_query_body()`'s own trust validation/defaulting exactly
    (no `entity_type`/`limit`/`show_edges` fields exist for this route --
    the response always carries all 8 GRAPH_ENTITY_TYPES keys, so there is
    nothing to filter/page/expand)."""
    trust_raw = body.get("trust")
    if trust_raw is None:
        trust_list = list(_DEFAULT_TRUST_LEVELS)
    else:
        if not isinstance(trust_raw, list) or not trust_raw or not all(isinstance(v, str) for v in trust_raw):
            raise CortexUIError(
                ErrorCode.VALIDATION_FAILED, detail="trust must be a non-empty list of strings"
            )
        for item in trust_raw:
            if item not in TRUST_LEVELS:
                raise CortexUIError(
                    ErrorCode.VALIDATION_FAILED, detail=f"trust contains an unrecognized value: {item}"
                )
        trust_list = trust_raw

    return {
        # ENVELOPE DIVERGENCE, resolved server-side -- see module docstring.
        "trust": ",".join(trust_list),
    }


def _bound_response_edges(result: dict) -> dict:
    """SEC-UIDESIGN-9.13.0-013 remediation -- see `MAX_RESPONSE_EDGES`'s own
    docstring for the full rationale. Truncates `result["edges"]` (present
    only when the caller requested `show_edges=True`) to at most
    `MAX_RESPONSE_EDGES` entries BEFORE the caller ever serializes this
    dict into a `JSONResponse` -- the bound is real by the time the bytes
    leave this process, never merely a downstream/frontend convention.
    Returns a NEW dict when truncation is needed (never mutates
    `entity_query()`'s own returned `GraphOpResult.result` in place); returns
    `result` UNCHANGED (same object, no copy) when no `edges` key is present
    or it is already within bound -- the common case incurs no extra
    allocation."""
    edges = result.get("edges")
    if not isinstance(edges, list) or len(edges) <= MAX_RESPONSE_EDGES:
        return result
    bounded = dict(result)
    bounded["edges"] = edges[:MAX_RESPONSE_EDGES]
    return bounded


async def _entity_query(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=entity_query)

    body = await _read_json_body(request)
    parsed = _parse_entity_query_body(body)

    service: GraphQueryService = request.app.state.graph

    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-001 remediation -- see
    # `_GRAPH_FAST_TIMEOUT_SECONDS`'s own block comment. Resource resolution
    # AND the `entity_query()` call itself (both synchronous, potentially
    # SQLite-blocking) now run off the event-loop thread, bounded by a fast
    # ceiling, matching `retrieval.py::_query()`'s own identical fix.
    #
    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002 remediation -- see
    # `GRAPH_SINGLEFLIGHT_LIMIT`'s own block comment. Identical concurrent
    # requests (same normalized key) now COALESCE onto ONE executor call via
    # `service.singleflight`, matching `retrieval.py::_query()`'s own
    # identical fix.
    def _resolve_and_entity_query() -> dict:
        store = service.resource.resolve()
        result = entity_query(
            EntityQueryRequest(
                store=store,
                entity_type=parsed["entity_type"],
                trust=parsed["trust"],
                limit=parsed["limit"],
                install_id=None,  # module docstring's ENVELOPE DIVERGENCE note
                show_edges=parsed["show_edges"],
            )
        )
        return result.result

    key = _entity_query_singleflight_key(parsed)
    try:
        result_dict = await asyncio.wait_for(
            service.singleflight.run(key, _resolve_and_entity_query),
            timeout=_GRAPH_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"graph entity query exceeded the {_GRAPH_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(_bound_response_edges(result_dict))


async def _entity_type_counts_handler(request: Request) -> JSONResponse:
    """ISS-WORKSPACECOLLECTIONS-9.13.0-001: `POST /api/v1/graph/counts` --
    per-type open-entity counts (all 8 GRAPH_ENTITY_TYPES keys, zero-filled)
    in ONE call, mirroring `_entity_query()`'s own authorize/parse/bounded-
    wait/singleflight/error-mapping shape exactly, but keyed on its OWN
    `service.counts_singleflight` instance (never shared with the query
    route's own `service.singleflight`)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section (same posture as _entity_query).
    await authorize(request, auth=auth, authz=authz, facade_fn=entity_type_counts)

    body = await _read_json_body(request)
    parsed = _parse_counts_body(body)

    service: GraphQueryService = request.app.state.graph

    def _resolve_and_count() -> dict:
        store = service.resource.resolve()
        result = entity_type_counts(
            EntityTypeCountsRequest(store=store, trust=parsed["trust"], install_id=None)
        )
        return result.result

    key = _entity_type_counts_singleflight_key(parsed)
    try:
        result_dict = await asyncio.wait_for(
            service.counts_singleflight.run(key, _resolve_and_count),
            timeout=_GRAPH_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"entity type counts exceeded the {_GRAPH_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(result_dict)


def graph_routes() -> "list[Route]":
    """The graph routes this module contributes to `create_app()`, matching
    `retrieval.py`'s/`auth.py`'s/`events.py`'s own `*_routes()` ->
    `list[Route]` convention."""
    return [
        Route("/api/v1/graph/query", _entity_query, methods=["POST"]),
        Route("/api/v1/graph/counts", _entity_type_counts_handler, methods=["POST"]),
    ]
