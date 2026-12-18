"""Facade: Retrieval domain (governing Sec10 row: search modes, filters,
query explanation, trust-filtered query, cache bypass, etc.).

Search is observation -- capability class `read`. Wired directly to the
UI-01b-extracted `cortex.retrieval` functions.

TASK T2.3 EXTENSION (v9.13.0, dzp-train train_20260817T210601Z_cortex-ui-
full-ship, D3 synthesis decision -- "`dailyWorkspace.input` gets full backend
extraction ... A scoped-down alias would soften the release claim"):
`run_input_query` below is the `dailyWorkspace.input` facade function, the
FULL `_input_cmd` semantics (not a thin alias of `run_query` above) -- the
§17.7 authorization matrix (`cortex.repl.resolve_input_trust` /
`cortex.repl.check_input_authorization`, task UI-01h's already-extracted
compute) runs BEFORE retrieval, then delegates to the SAME
`cortex.retrieval.run_query` path `run_query` already wires (§17.1: "full
access != bypass" -- no parallel retrieval implementation). The interactive
REPL dispatcher (`_input_interactive`/piped-stdin/one-shot-vs-TTY dispatch)
stays CLI-side (`cortex.repl`/`brain.py`) -- it is pure I/O-mode selection,
never reached by an HTTP request, which always carries exactly one query in
its body (the browser-control-plane equivalent of one-shot mode). Task
escalated to Tier 3 at Station 3 plan review ("§17.7 = OWASP A01
authorization matrix; `SEC-UIDESIGN-9.13.0-010`'s forward-gate names this
row").
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from cortex import repl as _repl
from cortex import retrieval as _retrieval

from . import capability


@dataclass(frozen=True)
class QueryRequest:
    store: Any  # cortex.store.Store
    embedder: Any  # cortex.embedder.Embedder
    text: str
    k: int
    trust: list[str] = field(default_factory=lambda: ["trusted", "semi", "untrusted"])
    hybrid: bool = False
    no_cache: bool = False
    rrf_k: int = 60
    recency_half_life_days: float = 30.0
    cache_ttl_seconds: int = 0


@dataclass(frozen=True)
class QueryResult:
    results: list[dict]


@capability("read")
def run_query(request: QueryRequest) -> QueryResult:
    """Ranked vector / hybrid search -- cortex.retrieval.run_query."""
    return QueryResult(
        results=_retrieval.run_query(
            request.store,
            request.embedder,
            text=request.text,
            k=request.k,
            trust=request.trust,
            hybrid=request.hybrid,
            no_cache=request.no_cache,
            rrf_k=request.rrf_k,
            recency_half_life_days=request.recency_half_life_days,
            cache_ttl_seconds=request.cache_ttl_seconds,
        )
    )


@dataclass(frozen=True)
class QueryNoticesRequest:
    data_dir: Path
    results: list[dict]
    k: int
    model_was_absent: bool = False


@dataclass(frozen=True)
class QueryNoticesResult:
    notices: list[str]


@capability("read")
def get_query_state_notices(request: QueryNoticesRequest) -> QueryNoticesResult:
    """Post-query state notices -- cortex.retrieval.query_state_notices."""
    return QueryNoticesResult(
        notices=_retrieval.query_state_notices(
            request.data_dir,
            request.results,
            request.k,
            model_was_absent=request.model_was_absent,
        )
    )


@dataclass(frozen=True)
class BuildQueryStoreRequest:
    repo: Path
    cfg: dict
    embedder_factory: Callable
    store_factory: Callable
    allow_unsafe: bool = False


@dataclass(frozen=True)
class BuildQueryStoreResult:
    store: Any  # cortex.store.Store
    embedder: Any  # cortex.embedder.Embedder


@capability("read")
def build_query_store(request: BuildQueryStoreRequest) -> BuildQueryStoreResult:
    """Construct (Store, Embedder) with the key-before-embedder ordering --
    cortex.retrieval.build_query_store. Observation-class: opens existing
    storage, no durable mutation."""
    store, embedder = _retrieval.build_query_store(
        request.repo,
        request.cfg,
        allow_unsafe=request.allow_unsafe,
        embedder_factory=request.embedder_factory,
        store_factory=request.store_factory,
    )
    return BuildQueryStoreResult(store=store, embedder=embedder)


# ---------------------------------------------------------------------------
# T2.3: dailyWorkspace.input -- full `_input_cmd` semantics (§17.7 gated)
# ---------------------------------------------------------------------------


class InputAuthorizationError(Exception):
    """§17.7 authorization-matrix hard-reject (governing OWASP A01,
    Megumi's Station-3 escalation reason verbatim). Raised by
    `run_input_query` when `cortex.repl.check_input_authorization`
    determines the resolved trust set is disallowed for the request's
    `purpose`/`agent`/`allow_untrusted` combination -- BEFORE
    `cortex.retrieval.run_query` is ever called (parity with the CLI's own
    store-construction-never-reached-on-reject behavior,
    `.protocol-state/brain/brain.py::_input_cmd`).

    Deliberately a plain facade-local exception, not a `cortex.errors.
    CortexError` subclass and not a `cortex_ui.service.errors.
    CortexUIError` -- the facade layer never imports the service layer's
    HTTP-shaped taxonomy (governing Sec5.1 boundary,
    `tests/cortex_ui/test_facade_contract.py`'s own zero-CLI/zero-brain-
    coupling discipline extended here to "the facade owns Cortex-domain
    errors, the service layer owns their HTTP mapping"). The owning route
    module (`cortex_ui/service/api/retrieval.py::_input`) catches this and
    maps it to `ErrorCode.CAPABILITY_DENIED` -- the closest existing
    taxonomy member for an authorization-matrix refusal, distinct from
    `VALIDATION_FAILED` (a malformed request shape) and from the
    Cortex-availability codes `map_cortex_exception_to_error_code()` already
    owns."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class InputQueryRequest:
    """Caller-relevant subset mirroring `QueryRequest` above, narrowed the
    same way `dailyWorkspaceTransport.ts`'s own disclosed convention already
    narrows `recall()` against this module's fuller internal surface
    (server-internal tuning knobs -- `no_cache`/`rrf_k`/
    `recency_half_life_days`/`cache_ttl_seconds` -- are never client-
    suppliable over HTTP; the route module holds them at default). `trust`
    is `None` by default (triggers §17.7 default resolution); an explicit
    list always passes through unchanged into the hard-reject check, exactly
    matching `cortex.repl.resolve_input_trust`'s own "explicit override
    always wins over any default" contract."""

    store: Any  # cortex.store.Store
    embedder: Any  # cortex.embedder.Embedder
    text: str
    k: int
    trust: "list[str] | None" = None
    purpose: str = "general"
    agent: bool = False
    allow_untrusted: bool = False
    hybrid: bool = False
    no_cache: bool = False
    rrf_k: int = 60
    recency_half_life_days: float = 30.0
    cache_ttl_seconds: int = 0


@dataclass(frozen=True)
class InputQueryResult:
    """`results` mirrors `QueryResult.results` exactly (same
    `cortex.retrieval.run_query` row shape) -- the route module's own
    envelope stays byte-identical to `dailyWorkspace.recall`'s
    `{"results": [...]}` shape, so `dailyWorkspaceTransport.ts`'s already-
    real `parseQueryResultPayload` needs no change. `resolved_trust` is the
    §17.7-resolved trust list actually used for retrieval -- exposed for
    direct facade-layer/parity verification; the route module does not
    surface it over HTTP (out of the disclosed wire contract)."""

    results: list[dict]
    resolved_trust: list[str]


@capability("read")
def run_input_query(request: InputQueryRequest) -> InputQueryResult:
    """`dailyWorkspace.input` -- the FULL `_input_cmd` semantics (task
    T2.3, D3): §17.7 trust-default resolution
    (`cortex.repl.resolve_input_trust`) -> §17.7 hard-reject check
    (`cortex.repl.check_input_authorization`, raises
    `InputAuthorizationError` BEFORE any retrieval on a violation) -> the
    SAME `cortex.retrieval.run_query` path `run_query` above already wires
    (§17.1: "full access != bypass" -- no parallel retrieval
    implementation).

    `full`/`--json`-rendering/piped-stdin/interactive-TTY dispatch mode
    selection (`resolve_input_json_flag`/`resolve_input_dispatch_mode`/
    `parse_piped_queries`/`run_piped_queries`, all in `cortex.repl`) are
    excluded here BY DESIGN: they are `_input_cmd`'s own CLI-only I/O-mode
    concerns (which mode of terminal interaction to use for ONE underlying
    query), never reached by an HTTP request, which is always exactly one
    query per call -- the browser-control-plane's structural equivalent of
    one-shot mode. `resolve_input_json_flag` is likewise moot here: every
    HTTP response from this route is already the structured/untruncated
    JSON shape agent-mode forces at the CLI layer (`_query`'s own `--json`
    branch never truncates to 800 chars regardless of `--full` either), so
    a `full` toggle changes nothing observable through this facade function
    -- accepted-and-ignored at the route layer for wire-compatibility with
    `dailyWorkspaceTransport.ts`'s own disclosed assumed contract, not
    threaded through to this request.
    """
    trust_arg = ",".join(request.trust) if request.trust is not None else None
    resolved = _repl.resolve_input_trust(
        trust_arg,
        purpose=request.purpose,
        agent=request.agent,
        allow_untrusted=request.allow_untrusted,
    )
    violation = _repl.check_input_authorization(
        resolved,
        purpose=request.purpose,
        agent=request.agent,
        allow_untrusted=request.allow_untrusted,
    )
    if violation is not None:
        raise InputAuthorizationError(violation["message"])

    resolved_trust = [item.strip() for item in resolved.split(",") if item.strip()]

    results = _retrieval.run_query(
        request.store,
        request.embedder,
        text=request.text,
        k=request.k,
        trust=resolved_trust,
        hybrid=request.hybrid,
        no_cache=request.no_cache,
        rrf_k=request.rrf_k,
        recency_half_life_days=request.recency_half_life_days,
        cache_ttl_seconds=request.cache_ttl_seconds,
    )
    return InputQueryResult(results=results, resolved_trust=resolved_trust)
