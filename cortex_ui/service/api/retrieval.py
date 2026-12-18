"""cortex_ui.service.api.retrieval -- POST /api/v1/retrieval/query (task
IMPL-CORTEXUIREAD-9.13.0-001, v9.13.0 Phase 4 read-slice).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes -- `read` requires only
Gate 0, owner login), Sec10 (Retrieval domain), Sec11.1/Sec11.2 (API
contract, closed error taxonomy).

WIRE CONTRACT -- reconciled directly against `frontend/cortex-ui/src/
screens/daily-workspace/dailyWorkspaceTransport.ts`'s own disclosed,
long-standing assumption (that module's `recall()`/`parseQueryResultPayload`,
verified real against `cortex.store._row_to_result_v2` at the time it was
written): `POST /api/v1/retrieval/query` accepts `{text, k, trust?,
hybrid?}` and returns `{"results": [...]}` where each row is
`cortex_ui.facade.retrieval.run_query()`'s own `QueryResult.results` --
`list[dict]`, each dict shaped exactly like `_row_to_result_v2()`'s output
(`id`, `text`, `source_path`, `line_start`, `line_end`, `source_type`,
`content_hash`, `trust`, `suspect`, `recorded_date`, `distance`). This
route returns that list VERBATIM inside the envelope -- no field renaming,
no re-shaping -- so the frontend's own already-real field-by-field
parsing needs no change. `phase4-route-manifest.json`'s
`dailyWorkspace.recall` entry is flipped `assumed` -> `real` by this same
task.

AUTHORIZATION (governing Sec6.3): `read`-class, gated via `cortex_ui.
service.authz.authorize()` -- the SAME shared gate `cortex_ui.service.
events._event_stream()` uses, NOT a parallel/hand-rolled session check.
`authorize()` resolves `run_query`'s capability class OFF the function
object itself (`@capability("read")`, UI-02) -- for `read`, this means
ONLY Gate 0 (owner login) applies; no CSRF token is required (mutations-
only, governing Sec6.3), matching `graphTransport.ts`'s own header note
that `entity_query` needs "no CSRF seam."

STORE/EMBEDDER CONSTRUCTION -- a NEW architectural surface (no prior
`cortex_ui` code constructs a real `Store`/`Embedder`): `cortex.retrieval.
build_query_store()` (the SAME function `cortex_ui.facade.retrieval.
build_query_store` wraps) takes `embedder_factory=`/`store_factory=` as
explicit, swappable callables BY DESIGN -- its own docstring names the
CLI's `brain.py::_embedder()`/`_store()` as the reference implementation,
deliberately kept OUT of `cortex/*.py` to avoid inverting the intended
`brain.py -> cortex/*` dependency direction. `default_retrieval_resource_
factory()` below imports THOSE exact functions from `brain` (this repo's
own `.protocol-state/brain/brain.py`, importable as a top-level module once
`cortex_ui`'s own `sys.path` wiring has run -- verified directly, not
assumed) rather than re-deriving construction logic (dimension resolution,
encryption-key wiring) in a SECOND place. This is a disclosed, deliberate
exception to this codebase's usual "duplicate small private helpers, don't
reach into another module's underscore-prefixed internals" convention
(`authz.py`'s own docstring states that convention explicitly) -- the
alternative here is re-deriving SECURITY-SENSITIVE encryption-key-
resolution logic in a second location, which `cortex.retrieval.
build_query_store()`'s OWN docstring already argues against ("Duplicating
their construction logic here would violate DRY"). FLAGGED HERE EXPLICITLY
FOR MEGUMI REVIEW, per this codebase's own established practice for a
non-obvious, disclosed judgment call.

CACHING (contrast with `cortex_ui.service.app`'s new `/api/v1/health`
route, which deliberately does NOT cache its `Store`): the `Embedder` this
route needs carries REAL model-weight cost. `RetrievalService.resource`
(`cortex_ui.service.api.LazyResolvedResource`) resolves `(store, embedder)`
ONCE on first success and reuses it for every subsequent query -- a
FAILURE (e.g. an encryption-locked brain) is NEVER cached, so the next
request retries construction fresh, recovering automatically if the
brain is later unlocked without requiring a `cortex-ui` service restart.

DEGRADE PATH (task brief requirement: "never hang or 500 raw"): both the
lazy resource resolution AND the `run_query()` call itself are wrapped in
the SAME `try/except`, mapped via the shared `cortex_ui.service.api.map_
cortex_exception_to_error_code()` -- `cortex.errors.QueryUnavailable`
("store is missing or empty," raised from WITHIN `run_query`, not
construction) is exactly why both steps share one handler rather than two
separate, narrower ones.

VALIDATION (defense-in-depth, not a spec-literal requirement): `text`
non-empty string; `k` an integer in `[1, MAX_QUERY_K]` (`MAX_QUERY_K = 100`,
a disclosed judgment call -- `run_query`'s own real signature has no upper
bound, but an unbounded client-suppliable `k` is an unnecessary resource-
exhaustion surface); `trust`, when present, a list of strings each drawn
from the real 3-value closed set (`trusted`/`semi`/`untrusted`, matching
`dailyWorkspaceTransport.ts`'s own `TRUST_LEVELS`); `hybrid`, when present,
a boolean. Every violation raises `ErrorCode.VALIDATION_FAILED` -- never a
raw `KeyError`/`TypeError` escaping this module's boundary, matching
`auth.py`'s/`authz.py`'s own established validation posture.

TASK T2.3 EXTENSION (v9.13.0, dzp-train train_20260817T210601Z_cortex-ui-
full-ship, D3 -- escalated to Tier 3 at Station 3 plan review: "§17.7 =
OWASP A01 authorization matrix; `SEC-UIDESIGN-9.13.0-010`'s forward-gate
names this row"): `POST /api/v1/retrieval/input` -- `dailyWorkspace.input`,
wiring `cortex_ui.facade.retrieval.run_input_query` (the FULL `_input_cmd`
semantics, §17.7 authorization matrix included, not a scoped-down alias of
`run_query` -- see that function's own module docstring extension note).

WIRE CONTRACT: reconciled against `dailyWorkspaceTransport.ts`'s own
disclosed, honest ASSUMED contract for this route (that module's header,
"ASSUMED (not yet real)" section) -- `{text, k, trust?, hybrid?, full?}` in,
`{"results": [...]}` out, the SAME envelope/row-shape `dailyWorkspace.recall`
already ships real. Three fields beyond that transport's own current
`InputRequest` shape are accepted (additively, never breaking that
transport's existing honest subset): `purpose` (closed 4-value set --
`general`/`recovery`/`release`/`security`, matching `brain.py`'s own
`--purpose` argparse `choices=` verbatim, imported from `cortex.repl.
DECISION_PURPOSES` rather than hand-duplicated so the two closed sets
cannot drift), `agent`, and `allow_untrusted` (both boolean, matching the
CLI's own `--agent`/`--allow-untrusted` flags) -- the browser owner is
treated as a human (non-agent) caller by DEFAULT when these are omitted,
matching `dailyWorkspaceTransport.ts`'s own disclosed observation that it
sends none of the three today; a future agent-mediated proxy caller
supplies them explicitly. `full`, when present, is validated (must be a
boolean) but deliberately NOT threaded into `InputQueryRequest` -- see
`run_input_query`'s own docstring for why it changes nothing observable
through this route (every response here is already the untruncated JSON
shape).

AUTHORIZATION (disclosed judgment call, FLAGGED HERE EXPLICITLY FOR MEGUMI
REVIEW, matching this module's own established practice above for the
STORE/EMBEDDER CONSTRUCTION note): `run_input_query` is classified `read`,
the SAME class `run_query` carries -- `input` is a query over already-
stored knowledge with no durable side effect; the §17.7 matrix it enforces
is a CONTENT-authorization control (which trust tiers this particular
request may see, given its declared purpose/agent context), not an AuthN
gate `authorize()` itself needs to model as a distinct capability class.
Gate 0 (owner login) therefore applies exactly as it does for
`dailyWorkspace.recall`; no CSRF token is required (governing Sec6.3: CSRF
guards mutations, and this route mutates nothing) -- `authorize()` is still
called FIRST, before any body parsing or facade invocation, matching every
other route in this module (and `tests/cortex_ui/test_authz.py::
TestCsrfPrecedesBusinessLogic`'s general gate-before-logic invariant, which
this route satisfies via the SAME `authorize()` entry point every
mutate-class route also calls first).

A §17.7 hard-reject (`InputAuthorizationError`, raised from within
`run_input_query`, BEFORE `cortex.retrieval.run_query` is ever reached --
see that exception's own docstring) is caught here and mapped to
`ErrorCode.CAPABILITY_DENIED` (403) -- the closest existing Sec11.2
taxonomy member for an authorization-matrix refusal, distinct from
`VALIDATION_FAILED` (a malformed request shape, which `_parse_input_body`
still owns for the purpose/agent/allow_untrusted field types themselves).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.repl import DECISION_PURPOSES
from cortex_ui.facade.retrieval import (
    BuildQueryStoreRequest,
    InputAuthorizationError,
    InputQueryRequest,
    QueryRequest,
    build_query_store,
    run_input_query,
    run_query,
)
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code, store_only_dim
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import SingleFlight, run_bounded  # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002; run_bounded: AMD10-115

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "MAX_QUERY_K",
    "TRUST_LEVELS",
    "PURPOSES",
    "RETRIEVAL_SINGLEFLIGHT_LIMIT",
    "STORE_RESOLUTION_SINGLEFLIGHT_LIMIT",
    "RESEARCH_READ_SINGLEFLIGHT_LIMIT",
    "RetrievalService",
    "resolve_store_offloaded",
    "offload_research_read",
    "default_retrieval_resource_factory",
    "default_store_only_resource_factory",
    "retrieval_routes",
]

# Disclosed judgment call -- see module docstring's VALIDATION section.
MAX_QUERY_K: int = 100

# REAL, verified against `.protocol-state/brain/cortex/store.py`'s own
# `content_refs.trust` column values -- the SAME 3-value closed set
# `dailyWorkspaceTransport.ts::TRUST_LEVELS` already validates client-side.
TRUST_LEVELS = frozenset({"trusted", "semi", "untrusted"})

# T2.3: `input`'s closed `purpose` set -- REAL, derived FROM
# `cortex.repl.DECISION_PURPOSES` (never hand-duplicated) plus the one
# non-decision value `brain.py`'s own `p_input.add_argument("--purpose",
# choices=[...])` also declares, matching that argparse choices list
# verbatim.
PURPOSES = DECISION_PURPOSES | {"general"}

# ---------------------------------------------------------------------------
# SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-001 remediation (ISS-HYBRIDRECALL-9.13.0-001
# dispatch, Megumi finding, 2026-09-09): bounded-wait executor offload,
# mirroring `cortex_ui.service.app._health()`'s already-reviewed pattern
# (`ISS-CORTEXINDEXBLOCKSUI-9.13.0-001`) exactly -- see that function's own
# block comment for the full design rationale this duplicates rather than
# imports (this codebase's established per-module self-contained-helper
# convention for small, non-drift-risk primitives; `app.py` is not imported
# from here to avoid reaching into another module's underscore-prefixed
# internals, matching `retrieval.py`'s own `_read_json_body` precedent).
#
# MEASURED (Yuuji, 2026-09-09, in-process against the real encrypted brain,
# unloaded): `build_query_store()` (cold, includes embedder model load)
# 3.578s; `run_query()` (k=10, matching `RecallPanel.tsx::
# DEFAULT_RESULT_COUNT`) 3.421-4.841s across both hybrid=True and
# hybrid=False, 3 runs each. A companion measurement (heartbeat-coroutine
# script) confirmed the event loop IS blocked for the full duration of a
# synchronous `run_query()` call made the way `_query()` called it before
# this fix (max heartbeat gap 4.2706s vs an unloaded baseline of 0.0630s).
# `_RETRIEVAL_FAST_TIMEOUT_SECONDS` is a DISCLOSED, REASONED (not
# load-measured) bound: roughly 3x the largest unloaded warm-query
# measurement (4.841s) plus the cold embedder-build cost (3.578s) -- ~25.3s
# -- rounded up to a round number with headroom for real contention (SQLite
# writer-lock waits, machine load) this task did not reproduce under load.
# Never claimed as measured under contention; a follow-up measurement under
# real load is a candidate finding for Gojo/Megumi, matching `_health()`'s
# own `posture_advisory()` follow-up precedent.
_RETRIEVAL_FAST_TIMEOUT_SECONDS: Final[float] = 30.0


# ---------------------------------------------------------------------------
# SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002 remediation (ISS-HYBRIDRECALL-9.13.0-
# 001 dispatch, Megumi finding 2, 2026-09-09): single-flight coalescing via
# the new shared `cortex_ui.service.singleflight.SingleFlight` primitive --
# see that module's own docstring for the full design. `_query()`/`_input()`
# below each key their call by a stable, normalized tuple of the REQUEST'S
# OWN parsed parameters, so identical concurrent requests coalesce onto one
# executor call while genuinely distinct requests do not.
#
# `RETRIEVAL_SINGLEFLIGHT_LIMIT = 2` is a disclosed judgment call, not a
# load-measured one (mirrors `_RETRIEVAL_FAST_TIMEOUT_SECONDS`'s own
# disclosed-not-measured-under-contention posture immediately above): small
# enough to keep a genuine burst of distinct concurrent queries from fanning
# out unbounded SQLite connections/executor threads (this finding's own
# concern), while still letting two genuinely different concurrent requests
# both make progress rather than fully serializing behind a limit of 1 --
# Mission Control's ruling default. `_query()` and `_input()` each get their
# OWN `SingleFlight` instance (below, `RetrievalService.singleflight`) so a
# burst of one kind never starves the other's budget.
RETRIEVAL_SINGLEFLIGHT_LIMIT: Final[int] = 2

# ---------------------------------------------------------------------------
# AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001, ISS-SYNCFACADEBLOCKING-
# 9.13.0-001, SEC-CORTEXUIRESOLVERACE-9.13.0-P3-001): the four sibling modules
# `cache.py` / `diagnostics.py` / `research.py` / `release.py` all resolve THIS
# module's `RetrievalService.resource` (a cached `(store, embedder)` whose cold
# construction loads an embedding model, measured 3.578s unloaded in the
# `_RETRIEVAL_FAST_TIMEOUT_SECONDS` derivation above) and used to do so
# SYNCHRONOUSLY on the event loop, protected only by "someone warmed it up
# first". They now share ONE offloaded, coalesced, bounded resolution point,
# `resolve_store_offloaded()` below, so a cold burst across all four costs one
# executor construction and never blocks the loop.
#
# `_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS` deliberately REUSES
# `_RETRIEVAL_FAST_TIMEOUT_SECONDS` (30.0s): it bounds the identical
# construction step that constant was derived from, so minting a different
# number without a new measurement would be exactly the unmeasured timeout
# ruling G3 forbids.
#
# `STORE_RESOLUTION_SINGLEFLIGHT_LIMIT = 1` is a disclosed judgment call,
# mirroring `FRESHNESS_SINGLEFLIGHT_LIMIT` / `_HEALTH_SINGLEFLIGHT_LIMIT`:
# every call uses the SAME fixed key, so a limit above 1 could never bind.
#
# `RESEARCH_READ_SINGLEFLIGHT_LIMIT = 2` bounds distinct offloaded research
# reads (`list_investigations`) exactly like `RETRIEVAL_SINGLEFLIGHT_LIMIT`.
#
# A WARM store resolution costs nothing (ISS-EXECUTORISOLATION-9.13.0-001,
# Maki F2): `resolve_store_offloaded()` reads the resource with the lock-free
# `LazyResolvedResource.peek()` and returns on the event loop; only a COLD
# resolve takes a `store_resolution_singleflight` permit and hops to the build
# pool. (Before AMD10-116 every warm call still paid a semaphore acquire and an
# executor round trip, and queued behind whatever held the shared default pool.)
#
# STORE-ONLY RESOURCE (same id, Maki F4): the four store-only modules (cache,
# diagnostics, research CRUD, release) never used the `Embedder` half of the
# `(store, embedder)` resource, yet their first cold call paid its whole
# construction (3.6 s unloaded, about 14.5 s with a model download) and could
# hit the 30 s ceiling for nothing. `RetrievalService.store_resource` is a
# second, independent `LazyResolvedResource` built with `embedder=None` --
# exactly `storage.py`'s shape -- and is what `resolve_store_offloaded()`
# resolves. `query`/`input`/research search keep the full resource.
# ---------------------------------------------------------------------------
_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS: Final[float] = _RETRIEVAL_FAST_TIMEOUT_SECONDS
STORE_RESOLUTION_SINGLEFLIGHT_LIMIT: Final[int] = 1
RESEARCH_READ_SINGLEFLIGHT_LIMIT: Final[int] = 2
_STORE_RESOLUTION_SINGLEFLIGHT_KEY: Final[str] = "store"


def _query_singleflight_key(parsed: dict) -> tuple:
    """Normalizes `_parse_query_body()`'s output into a stable, hashable
    key -- `trust` (a list, order-insignificant to `run_query`) is sorted so
    `["trusted", "semi"]` and `["semi", "trusted"]` coalesce as the SAME
    request, matching what `run_query` itself would actually return either
    way."""
    trust = parsed.get("trust")
    trust_key = tuple(sorted(trust)) if trust is not None else None
    return ("query", parsed["text"], parsed["k"], parsed["hybrid"], trust_key)


def _input_singleflight_key(parsed: dict) -> tuple:
    """Normalizes `_parse_input_body()`'s output -- same `trust`-sorting
    rationale as `_query_singleflight_key()`, extended with the three
    §17.7-matrix fields (`purpose`/`agent`/`allow_untrusted`) that also
    affect `run_input_query`'s real result."""
    trust = parsed.get("trust")
    trust_key = tuple(sorted(trust)) if trust is not None else None
    return (
        "input",
        parsed["text"],
        parsed["k"],
        parsed["hybrid"],
        trust_key,
        parsed["purpose"],
        parsed["agent"],
        parsed["allow_untrusted"],
    )


def default_retrieval_resource_factory(
    repo_root: "str | Path",
    config: "dict | None",
    embedder_provider: "Callable[[], Any] | None" = None,
) -> "Callable[[], tuple[Any, Any]]":
    """Builds the lazy `(Store, Embedder)` closure `RetrievalService`
    wraps in a `LazyResolvedResource`.

    `embedder_provider` (ISS-SHAREDEMBEDDER-9.13.0-001, AMD10-118): when given,
    the Embedder is the app's ONE shared instance (`cortex_ui.service.api.
    default_shared_embedder_factory`, resolved through `create_app()`'s shared
    `LazyResolvedResource`) instead of a fresh `brain._embedder()` build. It is
    still requested only AFTER `build_query_store`'s encryption-key check, so a
    locked vault never pays a model load. `None` keeps the standalone behavior.

    `cortex`/`brain` are imported INSIDE
    the returned closure, never at this module's import time -- matching
    `cortex_ui.service.app._default_control_conn_factory()`'s own lazy-
    import discipline exactly, so simply importing this module (hence
    calling `create_app()`) never touches the real Cortex brain filesystem;
    only an actual `/api/v1/retrieval/query` request does. See this
    module's own docstring's STORE/EMBEDDER CONSTRUCTION section for why
    `brain._embedder`/`brain._store` are imported directly rather than
    re-derived.
    """

    def _build() -> "tuple[Any, Any]":
        import brain as _cli  # DISCLOSED IMPORT -- see module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        if embedder_provider is not None:
            def _shared_embedder(_repo: Path, _cfg: dict, allow_unsafe: bool = False) -> Any:
                # SEC-SHAREDEMBEDDER-9.13.0-P3-003 (c): the shared Embedder is built
                # with allow_unsafe=False (`default_shared_embedder_factory`). The
                # old `brain._embedder` path honoured the flag, so a caller that
                # asks for True must be REFUSED, never silently handed an Embedder
                # built under the safe setting (fail closed).
                if allow_unsafe:
                    raise ValueError(
                        "the shared Embedder is built with allow_unsafe=False; refusing allow_unsafe=True"
                    )
                return embedder_provider()

            embedder_factory: Callable = _shared_embedder
        else:
            embedder_factory = _cli._embedder
        result = build_query_store(
            BuildQueryStoreRequest(
                repo=repo,
                cfg=cfg,
                embedder_factory=embedder_factory,
                store_factory=_cli._store,
            )
        )
        return result.store, result.embedder

    return _build


def default_store_only_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], Any]":
    """Builds the lazy store-only closure `RetrievalService.store_resource`
    wraps (`ISS-EXECUTORISOLATION-9.13.0-001`, Maki F4): the `Store` built with
    `embedder=None` (vector dimension from `cfg`), the same "model-free"
    construction `storage.py`, the health factory and the freshness factory
    use. `build_query_store()`'s encryption-key-before-embedder hoist is not
    needed: `brain._store()` resolves the key itself when encryption is on and
    raises `CortexKeyUnavailableError` for a locked vault, so a locked vault
    still maps to `cortex_locked` on every store-only route. `cortex`/`brain`
    are imported INSIDE the closure, never at import time, exactly like
    `default_retrieval_resource_factory()`."""

    def _build() -> Any:
        import brain as _cli  # DISCLOSED IMPORT -- see module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        # SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149): the MODEL's dimension, not the config default.
        return _cli._store(repo, cfg, None, allow_unsafe=False, dim=store_only_dim(cfg))

    return _build


@dataclass
class RetrievalService:
    """Per-app configuration `create_app()` stores at `app.state.retrieval`,
    mirroring `AuthService`'s/`EventStreamService`'s own `app.state.*`
    convention.

    `query_singleflight`/`input_singleflight` (SEC-CORTEXINDEXBLOCKSUI-
    9.13.0-P2-002): one `SingleFlight` instance each, constructed per-app by
    `create_app()` (never shared across apps -- every independent test app
    gets its own coalescing/bounding state) so `_query()`'s and `_input()`'s
    bursts are bounded independently of each other."""

    resource: LazyResolvedResource
    query_singleflight: SingleFlight
    input_singleflight: SingleFlight
    # AMD10-100: shared by cache/diagnostics/research/release store
    # resolution (fixed key, limit 1) and by offloaded research reads (keyed
    # per call parameters, limit 2). See the constants block above.
    store_resolution_singleflight: SingleFlight
    research_read_singleflight: SingleFlight
    # ISS-EXECUTORISOLATION-9.13.0-001 (F4): store-only resource -- resolves to
    # the bare `Store`, never constructs an `Embedder`. `None` (a hand-built
    # service that predates the field) falls back to the store half of
    # `resource`, the pre-AMD10-116 behavior.
    store_resource: "LazyResolvedResource | None" = None


async def resolve_store_offloaded(request: Request) -> Any:
    """Returns the `Store` for the store-only routes, WITHOUT blocking the
    event loop and without ever constructing an `Embedder`
    (`ISS-EXECUTORISOLATION-9.13.0-001`, Maki F2/F4).

    WARM: the resource is read with the lock-free `peek()` and returned right
    here on the loop, no permit, no executor hop. COLD: the construction runs on
    the dedicated build pool, coalesced through `store_resolution_singleflight`
    and bounded by `_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS`; on timeout the
    route degrades to `cortex_degraded` (503) while the construction keeps
    running in the background (the `SingleFlight` shields a STARTED factory),
    the same contract as `_query()`.

    Raises whatever `resource.resolve()` raises (e.g. `CortexKeyUnavailableError`)
    unchanged -- every caller already maps that in its own `except Exception`.
    MUST be called AFTER `authorize()` (Gate 0), never before: an
    unauthenticated caller must not be able to trigger construction I/O."""
    service: RetrievalService = request.app.state.retrieval
    store_resource = service.store_resource

    if store_resource is not None:
        warm = store_resource.peek()
        if warm is not None:
            return warm

        def _resolve() -> Any:
            return store_resource.resolve()

    else:
        warm_pair = service.resource.peek()
        if warm_pair is not None:
            return warm_pair[0]

        def _resolve() -> Any:
            store, _embedder = service.resource.resolve()
            return store

    try:
        return await asyncio.wait_for(
            service.store_resolution_singleflight.run(_STORE_RESOLUTION_SINGLEFLIGHT_KEY, _resolve),
            timeout=_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"store resolution exceeded the {_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None


async def offload_research_read(request: Request, key: "tuple", fn: "Callable[[], Any]") -> Any:
    """ISS-SYNCFACADEBLOCKING-9.13.0-001: runs a synchronous research READ
    (`fn` calls the facade with a store the caller ALREADY resolved through
    `resolve_store_offloaded()` -- it must not resolve a resource itself, so
    this fast-pool slot is never held on the construction lock:
    ISS-EXECUTORISOLATION-9.13.0-001) off the event loop, coalesced by `key`
    through `research_read_singleflight` and bounded by the same ceiling as
    store resolution. READ-class only: identical concurrent reads sharing one
    result is correct; never use this for a write (see `memory.py`'s
    per-call-unique key for why)."""
    service: RetrievalService = request.app.state.retrieval
    # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115): the bounded-wait shape now lives
    # in `singleflight.run_bounded`, shared with `offload_blocking` (same
    # timeout, same `cortex_degraded` detail as before).
    return await run_bounded(
        service.research_read_singleflight,
        key,
        fn,
        timeout=_STORE_RESOLUTION_FAST_TIMEOUT_SECONDS,
        what="research read",
        # SEC-GATECOMMIT-9.13.0-P3-006: stuck fast-fail exists to stop a hung
        # MUTATE wedging a single-permit lane. A research read is a coalesced READ:
        # a joiner of a same-key call already older than this ceiling may still be
        # answered if the call is about to finish, and refusing it "as stuck" would
        # be a behaviour change on a route outside AMD10-115's scope.
        detect_stuck=False,
    )


async def _read_json_body(request: Request) -> dict:
    """Deliberately duplicated from `auth.py`'s/`authz.py`'s identically-
    named private helper rather than imported -- matches those modules'
    own established precedent of keeping each service module's own private
    helpers self-contained."""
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


async def _query(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=run_query)

    body = await _read_json_body(request)
    parsed = _parse_query_body(body)

    service: RetrievalService = request.app.state.retrieval

    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-001 remediation -- see
    # `_RETRIEVAL_FAST_TIMEOUT_SECONDS`'s own block comment for the full
    # measured root cause. Resource resolution AND the `run_query()` call
    # itself (both synchronous, potentially SQLite-blocking) now run off the
    # event-loop thread, bounded by a fast ceiling, so a slow query or a
    # writer-lock contention on brain.db degrades this route to a retryable
    # `cortex_degraded` response instead of freezing this request AND every
    # other concurrent request this service is serving.
    #
    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002 remediation -- see
    # `RETRIEVAL_SINGLEFLIGHT_LIMIT`'s own block comment. Identical
    # concurrent requests (same normalized key) now COALESCE onto ONE
    # executor call via `service.query_singleflight` rather than each
    # independently opening its own SQLite connection/executor thread.
    def _resolve_and_query() -> "list[dict]":
        store, embedder = service.resource.resolve()
        return run_query(QueryRequest(store=store, embedder=embedder, **parsed)).results

    key = _query_singleflight_key(parsed)
    try:
        results = await asyncio.wait_for(
            service.query_singleflight.run(key, _resolve_and_query),
            timeout=_RETRIEVAL_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"retrieval query exceeded the {_RETRIEVAL_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"results": results})


def _parse_input_body(body: dict) -> dict:
    """T2.3: `dailyWorkspace.input` body parsing -- the same manual,
    non-pydantic validation style `_parse_query_body` above already
    establishes in this module, extended with the three §17.7-matrix input
    fields (`purpose`/`agent`/`allow_untrusted`) plus the accepted-and-
    ignored `full` field (see module docstring's WIRE CONTRACT section for
    why `full` is validated but never threaded through)."""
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

    purpose = body.get("purpose", "general")
    if not isinstance(purpose, str) or purpose not in PURPOSES:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"purpose must be one of {sorted(PURPOSES)}",
        )

    agent = body.get("agent", False)
    if not isinstance(agent, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="agent must be a boolean")

    allow_untrusted = body.get("allow_untrusted", False)
    if not isinstance(allow_untrusted, bool):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="allow_untrusted must be a boolean"
        )

    full = body.get("full", False)
    if not isinstance(full, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="full must be a boolean")
    # `full` is intentionally validated-then-discarded -- see module
    # docstring's WIRE CONTRACT section and run_input_query's own docstring.

    parsed: dict = {
        "text": text,
        "k": k,
        "hybrid": hybrid,
        "purpose": purpose,
        "agent": agent,
        "allow_untrusted": allow_untrusted,
    }
    if trust is not None:
        parsed["trust"] = trust
    return parsed


async def _input(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class -- see module docstring's AUTHORIZATION
    # section), called BEFORE any body parsing/facade invocation, matching
    # `_query()`'s own ordering exactly.
    await authorize(request, auth=auth, authz=authz, facade_fn=run_input_query)

    body = await _read_json_body(request)
    parsed = _parse_input_body(body)

    service: RetrievalService = request.app.state.retrieval

    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-001 remediation -- same bounded-wait
    # executor offload as `_query()` above; see `_RETRIEVAL_FAST_TIMEOUT_
    # SECONDS`'s own block comment for the full measured root cause.
    #
    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002 remediation -- same coalescing
    # as `_query()` above, via `service.input_singleflight` (its OWN
    # instance and budget, independent of `_query()`'s).
    def _resolve_and_input_query() -> "list[dict]":
        store, embedder = service.resource.resolve()
        return run_input_query(InputQueryRequest(store=store, embedder=embedder, **parsed)).results

    key = _input_singleflight_key(parsed)
    try:
        results = await asyncio.wait_for(
            service.input_singleflight.run(key, _resolve_and_input_query),
            timeout=_RETRIEVAL_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"input query exceeded the {_RETRIEVAL_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except InputAuthorizationError as exc:
        # §17.7 hard-reject -- see that exception's own docstring for why
        # CAPABILITY_DENIED is the closest existing taxonomy member.
        raise CortexUIError(ErrorCode.CAPABILITY_DENIED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"results": results})


def retrieval_routes() -> "list[Route]":
    """The retrieval routes this module contributes to `create_app()`,
    matching `auth.py`'s/`events.py`'s own `*_routes()` -> `list[Route]`
    convention."""
    return [
        Route("/api/v1/retrieval/query", _query, methods=["POST"]),
        Route("/api/v1/retrieval/input", _input, methods=["POST"]),
    ]
