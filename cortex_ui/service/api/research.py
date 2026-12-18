"""cortex_ui.service.api.research -- `POST /api/v1/research/search` (task
T2.5, v9.13.0 `train_20260817T210601Z_cortex-ui-full-ship`, plan row
`docs/superpowers/plans/2026-08-17-cortex-ui-full-ship-train-plan.md` line
72: "`research.search` route (reuses `retrieval.run_query`)").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes -- `read` requires only
Gate 0, owner login), Sec10 (Research domain), Sec11.1/Sec11.2 (API
contract, closed error taxonomy).

WIRE CONTRACT -- reconciled directly against `frontend/cortex-ui/src/
screens/research-studio/researchTransport.ts`'s own disclosed, long-standing
assumption (that module's `search()`/`SearchRequest`, verified real against
`cortex_ui/facade/retrieval.py::run_query` at the time it was written):
`POST /api/v1/research/search` accepts the SAME body shape
`/api/v1/retrieval/query` accepts (`{text, k, trust?, hybrid?}`) and returns
the SAME envelope (`{"results": [...]}`), because this route reuses the
IDENTICAL real facade function -- `cortex_ui.facade.retrieval.run_query` --
`research.py`'s own facade module declares no search-shaped function of its
own (only investigation CRUD, all still `wired=False` stubs). The plan row's
own mandated test is "route contract, envelope identical to recall";
`tests/cortex_ui/test_api_research.py` proves this directly, including a
byte-for-byte A/B comparison against `/api/v1/retrieval/query`'s own response
for the same fake `run_query` output.

AUTHORIZATION (governing Sec6.3, identical to `retrieval.py::_query`):
`read`-class, gated via `cortex_ui.service.authz.authorize()` -- ONLY Gate 0
(owner login) applies; no CSRF token is required (mutations-only, governing
Sec6.3).

RESOURCE SHARING (deliberate divergence from an independent
`LazyResolvedResource`): this route does NOT construct its own `(Store,
Embedder)` pair. It reads `request.app.state.retrieval` -- the SAME
`cortex_ui.service.api.retrieval.RetrievalService` instance
`cortex_ui.service.app.create_app()` already constructs for `/api/v1/
retrieval/query` -- and calls the SAME cached `LazyResolvedResource.resolve()`
on it. Because this route's search operation IS `retrieval.run_query`
(literally the same facade function, not merely the same shape), resolving a
SECOND, independent `Embedder` here would mean loading real model weights
twice for what is architecturally one search capability exposed at two
paths -- exactly the kind of avoidable duplicate cost `retrieval.py`'s own
module docstring names as the reason `Embedder` construction is cached in
the first place. `tests/cortex_ui/test_api_research.py::
TestSharedResourceWithRetrieval` proves the sharing directly (one resolution
total across both routes), not merely by inspection. This does mean
`research.py` has a load-bearing dependency on `cortex_ui.service.app`
constructing `app.state.retrieval` before this route is ever called --
`create_app()` already does so unconditionally (both routes are mounted by
the same factory call), so there is no ordering gap in practice; a future
route module built independently of `create_app()`'s own wiring should not
assume this pattern generalizes without re-checking that ordering.

TASK T2.7-T2.10 EXTENSION (v9.13.0, plan row "Research CRUD wired real:
list/create/archive/rename (D4)/annotate + annotation-history read
(reload-persistent)"): adds six investigation-CRUD routes below, wiring the
`cortex_ui.facade.research` functions this same task flips from `wired=
False` stubs to real (see that module's own docstring). These routes reuse
the IDENTICAL `request.app.state.retrieval` resource-sharing pattern `_search`
above already established -- investigation CRUD needs only the `Store` half
of the resolved `(store, embedder)` pair (no vector search involved), so
constructing a THIRD independent resource here would repeat the exact
avoidable-duplicate-`Embedder`-cost mistake this module's own RESOURCE
SHARING section above already argues against. No `cortex_ui.service.app`
change was needed to wire these routes live: `research_routes()`'s own
prior docstring already named this SAME list as additive ("T2.7-T2.10's
later CRUD routes... extend this SAME list, they do not replace it"), and
`create_app()` already calls `research_routes()` unconditionally for the
search route -- appending routes to that same function's return value is
sufficient.

WIRE CONTRACT -- reconciled against `frontend/cortex-ui/src/screens/
research-studio/researchTransport.ts`'s own disclosed ASSUMED contract
(that module's header, "WIRE CONTRACT" section) for FOUR of these six
routes: `GET /api/v1/research/investigations` (list, query-string
`?include_archived=true`, matching `healthTransport.ts`'s own GET-for-read
precedent that module cites), `POST /api/v1/research/investigations`
(create, body `{title}`), `POST /api/v1/research/investigations/archive`
(archive, body `{investigation_id}` -- a flat POST body, NOT a path
parameter, matching that transport module's own chosen shape), `POST /api/v1/
research/investigations/annotate` (annotate, body `{investigation_id,
annotation}` -- note the field is `annotation`, not `body`, matching
`AnnotateRequest.annotation` on both the TypeScript transport and this
route's own `cortex_ui.facade.research.AnnotateRequest.annotation`). Every
one of these four returns `{"investigation": {...}}`
(`parseInvestigationResultPayload`'s own expected shape) except list, which
returns `{"investigations": [...]}` (`parseListInvestigationsPayload`).

TWO ROUTES HAVE NO FRONTEND PRECEDENT (disclosed, not silently invented):
`researchTransport.ts`'s own header explicitly disclosed it invented NEITHER
a `rename()` method NOR a durable annotation-history read (its "DISCLOSED
GAP" and "Annotation TEXT/HISTORY is never returned" sections) -- both
predate this task, whose own governing plan row (D4) requires rename to be
real and whose own mandated-test column requires annotation history to be
real too. This task therefore CHOOSES the route shape for both, using the
SAME conventions the four reconciled routes above already establish (flat
POST body for a mutate, query-string GET for a read, `{"investigation":
...}`/`{"annotations": [...]}` envelopes) rather than inventing a divergent
shape: `POST /api/v1/research/investigations/rename` (body
`{investigation_id, title}` -> `{"investigation": {...}}`) and `GET /api/v1/
research/investigations/annotations?investigation_id=<id>` (->
`{"annotations": [...]}`). FLAGGED HERE EXPLICITLY FOR MEGUMI/NOBARA REVIEW
per this codebase's own established practice for a disclosed, non-obvious
judgment call -- a future frontend task reconciling `researchTransport.ts`
against these two new real routes should treat this section, not silent
inference, as the source of truth.

INVESTIGATION SHAPE (disclosed extension of the T2.5-era stub's own
"genuinely invented, not extracted" `Investigation` shape --
`researchTransport.ts`'s header names this explicitly): this task's `dict`
envelope carries `id`/`title`/`archived`/`created_at`/`updated_at` --
two fields (`created_at`/`updated_at`) beyond the three
(`id`/`title`/`archived`) `researchTransport.ts`'s own `parseInvestigation`
parser currently reads. This is additive, not a breaking re-shape: that
parser reads named keys off a `Record<string, unknown>` and ignores
anything else, so the two extra fields are inert to today's frontend and
available for a future consumer (e.g. a "last updated" display) without a
second route revision. Annotation rows are shaped `id`/`investigation_id`/
`body`/`created_at`/`actor`, mirroring `research_annotations`'s own v5
schema columns 1:1 (`store.py`'s own schema DDL) with `annotation_id`
renamed to the same `id` convention `Investigation` already uses.

AUTHORIZATION -- per-route, per governing Sec6.3: `list_investigations`/
`list_annotations` are `read`-class (Gate 0 only, no CSRF);
`create_investigation`/`archive_investigation`/`rename_investigation`/
`annotate` are `mutate`-class (Gate 0 + CSRF synchronizer token, the SAME
`authorize()` gate `memory.py::_remember` already uses for its own single
mutate route). Each route calls `authorize()` FIRST, before any body/query
parsing or facade invocation -- identical ordering to every other route in
this module and `memory.py`'s own established precedent.

ERROR MAPPING -- two NEW exception types this extension catches BEFORE the
shared `map_cortex_exception_to_error_code()` catch-all (which has no
branch for either): `cortex_ui.facade.research.ResearchNotFoundError`
(raised by `cortex.research` for an unknown `investigation_id`/
`annotation_id`) maps to `ErrorCode.RESOURCE_NOT_FOUND` -- the plan row's
own mandated test ("`RESOURCE_NOT_FOUND` on unknown id"). `cortex_ui.facade.
research.ResearchValidationError` (raised by `store.py`'s PRC-P3-1 `validate_
research_*` bound helpers, e.g. an oversized title or a control-character
annotation body) maps to `ErrorCode.VALIDATION_FAILED` -- both mirror
`retrieval.py::_input`'s own established "catch the specific domain
exception before the generic catch-all" pattern for `InputAuthorizationError`
-> `CAPABILITY_DENIED`.

T2.14 EXTENSION (v9.13.0, same train, plan row "Comparisons + study-artifacts
facade fns + routes per T1.5 contracts (read+mutate classes)"): adds ten
routes wiring the `cortex_ui.facade.research` comparisons/study-artifacts
functions this same task flips real (see that module's own extended
docstring, and `cortex.research`'s for the domain logic including the
homogeneity-shape-check gap it closes). These routes reuse the IDENTICAL
`_get_store(request)` resource-sharing helper the investigation-CRUD routes
above already established -- same rationale (no vector search involved, a
third independent resource would repeat the avoidable-duplicate-`Embedder`
mistake this module's own RESOURCE SHARING section already argues against).
No `cortex_ui.service.app` change is needed: `research_routes()` is
extended in place (same function, same list), and `create_app()` already
calls it unconditionally.

ROUTE SHAPE -- disclosed, NEW judgment call, NO frontend precedent (T3.29,
which will wire `researchTransport.ts` against these, has not run yet).
Follows the SAME conventions already established above (flat POST body for
a mutate, query-string GET for a read, `{"<entity>": {...}}`/
`{"<entities>": [...]}` envelope) rather than inventing a divergent shape.
Investigation CRUD has no "get one investigation" route to reuse as
precedent (only list/create/archive/rename/annotate/list_annotations exist)
-- for a genuine single-resource GET, `<collection>/detail?<id>=...` is this
task's own choice (a second path is required since Starlette dispatches by
path, and `<collection>` GET is already the list route):

  GET  /api/v1/research/comparisons          (list, query investigation_id)
  POST /api/v1/research/comparisons          (create, body {investigation_id, title, subject_type, subjects, note?})
  GET  /api/v1/research/comparisons/detail    (get, query comparison_id)
  POST /api/v1/research/comparisons/update    (update, body {comparison_id, title?, note?, subjects?})
  POST /api/v1/research/comparisons/delete    (delete, body {comparison_id})
  GET  /api/v1/research/study-artifacts       (list, query investigation_id)
  POST /api/v1/research/study-artifacts       (create, body {investigation_id, title, source_view, content, source_row_ids?})
  GET  /api/v1/research/study-artifacts/detail (get, query study_artifact_id)
  POST /api/v1/research/study-artifacts/update (update, body {study_artifact_id, title?, content?})
  POST /api/v1/research/study-artifacts/delete (delete, body {study_artifact_id})

FLAGGED HERE EXPLICITLY FOR MEGUMI/NOBARA/a future frontend task, matching
this module's own established practice for a disclosed, non-obvious
judgment call (see the "TWO ROUTES HAVE NO FRONTEND PRECEDENT" section
above for the identical precedent this follows).

AUTHORIZATION -- per-route, same Sec6.3 ruling already applied above:
list/get are `read`-class (Gate 0 only); create/update/delete are `mutate`-
class (Gate 0 + CSRF). `subject_type` is NOT a field on the update route
(Sec3.1: "fixed per comparison, never mixed") -- only `title?`/`note?`/
`subjects?` are accepted, matching `UpdateComparisonRequest`'s own shape.
Similarly, the study-artifact update route accepts only `title?`/`content?`
(Sec3.2's own CRUD contract) -- `source_view`/`source_row_ids` are not
updatable through this route at all.

VALIDATION -- deliberately DUPLICATED from `cortex_ui.service.api.retrieval`'s
own private `_read_json_body`/`_parse_trust`/`_parse_query_body` helpers
rather than imported, per this codebase's established convention of keeping
each service module's own private helpers self-contained (see `authz.py`'s
module docstring, `retrieval.py`'s own `_read_json_body` docstring citing the
same precedent). The two PUBLIC constants (`MAX_QUERY_K`, `TRUST_LEVELS`) ARE
imported directly from `cortex_ui.service.api.retrieval` (both are in that
module's `__all__`, not underscore-prefixed) rather than re-declared, so the
two routes can never silently drift on the shared numeric bound / closed
trust-value set -- `tests/cortex_ui/test_api_research.py::test_max_query_k_
matches_the_retrieval_route_constant` pins this identity directly.

T3.34 EXTENSION (v9.13.0, same train, `IMPL-003` HIGH remediation): adds
three routes wiring `cortex_ui.facade.research.add_evidence_ref`/`remove_
evidence_ref`/`list_evidence_refs` (see that module's own T3.34 EXTENSION
docstring section). Reuses the IDENTICAL `_get_store(request)`
resource-sharing helper every other research route above already
established. No `cortex_ui.service.app` change is needed: `research_routes()`
is extended in place (same function, same list), and `create_app()` already
calls it unconditionally -- same precedent T2.14's own EXTENSION section
above already states.

ROUTE SHAPE -- disclosed, NEW judgment call, NO frontend precedent yet
(T3.34's own frontend half wires `researchTransport.ts`/`InvestigationWorkspace
.tsx` against these in this SAME task). Follows the SAME conventions already
established above:

  GET  /api/v1/research/evidence-refs         (list, query investigation_id)
  POST /api/v1/research/evidence-refs         (add, body {investigation_id, source_path, line_start, line_end, trust, excerpt, content_hash?})
  POST /api/v1/research/evidence-refs/delete  (remove, body {investigation_id, evidence_ref_id})

AUTHORIZATION -- same Sec6.3 ruling already applied above: list is
`read`-class (Gate 0 only); add/delete are `mutate`-class (Gate 0 + CSRF).
`remove` REQUIRES both `investigation_id` AND `evidence_ref_id` in its body
(not merely the ref id) -- see `cortex.research.remove_evidence_ref`'s own
docstring for why this two-field shape is the load-bearing half of this
task's cross-investigation IDOR-class defense (Megumi Station-3 review
requirement): a caller cannot unpin -- or discover the existence of -- a
reference by id alone without also asserting which investigation they
believe it belongs to; a mismatched pair 404s identically to an id that
never existed.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.errors import SchemaMismatchError
from cortex_ui.facade.research import (
    AddEvidenceRefRequest,
    AnnotateRequest,
    ArchiveInvestigationRequest,
    CreateComparisonRequest,
    CreateInvestigationRequest,
    CreateStudyArtifactRequest,
    DeleteComparisonRequest,
    DeleteStudyArtifactRequest,
    GetComparisonRequest,
    GetStudyArtifactRequest,
    ListAnnotationsRequest,
    ListComparisonsRequest,
    ListEvidenceRefsRequest,
    ListInvestigationsRequest,
    ListStudyArtifactsRequest,
    RemoveEvidenceRefRequest,
    RenameInvestigationRequest,
    ResearchNotFoundError,
    ResearchValidationError,
    UpdateComparisonRequest,
    UpdateStudyArtifactRequest,
    add_evidence_ref,
    annotate,
    archive_investigation,
    create_comparison,
    create_investigation,
    create_study_artifact,
    delete_comparison,
    delete_study_artifact,
    get_comparison,
    get_study_artifact,
    list_annotations,
    list_comparisons,
    list_evidence_refs,
    list_investigations,
    list_study_artifacts,
    remove_evidence_ref,
    rename_investigation,
    update_comparison,
    update_study_artifact,
)
from cortex_ui.facade.retrieval import QueryRequest, run_query
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.api import retrieval as _retrieval
from cortex_ui.service.api.retrieval import (
    MAX_QUERY_K,
    RetrievalService,
    TRUST_LEVELS,
    offload_research_read,
    resolve_store_offloaded,
)
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode

# ISS-RESEARCHSCHEMAV4-9.13.0-001 (AMD10-152). The research tables exist only from brain schema v5 (evidence references:
# v6), and the engine deliberately does NOT auto-upgrade an older brain (a silent bump would break a peer engine on the same
# brain), so on a brain that is BEHIND every research operation fails closed with `SchemaMismatchError("<operation> requires
# schema vN; run migrate_vM_to_vN() first")`. That is a different condition from a marker disagreement (also a
# `SchemaMismatchError`), and it used to reach the owner as a bare `cortex_degraded`: a generic banner with no hint that the
# cause is a brain that is behind, not a fault. This pattern is how the two are told apart; a test pins it against the real
# guards' messages (`tests/cortex_ui/test_research_schema_behind.py`).
#
# The second shape is the one the registry row first described: a research READ that has no schema guard of its own reaches
# its table directly and fails with `sqlite3.OperationalError: no such table: research_...`. `cortex.research.
# list_evidence_refs` is one (its only guard is `get_investigation`, a v5 check, but it reads the v6 table
# `research_evidence_refs`), so on a v5 brain it used to surface as `cortex_unavailable`. A research table missing from the
# brain is the same condition, reported the same truthful way; the engine-side guard that would make the second shape
# unreachable lives in `cortex/research.py`, which this change did not touch (see the dev-notes entry).
_BRAIN_BEHIND_PATTERN = re.compile(r"requires schema v\d+; run migrate_v\d+_to_v\d+\(\) first")
_MISSING_RESEARCH_TABLE_PATTERN = re.compile(r"no such table: research_")


def _research_error(exc: BaseException) -> CortexUIError:
    """The `CortexUIError` for an exception from a research operation: `cortex_degraded` with the stable sub-reason
    `brain_schema_behind` when the brain's schema is behind, otherwise exactly what the shared mapping gives."""
    if (isinstance(exc, SchemaMismatchError) and _BRAIN_BEHIND_PATTERN.search(str(exc))) or (
        isinstance(exc, sqlite3.OperationalError) and _MISSING_RESEARCH_TABLE_PATTERN.search(str(exc))
    ):
        return CortexUIError(ErrorCode.CORTEX_DEGRADED, detail="brain schema is behind", reason="brain_schema_behind")
    return CortexUIError(map_cortex_exception_to_error_code(exc))


__all__ = [
    "MAX_QUERY_K",
    "TRUST_LEVELS",
    "research_routes",
]


async def _read_json_body(request: Request) -> dict:
    """Duplicated from `retrieval.py`'s identically-named private helper --
    see module docstring's VALIDATION section."""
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


def _parse_trust(value: object) -> "list[str] | None":
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="trust must be a list of strings")
    for item in value:
        if item not in TRUST_LEVELS:
            raise CortexUIError(
                ErrorCode.VALIDATION_FAILED, detail=f"trust contains an unrecognized value: {item}"
            )
    return value


def _parse_query_body(body: dict) -> dict:
    text = body.get("text")
    if not isinstance(text, str) or not text:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="text is required")

    k = body.get("k")
    if isinstance(k, bool) or not isinstance(k, int):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="k must be an integer")
    if not (1 <= k <= MAX_QUERY_K):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail=f"k must be between 1 and {MAX_QUERY_K}"
        )

    trust = _parse_trust(body.get("trust"))

    hybrid = body.get("hybrid", False)
    if not isinstance(hybrid, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="hybrid must be a boolean")

    parsed: dict = {"text": text, "k": k, "hybrid": hybrid}
    if trust is not None:
        parsed["trust"] = trust
    return parsed


async def _search(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section. `facade_fn=run_query` resolves to WHATEVER this
    # module's own `run_query` global is bound to at call time (ordinary
    # Python lookup) -- a test that monkeypatches `research_mod.run_query`
    # is classified identically to the real one.
    await authorize(request, auth=auth, authz=authz, facade_fn=run_query)

    body = await _read_json_body(request)
    parsed = _parse_query_body(body)

    # RESOURCE SHARING -- see module docstring. Reads the SAME
    # RetrievalService/LazyResolvedResource create_app() already built for
    # /api/v1/retrieval/query, rather than constructing an independent one.
    service: RetrievalService = request.app.state.retrieval

    # AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001): identical offload to
    # `retrieval.py::_query()` -- resource resolution AND the `run_query()`
    # call (both synchronous, potentially SQLite-blocking, and the first one
    # loads an embedding model) run off the event loop, coalesced through the
    # SAME `query_singleflight` under the SAME normalized key as
    # `/retrieval/query` (Megumi LOOPBLOCK plan review ruling: this route IS
    # that search capability at a second path, so an identical concurrent
    # search at both paths correctly shares one executor call), and bounded by
    # the same ceiling. `_query_singleflight_key` is imported, never
    # re-derived, so the two normalizations cannot drift. `authorize()` above
    # stays on the request coroutine, BEFORE any executor call.
    def _resolve_and_search() -> "list[dict]":
        store, embedder = service.resource.resolve()
        return run_query(QueryRequest(store=store, embedder=embedder, **parsed)).results

    key = _retrieval._query_singleflight_key(parsed)
    try:
        results = await asyncio.wait_for(
            service.query_singleflight.run(key, _resolve_and_search),
            timeout=_retrieval._RETRIEVAL_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"research search exceeded the {_retrieval._RETRIEVAL_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"results": results})


# ---------------------------------------------------------------------------
# T2.7-T2.10: investigation-CRUD request parsing (defense-in-depth shape
# checks, matching `_parse_query_body`'s/`_parse_remember_body`'s own
# established posture: every violation raises `ErrorCode.VALIDATION_FAILED`,
# never a raw `KeyError`/`TypeError` past this module's boundary). Bound
# (length/charset) validation itself is NOT duplicated here -- that stays
# the single source of truth in `store.py`'s PRC-P3-1 `validate_research_*`
# helpers, reached via `cortex.research`; a `ResearchValidationError` they
# raise is caught in each handler below and mapped to the SAME
# `VALIDATION_FAILED` code these shape checks use, so the client cannot tell
# which layer rejected an invalid value.
# ---------------------------------------------------------------------------


def _parse_title_body(body: dict) -> str:
    title = body.get("title")
    if not isinstance(title, str) or not title:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="title is required")
    return title


def _parse_investigation_id_body(body: dict) -> str:
    investigation_id = body.get("investigation_id")
    if not isinstance(investigation_id, str) or not investigation_id:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="investigation_id is required"
        )
    return investigation_id


def _parse_annotate_body(body: dict) -> "tuple[str, str]":
    investigation_id = _parse_investigation_id_body(body)
    annotation = body.get("annotation")
    if not isinstance(annotation, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="annotation must be a string")
    return investigation_id, annotation


async def _get_store(request: Request):
    """AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001): resolves the SAME
    cached `(store, embedder)` resource `_search` reads, discarding the
    unused `embedder` -- but OFF the event loop through the shared,
    coalesced, bounded `retrieval.resolve_store_offloaded()`. See this
    module's own TASK T2.7-T2.10 EXTENSION docstring section for why
    investigation CRUD reuses the resource rather than constructing a third
    independent one. Call only AFTER `authorize()`, inside the handler's own
    `try:`."""
    return await resolve_store_offloaded(request)


# ---------------------------------------------------------------------------
# T2.7-T2.10: investigation-CRUD routes
# ---------------------------------------------------------------------------


async def _list_investigations(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=list_investigations)

    include_archived = request.query_params.get("include_archived") == "true"

    # ISS-SYNCFACADEBLOCKING-9.13.0-001 (AMD10-100): this handler called the
    # synchronous `list_investigations()` facade directly on the event loop
    # (Daily Workspace loads it on mount, so it compounded under CPU
    # contention). The facade call now runs offloaded, coalesced by
    # `("research.list_investigations", include_archived)` through
    # `research_read_singleflight` (read-class: identical concurrent reads may
    # share one result) and bounded by the shared ceiling. `authorize()` above
    # stays on the request coroutine.
    #
    # ISS-EXECUTORISOLATION-9.13.0-001 (AMD10-116): the store is resolved FIRST
    # through `resolve_store_offloaded()` (warm: returned on the loop with no
    # hop; cold: built on the build pool, store-only, no Embedder), so the read
    # closure below never touches the construction lock and the fast-pool slot
    # is held only for the SQLite read itself.
    def _list(store) -> "list[dict]":
        return list_investigations(
            ListInvestigationsRequest(store=store, include_archived=include_archived)
        ).investigations

    try:
        store = await resolve_store_offloaded(request)
        investigations = await offload_research_read(
            request, ("research.list_investigations", include_archived), lambda: _list(store)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"investigations": investigations})


async def _create_investigation(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=create_investigation)

    body = await _read_json_body(request)
    title = _parse_title_body(body)

    try:
        store = await _get_store(request)
        result = create_investigation(CreateInvestigationRequest(store=store, title=title))
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"investigation": result.investigation})


async def _archive_investigation(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=archive_investigation)

    body = await _read_json_body(request)
    investigation_id = _parse_investigation_id_body(body)

    try:
        store = await _get_store(request)
        result = archive_investigation(
            ArchiveInvestigationRequest(store=store, investigation_id=investigation_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"investigation": result.investigation})


async def _rename_investigation(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=rename_investigation)

    body = await _read_json_body(request)
    investigation_id = _parse_investigation_id_body(body)
    title = _parse_title_body(body)

    try:
        store = await _get_store(request)
        result = rename_investigation(
            RenameInvestigationRequest(store=store, investigation_id=investigation_id, title=title)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"investigation": result.investigation})


async def _annotate(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=annotate)

    body = await _read_json_body(request)
    investigation_id, annotation_text = _parse_annotate_body(body)

    try:
        store = await _get_store(request)
        result = annotate(
            AnnotateRequest(store=store, investigation_id=investigation_id, annotation=annotation_text)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"investigation": result.investigation})


async def _list_annotations(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=list_annotations)

    investigation_id = request.query_params.get("investigation_id")
    if not investigation_id:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="investigation_id is required"
        )

    try:
        store = await _get_store(request)
        result = list_annotations(
            ListAnnotationsRequest(store=store, investigation_id=investigation_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"annotations": result.annotations})


# ---------------------------------------------------------------------------
# T2.14: comparisons/study-artifacts request parsing (defense-in-depth shape
# checks, same posture as the T2.7-T2.10 helpers above -- every violation
# raises ErrorCode.VALIDATION_FAILED, never a raw KeyError/TypeError past
# this module's boundary. Bound/charset/homogeneity validation is NOT
# duplicated here -- that stays cortex.research's/store.py's single source
# of truth, reached via a ResearchValidationError caught in each handler
# below, same as the investigation-CRUD handlers above.).
# ---------------------------------------------------------------------------

_COMPARISONS_PATH = "/api/v1/research/comparisons"
_COMPARISON_DETAIL_PATH = "/api/v1/research/comparisons/detail"
_COMPARISON_UPDATE_PATH = "/api/v1/research/comparisons/update"
_COMPARISON_DELETE_PATH = "/api/v1/research/comparisons/delete"
_STUDY_ARTIFACTS_PATH = "/api/v1/research/study-artifacts"
_STUDY_ARTIFACT_DETAIL_PATH = "/api/v1/research/study-artifacts/detail"
_STUDY_ARTIFACT_UPDATE_PATH = "/api/v1/research/study-artifacts/update"
_STUDY_ARTIFACT_DELETE_PATH = "/api/v1/research/study-artifacts/delete"
_EVIDENCE_REFS_PATH = "/api/v1/research/evidence-refs"
_EVIDENCE_REF_DELETE_PATH = "/api/v1/research/evidence-refs/delete"


def _parse_required_id_body(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"{field} is required")
    return value


def _parse_optional_string_body(body: dict, field: str) -> "str | None":
    if field not in body:
        return None
    value = body[field]
    if value is not None and not isinstance(value, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"{field} must be a string or null")
    return value


def _parse_subjects_body(value: object) -> list:
    if not isinstance(value, list):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="subjects must be a list")
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise CortexUIError(
                ErrorCode.VALIDATION_FAILED, detail=f"subjects[{idx}] must be an object"
            )
    return value


def _parse_source_row_ids_body(body: dict) -> "list[str] | None":
    value = body.get("source_row_ids")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="source_row_ids must be a list of strings"
        )
    return value


# ---------------------------------------------------------------------------
# T2.14: comparisons routes
# ---------------------------------------------------------------------------


async def _list_comparisons(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_comparisons)

    investigation_id = request.query_params.get("investigation_id")
    if not investigation_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="investigation_id is required")

    try:
        store = await _get_store(request)
        result = list_comparisons(
            ListComparisonsRequest(store=store, investigation_id=investigation_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"comparisons": result.comparisons})


async def _get_comparison(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_comparison)

    comparison_id = request.query_params.get("comparison_id")
    if not comparison_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="comparison_id is required")

    try:
        store = await _get_store(request)
        result = get_comparison(GetComparisonRequest(store=store, comparison_id=comparison_id))
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"comparison": result.comparison})


async def _create_comparison(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=create_comparison)

    body = await _read_json_body(request)
    investigation_id = _parse_investigation_id_body(body)
    title = _parse_title_body(body)
    subject_type = body.get("subject_type")
    if not isinstance(subject_type, str) or not subject_type:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="subject_type is required")
    subjects = _parse_subjects_body(body.get("subjects"))
    note = _parse_optional_string_body(body, "note")

    try:
        store = await _get_store(request)
        result = create_comparison(
            CreateComparisonRequest(
                store=store,
                investigation_id=investigation_id,
                title=title,
                subject_type=subject_type,
                subjects=subjects,
                note=note,
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"comparison": result.comparison})


async def _update_comparison(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=update_comparison)

    body = await _read_json_body(request)
    comparison_id = _parse_required_id_body(body, "comparison_id")
    title = _parse_optional_string_body(body, "title")
    note = _parse_optional_string_body(body, "note")
    subjects = (
        _parse_subjects_body(body["subjects"])
        if body.get("subjects") is not None
        else None
    )

    try:
        store = await _get_store(request)
        result = update_comparison(
            UpdateComparisonRequest(
                store=store,
                comparison_id=comparison_id,
                title=title,
                note=note,
                subjects=subjects,
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"comparison": result.comparison})


async def _delete_comparison(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=delete_comparison)

    body = await _read_json_body(request)
    comparison_id = _parse_required_id_body(body, "comparison_id")

    try:
        store = await _get_store(request)
        result = delete_comparison(DeleteComparisonRequest(store=store, comparison_id=comparison_id))
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"deleted": result.deleted})


# ---------------------------------------------------------------------------
# T2.14: study-artifacts routes
# ---------------------------------------------------------------------------


async def _list_study_artifacts(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_study_artifacts)

    investigation_id = request.query_params.get("investigation_id")
    if not investigation_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="investigation_id is required")

    try:
        store = await _get_store(request)
        result = list_study_artifacts(
            ListStudyArtifactsRequest(store=store, investigation_id=investigation_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"study_artifacts": result.study_artifacts})


async def _get_study_artifact(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_study_artifact)

    study_artifact_id = request.query_params.get("study_artifact_id")
    if not study_artifact_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="study_artifact_id is required")

    try:
        store = await _get_store(request)
        result = get_study_artifact(
            GetStudyArtifactRequest(store=store, study_artifact_id=study_artifact_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"study_artifact": result.study_artifact})


async def _create_study_artifact(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=create_study_artifact)

    body = await _read_json_body(request)
    investigation_id = _parse_investigation_id_body(body)
    title = _parse_title_body(body)
    source_view = body.get("source_view")
    if not isinstance(source_view, str) or not source_view:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="source_view is required")
    content = body.get("content")
    if not isinstance(content, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="content is required")
    source_row_ids = _parse_source_row_ids_body(body)

    try:
        store = await _get_store(request)
        result = create_study_artifact(
            CreateStudyArtifactRequest(
                store=store,
                investigation_id=investigation_id,
                title=title,
                source_view=source_view,
                content=content,
                source_row_ids=source_row_ids,
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"study_artifact": result.study_artifact})


async def _update_study_artifact(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=update_study_artifact)

    body = await _read_json_body(request)
    study_artifact_id = _parse_required_id_body(body, "study_artifact_id")
    title = _parse_optional_string_body(body, "title")
    content = _parse_optional_string_body(body, "content")

    try:
        store = await _get_store(request)
        result = update_study_artifact(
            UpdateStudyArtifactRequest(
                store=store,
                study_artifact_id=study_artifact_id,
                title=title,
                content=content,
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"study_artifact": result.study_artifact})


def _parse_required_int_body(body: dict, field: str) -> int:
    value = body.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"{field} must be an integer")
    return value


def _parse_required_string_body(body: dict, field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=f"{field} is required")
    return value


async def _add_evidence_ref(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=add_evidence_ref)

    body = await _read_json_body(request)
    investigation_id = _parse_investigation_id_body(body)
    source_path = _parse_required_string_body(body, "source_path")
    line_start = _parse_required_int_body(body, "line_start")
    line_end = _parse_required_int_body(body, "line_end")
    trust = _parse_required_string_body(body, "trust")
    excerpt = body.get("excerpt")
    if not isinstance(excerpt, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="excerpt must be a string")
    content_hash = _parse_optional_string_body(body, "content_hash")

    try:
        store = await _get_store(request)
        result = add_evidence_ref(
            AddEvidenceRefRequest(
                store=store,
                investigation_id=investigation_id,
                source_path=source_path,
                line_start=line_start,
                line_end=line_end,
                trust=trust,
                excerpt=excerpt,
                content_hash=content_hash,
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except ResearchValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"evidence_ref": result.evidence_ref})


async def _list_evidence_refs(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=list_evidence_refs)

    investigation_id = request.query_params.get("investigation_id")
    if not investigation_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="investigation_id is required")

    try:
        store = await _get_store(request)
        result = list_evidence_refs(
            ListEvidenceRefsRequest(store=store, investigation_id=investigation_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"evidence_refs": result.evidence_refs})


async def _remove_evidence_ref(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=remove_evidence_ref)

    body = await _read_json_body(request)
    # BOTH fields required -- see module docstring's T3.34 EXTENSION section
    # for why this is the load-bearing half of the cross-investigation
    # authorization guarantee, not incidental request shape.
    investigation_id = _parse_investigation_id_body(body)
    evidence_ref_id = _parse_required_id_body(body, "evidence_ref_id")

    try:
        store = await _get_store(request)
        result = remove_evidence_ref(
            RemoveEvidenceRefRequest(
                store=store, investigation_id=investigation_id, evidence_ref_id=evidence_ref_id
            )
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"deleted": result.deleted})


async def _delete_study_artifact(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=delete_study_artifact)

    body = await _read_json_body(request)
    study_artifact_id = _parse_required_id_body(body, "study_artifact_id")

    try:
        store = await _get_store(request)
        result = delete_study_artifact(
            DeleteStudyArtifactRequest(store=store, study_artifact_id=study_artifact_id)
        )
    except ResearchNotFoundError:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _research_error(exc) from None

    return JSONResponse({"deleted": result.deleted})


def research_routes() -> "list[Route]":
    """The research routes this module contributes to `create_app()`,
    matching `retrieval.py`'s/`graph.py`'s own `*_routes()` -> `list[Route]`
    convention. Additive by construction (single module-level router, one
    handler per route) -- the T2.5-era `/api/v1/research/search` route, plus
    T2.7-T2.10's six investigation-CRUD routes, plus T2.14's ten comparisons/
    study-artifacts routes, plus T3.34's three persisted-evidence-reference
    routes below, all mounted together (this task extended the SAME list
    rather than replacing it, per T2.5's own forward-looking docstring
    note)."""
    return [
        Route("/api/v1/research/search", _search, methods=["POST"]),
        Route("/api/v1/research/investigations", _list_investigations, methods=["GET"]),
        Route("/api/v1/research/investigations", _create_investigation, methods=["POST"]),
        Route(
            "/api/v1/research/investigations/archive",
            _archive_investigation,
            methods=["POST"],
        ),
        Route(
            "/api/v1/research/investigations/rename",
            _rename_investigation,
            methods=["POST"],
        ),
        Route("/api/v1/research/investigations/annotate", _annotate, methods=["POST"]),
        Route(
            "/api/v1/research/investigations/annotations",
            _list_annotations,
            methods=["GET"],
        ),
        # T2.14: comparisons
        Route(_COMPARISONS_PATH, _list_comparisons, methods=["GET"]),
        Route(_COMPARISONS_PATH, _create_comparison, methods=["POST"]),
        Route(_COMPARISON_DETAIL_PATH, _get_comparison, methods=["GET"]),
        Route(_COMPARISON_UPDATE_PATH, _update_comparison, methods=["POST"]),
        Route(_COMPARISON_DELETE_PATH, _delete_comparison, methods=["POST"]),
        # T2.14: study artifacts
        Route(_STUDY_ARTIFACTS_PATH, _list_study_artifacts, methods=["GET"]),
        Route(_STUDY_ARTIFACTS_PATH, _create_study_artifact, methods=["POST"]),
        Route(_STUDY_ARTIFACT_DETAIL_PATH, _get_study_artifact, methods=["GET"]),
        Route(_STUDY_ARTIFACT_UPDATE_PATH, _update_study_artifact, methods=["POST"]),
        Route(_STUDY_ARTIFACT_DELETE_PATH, _delete_study_artifact, methods=["POST"]),
        # T3.34: persisted evidence references (`IMPL-003` HIGH remediation)
        Route(_EVIDENCE_REFS_PATH, _list_evidence_refs, methods=["GET"]),
        Route(_EVIDENCE_REFS_PATH, _add_evidence_ref, methods=["POST"]),
        Route(_EVIDENCE_REF_DELETE_PATH, _remove_evidence_ref, methods=["POST"]),
    ]
