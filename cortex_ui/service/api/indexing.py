"""cortex_ui.service.api.indexing -- `POST /api/v1/indexing/rebuild` (tasks
T3.4-T3.5, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship,
plan row 88: "Workflows: Rebuild an index; Prepare a release (inventory gap,
added) ... route wiring tests; workflow e2e").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes -- `mutate` requires Gate
0 + CSRF), Sec10 (Indexing domain: "dry run, incremental index, full
rebuild, scoped sources, progress, skips and reasons"). Guided-workflow
design source: `docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara.md`
§3.7 G-series (the "Rebuild an index" G-series workflow card).

FACADE ALREADY WIRED -- NO STUB FLIP IN THIS TASK: `cortex_ui/facade/
indexing.py::run_index` is decorated `@capability("mutate")` with
`wired=True` (the module's own default, verified directly by reading that
file -- no `wired=False` appears anywhere in it), calling the real
`cortex.ingest.index` domain function. This task's own job is the missing
HTTP route layer, not a facade backend flip.

CAPABILITY-CLASS DETERMINATION (disclosed, per this task's own mandate to
check the facade's own decorator rather than assume): `run_index` is
`mutate`-class, NOT `destructive`/`break_glass` -- both incremental and full
(`force=True`) index rebuilds are ordinary, reversible writes (re-running
the rebuild recovers any prior state; nothing is destroyed that a second
rebuild cannot restore). Per design §3.7 G2 ("`read`/`mutate` class: single
'Start' button"), the Guided Workflows wizard for this capability therefore
sets `requiresConfirmation=false` -- the shared `DestructiveConfirmModal`
(§3.9) is never composed in, and no server-side step-up (password)
verification endpoint is needed for this route (that duty applies only to
`destructive`/`break_glass`-class capabilities, per the standing duty this
task's own dispatch names). This determination is grep-checkable against
`cortex_ui/facade/indexing.py`'s own `@capability("mutate")` decorator line
directly above `def run_index(` -- it is not this route module's own
opinion.

AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001, SEC-GATECOMMIT-9.13.0-P1-001,
-P3-012, -P3-013): `POST /rebuild` no longer runs the rebuild inline. It starts a
BACKGROUND JOB and returns 202 `{"job": {...}, "reconnected": false}` (200 with
`reconnected: true` when one is already running or the optional
`idempotency_key` names a tracked job). The OLD body `{"report": ...}` is gone;
the frontend transports that parse it are AMD10-102d's. Two routes were added:
`GET /api/v1/indexing/job` (the job record, live detail and the last
admission refusal's numbers; memory only, READ_CACHED) and
`POST /api/v1/indexing/job/cancel` (cooperative). The module that carries the
job's moving parts is `cortex_ui.service.index_job`.

`force=True` ALWAYS, NEVER CLIENT-CONTROLLED (disclosed judgment call): this
route always calls `run_index` with `force=True` -- a FULL rebuild -- and
silently ignores any `force` field a request body supplies. "Rebuild an
index" (the workflow's own name, plan row 88) names the full-rebuild
operation specifically; `cortex_ui/facade/indexing.py::run_index_dry_run`
(the `read`-class dry-run sibling) and `get_freshness` (also `read`-class)
remain genuinely unwired at the HTTP layer -- out of THIS task's scope
(no Guided Workflow stage in this wave needs them; the Prerequisites stage
instead reuses `GuidedWorkflowsTransport.checkSessionReady`, the SAME
session-liveness gate `FindKnowledgeWorkflow.tsx`/`AddMemoryWorkflow.tsx`
already established, per that module's own header rationale). A later Vault
"Indexing control" screen (`frontend/cortex-ui/src/screens/vault/
vaultCategories.ts`'s own "indexing-control" category) is free to add its
own route(s) wiring the dry-run/freshness siblings without touching this
one.

TASKS T3.11-T3.14 EXTENSION (v9.13.0, same train, plan row 91: "Vault:
Indexing control; Cache; Diagnostics; Storage & budgets ... same dir +
facade routes (`indexing.py`, `cache.py`, `diagnostics.py`, `storage.py` --
wire the 2 unwired storage reads or disclose)"): this is that "later Vault
screen" -- adds `POST /api/v1/indexing/dry-run` and `GET /api/v1/indexing/
freshness`, wiring the two ALREADY real+wired `read`-class siblings this
module's own paragraph above named (`run_index_dry_run`/`get_freshness`,
verified directly by reading `cortex_ui/facade/indexing.py` -- no stub flip
needed here either). Both reuse the SAME `IndexingService`/
`LazyResolvedResource` this module already constructs for `/rebuild` (one
cached `(store, embedder, repo, cfg)` 4-tuple backs all three routes) --
no new app.py seam was needed.

`force` IS client-controlled for `/dry-run` (disclosed judgment call,
deliberately DIFFERENT from `/rebuild`'s hard-coded `force=True`): a dry run
never durably mutates the index either way (`run_index_dry_run` always calls
`cortex.ingest.index(..., dry_run=True, ...)`), so there is no security or
data-integrity reason to deny an owner previewing what a FULL rebuild would
touch vs. an incremental one. `dry_run` itself is the one thing this route
never lets the client control (always `True`).

AUTHORIZATION: both `read`-class (`cortex_ui/facade/indexing.py`'s own
`@capability("read")` decorators on `run_index_dry_run`/`get_freshness`) --
only Gate 0 (owner login) applies; no CSRF token is required for either.

AUTHORIZATION (governing Sec6.3): `mutate`-class, gated via `cortex_ui.
service.authz.authorize()` -- the SAME shared gate `memory.py::_remember`/
`research.py`'s six investigation-CRUD mutate routes already use. For
`mutate`, `authorize()` additionally enforces the CSRF synchronizer-token
gate (`X-CSRF-Token` header) BEFORE this route's own business logic ever
runs.

RESOURCE CONSTRUCTION -- INDEPENDENT, NOT SHARED (deliberate divergence from
`research.py`'s/`release.py`'s own `request.app.state.retrieval`-reuse
pattern): `IndexRequest` needs `repo_root: Path` and `cfg: dict` DIRECTLY
(not merely `store`/`embedder`), so this module mirrors `memory.py`'s own
independent-resource precedent (which similarly needed a
`repo_root`/`memories_dir` beyond the bare `(store, embedder)` pair `research.
py` reuses) rather than `research.py`'s shared-resource one. `default_
indexing_resource_factory()` below constructs its OWN `(store, embedder,
repo_root, cfg)` 4-tuple via the SAME `brain._embedder`/`brain._store`
reference implementation `retrieval.py`/`memory.py` already import (never
re-derived) -- `cortex`/`brain` are imported INSIDE the lazy closure, never
at this module's import time, matching every sibling route module's own
lazy-import discipline exactly.

CACHING: the `(store, embedder, repo_root, cfg)` 4-tuple is resolved ONCE
per app on first success and reused (`LazyResolvedResource`, matching
`retrieval.py`'s/`memory.py`'s own rationale -- the `Embedder` carries real
model-weight cost); a failed resolution is never cached, so the next
request retries construction fresh.

DEGRADE PATH: identical shared-handler shape to `memory.py`'s own DEGRADE
PATH section -- both the lazy resource resolution AND the `run_index()`
call itself are wrapped in the SAME try/except, mapped via the shared
`cortex_ui.service.api.map_cortex_exception_to_error_code()`.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_indexing.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level for both this
module and its wrapped facade (the literal table-name string is
deliberately absent from this module's own source, including this
docstring, so that grep check stays meaningful).
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.indexing import FreshnessRequest, IndexRequest, get_freshness, run_index, run_index_dry_run
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code, store_only_dim
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.index_job import (  # AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001): the background rebuild job
    INDEX_JOB_KIND,
    IndexJobStatus,
    job_record_to_dict,
    run_rebuild_job,
)
from cortex_ui.service.store_gate import start_index_job  # AMD10-102a1/102a2 (SEC-GATECOMMIT-9.13.0-P1-001)
from cortex_ui.service.singleflight import (  # ISS-FRESHNESSBLOCKSLOOP-9.13.0-001; LANE_SCAN/offload_blocking: AMD10-115
    LANE_DIAGNOSTICS,  # ISS-INDEXADMISSION-9.13.0-001 (AMD10-122): index admission measurement
    LANE_SCAN,
    SingleFlight,
    offload_blocking,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

_log = logging.getLogger(__name__)

__all__ = [
    "FRESHNESS_SINGLEFLIGHT_LIMIT",
    "INDEX_RESOURCE_SINGLEFLIGHT_LIMIT",
    "IndexingService",
    "default_freshness_resource_factory",
    "default_indexing_resource_factory",
    "indexing_routes",
]


def default_indexing_resource_factory(
    repo_root: "str | Path",
    config: "dict | None",
    embedder_provider: "Callable[[], Any] | None" = None,
) -> "Callable[[], tuple[Any, Any, Path, dict]]":
    """Builds the lazy `(Store, Embedder, repo_root, cfg)` closure
    `IndexingService` wraps in a `LazyResolvedResource`.

    `embedder_provider` (ISS-SHAREDEMBEDDER-9.13.0-001, AMD10-118): when given,
    the Embedder is the app's ONE shared instance, so the first indexing call
    builds no model of its own. `None` keeps the standalone behavior
    (`brain._embedder()`). The Embedder is shared; the Store and the INDEPENDENT
    4-tuple (this resource is still not retrieval's) are not. `cortex`/`brain`
    are imported INSIDE the returned closure, never at this module's import
    time -- matching `cortex_ui.service.api.retrieval.default_retrieval_
    resource_factory()`'s/`memory.default_memory_resource_factory()`'s own
    lazy-import discipline exactly, so simply importing this module (hence
    calling `create_app()`) never touches the real Cortex brain filesystem;
    only an actual `/api/v1/indexing/rebuild` request does. See this
    module's own docstring's RESOURCE CONSTRUCTION section for why this is
    an INDEPENDENT resource rather than a reuse of `retrieval.py`'s own
    cached `(store, embedder)` pair.
    """

    def _build() -> "tuple[Any, Any, Path, dict]":
        import brain as _cli  # DISCLOSED IMPORT -- see cortex_ui.service.api.retrieval's module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        embedder = embedder_provider() if embedder_provider is not None else _cli._embedder(repo, cfg)
        store = _cli._store(repo, cfg, embedder, allow_unsafe=False)
        return store, embedder, repo, cfg

    return _build


def default_freshness_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Any, Path, dict]]":
    """Builds the lazy, per-call closure `_freshness()` uses to obtain a
    FRESH `(Store, repo_root, cfg)` triple -- `ISS-FRESHNESSBLOCKSLOOP-
    9.13.0-001` remediation (root cause: Yuuji AMD10-46 investigation,
    2026-09-16; plan reviewed by Megumi Tier-3, @approved-with-conditions,
    same date).

    Mirrors `cortex_ui.service.app._default_health_status_factory()`'s
    exact "fresh every call, `embedder=None`, no `LazyResolvedResource`"
    shape -- deliberately NOT `default_indexing_resource_factory()`'s own
    cached-Embedder shape immediately above -- because freshness's own
    facade call chain (`cortex_ui.facade.indexing.get_freshness` ->
    `cortex.ingest.freshness_summary`) never touches an Embedder at all
    (confirmed by direct read: `FreshnessRequest` has no `embedder` field,
    and `freshness_summary` only ever calls `discover()` + `store.
    list_indexed_sources()`/`store.source_state()` -- pure filesystem +
    SQLite I/O). There is nothing expensive left to cache once the
    Embedder is out of the picture.

    Deliberately INDEPENDENT of `IndexingService.resource` above -- never
    shares that cached 4-tuple with `/rebuild`/`/dry-run`. Sharing it was
    exactly the defect this factory closes: a cold first-ever resolution
    of the shared resource constructed a real `Embedder` synchronously
    (this route never needed it), which -- because nothing in that
    construction path ever yielded control back to the event loop --
    monopolized the whole single-threaded ASGI server for the download's
    full duration (measured ~14.5s in the AMD10-46 investigation),
    starving every other concurrently in-flight request process-wide.

    `cortex`/`brain` are imported INSIDE the closure, never at this
    module's import time -- matching every sibling factory's own
    lazy-import discipline exactly, so simply calling `create_app()` never
    touches the real Cortex brain filesystem; only an actual `GET
    /api/v1/indexing/freshness` request does.
    """

    def _build() -> "tuple[Any, Path, dict]":
        import brain as _cli  # DISCLOSED IMPORT -- see this module's own module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        # SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149): the MODEL's dimension, not the config default.
        store = _cli._store(repo, cfg, None, allow_unsafe=False, dim=store_only_dim(cfg))
        return store, repo, cfg

    return _build


# ---------------------------------------------------------------------------
# ISS-FRESHNESSBLOCKSLOOP-9.13.0-001 remediation: bounded-wait executor
# offload for `GET /api/v1/indexing/freshness`, mirroring `cortex_ui.
# service.app._health()`'s / `cortex_ui.service.api.retrieval._query()`'s
# already-reviewed pattern exactly -- see `default_freshness_resource_
# factory()`'s own docstring immediately above for why freshness gets an
# INDEPENDENT, uncached resource rather than reusing `IndexingService.
# resource` above.
#
# MEASURED (Yuuji, 2026-09-16, in-process against the real encrypted
# brain, repo_root=this project root, config=None -- the SAME resolution
# `default_freshness_resource_factory()`'s own `_build()` performs in
# production). LOAD DISCLOSURE (governing rule 10a): NOT unloaded -- CPU
# load 85-93% and 4-5 concurrent `node.exe` processes plus a second
# `python.exe` (~6.4GB RSS, consistent with another concurrent agent's
# work in this shared session) were observed immediately before and after
# this measurement; some portion of the measured time may reflect
# contention rather than pure closure cost. Three consecutive runs:
# 14.406s, 11.063s, 12.171s (max 14.406s). This DIVERGES from this
# constant's original planned derivation (which assumed a cheap,
# near-instant closure once the Embedder was dropped, floored at the
# SQLite `busy_timeout=10s` ceiling `_HEALTH_FAST_TIMEOUT_SECONDS` uses) --
# stated here rather than silently corrected: the Embedder assumption was
# right (this closure never constructs one), but `cortex.ingest.
# freshness_summary()`'s own `discover()` filesystem walk over this
# project's full tree is itself NOT cheap, independent of any model/
# network cost, and dominates over the SQLite-lock floor. Per this
# codebase's own established measured-then-multiplied discipline
# (`_RETRIEVAL_FAST_TIMEOUT_SECONDS`'s own derivation comment in
# `retrieval.py`), the constant is set to ~3x the measured max (3 x
# 14.406s = 43.2s), rounded up to a round number with headroom -- NOT the
# 10.0s SQLite-busy-timeout floor, which the measurement now exceeds on
# its own. DISCLOSED FOLLOW-UP, not fixed here (out of this row's own
# scope, matching `_health()`'s own `posture_advisory()` follow-up
# precedent): `discover()`'s per-call filesystem-walk cost on a large repo
# tree is itself a candidate performance finding worth Gojo/Megumi
# reviewing independently of this row's offload/bound/singleflight fix.
_FRESHNESS_FAST_TIMEOUT_SECONDS: Final[float] = 45.0

# Fixed single key -- `_freshness()` parses no body, no query string, so
# there is no legitimately-distinct second key (mirrors `_HEALTH_
# SINGLEFLIGHT_KEY`'s own identical reasoning in `cortex_ui/service/
# app.py`).
_FRESHNESS_SINGLEFLIGHT_KEY: Final[str] = "freshness"

# Public (no leading underscore) -- unlike `_FRESHNESS_FAST_TIMEOUT_
# SECONDS`/`_FRESHNESS_SINGLEFLIGHT_KEY` above (used only within this
# module's own `_freshness()`), this constant is imported into
# `cortex_ui.service.app` to construct the per-app `SingleFlight`
# instance, mirroring `RETRIEVAL_SINGLEFLIGHT_LIMIT`'s/
# `GRAPH_SINGLEFLIGHT_LIMIT`'s own public-constant convention exactly
# (`create_app()` reads this from `cortex_ui.service.app`'s own module
# namespace at wiring time, so a test that wants to patch it must patch
# `app_mod.FRESHNESS_SINGLEFLIGHT_LIMIT`, not this module's copy -- same
# discipline `SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-003` already established
# for `RETRIEVAL_SINGLEFLIGHT_LIMIT`).
#
# `= 1` is a disclosed judgment call, not a load-measured one (mirrors
# `_HEALTH_SINGLEFLIGHT_LIMIT`'s own identical reasoning): because every
# call always uses the SAME fixed key above, no second, genuinely-distinct
# key can ever exist for this site, so a limit above 1 would never
# actually bind anything in practice.
FRESHNESS_SINGLEFLIGHT_LIMIT: Final[int] = 1

# ---------------------------------------------------------------------------
# SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (Megumi LOOPBLOCK plan review binding
# condition 1, folded into AMD10-100): `/rebuild` and `/dry-run` resolve
# `IndexingService.resource`, whose cold construction builds a REAL `Embedder`
# -- and, unlike `/freshness`, they genuinely NEED it (`run_index` embeds), so
# the freshness fix's "drop the embedder" shape does not apply. The
# CONSTRUCTION now runs off the event loop through `resource_singleflight`
# (one fixed key: both routes share one `LazyResolvedResource`, so a cold
# `/rebuild` + `/dry-run` pair coalesces onto one construction), bounded and
# shielded exactly like `_freshness`.
#
# SCOPE BOUNDARY (this paragraph was true until AMD10-102a2 and is corrected
# here, not silently rewritten): when this block was written the `run_index()`
# call ITSELF still executed on the event-loop thread, and moving a full index
# rebuild off the loop was `ISS-CORTEXINDEXBLOCKSUI-9.13.0-001`'s scope. As of
# AMD10-102a2 `/rebuild` runs `run_index` as a background JobManager job (its
# own thread; see `_rebuild_index` and `cortex_ui.service.index_job`);
# `run_index_dry_run()` runs on the scan lane (AMD10-115). Only the resource
# CONSTRUCTION below still happens during the POST, off the loop.
#
# `INDEX_RESOURCE_SINGLEFLIGHT_LIMIT = 1` mirrors `FRESHNESS_SINGLEFLIGHT_
# LIMIT` (single fixed key: a larger limit could never bind). The 45.0s
# ceiling reuses `_FRESHNESS_FAST_TIMEOUT_SECONDS`' measured derivation
# (3x the 14.4s max measured under load, which is dominated by the same
# embedder/model cost) rather than minting an unmeasured number.
# ---------------------------------------------------------------------------
INDEX_RESOURCE_SINGLEFLIGHT_LIMIT: Final[int] = 1
_INDEX_RESOURCE_FAST_TIMEOUT_SECONDS: Final[float] = _FRESHNESS_FAST_TIMEOUT_SECONDS
_INDEX_RESOURCE_SINGLEFLIGHT_KEY: Final[str] = "index-resource"


@dataclass
class IndexingService:
    """Per-app configuration `create_app()` stores at `app.state.indexing`,
    mirroring `MemoryService`'s/`RetrievalService`'s own `app.state.*`
    convention.

    `freshness_resource`/`freshness_singleflight` (`ISS-
    FRESHNESSBLOCKSLOOP-9.13.0-001`): `/freshness`'s OWN independent,
    uncached resource + coalescing state -- never shares `resource` above
    with `/rebuild`/`/dry-run`. Kept on this SAME dataclass (not a new
    `app.state.*` slot) mirroring `GraphQueryService`'s own precedent of
    multiple `SingleFlight` fields on one service dataclass."""

    resource: "LazyResolvedResource[tuple[Any, Any, Path, dict]]"
    freshness_resource: "Callable[[], tuple[Any, Path, dict]]"
    freshness_singleflight: SingleFlight
    # SEC-CORTEXUILOOPBLOCK-9.13.0-P2-001 (AMD10-100): coalesces the cold
    # construction of `resource` for /rebuild and /dry-run.
    resource_singleflight: SingleFlight
    # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the admission call `/rebuild` makes BEFORE it
    # resolves the index resource (so before any model is built). `admit(session_cap)` returns an
    # `IndexGrant` or raises `IndexAdmissionRefused`; the default calls the one governed boundary
    # with the `ui` profile. A field so a test can inject a refusing/slow one.
    admit: "Callable[[int | None], Any]" = field(default_factory=lambda: _default_index_admit)
    # AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001): the background rebuild job.
    #   job_status          what /health and the job routes may read without touching the store;
    #   data_dir_for        (repo, cfg) -> the install's data directory, where `index.lock` lives (a seam so no test
    #                       ever resolves the LIVE Cortex data directory);
    #   release_grant       frees the host capacity lease the grant owns (AMD10-147). Idempotent by nonce, called from
    #                       the job's `finally`, the route's unused-grant `finally`, the cancelled-before-start callback
    #                       and the admission handoff;
    #   consume_grant       the job takes ownership of the lease at its start (cancels the unconsumed-grant watchdog);
    #                       False means the lease is already gone;
    #   lease_alive         True while the grant's lease is still held (the controller polls it);
    #   flush_retry_backoffs  seconds to back off, in turn, when a window finds the store locked (R6a);
    #   pressure            the LEGACY shared composition slot (None = none). A per-job controller cannot be a shared
    #                       callable (it carries run-scoped state), so:
    #   pressure_factory    builds ONE controller per job from the job's window hook (AMD10-147).
    job_status: IndexJobStatus = field(default_factory=IndexJobStatus)
    data_dir_for: "Callable[[Path, dict], Path]" = field(default_factory=lambda: _default_data_dir)
    release_grant: "Callable[[Any], None]" = field(default_factory=lambda: _default_release_grant)
    consume_grant: "Callable[[Any], bool]" = field(default_factory=lambda: _default_consume_grant)
    lease_alive: "Callable[[Any], bool]" = field(default_factory=lambda: _default_lease_alive)
    flush_retry_backoffs: "tuple[float, ...]" = (1.0, 2.0, 4.0)
    pressure: "Callable[[Any], Any] | None" = None
    pressure_factory: "Callable[[Any], Any] | None" = field(default_factory=lambda: _default_pressure_factory)

    def index_busy(self) -> bool:
        """True while an index run is KNOWN to be in progress: this service's own job, or (when the resource is already
        resolved, so nothing is built or opened here) a fresh `index.lock` held by an indexing process. Feeds the
        locked-store mapping (`bind_index_activity_probe`). Never raises; reads at most two small files."""
        if self.job_status.active:
            return True
        warm = self.resource.peek()
        if warm is None:
            return False
        try:
            from cortex import index_lock as _il

            lock = Path(self.data_dir_for(warm[2], warm[3])) / _il.LOCK_FILE_NAME
            holder = _il.holder_summary(lock)
            return (
                holder is not None
                and holder.get("kind") in (_il.KIND_INDEXER, _il.KIND_REBUILD_JOB)
                and not _il.lock_is_stale(lock)
            )
        except Exception:  # noqa: BLE001 - an advisory probe must never raise into an error mapping
            return False


def _default_data_dir(repo: "str | Path", cfg: dict) -> Path:
    # Imported at call time: `cortex.paths` is not touched merely by importing this module. Tests replace this
    # name (tests/cortex_ui/conftest.py) so none resolves the live Cortex data directory.
    from cortex import paths as _paths

    return _paths.data_dir(Path(repo), cfg, allow_unsafe=False)


def _default_release_grant(grant: Any) -> None:
    """Frees the host capacity lease the grant owns (AMD10-147). Idempotent by nonce; never raises."""
    from cortex import index_admission as _ia

    _ia.release_grant(grant)


def _default_consume_grant(grant: Any) -> bool:
    from cortex import index_admission as _ia

    return _ia.consume_grant(grant)


def _default_lease_alive(grant: Any) -> bool:
    from cortex import index_admission as _ia

    return _ia.lease_alive(grant)


def _default_pressure_factory(hook: Any) -> Any:
    """ONE pressure controller per rebuild job (AMD10-147, ISS-INDEXPRESSURECTL-9.13.0-001), built from the job's own
    window hook: its pause pulses the lock heartbeat through `hook.pulse`, honours a cancel through
    `hook.cancel_requested`, polls the lease through `hook.lease_check`, shows "paused" through `hook.on_pressure_state`
    and hands its last numbers to `hook.payload_sink`. Thresholds are the resource gate's own; there is no switch."""
    from cortex import index_admission as _ia

    return _ia.new_pressure_controller(
        "ui",
        pulse=hook.pulse,
        cancelled=lambda: hook.cancel_requested,
        lease_check=hook.lease_check,
        on_state=hook.on_pressure_state,
        payload_sink=hook.payload_sink,
    )


def _default_index_admit(session_cap: "int | None") -> Any:
    # Module attribute looked up at CALL time so a test can replace `admit_index_run`.
    from cortex import index_admission as _ia

    return _ia.admit_index_run("ui", session_cap=session_cap)


async def _resolve_index_resource(service: "IndexingService") -> "tuple[Any, Any, Path, dict]":
    """Resolves `service.resource` off the event loop (see the block comment
    above `INDEX_RESOURCE_SINGLEFLIGHT_LIMIT`). MUST be called only AFTER
    `authorize()` (Gate 0). Exceptions (e.g. `CortexKeyUnavailableError`)
    propagate for the caller's own `except Exception` mapping."""
    # ISS-EXECUTORISOLATION-9.13.0-001: a warm resource is returned here with
    # no permit and no hop (lock-free `peek()`); only a cold construction goes
    # to the build pool.
    warm = service.resource.peek()
    if warm is not None:
        return warm
    try:
        return await asyncio.wait_for(
            service.resource_singleflight.run(_INDEX_RESOURCE_SINGLEFLIGHT_KEY, service.resource.resolve),
            timeout=_INDEX_RESOURCE_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"index resource construction exceeded the {_INDEX_RESOURCE_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None


def _refuse_if_index_lock_held(data_dir: "str | Path") -> None:
    """AMD10-102a2 (design 2.3 steps 3-4): a cheap synchronous look at the cross-process half BEFORE a job is
    started. A fresh `index.lock` held by anyone (an indexer, a backup, a restore, ...) or an in-flight lifecycle
    indexer named by `index-inflight.json` refuses with `operation_conflict`, naming who holds it and for how
    long. This is advice, not the lock: the job thread takes `index.lock` for real (`run_rebuild_job`), and a
    foreign indexer that slips in between fails the JOB with `operation_conflict` instead. Reads at most two small
    files; a missing data directory means nothing holds anything."""
    from cortex import index_lock as _il

    base = Path(data_dir)
    lock = base / _il.LOCK_FILE_NAME
    holder = _il.holder_summary(lock)
    if holder is not None and not _il.lock_is_stale(lock):
        raise CortexUIError(
            ErrorCode.OPERATION_CONFLICT,
            detail=(
                f"index.lock is held by {holder.get('kind', 'another process')} "
                f"for {float(holder.get('age_s') or 0.0):.0f}s; retry when it finishes"
            ),
        )
    marker = _il.inflight_marker_holder(base)
    if marker is not None:
        raise CortexUIError(
            ErrorCode.OPERATION_CONFLICT,
            detail=f"a lifecycle index is running ({float(marker.get('age_s') or 0.0):.0f}s); retry when it finishes",
        )


def _warm_session_cap(request: Request, service: "IndexingService") -> "int | None":
    """The thread cap of the Embedder session that will do the work, when it already exists (Maki R2):
    the grant reports THAT cap, never a fresh config re-read that a mid-run edit could desynchronise from
    the session onnxruntime fixed at creation. Cold: None (the session is then built with the static cap
    right after admission). Lock-free reads only."""
    warm = service.resource.peek()
    if warm is not None:
        return getattr(warm[1], "threads", None)
    shared = getattr(request.app.state, "shared_embedder", None)
    session = shared.peek() if shared is not None else None
    return getattr(session, "threads", None) if session is not None else None


def _index_admission_refused() -> "type[Exception]":
    from cortex.index_admission import IndexAdmissionRefused

    return IndexAdmissionRefused


def _admission_refusal_error(exc: Exception, service: "IndexingService | None" = None) -> CortexUIError:
    """Maps an `IndexAdmissionRefused` to `cortex_degraded`. The `detail` carries the reason codes and the
    MEASURED cpu/RAM and thresholds (non-sensitive numbers, Maki R7), and the same line is logged. The HTTP
    envelope returns only the stable code (`CortexUIError.detail` is local-diagnostic by contract,
    cortex_ui.service.errors). AMD10-102a2: the NUMBERS reach the browser WITHOUT changing the global error envelope
    through `GET /indexing/job` -> `last_refusal` (kept on the job status object, replaced by each refusal; reason
    codes and cpu/RAM numbers only, never the gate's free text)."""
    detail = str(getattr(exc, "detail", exc))
    _log.warning("index rebuild refused by admission: %s", detail)
    if service is not None:
        try:
            service.job_status.set_refusal(getattr(exc, "reason_codes", ()) or (), getattr(exc, "payload", None))
        except Exception:  # noqa: BLE001 - recording a refusal must never mask it
            _log.warning("could not record the admission refusal numbers", exc_info=True)
    return CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=detail)


class _AdmissionHandoff:
    """The grant's hand-over between the admission WORKER thread and the awaiting route (AMD10-147, ISS-LEASEWORKEROUTLIVE-
    9.13.0-001, Megumi Item 4). The lane's bounded wait gives up on the CALLER, but the worker thread keeps running and may
    return a grant later that nobody is waiting for; a grant that owns a host capacity lease and is never released would
    hold the bulk class until the 300 s grant TTL, refusing every other rebuild meanwhile.

    The worker `deposit`s its grant. The route `claim`s it when the wait returns, or `abandon`s the hand-over when the wait
    ended in a refusal, a timeout or a cancel. WHICHEVER HAPPENS SECOND RELEASES: a deposit into an abandoned hand-over
    releases at once; an abandon after a deposit releases the deposited grant; a CLAIMED grant now belongs to the route
    (its own `finally` paths release it), so a later abandon leaves it alone. One lock, no I/O inside it, and a release
    that raises never escapes."""

    def __init__(self, release: "Callable[[Any], None]") -> None:
        self._release = release
        self._lock = threading.Lock()
        self._grant: Any = None
        self._state = "open"  # "open" | "claimed" | "abandoned"

    def _safe_release(self, grant: Any) -> None:
        try:
            self._release(grant)
        except Exception:  # noqa: BLE001 - a failing lease release must never mask the admission's own outcome
            _log.warning("release_grant failed for an unclaimed admission grant", exc_info=True)

    def deposit(self, grant: Any) -> bool:
        with self._lock:
            if self._state == "open":
                self._grant = grant
                return True
        self._safe_release(grant)  # the awaiting side already gave up: nobody will ever claim this grant
        return False

    def claim(self) -> Any:
        with self._lock:
            if self._state != "open" or self._grant is None:
                return None
            grant, self._grant = self._grant, None
            self._state = "claimed"
            return grant

    def abandon(self) -> None:
        with self._lock:
            if self._state == "claimed":
                return
            self._state = "abandoned"
            grant, self._grant = self._grant, None
        if grant is not None:
            self._safe_release(grant)


async def _admit_index_run(request: Request, service: "IndexingService") -> Any:
    """Takes the `ui`-profile admission grant OFF the event loop (a measurement takes seconds: the gate
    samples three times at least one second apart; 8 s was measured under load). It runs on
    `LANE_DIAGNOSTICS` (two slots, 60 s timeout, already in the slow pool's sizing), bounded by the lane timeout.
    MUST be called only AFTER `authorize()` (Gate 0).

    EVERY CALL IS ITS OWN RUN (AMD10-147). This used to be keyed read-class so identical concurrent requests shared ONE
    measurement (a reading of the machine). With a host capacity LEASE that is wrong twice over: two coalesced requests
    would share ONE grant, and the loser's unused-grant `finally` would free the lease the winner's job is using. The key
    now carries a per-call uuid (NOT a mutate-class key: its timeout text tells the user a write may have happened, which
    is false here). DISCLOSED BEHAVIOUR CHANGE: a duplicate POST that arrives while the first request is still being admitted
    now gets `LEASE_BUSY` (503 `cortex_degraded`, the code in `last_refusal`) instead of coalescing and reconnecting; once
    the first request's job exists, a duplicate POST still RECONNECTS to it (that check precedes admission). A per-call key
    also bypasses the keyed stuck-lane fast fail, so a hang is bounded by the lane timeout and the LEASE refuses everyone
    else at once.

    The grant is handed over through `_AdmissionHandoff`: if the wait ends without the route claiming it (refusal, timeout,
    cancel), the worker's late grant is released by the hand-over itself."""
    from cortex.index_admission import IndexAdmissionRefused

    session_cap = _warm_session_cap(request, service)
    handoff = _AdmissionHandoff(lambda grant: service.release_grant(grant))

    def _work() -> None:
        handoff.deposit(service.admit(session_cap))

    try:
        await offload_blocking(
            request,
            LANE_DIAGNOSTICS,
            ("index-admission", session_cap, uuid.uuid4().hex),
            _work,
            what="index admission",
        )
    except BaseException as exc:  # noqa: BLE001 - includes CancelledError: a cancelled request must not leak a lease
        handoff.abandon()
        if isinstance(exc, IndexAdmissionRefused):
            raise _admission_refusal_error(exc, service) from None
        raise
    grant = handoff.claim()
    if grant is None:
        raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail="index admission produced no grant")
    return grant


_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _parse_rebuild_body(body: dict) -> "str | None":
    """The ONLY body field `/rebuild` reads is an optional `idempotency_key` (a client-persisted key a browser refresh
    presents again to reconnect to its job). `force` is never read (see the module docstring: always a full rebuild)."""
    key = body.get("idempotency_key")
    if key is None:
        return None
    if not isinstance(key, str) or _IDEMPOTENCY_KEY_RE.fullmatch(key) is None:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="idempotency_key must be 1 to 128 characters of letters, digits and . _ : -",
        )
    return key


def _reconnectable_job(jobs: Any, key: "str | None") -> Any:
    """The job a POST should RECONNECT to instead of starting another: the one bound to `key` (even a finished one:
    that is the documented idempotency semantic), else the active one (single flight). Synchronous. The key lookup comes
    BEFORE the store gate is asked anything (Megumi 102a1 code-review note for 102a2): the gate refuses a new job while
    one runs, and a repeat POST with the same key must reconnect, not be refused."""
    if key is not None:
        bound = jobs.get_job_by_idempotency_key(key)
        if bound is not None:
            if bound.kind != INDEX_JOB_KIND:
                raise CortexUIError(
                    ErrorCode.OPERATION_CONFLICT, detail="that idempotency_key belongs to a different kind of job"
                )
            return bound
    return jobs.active_job(INDEX_JOB_KIND)


def _job_response(record: Any, *, reconnected: bool) -> JSONResponse:
    return JSONResponse(
        {"job": job_record_to_dict(record), "reconnected": reconnected}, status_code=200 if reconnected else 202
    )


def _make_job_run(
    service: "IndexingService", store: Any, embedder: Any, repo: Path, cfg: dict, grant: Any, data_dir: Path
) -> "Callable[[Any], dict | None]":
    """The `run(ctx)` the JobManager executes on its own thread. `run_index` is looked up at CALL time (a module
    global) so the facade function the route authorizes with is the one the job runs."""

    def run(ctx: Any) -> "dict | None":
        return run_rebuild_job(
            ctx,
            status=service.job_status,
            data_dir=data_dir,
            run_index_fn=lambda request: run_index(request),
            build_request=lambda hook: IndexRequest(
                repo_root=repo,
                cfg=cfg,
                store=store,
                embedder=embedder,
                force=True,
                grant=grant,
                window_hook=hook,
                flush_retry_backoffs=tuple(service.flush_retry_backoffs),
            ),
            grant=grant,
            release_grant=service.release_grant,
            consume_grant=service.consume_grant,
            pressure=service.pressure,
            # An explicitly installed legacy shared `pressure` callable (a test, or an embedding app) is the owner's
            # choice and wins; otherwise EVERY job gets its own controller from the factory.
            pressure_factory=None if service.pressure is not None else service.pressure_factory,
            lease_check=service.lease_alive,
        )

    return run


def _on_job_not_run(service: "IndexingService", grant: Any) -> None:
    """A rebuild job that was CANCELLED while still PENDING never runs `run_rebuild_job`, so its `finally` never releases the
    grant or finishes the status (SEC-INDEXJOB-9.13.0-P3-001). The job manager calls this instead, once, on its own thread:
    release the grant's lease and end the status as cancelled. Each step is fail-soft."""
    try:
        service.release_grant(grant)
    except Exception:  # noqa: BLE001
        _log.warning("release_grant failed for a job cancelled before it started", exc_info=True)
    try:
        service.job_status.set_stop("cancelled", None)
        service.job_status.finish("cancelled")
    except Exception:  # noqa: BLE001
        _log.warning("could not finish the status of a job cancelled before it started", exc_info=True)


async def _rebuild_index(request: Request) -> JSONResponse:
    """`POST /api/v1/indexing/rebuild` -- starts the full rebuild as a BACKGROUND JOB and returns at once
    (AMD10-102a2, ISS-CORTEXINDEXBLOCKSUI-9.13.0-001).

    202 `{"job": {...}, "reconnected": false}` for a new job; 200 `{"job": {...}, "reconnected": true}` when a rebuild is
    already active (single flight; also what a browser refresh gets) or the optional `idempotency_key` names a tracked
    job; 503 `cortex_degraded` when admission, the store gate or a resource refuses; 409 `operation_conflict` when a
    fresh `index.lock` is held. See the module docstring's `force=True` ALWAYS section for why the body's `force` is never
    read.

    ORDER (design 2.3), all after `authorize()` (Gate 0 + CSRF): (1) reconnect by key or to the active job; (2) peek the
    store gate (a COPY, a REPLACE or an active job refuses now, before an admission measurement is spent); (3) admission
    (a grant, off the loop); (4) the resource (the ONE shared Embedder, off the loop); (5) peek `index.lock`; (6) the
    SINGLE-FLIGHT RE-CHECK and `start_index_job`, with NO `await` between them, so two requests that both passed
    admission can never both start a job; a test walks the AST to keep that true. The job thread takes `index.lock`
    and holds it with a heartbeat; the gate's JOB hold is DERIVED from the JobManager (nothing to leak). Admission is
    at job START, never at submission to a queue (there is none), so the grant TTL cannot expire while waiting.
    A grant taken here and never used (a later refusal, or losing the single-flight race) is released."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3) -- see module
    # docstring's AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=run_index)

    service: IndexingService = request.app.state.indexing
    jobs = request.app.state.jobs
    gate = request.app.state.store_gate
    key = _parse_rebuild_body(await _read_json_body(request))
    grant = None
    started = False
    try:
        existing = _reconnectable_job(jobs, key)
        if existing is not None:
            return _job_response(existing, reconnected=True)
        gate.peek_job()  # cheap, synchronous: a COPY / REPLACE holder refuses before a measurement is spent
        grant = await _admit_index_run(request, service)
        store, embedder, repo, cfg = await _resolve_index_resource(service)
        data_dir = Path(service.data_dir_for(repo, cfg))
        _refuse_if_index_lock_held(data_dir)
        # ---- NO await from here to the end of the try (the single-flight window; enforced by an AST test) ----
        existing = _reconnectable_job(jobs, key)
        if existing is not None:
            return _job_response(existing, reconnected=True)
        record = start_index_job(
            gate,
            jobs,
            run_index,
            _make_job_run(service, store, embedder, repo, cfg, grant, data_dir),
            idempotency_key=key,
            on_not_run=lambda: _on_job_not_run(service, grant),
        )
        started = True
        service.job_status.register_job(record.job_id)
    except CortexUIError:
        raise
    except _index_admission_refused() as exc:
        # The ingest tripwire (NO_GRANT / GRANT_EXPIRED / CAP_MISMATCH / GRANT_NOT_ISSUED) is also a refusal,
        # not an internal failure.
        raise _admission_refusal_error(exc, service) from None
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        if grant is not None and not started:
            try:
                service.release_grant(grant)
            except Exception:  # noqa: BLE001 - a failing lease release must never mask the refusal
                _log.warning("release_grant failed for an unused admission grant", exc_info=True)

    return _job_response(record, reconnected=False)


async def _job_status(request: Request) -> JSONResponse:
    """`GET /api/v1/indexing/job` -- `{"job": record | null, "detail": {...} | null, "last_refusal": {...} | null}`.
    READ_CACHED in the store gate's manifest: it reads in-memory state only (the JobManager record and the status object),
    opens no store, takes no hold, and is answered while a restore swaps the store. `job` is the active rebuild, else the
    most recent one in this process. Gate 0 only (read-class); `authorize()` runs first, so an unauthenticated caller never
    reaches the status object."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_freshness)

    service: IndexingService = request.app.state.indexing
    jobs = request.app.state.jobs
    status = service.job_status
    record = jobs.active_job(INDEX_JOB_KIND)
    if record is None and status.job_id is not None:
        record = jobs.get_job(status.job_id)
    return JSONResponse(
        {
            "job": job_record_to_dict(record) if record is not None else None,
            "detail": status.snapshot() if record is not None else None,
            "last_refusal": status.last_refusal(),
        }
    )


async def _cancel_job(request: Request) -> JSONResponse:
    """`POST /api/v1/indexing/job/cancel` -- cooperative cancel of the active rebuild (mutate-class: Gate 0 + CSRF, bodyless:
    there is exactly one rebuild, so no job id parameter and no cross-job confusion). 202 with the job in state
    `cancel_requested` (the UI shows "cancelling" at once); 404 `resource_not_found` when none is running. The job honours
    it at the next window boundary and ends CANCELLED, never COMPLETED. Opens no store (exempt in the gate's manifest)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=run_index)

    service: IndexingService = request.app.state.indexing
    jobs = request.app.state.jobs
    active = jobs.active_job(INDEX_JOB_KIND)
    if active is None:
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND, detail="no rebuild is running")
    record = jobs.request_cancel(active.job_id)
    service.job_status.set_cancelling()
    return JSONResponse({"job": job_record_to_dict(record)}, status_code=202)


async def _read_json_body(request: Request) -> dict:
    """Duplicated from `retrieval.py`'s/`research.py`'s/`release.py`'s
    identically-named private helper -- see this codebase's established
    per-module self-contained-helper convention (`authz.py`'s own
    docstring). An EMPTY body is tolerated (returns `{}`) since `/dry-run`'s
    own `force` field is optional -- matching this route module's own
    `/rebuild` handler, which never reads a body at all."""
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


def _parse_dry_run_body(body: dict) -> bool:
    """`force` is optional, defaults `False` -- see module docstring's
    TASKS T3.11-T3.14 EXTENSION section for why this (unlike `/rebuild`) is
    genuinely client-controlled."""
    force = body.get("force", False)
    if not isinstance(force, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="force must be a bool")
    return force


async def _dry_run_index(request: Request) -> JSONResponse:
    """`POST /api/v1/indexing/dry-run` -- tasks T3.11-T3.14. See module
    docstring's TASKS T3.11-T3.14 EXTENSION section."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- no CSRF token required.
    await authorize(request, auth=auth, authz=authz, facade_fn=run_index_dry_run)

    body = await _read_json_body(request)
    force = _parse_dry_run_body(body)

    service: IndexingService = request.app.state.indexing
    try:
        store, embedder, repo, cfg = await _resolve_index_resource(service)

        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki AMD10-100 L1/F1):
        # `run_index_dry_run()` calls the same `discover()` filesystem walk that
        # makes `/freshness` take 11-14 s under load, and it used to run HERE, on
        # the event loop. It now runs on the app's slow pool through
        # `offload_blocking` (scan lane: one walk at a time, the freshness
        # ceiling as its bound). It is a READ: identical concurrent dry-runs
        # (same `force`) share one walk; a different `force` is a different key.
        # `/rebuild` is NOT changed by this row -- its long-running-job design
        # (progress, cancellation, no wall-clock timeout) is AMD10-102's.
        def _dry_run():
            return run_index_dry_run(
                IndexRequest(repo_root=repo, cfg=cfg, store=store, embedder=embedder, force=force)
            )

        result = await offload_blocking(
            request,
            LANE_SCAN,
            ("dry-run", force),
            _dry_run,
            what="index dry-run",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


async def _freshness(request: Request) -> JSONResponse:
    """`GET /api/v1/indexing/freshness` -- tasks T3.11-T3.14, extended by
    `ISS-FRESHNESSBLOCKSLOOP-9.13.0-001`. See module docstring's TASKS
    T3.11-T3.14 EXTENSION section for the original wiring, and
    `default_freshness_resource_factory()`'s own docstring for the full
    root cause and fix rationale this extension closes.

    ISS-FRESHNESSBLOCKSLOOP-9.13.0-001 remediation: this route no longer
    resolves the SHARED `IndexingService.resource` `/rebuild`/`/dry-run`
    use (a cold first-ever resolution of that resource constructs a real
    Embedder synchronously, which this route never needed, and which --
    because nothing in that construction path ever yielded control back to
    the event loop -- monopolized the whole single-threaded ASGI server
    for the construction's full duration, starving every other
    concurrently in-flight request). It now uses its OWN independent,
    uncached `service.freshness_resource`, resolved off the event-loop
    thread via `service.freshness_singleflight.run()` (which internally
    calls `loop.run_in_executor()` -- see `SingleFlight.run()`'s own
    docstring), bounded by `asyncio.wait_for(asyncio.shield(...),
    timeout=_FRESHNESS_FAST_TIMEOUT_SECONDS)`, mirroring `cortex_ui.
    service.app._health()`'s / `retrieval.py::_query()`'s already-reviewed
    pattern exactly.
    """
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- no CSRF token required.
    #
    # MEGUMI PLAN-REVIEW BINDING CONDITION 1: this call MUST stay here, on
    # the request-handling coroutine, BEFORE any SingleFlight/executor call
    # below -- it MUST NEVER move inside `_resolve_and_get_freshness()`
    # (which runs on a background executor thread), which would let an
    # unauthenticated caller trigger real resource-construction I/O before
    # Gate 0 ever runs.
    await authorize(request, auth=auth, authz=authz, facade_fn=get_freshness)

    service: IndexingService = request.app.state.indexing

    def _resolve_and_get_freshness() -> dict:
        store, repo, cfg = service.freshness_resource()
        return get_freshness(FreshnessRequest(repo_root=repo, cfg=cfg, store=store)).freshness

    try:
        freshness = await asyncio.wait_for(
            service.freshness_singleflight.run(_FRESHNESS_SINGLEFLIGHT_KEY, _resolve_and_get_freshness),
            timeout=_FRESHNESS_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"freshness check exceeded the {_FRESHNESS_FAST_TIMEOUT_SECONDS}s bounded wait",
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring DEGRADE PATH)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"freshness": freshness})


def indexing_routes() -> "list[Route]":
    """The indexing routes this module contributes to `create_app()`,
    matching `memory.py`'s/`retrieval.py`'s own `*_routes()` ->
    `list[Route]` convention. Three routes as of tasks T3.11-T3.14 (was one
    at tasks T3.4-T3.5); five as of AMD10-102a2 (the rebuild is a background
    job: `GET /indexing/job` and `POST /indexing/job/cancel`)."""
    return [
        Route("/api/v1/indexing/rebuild", _rebuild_index, methods=["POST"]),
        Route("/api/v1/indexing/dry-run", _dry_run_index, methods=["POST"]),
        Route("/api/v1/indexing/freshness", _freshness, methods=["GET"]),
        Route("/api/v1/indexing/job", _job_status, methods=["GET"]),
        Route("/api/v1/indexing/job/cancel", _cancel_job, methods=["POST"]),
    ]
