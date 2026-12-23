"""cortex_ui.service.app -- ASGI application factory + loopback-only bind
guards (task UI-16, v9.13.0 Phase 3 opener).

STACK CONFIRMATION (task UI-16, governing Sec4.1/Sec4.2): the plan's
proposed stack -- Starlette (ASGI web framework) + Uvicorn (ASGI server) +
Pydantic (schema-validated request/response models) -- is CONFIRMED. Full
direct + transitive dependency closure reviewed for OSI-approved licenses
and hash-pinned in `requirements-cortex-ui.txt` (repo root); see that
file's header for the complete license table, the Python-3.9-floor
downgrade rationale for six packages, and the regeneration procedure. No
dependency in the closure required escalating a USER license-conflict
decision (every one is BSD-3-Clause / MIT / PSF-2.0).

This module is a Phase 3 OPENER, not the finished HTTP shell:

- The loopback-only bind guard (`bind_config()` /
  `verify_bound_socket_is_loopback()` / `create_bound_socket()`) is
  pure-stdlib (`socket` + `ipaddress`) and does NOT import Starlette --
  deliberately, so the governing Sec8 bind invariant can be tested on
  every CI lane regardless of whether the optional ASGI-stack
  dependencies (`requirements-cortex-ui.txt`) are installed there yet
  (they are not installed by `.github/workflows/portability-matrix.yml`
  as of this task, matching the pre-existing `requirements-clock.txt`
  precedent of a consumer-facing-but-not-CI-forced requirements file --
  see this task's report for the disclosed scope boundary).
- `create_app()` returns a Starlette app with the `GET /api/v1/health`
  route and ONE registered exception handler (mapping
  `cortex_ui.service.errors.CortexUIError` to a stable-code JSON
  response). No authz, CSRF, security headers, jobs, or event-stream
  wiring -- those remain Phase 3's later tasks (UI-19..UI-23, plan Sec2)
  and Phase 4's business-domain routes.

TASK UI-18 EXTENSION (v9.13.0 Phase 3, `cortex_ui/service/auth.py`):
`create_app()` now also mounts `cortex_ui.service.auth.auth_routes()`
(bootstrap-token exchange, first-run enrollment gate, login, logout,
session status) and constructs one `cortex_ui.service.auth.AuthService`
per app, stored at `app.state.auth`. The `AuthService`'s connection to
`control.db` is LAZY -- `create_app()` builds (but never calls) a closure
that only opens the database the first time an auth route actually needs
it, via `cortex.control.store.connect(repo_root, config)`. This
deliberately preserves this module's own "no Store construction... in this
file" discipline for every OTHER existing test in this file's companion
suite (`tests/cortex_ui/test_app_scaffold.py`): calling `create_app()` with
its defaults and only ever exercising `/api/v1/health` touches no
filesystem path beyond what already existed, exactly as before this task.
`app.state.auth.invalidate_all_sessions` is wired to Starlette's
`on_shutdown` event (governing Sec6.1: "Sessions expire ... at service
shutdown").

TASK AMD10-57 STEP 2 EXTENSION (v9.13.0, `ISS-TESTLIVECONTROLWRITE-9.13.0-
001`): the "touches no filesystem path beyond what already existed" claim
two sentences above remains true for `tests/cortex_ui/test_app_scaffold.py`
specifically (it runs under real pytest with `tests/conftest.py`'s autouse
`DZP_CORTEX_DATA_DIR`-pinning fixture already active), but is no longer
unconditionally true for EVERY caller: `create_app()` now raises
`cortex.errors.AmbientServiceConfigError` at construction time, before
building any of its ~20 default connection/resource factories, for a
caller with no explicit config isolation, no active-pytest isolation
signal, and no `ambient_default_intent=True`. See `create_app()`'s own
docstring, EAGER CONFIG-SUFFICIENCY CHECK section, for the full contract.

TASK UI-20 EXTENSION (v9.13.0 Phase 3, `cortex_ui/service/http_security.py`):
`create_app()` now also accepts `security_policy` and installs `cortex_ui.
service.http_security.HTTPSecurityMiddleware` as the OUTERMOST layer of the
Starlette `middleware=` stack -- the single, non-parallel integration point
for governing Sec8's Host/Origin/Sec-Fetch-Site checks and static security
response headers (CSP, `X-Content-Type-Options`, `Permissions-Policy`,
`Referrer-Policy`, `frame-ancestors`). See that module's own docstring for
the full two-tier (coarse/strict) policy design and its rationale.
`security_policy=None` (this function's default, matching every pre-UI-20
call site in the existing test suites) installs the module's `DEFAULT_
POLICY` -- a deliberately weaker but never-null policy; the REAL, exact
policy is threaded in by `cortex_ui.launcher._build_default_server()` from
the actual bound loopback socket once UI-17's launcher has one.

TASK UI-23 EXTENSION (v9.13.0 Phase 3, `cortex_ui/service/events.py`):
`create_app()` now also mounts `cortex_ui.service.events.event_routes()`
(the authenticated `GET /api/v1/events` SSE stream) and constructs one
`cortex_ui.service.events.EventStreamService` per app, stored at
`app.state.events`. Two new injectable seams, matching the
`control_conn_factory=`/`security_policy=` precedent: `event_source=`
(defaults to `events.NullEventSource()` -- no real business events exist
yet, see that module's docstring) and `event_stream_heartbeat_seconds=`
(defaults to `events.DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS`; tests inject
a much smaller value so they never sleep production-scale intervals). The
route authenticates via `auth.py`'s existing `require_authenticated_session`
-- no parallel auth path -- and closes when that session is no longer live
for ANY reason, including the SAME `on_shutdown` handler this file already
wires for `AuthService.invalidate_all_sessions` above (see `events.py`'s
own docstring for why shutdown needs no separate detection code here).

TASK IMPL-CORTEXUISERVE-9.13.0-001 EXTENSION (v9.13.0, interim dev-mode
frontend serving): `create_app()` now also serves the built Cortex UI SPA
when a bundle directory is found, closing the live 404 a fresh
`cortex-ui --auto` launch previously hit (no `StaticFiles` mount existed
anywhere in `cortex_ui`, and `cortex_ui/service/static/` -- the eventual
UI-50-built shipped path -- does not exist yet). New `static_dir=` seam
(default `None`, meaning "auto-search"), matching the `control_conn_
factory=`/`security_policy=`/`event_source=` injectable-seam precedent
already established in this function: `_resolve_static_dir()` searches, IN
ORDER, `cortex_ui/service/static/` (future shipped path) then
`frontend/cortex-ui/dist/` (maintainer dev fallback, this repo's own
gitignored-but-locally-real Vite build output) for the first candidate that
both exists AND contains an `index.html`; if NEITHER does, behavior is
UNCHANGED (fail-soft, no crash, no half-mounted route). When a bundle IS
found, `_build_spa_routes()` appends exactly ONE new catch-all `Route`
(`/{full_path:path}`, methods `GET`/`HEAD`) to the END of the existing
routes list -- ordered last so it can never shadow an already-registered
`/api/v1/*` route, and its own handler additionally hard-excludes any
`/api/`-prefixed path (independent of the current v1 version string) from
ever reaching SPA-fallback logic, re-raising the byte-identical
`HTTPException(404)` Starlette's router would already have produced for
that path -- so the pre-existing "unmatched API path -> plain-text 404"
contract this file's OWN pre-existing test suite pins is provably
unchanged, not merely assumed unchanged. ONE `starlette.staticfiles.
StaticFiles(html=True)` instance backs BOTH real-asset lookups and the SPA
fallback (an unmatched, non-`/api/` path re-attempts `index.html` through
that SAME instance) -- reusing Starlette's own traversal-safe path
resolution (`StaticFiles.lookup_path`'s `os.path.commonpath` containment
check) for both, per this task's own "use Starlette StaticFiles semantics"
constraint, rather than hand-rolling a second file-path-joining
implementation. `HTTPSecurityMiddleware` (installed as this function's
outermost security-relevant layer, unchanged by this task) already wraps
`send()` for EVERY response the whole ASGI app produces, including these
new static/SPA-fallback responses -- no separate wiring was needed for the
static security response headers to apply to them; `tests/cortex_ui/
test_spa_serving.py` verifies this directly rather than assuming it. No
CSP directive was touched by this task (`SEC-CORTEXUI-9.13.0-013`, the CSP
plan row, remains USER-parked; nothing here required a CSP decision -- the
existing `connect-src 'self'`/`script-src 'self'` policy already permits a
same-origin-served SPA bundle to load and run without modification). See
`tests/cortex_ui/test_spa_serving.py`'s own module docstring for the full
test breakdown (fail-soft, SPA fallback, security, resolution order).

TASK UI-24 EXTENSION (v9.13.0 Phase 3 close, `cortex_ui/service/api/__init__.py`):
`create_app()` now also installs `cortex_ui.service.api.CorrelationIdMiddleware`
as the NEW OUTERMOST layer of the `middleware=` stack -- one layer further out
than `HTTPSecurityMiddleware` -- so governing Sec11.1's "the server returns a
correlation identifier safe for local diagnostics" holds for every response
this service ever sends, including a request `HTTPSecurityMiddleware` rejects
before routing ever runs. See that class's own docstring for the full ordering
rationale (verified directly against the pinned Starlette source, not
assumed). The `/api/v1/health` route path is now built from `api.
API_V1_PREFIX` rather than a hand-typed literal -- the value is unchanged
("/api/v1/health"), only its construction is now wired to the shared
constant. `_PROVISIONAL_STATUS_BY_CODE` is PROMOTED, not replaced: it is now
a plain alias for `cortex_ui.service.api.ERROR_HTTP_STATUS` (`is`, same dict
object) -- the reviewed, canonical status mapping now lives in that shared
module (see its own docstring item 3), and this name is kept, unchanged,
purely so the pre-existing test suite that reads it by this name
(`tests/cortex_ui/test_app_scaffold.py`, `tests/cortex_ui/test_http_security.py`)
needs no changes. The `_cortex_ui_error_handler`'s own JSON body shape is
UNCHANGED by this task -- see `cortex_ui.service.api`'s module docstring item
2 for why the correlation id is delivered as a response header rather than
embedded in that body.

TASK IMPL-CORTEXUIREAD-9.13.0-001 EXTENSION (v9.13.0, Phase 4 read-slice --
the frontend's first REAL data): `/api/v1/health`'s body is no longer the
UI-16 liveness stub -- it is now the REAL `cortex_ui.facade.health.
get_status()` payload (`cortex.health.build_status()`'s dict), matching
`healthTransport.ts`'s own `HealthStatusPayload` parser's long-disclosed
assumption exactly (`db`/`posture` are present in the returned dict,
unfiltered -- the frontend already ignores them by design). Route path/
method are UNCHANGED.

SEC-CORTEXUI-9.13.0-026 REMEDIATION (Megumi Tier-2 finding 1, P2,
CWE-306/A01, same-day follow-up): `/api/v1/health` initially shipped this
rich body BEHIND ZERO AUTHENTICATION -- the route itself was always
unauthenticated (UI-16, by design, as a liveness probe), but that was fine
only while the body was the trivial `{"status": "ok"}`; keeping it
unauthenticated once the body became the full facade payload (absolute DB/
backups_dir paths, corpus/storage telemetry, encryption lock state) was an
inconsistency within this SAME task's own scope -- both sibling routes
(`retrieval.py`, `graph.py`) called `authorize()` as their first statement
from day one. Fixed same-day: `_health()` now calls the identical Gate 0
`authorize()` gate its siblings use, BEFORE `health_status_factory()` is
ever invoked (so an unauthenticated caller triggers neither the Store-
construction I/O nor the directory-discovery walk either -- closing
Megumi's secondary resource-consumption note too). Option chosen (of the
two Megumi's finding offered): wire through `authorize()` alone, WITHOUT a
separate always-unauthenticated liveness alias -- verified, not assumed,
that nothing needs one (`cortex_ui.launcher.wait_for_readiness()`'s own
docstring: "deliberately NOT an HTTP round-trip against `/api/v1/health`";
no pre-auth screen calls `healthTransport.ts`, only `MissionControlScreen.
tsx` does, which mounts post-auth only). See `_health()`'s own docstring
for the full remediation note and `tests/cortex_ui/test_api_health.py`'s
`TestAuthorizationGating` class for the tests proving it.

CACHING DECISION (disclosed judgment call, flagged for Megumi): health does
NOT cache its `Store` across requests (unlike retrieval/graph below) --
`_default_health_status_factory()`'s closure builds a FRESH, `embedder=None`
("model-free", per `brain.py::_store()`'s own docstring -- no model-weight
cost) `Store` on EVERY call. A liveness/status endpoint's whole purpose is
reporting CURRENT state; caching a handle risks describing a since-resolved
lock/corruption as still-broken until a service restart, which is a worse
failure mode for THIS specific route than the modest, connection-only
reconstruction cost -- unlike retrieval/graph, where the cached resource is
an `Embedder` (real model-weight cost), making the cache asymmetrically
worth its own staleness risk there instead.

TWO-TIER DEGRADE MODEL (mirrors `brain.py`'s own CLI `status` command
fast-path precedent, read directly, not re-derived): if `Store` CONSTRUCTION
itself fails (`_default_health_status_factory()`'s closure raises), this
route short-circuits BEFORE ever calling `get_status()`/`build_status()` --
`cortex.errors.CortexKeyUnavailableError` (encryption key unresolvable) maps
to `CORTEX_LOCKED`; any other `cortex.errors.CortexError` maps via the
shared `cortex_ui.service.api.map_cortex_exception_to_error_code()`; any
other exception maps to `INTERNAL_FAILURE` -- ALWAYS the closed-taxonomy
JSON error envelope, never a raw 500. If Store construction SUCCEEDS but
the underlying DB is unreadable for some OTHER reason (corruption, a
stale/wrong key that still resolves to bytes, a genuinely locked SQLite
file), `build_status()`'s OWN internal `try/except` already produces a
COMPLETE, correctly-shaped 200 body with `"ok": false`/`"db_error"`/
`"availability_status": "unavailable"` -- this route does not need to
special-case that path at all; it is real, tested facade behavior this
route merely surfaces unmodified. A hand-rolled MINIMAL JSON shape (mirroring
`brain.py`'s own locked-key CLI fast-path body, which omits `chunks`/`dim`/
`vec_version`/`storage`/`backup_info`/etc.) was considered and REJECTED for
the encryption-locked case specifically: `healthTransport.ts`'s strict
`parseHealthStatusPayload()` would throw `HealthPayloadShapeError` on that
minimal shape (missing required fields), degrading to the generic
`unrecoverable-failure` screen state instead of the purpose-built "Cortex
locked" Seal treatment `missionControlState.ts` already implements for the
real `cortex_locked` ErrorCode -- returning that CODE via the normal error
envelope (not a fabricated 200 body) is what actually reaches the UI
treatment that was built for this exact scenario.

New injectable seam, matching the `control_conn_factory=`/`security_
policy=`/`event_source=`/`static_dir=` precedent: `health_status_factory:
Callable[[], dict] | None = None`. `None` (the default) installs
`_default_health_status_factory(repo_root, config)`; tests inject a fake
(never touching this repo's own real, live `.protocol-state/brain` Cortex
data -- see `tests/cortex_ui/test_api_health.py`'s own module docstring for
why that matters here specifically, beyond the general injectable-seam
convention).

TASK IMPL-CORTEXUIREAD-9.13.0-001 ALSO WIRES two brand-new business routes,
each in its OWN module (matching `auth.py`'s/`events.py`'s own "route
module contributes its own `*_routes()` list" convention) --
`cortex_ui.service.api.retrieval.retrieval_routes()` (`POST /api/v1/
retrieval/query`, wrapping `cortex_ui.facade.retrieval.run_query`) and
`cortex_ui.service.api.graph.graph_routes()` (`POST /api/v1/graph/query`,
wrapping `cortex_ui.facade.graph.entity_query`) -- see each module's own
docstring for its full wire-contract reconciliation against `dailyWorkspace
Transport.ts`'s/`graphTransport.ts`'s own disclosed assumptions. Both are
`read`-class (governing Sec6.3) and are gated by the SAME `cortex_ui.
service.authz.authorize()` this codebase's OWN `authz.py` module docstring
named as "not yet wired... each such route's own job when it lands" --
THIS task is that route. `create_app()` now constructs ONE `cortex_ui.
service.authz.AuthzService` per app, stored at `app.state.authz`, mirroring
`app.state.auth`/`app.state.events`. Both new routes use the SAME lazy-
resolve-and-cache pattern (`cortex_ui.service.api.LazyResolvedResource`) for
their own `Store`/`Embedder` construction -- see each module's own
docstring for why THEIR resource (an `Embedder`, real model-weight cost) is
worth caching where health's is not.

Governing contract: docs/superpowers/specs/2026-08-03-cortex-browser-
control-plane-v9-12-design.md Sec1 (stack proposal), Sec4.1 ("Selected
architecture" -- "The service binds to 127.0.0.1 and, where supported,
::1 only, on an operating-system-assigned ephemeral port"), Sec4.2
(dependency policy), Sec5.1 ("HTTP shell" component boundary), Sec8
("Browser security model" -- "Bind only literal loopback addresses and
verify the resulting socket address." / Host/Origin/Sec-Fetch-Site/CSP/
Permissions-Policy/Referrer-Policy bullets, UI-20 / "Authenticate the event
stream and close it when the session expires.", UI-23), Sec11.1 ("API
contract and data flow" -- base path, correlation identifiers, error
taxonomy wiring, UI-24).
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import stat as _stat_mod
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final

from starlette.applications import Starlette
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from cortex import paths as _paths  # ISS-TESTLIVECONTROLWRITE-9.13.0-001 -- has_isolation_signal() only, no I/O at import time
from cortex import posture as _posture  # ISS-LANECOLDSTART-9.13.0-001 -- background posture-cache warm-up
from cortex.errors import AmbientServiceConfigError  # ISS-TESTLIVECONTROLWRITE-9.13.0-001
from cortex_ui.service.api import (
    API_V1_PREFIX,
    ERROR_HTTP_STATUS,
    CorrelationIdMiddleware,
    FirstRequestSignalMiddleware,
    LazyResolvedResource,
    SHARED_EMBEDDER_BUILD_BACKOFF_SECONDS,  # ISS-INDEXADMISSION-9.13.0-001 (AMD10-122)
    default_shared_embedder_factory,  # ISS-SHAREDEMBEDDER-9.13.0-001 (AMD10-118)
    bind_index_activity_probe,  # AMD10-102a2: "database is locked while indexing" is transient, not an outage
    map_cortex_exception_to_error_code,
    store_only_dim,  # SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149)
    unbind_index_activity_probe,
)
from cortex_ui.service.index_job import IndexJobStatus, make_index_job_shutdown_handler  # AMD10-102a2
from cortex_ui.facade.health import get_status
from cortex_ui.service.singleflight import (  # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002; ServiceExecutors: AMD10-116; BlockingOffload: AMD10-115
    BLOCKING_LANES_TOTAL_LIMIT,
    BlockingOffload,
    ServiceExecutors,
    SingleFlight,
)
from cortex_ui.service.api.backup import (  # tasks T3.6-T3.9
    BackupService,
    default_backup_resource_factory,
    default_backup_status_checker,
    backup_routes,
)
from cortex_ui.service.api.cache import cache_routes  # tasks T3.11-T3.14 -- see routes= below
from cortex_ui.service.api.diagnostics import (  # tasks T3.11-T3.14
    DiagnosticsService,
    default_diagnostics_data_dir_factory,
    diagnostics_routes,
)
from cortex_ui.service.api.encryption import (  # tasks T3.6-T3.9
    EncryptionService,
    default_encryption_resource_factory,
    encryption_routes,
)
from cortex_ui.service.api.graph import (
    GRAPH_SINGLEFLIGHT_LIMIT,
    GraphQueryService,
    default_graph_store_factory,
    graph_routes,
)
from cortex_ui.service.api.indexing import (  # tasks T3.4-T3.5, extended T3.11-T3.14, ISS-FRESHNESSBLOCKSLOOP-9.13.0-001
    FRESHNESS_SINGLEFLIGHT_LIMIT,
    INDEX_RESOURCE_SINGLEFLIGHT_LIMIT,  # AMD10-100
    IndexingService,
    default_freshness_resource_factory,
    default_indexing_resource_factory,
    indexing_routes,
)
from cortex_ui.service.api.memory import (  # task T2.4, AMD10-100
    REMEMBER_SINGLEFLIGHT_LIMIT,
    MemoryService,
    default_memory_resource_factory,
    memory_routes,
)
from cortex_ui.service.api.notifications import (  # task T2.11
    NotificationService,
    default_notification_conn_factory,
    notification_routes,
)
from cortex_ui.service.api.portability import (  # task T3.15
    PortabilityService,
    default_portability_resource_factory,
    portability_routes,
)
from cortex_ui.service.api.profile import (  # task T3.21
    ProfileService,
    default_profile_conn_factory,
    profile_routes,
)
from cortex_ui.service.api.recovery import (  # tasks T3.6-T3.9
    RecoveryService,
    default_recovery_resource_factory,
    recovery_routes,
)
from cortex_ui.service.api.release import release_routes  # tasks T3.4-T3.5 -- see routes= below
from cortex_ui.service.api.research import research_routes  # task T2.5 -- see routes= below
from cortex_ui.service.api.reset import (  # tasks T3.6-T3.9
    ResetService,
    default_reset_resource_factory,
    reset_routes,
)
from cortex_ui.service.api.forget import (  # AMD14-2 -- see routes= below
    FORGET_SINGLEFLIGHT_LIMIT,  # SEC-FORGETSINGLEFLT-9.13.0-P2-001, AMD10-36
    ForgetService,
    default_forget_resource_factory,
    forget_routes,
)
from cortex_ui.service.api.retrieval import (
    RESEARCH_READ_SINGLEFLIGHT_LIMIT,  # AMD10-100
    RETRIEVAL_SINGLEFLIGHT_LIMIT,
    STORE_RESOLUTION_SINGLEFLIGHT_LIMIT,  # AMD10-100
    RetrievalService,
    default_retrieval_resource_factory,
    default_store_only_resource_factory,  # AMD10-116 (F4)
    retrieval_routes,
)
from cortex_ui.service.api.session_digest import SessionDigestService, session_digest_routes  # task T10.1
from cortex_ui.service.api.siem_dashboard import siem_dashboard_routes  # task T3.28 (UI-81), reconciler merge G-R
from cortex_ui.service.api.siem_export_connector import (  # task T3.28 (UI-84), reconciler merge G-R
    SiemExportConnectorService,
    default_siem_export_connector_resource_factory,
    siem_export_connector_routes,
)
from cortex_ui.service.api.storage import (  # tasks T3.11-T3.14
    STORAGE_SINGLEFLIGHT_LIMIT,  # AMD10-100
    StorageService,
    default_storage_resource_factory,
    storage_routes,
)
from cortex_ui.service.api.themes import (  # P3 wave P3-I dispatch group I-B, task T3.27 -- closes IMPL-005
    ThemeService,
    default_theme_brain_conn_factory,
    default_theme_conn_factory,
    theme_routes,
)
from cortex_ui.session_limits import resolve_session_limits
from cortex_ui.service.auth import SESSION_COOKIE_NAME, AuthService, auth_routes, session_cookie_name_for
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.events import (
    DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS,
    EventSource,
    EventStreamService,
    NotificationGateway,
    NullEventSource,
    event_routes,
)
from cortex_ui.service.http_security import HTTPSecurityMiddleware, SecurityPolicy
from cortex_ui.service.jobs import JobManager
from cortex_ui.service.store_gate import StoreGate, StoreGateMiddleware  # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-001)
from cortex_ui.service import service_lock as _svc_lock  # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-007)
from cortex_ui.service.service_lock import NO_SERVICE_LOCK  # noqa: F401  (re-exported opt-out sentinel)

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

__all__ = [
    "ALLOWED_LOOPBACK_HOSTS",
    "NonLoopbackBindError",
    "BindConfig",
    "bind_config",
    "verify_bound_socket_is_loopback",
    "create_bound_socket",
    "create_app",
]

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Loopback-only bind guard (governing Sec8: "Bind only literal loopback
# addresses and verify the resulting socket address.")
#
# Pure stdlib (`socket` + `ipaddress`) -- no Starlette/Uvicorn/Pydantic
# import anywhere in this section, so it is exercisable without the
# optional ASGI-stack dependencies installed (see module docstring).
# ---------------------------------------------------------------------------

# Governing Sec4.1's exact two literal addresses -- not "any loopback
# address" (127.0.0.2, ::ffff:127.0.0.1, etc. are all technically loopback
# per RFC but are refused here as a deliberately narrower allowlist than
# `ipaddress`'s own `is_loopback` predicate; see `bind_config()`).
ALLOWED_LOOPBACK_HOSTS: Final[frozenset] = frozenset({"127.0.0.1", "::1"})


class NonLoopbackBindError(ValueError):
    """Raised STRUCTURALLY (never merely logged/warned) whenever a bind
    configuration or an already-bound socket resolves to anything other
    than a literal loopback address in `ALLOWED_LOOPBACK_HOSTS`.

    Deliberately NOT a `cortex_ui.service.errors.CortexUIError`: the
    stable Sec11.2 taxonomy models request/response failures on an
    ALREADY-RUNNING, already-bound service; a bind refusal happens at
    process-configuration time, before any HTTP request could ever be
    served, and is closer in kind to a fatal startup/configuration error
    than a browser-facing API error. Keeping it a distinct, narrowly-typed
    `ValueError` subclass still satisfies "typed error, never a warning"
    without stretching the closed 20-code taxonomy to cover a case Sec11.2
    was never written to describe.
    """


@dataclass(frozen=True)
class BindConfig:
    """A validated loopback-only bind target. `port=0` (the default)
    requests an OS-assigned ephemeral port, per governing Sec4.1."""

    host: str
    port: int = 0


def bind_config(host: str = "127.0.0.1", port: int = 0) -> BindConfig:
    """Build a validated, loopback-only bind configuration.

    Refuses -- structurally, via `NonLoopbackBindError`, never merely a
    warning -- any host that is not one of the governing spec's two exact
    literal addresses. This deliberately rejects hostnames such as
    `"localhost"` too: governing Sec8 says "literal loopback addresses",
    and trusting a name to resolve correctly (via `/etc/hosts`, `nsswitch`,
    or a DNS override) is exactly the class of "config/resolution
    surprise" this function and `verify_bound_socket_is_loopback()`
    together exist to close out (Sec8's two-part requirement: bind only
    literal addresses AND verify the resulting socket address).
    """
    try:
        addr = ipaddress.ip_address(host)
    except ValueError as exc:
        raise NonLoopbackBindError(
            f"bind host {host!r} is not a literal IP address -- only "
            f"{sorted(ALLOWED_LOOPBACK_HOSTS)} are accepted (governing "
            "Sec8: \"Bind only literal loopback addresses\")"
        ) from exc

    if host not in ALLOWED_LOOPBACK_HOSTS:
        # Covers two distinct refusal cases with one message: a
        # non-loopback literal (e.g. "0.0.0.0", "192.168.1.5") AND a
        # technically-loopback-but-not-one-of-the-two-named literals
        # (e.g. "127.0.0.2", "::ffff:127.0.0.1") -- governing Sec4.1 names
        # exactly two accepted addresses, not "anything is_loopback".
        loopback_note = " (is_loopback, but not one of the two named)" if addr.is_loopback else ""
        raise NonLoopbackBindError(
            f"bind host {host!r} is not one of the governing spec's two "
            f"accepted literal loopback addresses {sorted(ALLOWED_LOOPBACK_HOSTS)}"
            f"{loopback_note} (governing Sec4.1/Sec8)"
        )

    if not (0 <= port <= 65535):
        raise NonLoopbackBindError(
            f"bind port {port} is out of the valid range 0-65535 "
            "(0 requests an OS-assigned ephemeral port, governing Sec4.1)"
        )

    return BindConfig(host=host, port=port)


def verify_bound_socket_is_loopback(sock: socket.socket) -> None:
    """Governing Sec8's second half: after a real bind, verify the
    RESULTING socket address -- not merely the requested configuration.

    This is deliberately a SEPARATE check from `bind_config()`'s pre-bind
    validation: it defends against the OS, a broken interception layer, or
    an unexpected resolution/binding surprise handing back a socket whose
    actual address differs from what was requested, closing the exact gap
    governing Sec8 names ("verify the resulting socket address").
    """
    sockname = sock.getsockname()
    ip_str = sockname[0]
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise NonLoopbackBindError(
            f"bound socket's resulting address {ip_str!r} is not a "
            "parseable IP address -- refusing to serve (governing Sec8)"
        ) from exc
    if not addr.is_loopback:
        raise NonLoopbackBindError(
            f"bound socket resolved to a non-loopback address {ip_str!r} "
            "-- refusing to serve (governing Sec8 resulting-socket-address "
            "verification)"
        )


def create_bound_socket(config: BindConfig) -> socket.socket:
    """Create, bind, and verify a real loopback-only listening socket in
    one flow -- governing Sec8 states "bind only literal loopback
    addresses and verify the resulting socket address" as a single
    requirement, and this function is that requirement's single entry
    point. The caller (task UI-17's launcher) owns `listen()` and handing
    the verified socket to the ASGI server.

    On ANY failure (bind error, or a post-bind verification failure) the
    socket is closed before the exception propagates -- never leaked.
    """
    family = socket.AF_INET6 if ":" in config.host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        # ISS-UIPORTSHARE-9.13.1-P1-001: on Windows `SO_REUSEADDR` lets a second process bind a port that is already
        # being served, and requests then reach either one. `SO_EXCLUSIVEADDRUSE` refuses that, also against an older
        # release that still sets `SO_REUSEADDR`. Elsewhere `SO_REUSEADDR` only allows a prompt restart.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        sock.setsockopt(socket.SOL_SOCKET, exclusive if exclusive is not None else socket.SO_REUSEADDR, 1)
        sock.bind((config.host, config.port))
        verify_bound_socket_is_loopback(sock)
    except Exception:
        sock.close()
        raise
    return sock


# ---------------------------------------------------------------------------
# A7.1 (BUG-CORTEXUIHEALTH-9.13.0-001, plan Amendment 7 F1/F2/F3): permanent,
# default-off local diagnostic lever for `_health()`'s own `except Exception`
# block below. Its ABSENCE was itself a disclosed OWASP A09:2021 (Security
# Logging and Monitoring Failures) gap (Megumi's T7.4 review, finding P2-3) --
# every prior `internal_failure` 500 from this route left zero local signal
# naming the actual exception. This closes that gap PERMANENTLY (not a
# temporary debug patch to be reverted once this task's own bug closes) --
# see the Cortex UI guide's troubleshooting note for the operator-facing
# documentation.
# ---------------------------------------------------------------------------

DZP_CORTEX_UI_DIAG_LOG_ENV_VAR: Final[str] = "DZP_CORTEX_UI_DIAG_LOG"
_DIAG_LOG_MAX_CHARS: Final[int] = 200

# Never-log list (plan-review F1): these patterns, if present anywhere in a
# raised exception's own str(), are redacted BEFORE truncation -- truncation
# alone does not guarantee exclusion (a secret occurring in the first 200
# characters would be truncated IN, not out). Deliberately conservative
# (key=value / key: value / key "value" shapes, case-insensitive) rather than
# an exact-value allowlist, since the exact shape of a future exception
# message is not predictable. A local filesystem path or OS username
# incidentally appearing in a message is NOT redacted -- disclosed, accepted
# residual of a local-only, never-transmitted, stderr-only channel (plan
# Amendment 7 §17.3 A7.1 row).
_DIAG_NEVER_LOG_PATTERNS: "Final[tuple[re.Pattern[str], ...]]" = (
    re.compile(re.escape(SESSION_COOKIE_NAME) + r"(?:_\d+)?[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
    re.compile(r"session[_-]?(?:id|cookie)[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
    re.compile(r"csrf[_-]?token[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
    re.compile(r"password[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
    re.compile(r"passphrase[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
    re.compile(r"pepper[=:]\s*['\"]?[^\s'\";,]+", re.IGNORECASE),
)


def _diag_redact(message: str) -> str:
    """Applies `_DIAG_NEVER_LOG_PATTERNS` to `message`, replacing each match
    with the literal `<redacted>` -- see that tuple's own docstring comment
    for the full never-log rationale."""
    for pattern in _DIAG_NEVER_LOG_PATTERNS:
        message = pattern.sub("<redacted>", message)
    return message


def _diag_log_health_exception(exc: BaseException) -> None:
    """Permanent, default-off local diagnostic capture for `_health()`'s own
    `except Exception` block (A7.1, `BUG-CORTEXUIHEALTH-9.13.0-001`).

    Gated on `DZP_CORTEX_UI_DIAG_LOG` (presence-only check -- any truthy
    string enables it): OFF by default, so this function is a no-op unless
    an operator has explicitly opted in for troubleshooting.

    When enabled, writes exactly ONE line -- `type(exc).__name__` plus
    `str(exc)` (never-log-redacted, THEN truncated to `_DIAG_LOG_MAX_CHARS`
    (200) characters) -- to **STDERR ONLY**. Deliberately NEVER a file
    resolved through `cortex.paths.data_dir()`: `data_dir()` is the exact
    subsystem `A6.1` is concurrently hardening, and writing this diagnostic
    through it would create a diagnosis-depends-on-the-subsystem-under-
    diagnosis hazard (if the real fault lives inside `data_dir()`/
    `resolve_install_segment()` itself, routing the diagnostic write through
    that same function could recurse into the very failure it exists to
    capture, or silently mask it). A future file-based lever, if ever
    wanted, must resolve its own path independently of `data_dir()` -- e.g.
    `cortex_ui.launcher`'s own `repo_root / ".protocol-state" / "logs"`
    convention (`launcher.py`'s own already-shipped stderr precedent at its
    `[cortex-ui] REFUSED: ...` line).

    NEVER touches the HTTP response body (Sec11.2 is unaffected by this
    function's existence -- `_health()`'s own mapped `CortexUIError` is
    raised exactly as before, unconditionally, whether or not this lever is
    on; this function's own return value is always `None` and it never
    raises).

    Permanent by design (plan Amendment 7 F3): this is NOT a temporary debug
    patch to be reverted once `BUG-CORTEXUIHEALTH-9.13.0-001` closes -- its
    prior absence was itself the disclosed OWASP A09:2021 gap named above.
    """
    if not os.environ.get(DZP_CORTEX_UI_DIAG_LOG_ENV_VAR):
        return
    message = _diag_redact(str(exc))[:_DIAG_LOG_MAX_CHARS]
    print(f"[cortex-ui][diag] {type(exc).__name__}: {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# ASGI application factory (Phase 3 opener -- health endpoint only)
# ---------------------------------------------------------------------------

def _default_health_status_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], dict]":
    """Builds the lazy, per-call closure `_health()` uses to obtain the
    REAL status dict (task IMPL-CORTEXUIREAD-9.13.0-001) -- see module
    docstring's own extension note for the full CACHING DECISION and
    TWO-TIER DEGRADE MODEL rationale.

    Constructs a FRESH, `embedder=None` ("model-free", per `brain.py::
    _store()`'s own docstring) `Store` on EVERY call -- deliberately NOT
    cached (contrast `cortex_ui.service.api.retrieval`'s/`.graph`'s own
    `LazyResolvedResource`-cached resources). `cortex`/`brain` are imported
    INSIDE this closure, never at this module's import time -- matching
    `_default_control_conn_factory()`'s own lazy-import discipline exactly,
    so simply calling `create_app()` never touches the real Cortex brain
    filesystem; only an actual `/api/v1/health` request does.

    BUG-CORTEXUIHEALTH-9.13.0-001 (A7.1) fix: a caller-supplied `config` is
    NOT guaranteed to be a complete Cortex-schema dict. The REAL launcher
    (`cortex_ui.launcher._build_default_server()`, fed by `dzp.py`'s
    `_load_protocol_config()`) threads THIS repo's own top-level
    `protocol.config.yaml` (versioning/safety/self_identification/
    cortex_ui.port/etc. -- an entirely different schema, added by task
    `IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001` so `cortex_ui.port` could be
    read) through `create_app(config=...)` on EVERY real invocation. Before
    this fix, `cfg = config if config is not None else _cfgmod.load(repo)`
    took that dict VERBATIM whenever it was not `None` -- since
    `protocol.config.yaml` has none of Cortex's own schema keys (no
    "model", no "encryption", etc.), `cortex.health.build_status()`'s
    `cfg["model"]` (a direct subscript, not `.get()`) raised a raw
    `KeyError` for EVERY freshly-enrolled owner on a fresh install, BEFORE
    that function's own try/except degrade-model block (which only wraps
    the Store I/O calls, not this dict-construction line) was ever reached
    -- confirmed via a real, live, out-of-process `python dzp.py cortex-ui`
    repro using the A7.1 diagnostic lever (captured line:
    `[cortex-ui][diag] KeyError: 'model'`).

    Fix: when `config` is given, it is now deep-merged ONTO
    `cortex.config.DEFAULT_CONFIG` as a floor -- the EXACT same
    floor-then-overlay pattern `cortex.config.load()` itself already uses
    for a `brain.config.yaml` overlay (`cfg = dict(DEFAULT_CONFIG); cfg =
    _deep_merge(cfg, loaded)`) -- so every required Cortex key is always
    present, while every existing caller's own explicit override (e.g.
    this module's own test suite's `config={"model": "fake-model", ...}`)
    still wins verbatim over the floor's default (behavior-preserving: the
    floor's own default values are, by construction, identical to the
    inline `.get(key, default)` fallbacks `cortex.health`/`cortex.store`
    already use for every key this closure's callers have ever set).

    DISCLOSED FOLLOW-UP (not this task's scope -- outside A7.1's own
    landing zone): `cortex_ui.service.api.retrieval`/`.graph`/`.memory`/etc.
    each have their OWN `default_*_resource_factory()` with the identical
    pre-fix `cfg = config if config is not None else _cfgmod.load(repo)`
    shape, and therefore the SAME latent exposure to the launcher's
    `protocol.config.yaml` pass-through -- health surfaced first only
    because it polls unconditionally at t=0 on every screen; the others
    require an actual query against real content, which a freshly-enrolled
    owner with zero content never triggers. Recommend a follow-up audit of
    every sibling factory once this task's file-collision constraints
    (`launcher.py`, owned by A5.4/A5.5/A6.3) clear.
    """

    def _build() -> dict:
        import brain as _cli  # DISCLOSED IMPORT -- see cortex_ui.service.api.retrieval's module docstring
        from cortex import config as _cfgmod
        from cortex_ui.facade.health import StatusRequest

        repo = Path(repo_root)
        if config is None:
            cfg = _cfgmod.load(repo)
        else:
            cfg = _cfgmod._deep_merge(dict(_cfgmod.DEFAULT_CONFIG), config)
        # SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149): a store-only Store takes the MODEL's vector dimension
        # (`store_only_dim`), never the config default, so it cannot create the vector table at the wrong width.
        store = _cli._store(repo, cfg, None, allow_unsafe=False, dim=store_only_dim(cfg))
        return get_status(StatusRequest(repo=repo, cfg=cfg, store=store)).status

    return _build


# ---------------------------------------------------------------------------
# ISS-CORTEXINDEXBLOCKSUI-9.13.0-001 / ISS-CORTEXSTARTUPSTATE-9.13.0-001
# (backend half) -- non-blocking health path + startup/ingesting phase
# signal.
#
# MEASURED ROOT CAUSE (see this task's own implementation record,
# `.protocol-state/pending-appends/2026-09-08-yuuji-CORTEXSTARTUPSTATE-2-
# implementation.md`, section A): `status_factory()` was called
# SYNCHRONOUSLY, directly on this coroutine, i.e. on the single asyncio
# event-loop thread. `cortex.store.Store.connect()` opens a FRESH sqlite3
# (or, when encrypted, sqlcipher3) connection per call with a 10s
# `busy_timeout` (`store.py:227,231`; `crypto.py:366,377` for the encrypted
# path) -- when another process (the indexer) holds a write lock, EVERY
# blocking call inside `build_status()` (`store.count()`, `vec_version()`,
# `get_meta()`, each opening its own connection) can independently block
# for up to that 10s ceiling before `build_status()`'s own internal
# `except Exception` degrade-path is even reached. Because this blocking
# happened directly on the event loop, it froze EVERY concurrent request
# this service was serving -- not just `/api/v1/health` -- for the
# duration, which matches the measured symptom (`curl --max-time 5`
# returning `000` on BOTH `/` and `/api/v1/health` for the whole ~8-minute
# supervised index run).
#
# FIX: `status_factory()` now runs in the loop's default thread-pool
# executor (`loop.run_in_executor`), so a blocking SQLite call never stalls
# the event loop -- every OTHER request keeps flowing while one health
# call is stuck waiting on a lock. The awaiting coroutine additionally
# bounds its OWN wait with `asyncio.wait_for(..., timeout=
# _HEALTH_FAST_TIMEOUT_SECONDS)`, `asyncio.shield()`-ing the inner future
# so a timeout here does not cancel the in-flight call -- it keeps running
# to completion in the background (its result is simply not awaited
# further by this particular request; see `cortex_ui.service.singleflight.
# SingleFlight`'s own done-callback -- SEC-CORTEXFLAPPING-9.13.0-P2-001
# remediation below moved this call onto that shared primitive, which now
# owns this retrieve-and-discard responsibility -- for why an abandoned
# call's eventual exception, if any, is deliberately retrieved-and-discarded
# rather than left to log an
# "exception was never retrieved" warning at GC time).
#
# `_HEALTH_FAST_TIMEOUT_SECONDS` is ASSERTED, not measured against the
# live encrypted brain (this task is expressly forbidden from touching the
# live brain) -- the same disclosed-not-measured posture Megumi's Finding 3
# (`.protocol-state/pending-appends/2026-09-08-megumi-ISS-CORTEXINDEXSTAMP-
# review.md`) used for `_INTERNAL_STATUS_TIMEOUT_SECONDS`.
#
# CORRECTED DURING THIS TASK'S OWN TDD PASS (stated here rather than
# silently fixed, matching CLAUDE.md's own governing-rule precedent for
# correcting a wrong claim in the open): a first draft of this constant
# used 3.0s, reasoned from `store.count()`/`vec_version()`/`get_meta()`
# alone (each a small, indexed lookup, measured under 100ms with no
# contention by this task's own `tests/brain/
# test_cortex_health_startup_signal.py::TestSynchronousBlockingReproduction`).
# Running this task's OWN existing-suite regression pass
# (`tests/cortex_ui/test_api_health.py`) surfaced a DIFFERENT, real,
# measured latency source in the SAME call chain: `cortex.health.
# build_status()` also calls `cortex.posture.posture_advisory()`
# (`health.py`'s own `_posture_advisory` import), which on Windows shells
# out to `manage-bde.exe -status C:` (`posture.py::_disk_encryption_status`,
# its own internal `timeout=8`) on EVERY call, with no caching. Measured
# directly on this task's own machine (`get_status()` called twice in a
# row, a fake in-memory Store, zero SQLite I/O involved at all): 5.41s then
# 5.23s -- entirely attributable to this one subprocess call, confirmed by
# isolating each `build_status()` sub-call's own timing
# (`build_storage_status`/`get_backup_info`/`compute_availability_status`
# all measured at 0.000s; `posture_advisory` alone measured at 5.14s). This
# is a REAL, pre-existing characteristic of `build_status()` on Windows,
# entirely independent of any SQLite lock contention -- and it means a
# perfectly HEALTHY `/api/v1/health` call already carries several seconds
# of synchronous subprocess latency before this task's fix was ever
# written (compounding, not caused by, the SQLite-blocking defect this
# task addresses). 3.0s would have misclassified this legitimate case as
# "ingesting" on every single healthy Windows call -- confirmed the hard
# way, not by review: `tests/cortex_ui/test_api_health.py`'s own
# PRE-EXISTING, real-default-factory tests started failing (`ok=False`
# where they had asserted `ok=True`) against a 3.0s bound. 10.0s is
# reasoned from the darwin/linux paths' own 5s subprocess timeouts and the
# Windows path's own explicit `timeout=8` in `_disk_encryption_status`
# (`posture.py`) -- comfortably above the worst case any of those three
# probes can legitimately take, while still bounded (never the open-ended
# hang this task exists to close). NOT claimed as measured against the
# real ~557MB encrypted brain (still forbidden this task); recommended
# follow-up, disclosed rather than silently left: `posture_advisory()`'s
# `manage-bde` probe should be cached/throttled (it answers the same
# question, a whole-disk encryption state that changes on the order of
# "never during a session," on every single poll) -- that is a change to
# `.protocol-state/brain/cortex/posture.py`, out of this task's explicit
# file scope, filed as a candidate finding for Gojo/Megumi rather than
# made here.
#
# STATUS CORRECTION (AMD10-95, disclosed rather than silently fixed, per
# CLAUDE.md's own "correct a wrong claim in the open" precedent): the
# follow-up named immediately above HAS landed since this paragraph was
# written -- `.protocol-state/brain/cortex/posture.py`'s `_disk_encryption_
# status()` now carries a 300s-TTL process-global cache
# (`ISS-CORTEXFLAPPING-9.13.0-001`). That cache only helps the SECOND-and-
# later call in a process's lifetime, though: it starts EMPTY every time a
# fresh service process starts, so the FIRST `/api/v1/health` call after
# every service start still paid the full ~5.1-5.4s uncached probe cost
# itself -- measured to race `tests/e2e/specs/cortex-ui/reflow.spec.ts`'s
# own `navigateToScreen()` against its 15s budget immediately after
# service start (`ISS-LANECOLDSTART-9.13.0-001`/
# `ISS-REFLOWLOADTIMING-9.13.0-001`). `_warm_disk_encryption_posture_
# cache()` below closes THAT remaining half.
_HEALTH_FAST_TIMEOUT_SECONDS: Final[float] = 10.0

# ---------------------------------------------------------------------------
# ISS-LANECOLDSTART-9.13.0-001 remediation: runs `posture.py`'s own
# `_disk_encryption_status()` probe ONCE, on a background daemon thread, the
# moment this app's ASGI `startup` event fires -- so by the time any real
# request (health or otherwise) reaches this process, the 300s-TTL cache
# that function already maintains (see the STATUS CORRECTION comment
# immediately above) is warm, and the FIRST real `/api/v1/health` call no
# longer pays the ~5.1-5.4s cost itself.
#
# Non-blocking by construction: `_warm_posture_cache_on_startup()` below
# spawns the thread and returns immediately -- it does NOT await the
# probe. This does NOT meaningfully delay `cortex_ui.launcher.
# wait_for_readiness()`'s own "server started" signal -- CORRECTED
# (AMD10-95 remediation round 1, SEC-POSTUREWARM-9.13.0-P3-001): that poll
# watches `uvicorn.Server.started`, which IS gated on the ASGI `lifespan`
# `startup` phase completing (i.e. every registered `on_startup` handler,
# this one included, having already returned) -- it is not "entirely
# unrelated" to Starlette's own `startup` event handlers, as this comment
# previously claimed. The practical conclusion is still correct for the
# reason actually named above: the handler itself returns almost
# immediately (it starts a thread and does not await it), so its own
# contribution to that gated wait is negligible, not zero-because-
# unrelated.
#
# Fail-soft, matching the probe it wraps: `_disk_encryption_status()`
# itself already never raises (its own `try`/`except Exception: return
# "unknown"`, `posture.py`) -- the `try`/`except` below is defensive-only,
# in case a FUTURE change to that contract is ever introduced, so a broken
# warm-up can never crash app startup or leave a dangling
# "exception was never retrieved" warning at interpreter exit (matching
# this module's own established `_diag_log_health_exception()` fail-soft
# discipline elsewhere in this file).
#
# What this does NOT change: once warm (from this warm-up OR from an
# ordinary request, whichever reaches the probe first -- the cache is a
# single process-global slot, indifferent to which caller populated it),
# `/api/v1/health`'s OWN response shape/values are completely unaffected;
# this only changes WHEN the ~5s cost is paid, never WHAT is returned.
def _warm_disk_encryption_posture_cache() -> None:
    def _run() -> None:
        try:
            _posture._disk_encryption_status()
        except Exception:
            _log.warning(
                "background disk-encryption posture-cache warm-up failed "
                "(fail-soft: /api/v1/health is unaffected, the next real "
                "call simply re-pays the probe cost itself)",
                exc_info=True,
            )

    threading.Thread(target=_run, name="cortex-ui-posture-warmup", daemon=True).start()


# ISS-HEALTHLATENCY-9.13.0-001 (AMD10-149): the cache the warm-up fills is a 300 s TTL cache, so once per window
# the next `/api/v1/health` paid the whole ~5 s probe INLINE -- the warm-up only ever covered the FIRST window
# (a service up for more than five minutes is the normal case). `_PostureKeepWarm` re-probes on a daemon thread a
# little before the window would turn over (`cortex.posture.refresh_disk_encryption_cache`, which joins a probe
# already in flight and writes the cache), so a routine health read is answered from the cache every time.
# It is opt-in per app (`keep_posture_warm_on_startup`, default: the one real server only), so a test app never
# owns a timer thread that could probe the real OS in the middle of an unrelated test; it ends at shutdown.
# 240 s = 0.8 x the 300 s TTL, a judgment value; a test pins that it stays inside the TTL.
_POSTURE_KEEPWARM_INTERVAL_SECONDS: Final[float] = 240.0


class _PostureKeepWarm:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="cortex-ui-posture-keepwarm", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(_POSTURE_KEEPWARM_INTERVAL_SECONDS):
            try:
                _posture.refresh_disk_encryption_cache()
            except Exception:  # noqa: BLE001 - fail-soft: the next routine read simply pays the probe itself
                _log.warning("background disk-encryption posture refresh failed", exc_info=True)

    def stop(self) -> None:
        self._stop.set()


def _warm_posture_cache_on_startup() -> None:
    """Starlette `startup` event handler -- see `_warm_disk_encryption_
    posture_cache()`'s own docstring/comment above for the full rationale.
    A plain (non-async) handler, matching this module's own
    `add_event_handler` convention for `auth_service.invalidate_all_
    sessions`/`events_service.replay_buffers.clear_all` below (`Router.
    startup()`, Starlette's own `routing.py`, calls a non-async handler
    synchronously and awaits an async one -- this one is intentionally
    synchronous because the ONLY thing it does is start a thread and
    return; there is nothing in it to `await`).
    """
    _warm_disk_encryption_posture_cache()


# ---------------------------------------------------------------------------
# SEC-CORTEXFLAPPING-9.13.0-P2-001 remediation (ISS-HYBRIDRECALL-9.13.0-001
# dispatch, Megumi finding, 2026-09-09): single-flight coalescing via the new
# shared `cortex_ui.service.singleflight.SingleFlight` primitive -- see that
# module's own docstring for the full design. `_health()` below uses ONE
# constant key (`_HEALTH_SINGLEFLIGHT_KEY`) for every call, since a health
# probe carries no per-request parameters that could make two concurrent
# probes legitimately distinct -- every concurrent `/api/v1/health` request
# is, by definition, asking the identical question, so all of them coalesce
# onto ONE `status_factory()` executor call rather than each opening its own
# SQLite connection during writer-lock contention (the exact burst scenario
# this finding named).
#
# `_HEALTH_SINGLEFLIGHT_LIMIT = 1` is a disclosed judgment call, not a
# load-measured one: because every call always uses the SAME key, no second,
# genuinely-DISTINCT key can ever exist for this site, so a limit above 1
# would never actually bind anything in practice. 1 is kept anyway (rather
# than, say, special-casing "no limit" for a single-key site) so this call
# site's wiring matches `retrieval.py`'s/`graph.py`'s own identical
# `SingleFlight(limit=...)` construction shape exactly -- one less special
# case to reason about, at zero behavioral cost given the fixed key.
_HEALTH_SINGLEFLIGHT_KEY: Final[str] = "health"
_HEALTH_SINGLEFLIGHT_LIMIT: Final[int] = 1

# ---------------------------------------------------------------------------
# ISS-EXECUTORISOLATION-9.13.0-001 (AMD10-116, Maki AMD10-100 F2/F3): three
# dedicated thread pools per app (`ServiceExecutors`, see its docstring for the
# why). Each pool is sized to the SUM of the `SingleFlight` limits assigned to
# it, so the per-instance permit counts stay the only concurrency bound and a
# pool never queues internally:
#
#   fast  : /health (1) + research reads (RESEARCH_READ_SINGLEFLIGHT_LIMIT)
#   slow  : query + input (2x RETRIEVAL) + graph query + counts (2x GRAPH) +
#           remember + storage + forget + freshness + the blocking lanes
#           (`BlockingOffload`: mutate/scan/diagnostics, AMD10-115)
#   build : store resolution + index resource construction + the startup
#           prewarm (1)
#
# `tests/cortex_ui/test_executor_isolation.py::TestSaturatedPoolsNeverStarve
# CheapRoutes::test_each_pool_is_at_least_as_wide_as_the_sum_of_the_limits_
# assigned_to_it` re-derives that sum from the WIRED app, so adding a
# SingleFlight without widening its pool fails a test.
# ---------------------------------------------------------------------------
_FAST_POOL_WORKERS: Final[int] = _HEALTH_SINGLEFLIGHT_LIMIT + RESEARCH_READ_SINGLEFLIGHT_LIMIT
_SLOW_POOL_WORKERS: Final[int] = (
    2 * RETRIEVAL_SINGLEFLIGHT_LIMIT
    + 2 * GRAPH_SINGLEFLIGHT_LIMIT
    + REMEMBER_SINGLEFLIGHT_LIMIT
    + STORAGE_SINGLEFLIGHT_LIMIT
    + FORGET_SINGLEFLIGHT_LIMIT
    + FRESHNESS_SINGLEFLIGHT_LIMIT
    + BLOCKING_LANES_TOTAL_LIMIT  # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115)
)
_BUILD_POOL_WORKERS: Final[int] = STORE_RESOLUTION_SINGLEFLIGHT_LIMIT + INDEX_RESOURCE_SINGLEFLIGHT_LIMIT + 1

# ---------------------------------------------------------------------------
# AMD10-116 (Maki AMD10-100 M1): startup prewarm of the retrieval resource.
#
# MEASURED (Yuuji, 2026-09-29, faulthandler watchdog over a cold build against
# a real cached bge-small model): the first cold `Embedder` build holds the GIL
# for ~0.22-0.30 s inside `onnxruntime.InferenceSession.__init__` (the C++
# session initialisation, `_create_inference_session`), and the stall persists
# with fastembed/onnxruntime already imported. Moving the build to a worker
# thread cannot help: a C call that never releases the GIL freezes every Python
# thread, the event loop included. The stall cannot be removed, only MOVED, so
# the real server builds the retrieval resource once at startup, on the build
# pool, BEFORE it accepts a connection (uvicorn runs lifespan startup ahead of
# binding the socket) -- when no request exists to be frozen.
#
# NO UNASKED DOWNLOAD: the Embedder is built at startup only when the model-cache
# PROVES complete for the configured model (`_prewarm_model_is_local`, which asks
# `cortex.embedder.model_cache_status`: the revision `refs/main` names holds every
# file fastembed needs, none empty), or the model is the STUB model, or fastembed
# does not list the model at all (it then refuses the build before fetching
# anything, so the old non-empty-directory test cannot start a download for it).
# A complete cache is also built with `local_files_only` (`Embedder.__init__`), so
# the build makes no network call, not even a revision check. A partial or foreign
# cache skips the prewarm (SEC-CORTEXUIPREWARMGUARD-9.13.0-P3-001, duplicate
# SEC-SHAREDEMBEDDER-9.13.0-P3-004, AMD10-149); a first-run install (empty or
# partial cache) keeps its model download at the first real query, exactly as
# before.
#
# BOUNDED: startup waits at most `_PREWARM_STARTUP_WAIT_SECONDS` for it. A
# build that outlasts it (a first-run model download, about 14.5 s measured in
# `memory.py`) must not delay the server indefinitely: startup continues and
# the build keeps running in the background, and the GIL stall then lands
# during serving exactly as it did before -- disclosed, not hidden. 4.0 s is a
# judgment call (about 2x the measured 1.6-2.0 s prewarm cost on this class of
# machine), not a measurement. IT MUST STAY WELL INSIDE THE LAUNCHER'S READINESS
# BUDGET (`cortex_ui.launcher._DEFAULT_READINESS_TIMEOUT_SECONDS`, 10.0 s):
# `server.started` flips only after every startup handler returns, and on a
# readiness timeout the launcher stops the server, so a cap at or near the
# budget turns a slow (fail-soft) prewarm into a failed launch (Maki C1,
# AMD10-116 round 1). A test pins cap <= half the budget.
# FAIL-SOFT: any failure is logged and swallowed;
# a failure is never cached, so the first real request retries it.
#
# Off by default for every app except the one real server (`ambient_default_
# intent=True`, granted to `cortex_ui.launcher._build_default_server()` alone),
# so a test app that drives the lifespan never builds a real model.
# ---------------------------------------------------------------------------
_PREWARM_STARTUP_WAIT_SECONDS: Final[float] = 4.0


def _retrieve_and_discard(future: "asyncio.Future") -> None:
    """Done-callback: mark a background prewarm's outcome retrieved so asyncio
    never logs "exception was never retrieved" for a build nobody awaited."""
    if not future.cancelled():
        future.exception()  # noqa: B018 - deliberate retrieve-and-discard


def _prewarm_model_is_local(repo_root: "str | Path", config: "dict | None") -> bool:
    """True when building the Embedder now would NOT start a model download:
    a STUB model, or a model cache that PROVES complete for the configured model
    (`cortex.embedder.model_cache_status` == "complete": the revision `refs/main`
    names holds every file fastembed needs, none empty). A model fastembed does
    not list reads as "unknown_model" and keeps the old non-empty-directory test,
    because fastembed refuses such a model before fetching anything. The startup
    prewarm builds the Embedder only in those cases -- a first-run install (empty
    or partial cache) keeps its download at the first real query, exactly as
    before, instead of opening a network connection at launch nobody asked for.
    It does not create the model-cache directory (unlike
    `cortex.paths.model_cache()`, which does), but it is NOT side-effect free:
    `_paths.data_dir()` creates the data directory and writes the install
    marker. Any failure (for example the vanished-install guard) reads as "not
    local": skip the Embedder, let the first real request surface the real
    error."""
    try:
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        if _cfgmod.is_stub_model(cfg):
            return True
        cache = _paths.data_dir(repo, cfg) / "model-cache"
        if not cache.is_dir():
            return False
        from cortex import embedder as _embedder_mod

        status = _embedder_mod.model_cache_status(str(cfg.get("model", "")), cache)
        if status == "complete":
            return True
        if status == "unknown_model":
            return any(cache.iterdir())
        return False
    except Exception:  # noqa: BLE001 - read-only probe, fail-closed to "skip the prewarm"
        return False


def _make_retrieval_prewarm_handler(
    app: "Starlette", *, model_must_be_local: bool, repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], Any]":
    """Builds the async `startup` handler that prewarms the retrieval
    resources (see the block comment above): the store-only resource first
    (cheap, makes the store-only routes warm at once), then the full
    Embedder-bearing resource -- the latter only when `model_must_be_local` is
    False (an injected factory, i.e. a test seam) or the model is already
    cached (`_prewarm_model_is_local`)."""

    def _build() -> None:
        service: RetrievalService = app.state.retrieval
        model_ok = (not model_must_be_local) or _prewarm_model_is_local(repo_root, config)
        # ISS-PREWARMLOCKEDMODEL-9.13.0-001 (USER ruling 2026-10-06): the shared
        # Embedder needs no vault key, so it is built FIRST, behind the same
        # local-model guard, and a vault that is locked at launch (which makes
        # the store resolves below raise) no longer leaves the model cold. Only
        # the default wiring uses the shared Embedder (`model_must_be_local`);
        # an injected retrieval factory (every test seam) keeps its own. A failure
        # here is logged and the prewarm continues as before.
        if model_must_be_local and model_ok:
            shared = getattr(app.state, "shared_embedder", None)
            if shared is not None:
                try:
                    shared.resolve()
                except Exception as exc:  # noqa: BLE001 - fail-soft, same as the prewarm as a whole
                    _log.warning("retrieval prewarm: shared Embedder build failed (%s)", type(exc).__name__)
        if service.store_resource is not None:
            service.store_resource.resolve()
        if not model_ok:
            _log.info("retrieval prewarm: embedding model not cached locally; skipping the Embedder build")
            return
        service.resource.resolve()

    async def _prewarm() -> None:
        _gate_q = getattr(app.state, "store_gate", None)
        if _gate_q is not None and _gate_q.quarantine_reason() is not None:
            # Toji finding 203: an unresolved restore marker means the live store is ambiguous; opening it
            # (schema stamp, install stamp, connection) could destroy the evidence reconciliation needs.
            _log.warning("retrieval prewarm skipped: the store is quarantined (%s)", _gate_q.quarantine_reason())
            return
        try:
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(app.state.executors.build, _build)
            future.add_done_callback(_retrieve_and_discard)
            await asyncio.wait_for(asyncio.shield(future), timeout=_PREWARM_STARTUP_WAIT_SECONDS)
        except asyncio.TimeoutError:
            _log.warning(
                "retrieval prewarm did not finish within %.1fs; startup continues and the "
                "build keeps running in the background",
                _PREWARM_STARTUP_WAIT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - fail-soft by design (block comment above)
            _log.warning(
                "retrieval prewarm failed (%s); fail-soft, the first real request retries it",
                type(exc).__name__,
            )

    return _prewarm

# NOTE: this module's former `_swallow_background_exception()` done-callback
# (the single-caller retrieve-and-discard helper) was removed by the
# SEC-CORTEXFLAPPING-9.13.0-P2-001 remediation above -- `SingleFlight`'s own
# done-callback (`cortex_ui/service/singleflight.py`) now owns that
# responsibility for every caller of a coalesced key, not just this route's
# own single request.


def _collect_store_resources(direct: "list[Any]", services: "list[Any]", *, exclude: Any) -> "list[Any]":
    """The LazyResolvedResource instances a store REPLACE must invalidate (identity-deduplicated)."""
    found: "list[Any]" = []
    seen: "set[int]" = set()
    candidates = list(direct)
    for service in services:
        resource = getattr(service, "resource", None)
        if resource is not None:
            candidates.append(resource)
        store_resource = getattr(service, "store_resource", None)
        if store_resource is not None:
            candidates.append(store_resource)
    for candidate in candidates:
        if candidate is exclude or id(candidate) in seen or not hasattr(candidate, "invalidate"):
            continue
        seen.add(id(candidate))
        found.append(candidate)
    return found


def _invalidate_store_state(app: Any) -> None:
    """The REPLACE epilogue (Megumi condition 9): drop every store-bearing resource (an in-flight
    build is discarded by epoch) and the cached degraded health body. Per-Store memos
    (`_schema_initialized`, `_active_schema`, the memoised key) live on the Store objects the
    dropped resources held, so they go with them. The shared Embedder is never touched."""
    for resource in getattr(app.state, "store_resources", ()):
        resource.invalidate()
    cache = getattr(app.state, "health_cache", None)
    if isinstance(cache, dict):
        cache["status"] = None
        cache["at"] = None


def _make_restore_reconcile_handler(app: Any) -> "Callable[[], Any]":
    """Startup handler: if `restore-pending.json` exists, reconcile it (exact states only) on the
    build pool; a state outside the table puts the service in a visible degraded state naming the
    marker (`app.state.restore_degraded`, surfaced in the health body) and leaves every artifact."""

    async def _reconcile() -> None:
        loop = asyncio.get_running_loop()

        def _work() -> "dict | None":
            from cortex import recover as _recover
            from cortex.index_lock import acquire_index_lock

            service = app.state.backup
            db, data_dir, _cfg = service.resource.resolve()
            if _recover.read_restore_marker(data_dir) is None:
                return None
            key = None
            if not _recover._is_plaintext_file(Path(db)):
                try:
                    from cortex import crypto as _crypto

                    key = _crypto.resolve_key(data_dir, allow_prompt=False)
                except Exception:  # noqa: BLE001
                    key = None
            # Maki finding 9: the lock carries its own kind, so a lifecycle hook that skips because a
            # restore reconciliation is running logs the warning-class line, not the benign one.
            with acquire_index_lock(data_dir, kind="restore") as acquired:
                if not acquired:
                    return {"state": "degraded", "reason": "index.lock is held; reconciliation postponed"}
                return _recover.reconcile_pending_restore(Path(db), Path(data_dir), key=key)

        try:
            result = await loop.run_in_executor(app.state.executors.build, _work)
        except Exception as exc:  # noqa: BLE001 - fail-soft: never block startup
            _log.warning("restore reconciliation could not run (%s)", type(exc).__name__)
            # Megumi finding 5: a reconciliation that could not RUN is not "nothing to reconcile". When a
            # marker is on disk the service reports the degraded state (health body, and every reset,
            # compact, repair and set-key refuses through `held_index_lock`) instead of serving as normal.
            try:
                from cortex import recover as _recover

                _db, _data_dir, _c = app.state.backup.resource.resolve()
                blocker = _recover.restore_marker_blocks(_data_dir)
            except Exception:  # noqa: BLE001 - no store to describe
                blocker = None
            if blocker:
                app.state.restore_degraded = {
                    "state": "degraded",
                    "reason": f"restore reconciliation could not run ({type(exc).__name__}); {blocker}",
                    "phase": "unreconciled",
                }
                _gate_q = getattr(app.state, "store_gate", None)
                if _gate_q is not None:
                    _gate_q.set_quarantine(app.state.restore_degraded["reason"])
            return
        if result is None:
            return
        if result.get("state") == "degraded":
            app.state.restore_degraded = {
                "state": "degraded",
                "reason": str(result.get("reason", "")),
                "phase": str(result.get("phase", "")),
            }
            # Toji finding 203: displayed AND enforced -- ordinary store activity (and the startup prewarm)
            # is refused until the owner resolves the marker.
            _gate_q = getattr(app.state, "store_gate", None)
            if _gate_q is not None:
                _gate_q.set_quarantine(str(result.get("reason", "")) or "restore state degraded")
            _log.warning("restore-pending.json left in place: %s", result.get("reason"))
        else:
            _log.info("restore-pending.json reconciled: %s", result.get("state"))

    return _reconcile


def _degraded_status_for_bounded_wait(
    cache: "dict[str, Any]", attempt_started_monotonic: float
) -> dict:
    """Builds the honest, never-hanging fallback body `_health()` returns
    when `status_factory()` has not answered within
    `_HEALTH_FAST_TIMEOUT_SECONDS`. Per Nobara's ruling (`.protocol-state/
    pending-appends/2026-09-08-nobara-CORTEXSTARTUPSTATE-ruling.md` sec2):
    "cached last-known status + phase, or a bounded busy timeout with an
    honest 'ingesting' result, never a hang."

    `elapsed_seconds` is always REAL (measured from `attempt_started_
    monotonic`, recorded by the caller before the bounded wait began) --
    never fabricated, per rule 9/CLAUDE.md's governing "no fake results".

    JUDGMENT CALL, DISCLOSED FOR MEGUMI REVIEW (mirrors Nobara's own
    explicit invitation in her ruling sec2's "database is locked" bullet):
    a bounded wait that simply has not yet returned an answer is WEAKER
    evidence than a confirmed `sqlite3.OperationalError` (which `cortex.
    health.build_status()` itself already labels `startup.phase=
    "ingesting"`, `detail.reason="database_locked"`, when it fires -- see
    that function's own comment). This service has exactly one process
    that ever holds a long write lock on brain.db (the Cortex indexer;
    this is a local, single-owner desktop app, not a multi-writer
    service) -- so a read that has not answered within a generous,
    convention-based bound is treated as the SAME "ingesting" phase, with
    a distinct `detail.reason="read_blocked_timeout"` so the two evidence
    strengths remain distinguishable in the payload rather than
    conflated. This inference (not a hard proof) is exactly the kind of
    claim Megumi should confirm or challenge during review.
    """
    elapsed = round(time.monotonic() - attempt_started_monotonic, 3)
    last_status = cache.get("status")
    if last_status is not None:
        # Reuse the last REAL, successfully-built status dict (never
        # invented fields) as the body, overriding only the startup phase
        # and an explicit staleness marker so nothing downstream mistakes
        # cached data for a fresh read.
        status = dict(last_status)
        status["ok"] = False
        status["stale_cache"] = True
        status["startup"] = {
            "phase": "ingesting",
            "elapsed_seconds": elapsed,
            "detail": {"reason": "read_blocked_timeout"},
        }
        return status
    # No prior successful status exists yet at all (e.g. the very first
    # request this process has ever served). Minimal, honest body -- no
    # chunk counts, no db path, nothing this process has not actually
    # observed.
    return {
        "ok": False,
        "chunks": 0,
        "stale": True,
        "startup": {
            "phase": "ingesting",
            "elapsed_seconds": elapsed,
            "detail": {"reason": "read_blocked_timeout"},
        },
    }


def _restore_in_progress_status(cache: "dict[str, Any]") -> dict:
    """AMD10-102a1 (READ_CACHED class, revision 1 section 4.1): the body `/api/v1/health` returns
    while a store REPLACE (a restore) is active. Zero store opens: it is the last REAL status the
    process built, marked stale, with the phase and an honest reason; with no prior status at all,
    a minimal body that claims nothing it has not observed."""
    last_status = cache.get("status")
    startup = {"phase": "ingesting", "elapsed_seconds": 0.0, "detail": {"reason": "restore_in_progress"}}
    if last_status is not None:
        status = dict(last_status)
        status["ok"] = False
        status["stale_cache"] = True
        status["startup"] = startup
        return status
    return {"ok": False, "chunks": 0, "stale": True, "startup": startup}


def _store_file_state(cache: "dict[str, Any]") -> str:
    """SEC-REBUILDJOBUI-9.13.0-P3-001 (AMD10-149): the one thing that can be said about the store WITHOUT opening it,
    while a rebuild job holds the writer: whether the database file the last real status named is still there.
    One `stat` of one path -- no connection, no gate token, no store open (the refusal to open one is deliberate,
    see `_health()`). Returns "present", "missing", "unreadable", or "unknown" (no cached status names a path)."""
    last = cache.get("status")
    db = last.get("db") if isinstance(last, dict) else None
    if not isinstance(db, str) or not db:
        return "unknown"
    try:
        info = os.stat(db)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not _stat_mod.S_ISREG(info.st_mode) or not os.access(db, os.R_OK):
        return "unreadable"
    return "present"


def _indexing_job_status_body(cache: "dict[str, Any]", job_status: Any) -> dict:
    """AMD10-102a2: the `/api/v1/health` body while a rebuild job runs in this process. ZERO store opens: it is the last
    REAL status this process built (or a minimal body that claims nothing it has not observed), marked stale, with
    `startup.phase = "ingesting"` (`detail.reason = "ui_index_job"`), `status_age_s` (how old the cached numbers are) and
    the live `indexing` block (numbers and fixed words only, from the job's status object)."""
    block = job_status.health_block()
    startup = {
        "phase": "ingesting",
        "elapsed_seconds": block.get("elapsed_s", 0.0),
        "detail": {"reason": "ui_index_job"},
    }
    at = cache.get("at")
    age = round(max(time.time() - at, 0.0), 3) if isinstance(at, (int, float)) else None
    last_status = cache.get("status")
    if last_status is not None:
        body = dict(last_status)
        body["ok"] = False
        body["stale_cache"] = True
        body["startup"] = startup
    else:
        body = {"ok": False, "chunks": 0, "stale": True, "startup": startup}
    body["status_age_s"] = age
    # SEC-REBUILDJOBUI-9.13.0-P3-001: a store that vanished mid-rebuild must not stay invisible behind the cached
    # numbers. The shell derives "unavailable" from `availability_status`, so a database file that is gone or
    # unreadable says so; the rebuild chip's own signal (`startup.detail.reason`) is untouched.
    store_file = _store_file_state(cache)
    body["store_file"] = store_file
    if store_file in ("missing", "unreadable"):
        body["availability_status"] = "unavailable"
    body["indexing"] = block
    return body


async def _health(request: Request) -> JSONResponse:
    """Real `/api/v1/health` body (task IMPL-CORTEXUIREAD-9.13.0-001) --
    `cortex_ui.facade.health.get_status()`'s payload (`cortex.health.
    build_status()`'s dict), via `app.state.health_status_factory`. See
    module docstring's own extension note for the full TWO-TIER DEGRADE
    MODEL: a factory-construction failure raises `CortexUIError` (mapped
    via the shared `cortex_ui.service.api.map_cortex_exception_to_error_
    code()`) BEFORE any status dict is ever built; a successfully-
    constructed-but-unreadable-DB case is already handled INSIDE
    `build_status()` itself (a complete, correctly-shaped 200 body with
    `"ok": false`/`"db_error"`), never raised here at all.

    SEC-CORTEXUI-9.13.0-026 remediation (Megumi Tier-2 finding 1, P2,
    CWE-306/A01): this route now calls the SAME `cortex_ui.service.authz.
    authorize()` Gate 0 (read-class, owner login only, no CSRF) its two
    sibling routes (`retrieval.py::_query`, `graph.py::_entity_query`)
    already call as their first statement -- closing the one facade-backed
    route in this delivery that did not enforce the architecture's own
    declared "Gate 0 applies to every capability class" baseline. Option
    chosen (of the two Megumi offered): wire through `authorize()` (her
    "preferred" option), WITHOUT also shipping a separate always-
    unauthenticated minimal liveness alias -- verified directly, not
    assumed, that nothing in this codebase needs one: `cortex_ui.launcher.
    wait_for_readiness()`'s own docstring states it is "deliberately NOT an
    HTTP round-trip against `/api/v1/health`" (polls `uvicorn.Server.
    started` instead), and neither `AuthFlow.tsx` nor any pre-auth screen
    (`LaunchHandshakeScreen`/`LoginScreen`/`EnrollmentScreen`) ever calls
    `healthTransport.ts` -- that transport is `MissionControlScreen.tsx`'s
    alone, which only ever mounts POST-authentication (`AppRoot.tsx`'s
    tree). A second, narrower route would reopen the exact "what should be
    exposed pre-auth" question this finding raises, for zero current
    benefit -- if a real future need for an unauthenticated liveness probe
    emerges (e.g. a process-supervisor healthcheck), that is its own,
    separately-designed feature, not spec­ulatively built here.
    `authorize()` runs BEFORE `status_factory()` is ever called, so an
    unauthenticated caller triggers NEITHER the Store-construction I/O NOR
    the directory-discovery walk Megumi's finding named as a secondary
    (non-blocking) resource-consumption concern -- `tests/cortex_ui/
    test_api_health.py::TestAuthorizationGating::test_unauthenticated_
    request_never_touches_the_status_factory` proves this directly via a
    call-counting fake.
    """
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see this function's own
    # SEC-CORTEXUI-9.13.0-026 remediation note above.
    await authorize(request, auth=auth, authz=authz, facade_fn=get_status)

    # AMD10-102a1: READ_CACHED. While a restore swaps the store, health answers from cache and
    # opens nothing (an unauthenticated caller never reaches this line: `authorize()` is above).
    _gate = getattr(request.app.state, "store_gate", None)
    if _gate is not None and _gate.replace_active():
        return JSONResponse(_restore_in_progress_status(request.app.state.health_cache))

    # AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001 closure item 2): while THIS process runs a rebuild job, health is
    # answered from the cache plus the live `indexing` block, and opens NO store (no status factory call, no
    # connection): the job's commits would otherwise queue every health refresh behind the writer. `authorize()` is
    # above, so an unauthenticated caller never reads the status object.
    _indexing_service = getattr(request.app.state, "indexing", None)
    if _indexing_service is not None and _indexing_service.job_status.active:
        _job_body = _indexing_job_status_body(request.app.state.health_cache, _indexing_service.job_status)
        _pending_job = getattr(request.app.state, "restore_degraded", None)
        if _pending_job:
            _job_body["restore_pending"] = dict(_pending_job)
        return JSONResponse(_job_body)

    # Toji finding 204 / round 1: health is READ_CACHED (no token for the CACHED answer), but the REFRESH below
    # opens the store. A point-in-time `replace_active()` check is not exclusion: a replacement admitted after
    # it would overlap the refresh worker. The refresh therefore holds a REAL READ token, attached to the
    # SingleFlight worker (released at the later of this request's end and the worker's end, even when the
    # health request itself times out), and a replacement must drain it. A draining or active REPLACE refuses
    # the acquisition at once and the cached body is served.
    _health_token = None
    if _gate is not None:
        from cortex_ui.service.store_gate import READ as _READ, StoreBusy as _StoreBusy, current_read_token as _crt

        try:
            _health_token = _gate.acquire(_READ, "GET /api/v1/health (status refresh)", wait=False)
        except _StoreBusy:
            # The refusal has two possible causes. The service lock being lost, with no replacement active, is
            # the only one served as "degraded"; everything else (a replacement draining or active, or the store
            # quarantined) is served as the restore-in-progress body. `replace_active()` was already tested above
            # and returned early, so it is re-read here only to catch a replacement admitted since then.
            _service_lock_lost_only = _gate.service_lock_lost() is not None and not _gate.replace_active()
            if _service_lock_lost_only:
                # no store is opened; the last-known status is served as degraded
                return JSONResponse(
                    _degraded_status_for_bounded_wait(request.app.state.health_cache, time.monotonic())
                )
            _cached_body = dict(_restore_in_progress_status(request.app.state.health_cache))
            _pending_q = getattr(request.app.state, "restore_degraded", None)
            if _pending_q:
                _cached_body["restore_pending"] = dict(_pending_q)
            return JSONResponse(_cached_body)
        _crt.set(_health_token)
    try:
        status_factory: "Callable[[], dict]" = request.app.state.health_status_factory
        # ISS-CORTEXINDEXBLOCKSUI-9.13.0-001 fix -- see the block comment above
        # `_HEALTH_FAST_TIMEOUT_SECONDS` for the full measured root cause.
        # `status_factory()` (a synchronous, potentially SQLite-blocking call)
        # now runs off the event-loop thread, bounded by a fast ceiling, so a
        # writer-lock contention on brain.db degrades this route to an honest
        # "still ingesting" body instead of freezing this request AND every
        # other concurrent request this service is serving.
        #
        # SEC-CORTEXFLAPPING-9.13.0-P2-001 remediation -- see the block comment
        # above `_HEALTH_SINGLEFLIGHT_LIMIT` for the full design. Concurrent
        # health probes now COALESCE onto one shared `status_factory()` call
        # (via `app.state.health_singleflight`) rather than each independently
        # opening its own SQLite connection during writer-lock contention.
        singleflight: SingleFlight = request.app.state.health_singleflight
        attempt_started = time.monotonic()
        try:
            # AMD10-116 (SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001): no outer
            # `asyncio.shield` -- `SingleFlight.run` shields the started future
            # itself (`singleflight.py`).
            status = await asyncio.wait_for(
                singleflight.run(_HEALTH_SINGLEFLIGHT_KEY, status_factory),
                timeout=_HEALTH_FAST_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            status = _degraded_status_for_bounded_wait(
                request.app.state.health_cache, attempt_started
            )
        except CortexUIError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
            # A7.1 (BUG-CORTEXUIHEALTH-9.13.0-001): permanent, default-off local
            # diagnostic capture -- see `_diag_log_health_exception()`'s own
            # docstring. No-op unless DZP_CORTEX_UI_DIAG_LOG is set; never
            # touches the response below.
            _diag_log_health_exception(exc)
            raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
        else:
            # Cache the last REAL, successfully-built status so a FUTURE
            # bounded-timeout request has real data to degrade from, per
            # `_degraded_status_for_bounded_wait()`'s own docstring.
            request.app.state.health_cache["status"] = status
            request.app.state.health_cache["at"] = time.time()
    finally:
        if _health_token is not None:
            _health_token.release()
    _pending = getattr(request.app.state, "restore_degraded", None)
    if _pending:
        status = dict(status)
        status["restore_pending"] = dict(_pending)
    return JSONResponse(status)


# ---------------------------------------------------------------------------
# Interim dev-mode SPA serving (task IMPL-CORTEXUISERVE-9.13.0-001) -- see
# module docstring's own extension note for the full rationale.
# ---------------------------------------------------------------------------

# Prefix-based, not tied to the current "v1" version string -- a
# hypothetical future `/api/v2/...` route is excluded from SPA fallback by
# this same check, with no code change needed when that day comes.
_API_PATH_PREFIX: Final[str] = "/api/"

# ---------------------------------------------------------------------------
# SEC-CORTEXUI-9.13.0-050 remediation (AMD10-18, v9.13.0): asset allowlist.
#
# `_spa_or_asset()` previously served ANY file that happened to exist under
# `static_dir` -- no filtering at all. That is a pre-authentication
# disclosure surface: every new non-asset file that lands in the served
# directory (by build tooling, by accident, or by a later feature) is an
# individual disclosure. Two prior findings this same session
# (SEC-CORTEXUI-9.13.0-048 `BUILD_INFO.json`, -049
# `THIRD_PARTY_LICENSES.md`) were each closed by relocating the offending
# file to a SIBLING of `static_dir` -- directory hygiene, not a structural
# fix. `SEC-CORTEXUI-9.13.0-050` is the class-level finding that a THIRD
# such file, or any future one, would be served again with zero code
# change; this allowlist is that structural fix.
#
# EXTENSION-based, not manifest-based: a manifest built by walking
# `static_dir` at route-construction time would be no stronger than the
# status quo -- it would faithfully include whatever real files exist at
# that moment, exactly like today's unfiltered `StaticFiles` lookup, so an
# accidentally-placed `BUILD_INFO.json`-shaped file would still be captured
# into "the known asset set" and served. A `manifest.json` Vite itself could
# emit is also not relied on here: Vite's manifest plugin is not enabled in
# this project's `vite.config.ts`, so depending on one would be depending on
# a file that does not exist. An extension allowlist, by contrast, filters
# on the FILE TYPE the SPA legitimately ships (JS/CSS/HTML/images/fonts),
# which structurally excludes the exact classes of file the two prior
# findings were about (`.json` build metadata, `.md` license text) and the
# `.map` sourcemap class SEC-CORTEXUI-9.13.0-046 already disabled at build
# time (`vite.config.ts`'s `sourcemap: false`) -- covered here too, as
# defense-in-depth, in case a future dependency ever re-enables it.
_SPA_ASSET_ALLOWED_EXTENSIONS: Final[frozenset] = frozenset(
    {
        # Markup, script, and style -- the SPA shell and its bundles.
        ".html",
        ".js",
        ".mjs",
        ".cjs",
        ".css",
        # Images/icons a Vite build commonly emits (favicon, inlined-asset
        # fallbacks, logo art).
        ".svg",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".ico",
        # Web fonts.
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        # PWA/web-app manifest, if this project ever ships one.
        ".webmanifest",
    }
)


def _is_allowed_spa_asset_path(full_path: str) -> bool:
    """Returns whether `full_path` (the SPA catch-all route's own
    `full_path` path param -- see `_build_spa_routes()`) is eligible to be
    looked up as a real static asset at all.

    `""` (root, e.g. `GET /`) is always eligible -- `StaticFiles(html=True)`
    resolves it to `index.html` internally, which is itself an allowed
    extension; no separate check is needed for that case.

    A path ending in `/` (a directory-style request, e.g. `assets/`) is
    never eligible -- there is no filename component to extension-check,
    and a directory has no business being served as a file regardless
    (`StaticFiles` has no directory-listing feature at all, per
    `TestSpaServingSecurity::test_no_directory_listing_for_a_real_
    subdirectory_without_index`, which this preserves unchanged).

    Everything else is eligible only if its extension (case-insensitive) is
    in `_SPA_ASSET_ALLOWED_EXTENSIONS`. A refused path is NOT itself an
    error condition here -- see `_spa_or_asset()`'s own docstring for why
    the caller treats "disallowed" identically to "does not exist"."""
    if full_path in ("", "/"):
        return True
    if full_path.endswith("/"):
        return False
    suffix = Path(full_path).suffix.lower()
    return suffix in _SPA_ASSET_ALLOWED_EXTENSIONS


def _default_static_dir_candidates() -> "tuple[Path, ...]":
    """The real, non-injected search order this task's brief names: `cortex_
    ui/service/static/` (the future path `scripts/distro/build_cortex_ui_
    assets.py`, a LATER UI-50 task, will populate -- does not exist yet)
    THEN `frontend/cortex-ui/dist/` (this repo's own Vite build output --
    real once `npm run build` has been run, but gitignored, never
    committed, so it will NOT exist on a fresh checkout/CI runner until a
    build step produces it).

    Deliberately its own top-level function (not inlined into
    `_resolve_static_dir()`) so `tests/cortex_ui/test_spa_serving.py` can
    monkeypatch exactly this one seam to prove the ORDER without touching
    real repo paths -- matching this file's own established
    `_default_control_conn_factory()` precedent for "the real default lives
    in its own named function, importable and monkeypatchable
    independently of the factory that calls it."
    """
    service_dir = Path(__file__).resolve().parent  # .../cortex_ui/service
    repo_root = service_dir.parents[1]  # .../cortex_ui/service -> cortex_ui -> repo root
    return (
        service_dir / "static",
        repo_root / "frontend" / "cortex-ui" / "dist",
    )


def _resolve_static_dir(static_dir: "str | Path | None") -> "Path | None":
    """Resolves which SPA bundle directory (if any) `create_app()` should
    serve for this task.

    `static_dir=None` (the default): searches `_default_static_dir_
    candidates()` IN ORDER; the FIRST candidate that both exists AND
    contains a real `index.html` file wins. If NONE do, returns `None` --
    callers must leave behavior EXACTLY as it was before this task
    (fail-soft, no crash, no half-mounted state, per this task's own brief
    requirement 1).

    An explicit `static_dir` (str/Path) is used AS GIVEN instead of the
    search order -- the seam every test in `tests/cortex_ui/
    test_spa_serving.py` uses instead of depending on real repo-layout
    state. An explicit directory that does not exist, or exists but has no
    `index.html`, is treated exactly like "no candidate exists" (fail-soft,
    `None`) -- never a crash -- so a caller can also exercise the
    "no bundle" path deterministically through the SAME parameter, without
    a second dedicated flag.
    """
    candidates: "tuple[Path, ...]"
    if static_dir is not None:
        candidates = (Path(static_dir),)
    else:
        candidates = _default_static_dir_candidates()
    for candidate in candidates:
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    return None


def _build_spa_routes(static_dir: Path) -> "list[Route]":
    """Builds the SPA-serving route for an already-resolved, real bundle
    directory (this task's requirement 2).

    ONE `starlette.staticfiles.StaticFiles(html=True)` instance backs BOTH
    real-asset lookups and the SPA fallback -- reusing Starlette's own
    traversal-safe path resolution (`StaticFiles.lookup_path`'s
    `os.path.commonpath` containment check) for both, per this task's
    "use Starlette StaticFiles semantics" constraint, rather than
    hand-rolling a second file-path-joining implementation.
    `tests/cortex_ui/test_spa_serving.py`'s `TestSpaServingSecurity` class
    exercises this directly with a literal `../` probe.

    `/api/`-prefixed paths are hard-excluded from fallback (requirement 2:
    "MUST NOT shadow any existing mounted route... API 404s must stay API
    404s"): re-raises `StarletteHTTPException(status_code=404)` for those,
    which Starlette's own default exception handling renders as the exact
    same `PlainTextResponse("Not Found", 404)` an actually-unmatched route
    already produced before this task existed (verified byte-for-byte in
    `tests/cortex_ui/test_spa_serving.py`) -- so this route's mere presence
    changes nothing about the pre-existing API 404 contract, even though it
    is technically now the route that "catches" an unmatched `/api/*`
    request instead of Starlette's router itself doing so implicitly.

    SEC-CORTEXUI-9.13.0-050 remediation (AMD10-18): before ever attempting a
    real filesystem lookup, `_spa_or_asset()` now checks `full_path` against
    `_is_allowed_spa_asset_path()`'s extension allowlist (see that
    function's own docstring for the full class-level rationale -- this
    closes the "serves ANY file under static_dir" finding structurally,
    rather than relying on every future build step to keep non-asset files
    out of the directory, which is what the two prior sibling findings,
    SEC-CORTEXUI-9.13.0-048/-049, did instead).

    A path that fails the allowlist is treated IDENTICALLY to a path that
    genuinely does not exist on disk: both fall through to the SAME
    `index.html` fallback branch below. This is a deliberate choice, not an
    oversight -- returning a distinct status/body for "disallowed" versus
    "not found" would itself leak information (an attacker could enumerate
    which non-asset filenames exist by noticing which ones get a different
    refusal). Reusing the single existing not-found/fallback branch makes
    "disallowed by policy", "genuinely absent", and "an unmapped
    client-side route" (e.g. `/workspace`) provably indistinguishable to
    the caller -- the strongest reading of "leaks nothing about what
    exists" available without inventing a new response shape.
    """
    static_files = StaticFiles(directory=str(static_dir), html=True)

    async def _spa_or_asset(request: Request) -> Response:
        if request.url.path.startswith(_API_PATH_PREFIX):
            raise StarletteHTTPException(status_code=404)
        full_path = request.path_params.get("full_path", "")
        if _is_allowed_spa_asset_path(full_path):
            try:
                return await static_files.get_response(full_path, request.scope)
            except StarletteHTTPException as exc:
                if exc.status_code != 404:
                    raise
        # Either `full_path` failed the allowlist above, or it passed but
        # genuinely does not exist -- both fall back to the SPA shell so the
        # client-side History-API router (frontend/cortex-ui/src/state/
        # router.tsx) can take over (requirement 2: "unknown non-API GET
        # paths serve index.html"), and so a disallowed file is refused with
        # zero observable difference from a missing one (see this
        # function's own SEC-CORTEXUI-9.13.0-050 remediation note above).
        return await static_files.get_response("index.html", request.scope)

    return [Route("/{full_path:path}", _spa_or_asset, methods=["GET", "HEAD"])]


# PROMOTED by task UI-24 (Phase 3 close): this name is kept, UNCHANGED, so
# the pre-existing test suites that read it by this name
# (tests/cortex_ui/test_app_scaffold.py, tests/cortex_ui/test_http_security.py)
# need no changes -- but it is no longer a locally hand-maintained dict. It
# is now a plain alias (`is`, same object) for the canonical, reviewed
# mapping in `cortex_ui.service.api.ERROR_HTTP_STATUS` (see that module's
# own docstring item 3 for the full governing-Sec11.1/Sec11.2 rationale and
# why the reviewed per-code user-message half of that mapping is delivered
# as a SEPARATE `api.ERROR_USER_MESSAGE` table rather than embedded in this
# handler's JSON body). Every one of the 20 `ErrorCode` members is covered
# explicitly (see `test_provisional_status_map_covers_every_error_code` in
# the companion test module, and `cortex_ui.service.api`'s own completeness
# test) so a future addition/removal to the taxonomy is caught rather than
# silently falling through to a default.
_PROVISIONAL_STATUS_BY_CODE: Final[dict] = ERROR_HTTP_STATUS


async def _cortex_ui_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Maps a raised `CortexUIError` to a stable-code JSON response.

    Governing Sec11.2 / `errors.py`'s own docstring: `detail` is
    "local-diagnostic-only free text (never shown to the browser
    verbatim)". This handler therefore returns ONLY the stable `code`
    string in the response body -- never `exc.detail`.
    """
    assert isinstance(exc, CortexUIError)
    status_code = _PROVISIONAL_STATUS_BY_CODE[exc.code]
    body: "dict[str, str]" = {"code": exc.code.value}
    # a stable sub-reason (whitelisted keys only) tells the owner WHY, e.g. a full disk; never `detail`
    from cortex_ui.service.api import ERROR_REASON_MESSAGE as _reasons

    reason = getattr(exc, "reason", "")
    if reason in _reasons:
        body["reason"] = reason
        body["message"] = _reasons[reason]
    return JSONResponse({"error": body}, status_code=status_code)


def _default_control_conn_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], sqlite3.Connection]":
    """Builds the LAZY `control.db` connection closure `create_app()` hands
    to `AuthService` by default. The `cortex.control.store` import happens
    INSIDE the closure, not at this function's call time and not at this
    module's top level -- so simply calling `create_app()` never imports or
    touches `control.db` machinery; only an actual auth-route request that
    reaches `AuthService._conn()` does. See this module's UI-18 extension
    docstring note for why this matters for the existing health-only test
    suite.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, condition C):
    `config` now self-heals to `cortex.config.load(repo_root)` when `None`,
    matching the ALREADY-SAFE convention `cortex_ui.service.api.backup.
    default_backup_status_checker`/`default_backup_resource_factory` and
    `cortex_ui.service.api.retrieval.default_retrieval_resource_factory`
    already establish for the brain.db-family factories -- this was the ONE
    outlier convention (`config` passed straight through, no fallback) among
    the four control.db-family factories, closed here and at the three
    siblings named in this same commit's dev-notes entry. A caller passing
    `config={}` (an explicit, non-`None` empty dict) is NOT self-healed --
    `config is not None` is true, so `cfg` stays `{}` -- an intentional,
    pre-existing gap in this convention shared by every sibling using it,
    unaffected by this change; ordinary production callers (which pass
    `None`, never `{}`) are unaffected."""

    def _connect() -> "sqlite3.Connection":
        from cortex import config as _cfgmod
        from cortex.control import store as _control_store

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _control_store.connect(repo, cfg)

    return _connect


def create_app(
    *,
    repo_root: "str | Path" = ".",
    config: "dict | None" = None,
    control_conn_factory: "Callable[[], sqlite3.Connection] | None" = None,
    security_policy: "SecurityPolicy | None" = None,
    event_source: "EventSource | None" = None,
    event_stream_heartbeat_seconds: float = DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS,
    static_dir: "str | Path | None" = None,
    health_status_factory: "Callable[[], dict] | None" = None,
    retrieval_resource_factory: "Callable[[], tuple[Any, Any]] | None" = None,
    graph_store_factory: "Callable[[], Any] | None" = None,
    memory_resource_factory: "Callable[[], tuple[Any, Any, Path]] | None" = None,
    notification_conn_factory: "Callable[[], sqlite3.Connection] | None" = None,
    indexing_resource_factory: "Callable[[], tuple[Any, Any, Path, dict]] | None" = None,
    freshness_resource_factory: "Callable[[], tuple[Any, Path, dict]] | None" = None,
    index_data_dir_factory: "Callable[[Path, dict], Path] | None" = None,
    profile_conn_factory: "Callable[[], sqlite3.Connection] | None" = None,
    diagnostics_data_dir_factory: "Callable[[], Path] | None" = None,
    storage_resource_factory: "Callable[[], tuple[Any, Path, dict]] | None" = None,
    backup_resource_factory: "Callable[[], tuple[Path, Path, dict]] | None" = None,
    encryption_resource_factory: "Callable[[], tuple[Path, dict]] | None" = None,
    recovery_resource_factory: "Callable[[], tuple[Path, dict]] | None" = None,
    reset_resource_factory: "Callable[[], tuple[Path, dict]] | None" = None,
    forget_resource_factory: "Callable[[], tuple[Path, dict]] | None" = None,
    backup_status_checker: "Callable[[], bool] | None" = None,
    portability_resource_factory: "Callable[[], tuple[Path, Path, dict]] | None" = None,
    siem_export_connector_resource_factory: "Callable[[], tuple[Path, dict]] | None" = None,
    theme_conn_factory: "Callable[[], sqlite3.Connection] | None" = None,
    theme_brain_conn_factory: "Callable[[], sqlite3.Connection] | None" = None,
    ambient_default_intent: bool = False,
    warm_posture_cache_on_startup: bool = True,
    keep_posture_warm_on_startup: "bool | None" = None,
    store_resource_factory: "Callable[[], Any] | None" = None,
    prewarm_retrieval_on_startup: "bool | None" = None,
    service_lock: Any = _svc_lock.UNSET,
) -> Starlette:
    """Phase 3 app factory (task UI-16 opener, extended by tasks UI-18/
    UI-20/UI-23/UI-24, Phase 4's IMPL-CORTEXUIREAD-9.13.0-001, and task
    T2.2).

    Routes: `/api/v1/health` (UI-16), `cortex_ui.service.auth`'s
    bootstrap/enroll/login/logout/status routes (UI-18), and
    `cortex_ui.service.events`'s authenticated `GET /api/v1/events` SSE
    stream (UI-23). Authorization (UI-19's capability-class gate,
    `cortex_ui.service.authz.AuthzService`, constructed once per app below
    and stored at `app.state.authz`) IS now wired -- both business routes
    this factory mounts (`retrieval_routes()`/`graph_routes()`) and
    `/api/v1/health` itself call `authorize()` as their first statement
    (IMPL-CORTEXUIREAD-9.13.0-001; this docstring paragraph previously
    read "not yet wired", which was accurate only through Phase 3's close
    and had gone stale by the time Phase 4 business routes landed --
    corrected here, task T2.2). Task T2.2 additionally reads
    `app.state.authz` from three OF `auth.py`'s OWN pre-existing routes
    (`_login`/`_status`/`_logout`) for CSRF-token issuance/peek/clear -- no
    NEW construction or wiring was needed in THIS function for that, since
    `authz_service`/`app.state.authz` (below) already existed for the
    business-route gating use above; see `auth.py`'s own TASK T2.2
    EXTENSION docstring note for the full CSRF-issuance rationale. HTTP
    security headers/Host/Origin/Sec-Fetch-Site enforcement (UI-20) IS
    wired, as the outermost middleware layer -- see
    `cortex_ui.service.http_security`'s module docstring.

    `control_conn_factory` is an injectable seam (tests pass a factory
    against a temporary `control.db`; production leaves it `None` and gets
    the lazy `cortex.control.store.connect(repo_root, config)` default --
    see `_default_control_conn_factory()`).

    `security_policy` is a second injectable seam: `None` (the default,
    matching every pre-UI-20 call site) installs `http_security.
    DEFAULT_POLICY`; the real launcher (`cortex_ui.launcher.
    _build_default_server()`) passes a `http_security.build_security_
    policy(host, port)` derived from the actual bound loopback socket.

    `event_source`/`event_stream_heartbeat_seconds` are a third pair of
    injectable seams (task UI-23): `event_source=None` (the default)
    installs `events.NullEventSource()` -- no real business events exist
    yet, see that module's docstring; a later task (UI-64) supplies a real
    `EventSource` implementation here. `event_stream_heartbeat_seconds`
    defaults to `events.DEFAULT_EVENT_STREAM_HEARTBEAT_SECONDS`; tests pass
    a much smaller value so they never sleep production-scale intervals.
    UPDATED by task AMD10-22: this factory also now constructs a live
    `cortex_ui.service.jobs.JobManager` per app (stored at `app.state.jobs`)
    and, when THIS `event_source` argument is a real `events.
    NotificationGateway` instance, wires the JobManager's `on_transition`
    hook to that gateway's `record_job_transition()` -- see `jobs.py`'s own
    ON_TRANSITION HOOK docstring section for the full design. The
    `event_source=None` default is unaffected: it still installs
    `NullEventSource()`, so a caller must opt in with an explicit
    `NotificationGateway` for job transitions to ever reach a browser.

    `service_lock` (AMD10-102a1, SEC-GATECOMMIT-9.13.0-P2-007): the per-install
    SERVICE lock (`cortex.service_lock`) is taken BY DEFAULT and fails closed
    with `ServiceLockHeld` when another process already serves this install.
    `NO_SERVICE_LOCK` is the explicit opt-out (tests only; there is no
    environment variable or config key that does the same), a `ServiceLock`
    instance is a lock the real launcher already took before it bound its
    socket, and a data directory that does not exist yet defers the
    acquisition to the first startup handler. See `service_lock.py`.

    `static_dir` is a fourth injectable seam (task IMPL-CORTEXUISERVE-
    9.13.0-001): `None` (the default) auto-searches `_default_static_dir_
    candidates()`; an explicit str/Path is used as-is (primarily for
    tests). See `_resolve_static_dir()`'s own docstring for the full
    fail-soft contract. When a real bundle is found, ONE new SPA-serving
    Route is appended to the END of `routes` (see `_build_spa_routes()`);
    when none is found, `routes` is byte-for-byte what this function has
    always built, unchanged.

    `health_status_factory`/`retrieval_resource_factory`/`graph_store_
    factory` are a fifth, sixth, and seventh injectable seam (task
    IMPL-CORTEXUIREAD-9.13.0-001), matching the SAME "`None` installs a
    lazy, real, repo_root/config-derived default" convention as every seam
    above: `None` installs `_default_health_status_factory(repo_root,
    config)` / `cortex_ui.service.api.retrieval.default_retrieval_resource_
    factory(repo_root, config)` / `cortex_ui.service.api.graph.default_
    graph_store_factory(repo_root, config)` respectively. Tests inject
    fakes -- this repo's own `.protocol-state/brain` is a REAL, live Cortex
    install (this project's own dogfooded brain), so a test that let the
    real defaults run would touch genuine production Cortex state; every
    test in `tests/cortex_ui/test_api_health.py`/`test_api_retrieval.py`/
    `test_api_graph.py` injects one of these three seams for exactly that
    reason, matching the pre-existing `_fake_keyring`/`control_conn_factory`
    "never touch the real thing from a wiring test" discipline this test
    suite already established elsewhere.

    `memory_resource_factory` is an eighth injectable seam (task T2.4,
    v9.13.0 dzp-train), matching the SAME "`None` installs a lazy, real,
    repo_root/config-derived default" convention as `retrieval_resource_
    factory`/`graph_store_factory` above: `None` installs `cortex_ui.
    service.api.memory.default_memory_resource_factory(repo_root, config)`.
    Backs `POST /api/v1/memory/remember` (`memory_routes()` below,
    `mutate`-class -- the first CSRF-gated business route this factory
    mounts).

    `notification_conn_factory` is a ninth injectable seam (task T2.11,
    v9.13.0 dzp-train), matching the SAME "`None` installs a lazy, real,
    repo_root/config-derived default" convention as every seam above: `None`
    installs `cortex_ui.service.api.notifications.default_notification_conn_
    factory(repo_root, config)`. Connects to the SAME `control.db`
    `control_conn_factory` above already targets (this is a disclosed,
    independent seam rather than a reuse of `control_conn_factory` itself --
    matching every OTHER business-route module's own dedicated seam, e.g.
    `memory_resource_factory` is independent of `retrieval_resource_factory`
    even though both ultimately construct a `Store`). Backs `GET /api/v1/
    notifications/history` (`read`-class) and three `mutate`-class routes
    (`POST .../{event_id}/read`, `POST .../read-all`, `POST .../
    {event_id}/dismiss`) -- `notification_routes()` below.

    `indexing_resource_factory` is a tenth injectable seam (tasks T3.4-T3.5,
    v9.13.0 dzp-train, plan row 88), matching the SAME "`None` installs a
    lazy, real, repo_root/config-derived default" convention as every seam
    above: `None` installs `cortex_ui.service.api.indexing.default_indexing_
    resource_factory(repo_root, config)`. Backs `POST /api/v1/indexing/
    rebuild` (`indexing_routes()` below, `mutate`-class -- see that module's
    own docstring for why this is an INDEPENDENT `(store, embedder, repo_
    root, cfg)` resource rather than a reuse of `retrieval_resource_factory`).
    `release_routes()` (below, `POST /api/v1/release/check`, `read`-class)
    needs NO new seam here at all -- it reuses `app.state.retrieval`
    directly (see `cortex_ui/service/api/release.py`'s own docstring).

    `freshness_resource_factory` (`ISS-FRESHNESSBLOCKSLOOP-9.13.0-001`,
    v9.13.0) is a DELIBERATELY SEPARATE seam from `indexing_resource_
    factory` immediately above, matching the SAME "`None` installs a lazy,
    real, repo_root/config-derived default" convention: `None` installs
    `cortex_ui.service.api.indexing.default_freshness_resource_factory(
    repo_root, config)`. Backs ONLY `GET /api/v1/indexing/freshness`
    (`read`-class) -- this route no longer shares `IndexingService.
    resource` with `/rebuild`/`/dry-run` at all (see that factory's own
    docstring for why: a cold first-ever resolution of the SHARED
    resource constructed a real Embedder synchronously that `/freshness`
    never needed, blocking the whole event loop for the construction's
    full duration).

    `index_data_dir_factory` (AMD10-102a2) is the seam the background rebuild
    job resolves its install's DATA DIRECTORY through (where `index.lock`
    lives): `(repo_root, cfg) -> Path`. `None` keeps the real resolver
    (`cortex.paths.data_dir`). Every test passes a tmp path (or relies on the
    suite-wide fixture in `tests/cortex_ui/conftest.py`) so that no test ever
    creates a lock file in the LIVE Cortex data directory.

    `profile_conn_factory` is an eleventh injectable seam (task T3.21,
    v9.13.0 dzp-train), matching the SAME "`None` installs a lazy, real,
    repo_root/config-derived default" convention as every seam above: `None`
    installs `cortex_ui.service.api.profile.default_profile_conn_factory(
    repo_root, config)`. Connects to the SAME `control.db`
    `control_conn_factory`/`notification_conn_factory` above already target.
    Backs `GET /api/v1/profile` (`read`-class) and two `mutate`-class routes
    (`POST .../preferences`, `POST .../password`) -- `profile_routes()`
    below.

    `diagnostics_data_dir_factory` is a twelfth injectable seam (tasks
    T3.11-T3.14, v9.13.0 dzp-train, plan row 91), matching the SAME "`None`
    installs a lazy, real, repo_root/config-derived default" convention:
    `None` installs `cortex_ui.service.api.diagnostics.default_diagnostics_
    data_dir_factory(repo_root, config)`. Backs ONLY `GET /api/v1/
    diagnostics/posture` (`read`-class) -- the OTHER three diagnostics
    routes (doctor/dedup/integrity) need no new seam at all, reusing
    `app.state.retrieval` directly (see `cortex_ui/service/api/
    diagnostics.py`'s own docstring RESOURCE SHARING section).

    `storage_resource_factory` is a thirteenth injectable seam (tasks
    T3.11-T3.14, v9.13.0 dzp-train, plan row 91), matching the SAME "`None`
    installs a lazy, real, repo_root/config-derived default" convention as
    `indexing_resource_factory` above: `None` installs `cortex_ui.service.
    api.storage.default_storage_resource_factory(repo_root, config)`. Backs
    `POST /api/v1/storage/compact` (`mutate`-class) and `GET /api/v1/
    storage/{budgets,eviction-preview}` (`read`-class) -- `storage_routes()`
    below. `cache_routes()` (`GET /api/v1/cache/status`, `POST /api/v1/
    cache/clear`) needs NO new seam here at all -- it reuses `app.state.
    retrieval` directly (see `cortex_ui/service/api/cache.py`'s own
    docstring), matching `release_routes()`'s own precedent immediately
    above.

    `backup_resource_factory`/`encryption_resource_factory`/`recovery_resource_factory`/
    `reset_resource_factory` are four further injectable seams (tasks T3.6-T3.9, v9.13.0
    dzp-train train_20260817T210601Z_cortex-ui-full-ship, plan row 89: "Workflows: Manage
    encryption; Repair Cortex; Restore safely; Reset safely"), matching the SAME "`None`
    installs a lazy, real, repo_root/config-derived default" convention as every seam above.
    None of the four constructs a `Store`/`Embedder` -- all four domains operate on bare
    filesystem paths (`backup`/`recovery`) or `(data_dir, cfg)` (`encryption`) or `(repo, cfg)`
    (`reset`) directly, per each module's own docstring. Backs `GET /api/v1/backup/list` +
    `POST /api/v1/backup/restore` (`backup_routes()`), `GET /api/v1/encryption/key-status` +
    `POST /api/v1/encryption/key` (`encryption_routes()`), `GET /api/v1/recovery/diagnose` +
    `POST /api/v1/recovery/repair-high-water` (`recovery_routes()`), and `POST /api/v1/
    reset/orphans` (`reset_routes()`) -- all four `POST` routes are `destructive`-class.

    `backup_status_checker` is a FIFTH new seam from the SAME task wave: `None` (the default)
    installs `cortex_ui.service.api.backup.default_backup_status_checker(repo_root, config)` --
    the ONE real implementation of governing Sec6.3's Gate 4 predicate ("a current backup-status
    acknowledgement") this train wave ships, threaded into every destructive route above's own
    `authorize()` call (never independently re-derived four times) via `app.state.backup_status_
    checker`. Tests inject a fake (`lambda: True`/`lambda: False`) to exercise both sides of Gate
    4 deterministically without touching a real backups directory.

    `siem_export_connector_resource_factory` is a SIXTH new seam (task
    T3.28/UI-84, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-
    ship, wave P3-G-prime reconciler merge G-R), matching the SAME "`None`
    installs a lazy, real, repo_root/config-derived default" convention as
    every seam above: `None` installs `cortex_ui.service.api.
    siem_export_connector.default_siem_export_connector_resource_factory(
    repo_root, config)`. Used ONLY for install_id resolution (mirrors
    `reset_resource_factory`'s own bare `(repo, cfg)` shape -- neither a
    `Store` nor an `Embedder`). Backs the seven `siem_export_connector_
    routes()` mounted below (consent read/acknowledge, destination CRUD,
    test-send). `siem_dashboard_routes()` (task T3.28/UI-81, three
    `read`-class routes) needs NO new seam of its own at all -- it reuses
    the SAME `app.state.control_conn_factory` seam `reset_routes()` above
    already established (see `cortex_ui/service/api/siem_dashboard.py`'s
    own docstring). LOCAL-ONLY (condition `LOCAL-1`, plan §11.9/§11.10):
    neither module performs outbound network I/O -- the one governed
    exception, `.protocol-state/brain/cortex/control/siem_export.py`'s own
    `default_sender()`, is reached only transitively, never imported here.

    `theme_conn_factory`/`theme_brain_conn_factory` are a SEVENTH and
    EIGHTH new seam (P3 wave P3-I dispatch group I-B, task T3.27, closing
    `IMPL-005` -- "eleven theme routes defined, none mounted"), matching
    the SAME "`None` installs a lazy, real, repo_root/config-derived
    default" convention as every seam above. `theme_conn_factory` connects
    to the SAME `control.db` `control_conn_factory`/`profile_conn_factory`
    above already target (`None` installs `cortex_ui.service.api.themes.
    default_theme_conn_factory(repo_root, config)`); `theme_brain_conn_
    factory` is the SIBLING `brain.db` connection this domain's storage
    split requires (`None` installs `cortex_ui.service.api.themes.
    default_theme_brain_conn_factory(repo_root, config)` -- see that
    function's own docstring for why it reuses `retrieval.py`'s
    `Store`-construction path rather than inventing a second one). Backs
    `theme_routes()` (eleven routes: accent read/set, gallery list,
    validate/inspect/preview, install/activate/deactivate/remove/revert --
    see that module's own docstring for the full method/path/capability
    table).

    EAGER CONFIG-SUFFICIENCY CHECK (ISS-TESTLIVECONTROLWRITE-9.13.0-001,
    AMD10-57 step 2): before any of the ~20 default factories above are
    constructed, this function now raises `cortex.errors.
    AmbientServiceConfigError` unless at least one of (1) `config` already
    carries a truthy `data_dir`/`install_group`, (2) pytest is active
    (`"pytest" in sys.modules`) with an isolation signal present
    (`cortex.paths.has_isolation_signal(config)`), or (3) the new
    `ambient_default_intent=True` keyword was passed explicitly (granted to
    exactly one call site, `cortex_ui.launcher._build_default_server()`).
    This closes a real incident: a standalone, non-pytest script calling
    `create_app()` with all-default arguments resolved the SAME 12-hex
    install segment as this repo's real, live `%LOCALAPPDATA%\\dzp-cortex\\
    <hash>\\control\\control.db` and wrote to it (see the root-cause
    record cited in `AmbientServiceConfigError`'s own docstring). The
    check does NO I/O -- it only inspects `config`/`os.environ`/`sys.
    modules`/the new keyword argument already in hand -- so the
    pre-existing "calling `create_app()` never touches `control.db`"
    laziness claim (this function's own module docstring, and every
    `_default_*`/`default_*_conn_factory` docstring above) remains
    literally true. What is NO LONGER true is a second, separate claim
    this docstring never made explicitly but a future reader might
    otherwise assume: "never validates anything about where control.db
    would be." `ambient_default_intent` is a call-time keyword ONLY --
    never stored into `config`, never threaded to any factory below --
    so it cannot propagate to a factory by config-dict aliasing the way a
    `config[...]` key would.

    `warm_posture_cache_on_startup` (AMD10-95 remediation round 1,
    SEC-POSTUREWARM-9.13.0-P2-001): defaults `True` (production behavior
    unchanged) -- registers the ASGI `startup` handler that warms
    `cortex.posture`'s disk-encryption cache (see the ISS-LANECOLDSTART-
    9.13.0-001 comment block above `_warm_disk_encryption_posture_cache()`).
    Pass `False` to skip registering that handler entirely: intended for
    callers that drive the real ASGI `lifespan` protocol for a purpose
    UNRELATED to posture/health (e.g. proving session/event shutdown
    wiring) and have no reason to pay a real, unmocked OS subprocess probe
    (`manage-bde.exe`/`fdesetup`/`lsblk`) as an unrelated side effect of
    doing so -- see `tests/cortex_ui/test_auth.py`'s and `tests/cortex_ui/
    test_events.py`'s own `_make_app()` helpers, both of which pass
    `False` for exactly this reason.

    `keep_posture_warm_on_startup` (AMD10-149, ISS-HEALTHLATENCY-9.13.0-001): starts a daemon thread that
    refreshes `cortex.posture`'s disk-encryption cache every `_POSTURE_KEEPWARM_INTERVAL_SECONDS`, so a routine
    health read never pays the probe inline when the 300 s window turns over (see `_PostureKeepWarm`). `None` (the
    default) follows `ambient_default_intent`: the one real server keeps it warm, no other app does. It stops
    at shutdown.

    `store_resource_factory` (ISS-EXECUTORISOLATION-9.13.0-001, Maki F4): the
    factory behind `RetrievalService.store_resource`, the Embedder-free `Store`
    that cache/diagnostics/research-CRUD/release resolve. `None` installs
    `retrieval.default_store_only_resource_factory(repo_root, config)` -- unless
    the caller injected its own `retrieval_resource_factory` (every test
    seam), in which case the store-only resource resolves the store half of
    THAT factory's result, so an injected fake keeps backing every route it
    always backed.

    `prewarm_retrieval_on_startup` (AMD10-116, Maki M1): builds the retrieval
    resource once at startup, before the server accepts a request (see the
    block comment above `_PREWARM_STARTUP_WAIT_SECONDS` for why and how it is
    bounded). `None` (the default) follows `ambient_default_intent`: the one
    real server prewarms, no other app does. Pass `True`/`False` to force it.
    """
    if not ambient_default_intent:
        # Remediation F1 (AMD10-57 step 2 post-impl review,
        # ISS-TESTLIVECONTROLWRITE-9.13.0-001): branch (1) now calls the
        # shared config-only helper directly instead of hand-copying its
        # logic inline -- see `cortex.paths.config_has_isolation_signal()`'s
        # own docstring. This branch MUST stay config-only (never also
        # honor the environment-variable signal `has_isolation_signal()`
        # checks below for branch (2)) -- R2's own binding condition.
        _explicit_isolation = _paths.config_has_isolation_signal(config)
        _pytest_isolated = "pytest" in sys.modules and _paths.has_isolation_signal(config)
        if not (_explicit_isolation or _pytest_isolated):
            raise AmbientServiceConfigError(
                "create_app() was called with no explicit config['data_dir']/"
                "config['install_group'], no active-pytest isolation signal, "
                "and no ambient_default_intent=True. This would silently "
                "resolve every default control.db/brain.db connection factory "
                "against the ambient, real OS Cortex data directory "
                "(ISS-TESTLIVECONTROLWRITE-9.13.0-001). Fix: pass an explicit "
                "config['data_dir']/config['install_group'] (or the "
                "DZP_CORTEX_DATA_DIR/DZP_CORTEX_INSTALL_GROUP env var), route "
                "config through cortex.config.load() first, or -- for the one "
                "legitimate shipped ambient-default caller -- pass "
                "ambient_default_intent=True explicitly."
            )
    if control_conn_factory is None:
        control_conn_factory = _default_control_conn_factory(repo_root, config)
    if health_status_factory is None:
        health_status_factory = _default_health_status_factory(repo_root, config)
    retrieval_factory_injected = retrieval_resource_factory is not None
    # ISS-SHAREDEMBEDDER-9.13.0-001 (AMD10-118, Maki AMD10-116 R1): ONE Embedder
    # per app, built lazily and at most once (a failed build is never cached),
    # shared by the retrieval, memory and indexing default resource factories
    # below and published at `app.state.shared_embedder` for later consumers
    # (AMD10-102). The startup prewarm builds it through the retrieval resource.
    # An injected factory (every test seam) keeps whatever it returns.
    # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): this resource alone opts in to the negative cache
    # (a failed model build arms a retry window instead of every waiter re-running it), and its
    # factory builds the session with the static thread cap.
    shared_embedder = LazyResolvedResource(
        default_shared_embedder_factory(repo_root, config),
        failure_backoff=SHARED_EMBEDDER_BUILD_BACKOFF_SECONDS,
        failure_label="embedding model build",
    )
    if retrieval_resource_factory is None:
        retrieval_resource_factory = default_retrieval_resource_factory(
            repo_root, config, embedder_provider=shared_embedder.resolve
        )
    if graph_store_factory is None:
        graph_store_factory = default_graph_store_factory(repo_root, config)
    if memory_resource_factory is None:
        memory_resource_factory = default_memory_resource_factory(
            repo_root, config, embedder_provider=shared_embedder.resolve
        )
    if notification_conn_factory is None:
        notification_conn_factory = default_notification_conn_factory(repo_root, config)
    if indexing_resource_factory is None:
        indexing_resource_factory = default_indexing_resource_factory(
            repo_root, config, embedder_provider=shared_embedder.resolve
        )
    if freshness_resource_factory is None:
        freshness_resource_factory = default_freshness_resource_factory(repo_root, config)
    if profile_conn_factory is None:
        profile_conn_factory = default_profile_conn_factory(repo_root, config)
    if diagnostics_data_dir_factory is None:
        diagnostics_data_dir_factory = default_diagnostics_data_dir_factory(repo_root, config)
    if storage_resource_factory is None:
        storage_resource_factory = default_storage_resource_factory(repo_root, config)
    if backup_resource_factory is None:
        backup_resource_factory = default_backup_resource_factory(repo_root, config)
    if encryption_resource_factory is None:
        encryption_resource_factory = default_encryption_resource_factory(repo_root, config)
    if recovery_resource_factory is None:
        recovery_resource_factory = default_recovery_resource_factory(repo_root, config)
    if reset_resource_factory is None:
        reset_resource_factory = default_reset_resource_factory(repo_root, config)
    if forget_resource_factory is None:
        forget_resource_factory = default_forget_resource_factory(repo_root, config)
    if backup_status_checker is None:
        backup_status_checker = default_backup_status_checker(repo_root, config)
    if portability_resource_factory is None:
        portability_resource_factory = default_portability_resource_factory(repo_root, config)
    if siem_export_connector_resource_factory is None:
        siem_export_connector_resource_factory = default_siem_export_connector_resource_factory(
            repo_root, config
        )
    if theme_conn_factory is None:
        theme_conn_factory = default_theme_conn_factory(repo_root, config)
    if theme_brain_conn_factory is None:
        theme_brain_conn_factory = default_theme_brain_conn_factory(repo_root, config)

    auth_service = AuthService(
        control_conn_factory,
        project_name=Path(os.path.abspath(repo_root)).name,
        limits=resolve_session_limits(config),
        revival_scope=_paths.install_id(repo_root),
    )
    authz_service = AuthzService()
    auth_service.on_session_retired = authz_service.retire_session
    authz_service.run_if_session_live = auth_service.run_if_session_live
    authz_service.is_signed_in = auth_service.is_signed_in
    events_service = EventStreamService(
        source=event_source if event_source is not None else NullEventSource(),
        heartbeat_seconds=event_stream_heartbeat_seconds,
    )
    # task AMD10-22 ("Jobs producer wired"): a live `JobManager` per app,
    # stored at `app.state.jobs` below -- matching `AuthService`'s own
    # `app.state.auth` convention (`jobs.py`'s own SCOPE note: "a future
    # route module constructs and stores one at `app.state.jobs`" -- this
    # is that construction). When the CALLER-supplied `event_source` is a
    # real `NotificationGateway` instance (never the `NullEventSource`
    # default, and never some other fake/test `EventSource`), the
    # JobManager's `on_transition` hook is wired to call that gateway's
    # `record_job_transition()` on every job-state snapshot -- see
    # `JobManager`'s own `_notify()` docstring for how this hook safely
    # crosses from a job's background execution thread onto the ASGI event
    # loop. No HTTP route submits a job through this wiring yet -- AMD10-29's
    # own declared scope (cancellation during PENDING, idempotency-key kind
    # check, bounded read timeout) -- and this factory's DEFAULT
    # `event_source=None` still resolves to `NullEventSource()` above, so a
    # shipped default server (`cortex_ui.launcher._build_default_server()`,
    # which never passes `event_source=`) still has no live producer.
    _job_notification_gateway = (
        event_source if isinstance(event_source, NotificationGateway) else None
    )
    job_manager = JobManager(
        on_transition=(
            _job_notification_gateway.record_job_transition
            if _job_notification_gateway is not None
            else None
        )
    )
    # SEC-CORTEXINDEXBLOCKSUI-9.13.0-P2-002: one `SingleFlight` instance per
    # service, per app -- see `RetrievalService`'s/`GraphQueryService`'s own
    # docstrings and each site's own `*_SINGLEFLIGHT_LIMIT` block comment.
    #
    # ISS-EXECUTORISOLATION-9.13.0-001 (AMD10-116): every SingleFlight below
    # runs on one of the three dedicated pools (`executors`), never the loop's
    # shared default executor -- fast (health + cheap reads), slow (queries,
    # graph, remember, storage, forget, freshness), build (resource
    # construction). See `ServiceExecutors` and the pool-sizing block comment
    # above `_FAST_POOL_WORKERS`.
    executors = ServiceExecutors(
        fast_workers=_FAST_POOL_WORKERS,
        slow_workers=_SLOW_POOL_WORKERS,
        build_workers=_BUILD_POOL_WORKERS,
    )
    retrieval_resource = LazyResolvedResource(retrieval_resource_factory)
    # F4: the store-only resource. An injected retrieval factory (every test
    # seam) keeps backing the store-only routes through its store half; the
    # real server builds an Embedder-free Store.
    if store_resource_factory is not None:
        store_only_resource = LazyResolvedResource(store_resource_factory)
    elif retrieval_factory_injected:
        store_only_resource = LazyResolvedResource(lambda: retrieval_resource.resolve()[0])
    else:
        store_only_resource = LazyResolvedResource(default_store_only_resource_factory(repo_root, config))
    retrieval_service = RetrievalService(
        resource=retrieval_resource,
        query_singleflight=SingleFlight(limit=RETRIEVAL_SINGLEFLIGHT_LIMIT, executor=executors.slow),
        input_singleflight=SingleFlight(limit=RETRIEVAL_SINGLEFLIGHT_LIMIT, executor=executors.slow),
        # AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001,
        # ISS-SYNCFACADEBLOCKING-9.13.0-001): the shared offloaded store
        # resolution point for cache/diagnostics/research/release, and the
        # offloaded-research-read coalescer. Each its OWN instance, never
        # shared with query/input -- see retrieval.py's constants block.
        store_resolution_singleflight=SingleFlight(
            limit=STORE_RESOLUTION_SINGLEFLIGHT_LIMIT, executor=executors.build
        ),
        research_read_singleflight=SingleFlight(
            limit=RESEARCH_READ_SINGLEFLIGHT_LIMIT, executor=executors.fast
        ),
        store_resource=store_only_resource,
    )
    graph_service = GraphQueryService(
        resource=LazyResolvedResource(graph_store_factory),
        singleflight=SingleFlight(limit=GRAPH_SINGLEFLIGHT_LIMIT, executor=executors.slow),
        # ISS-WORKSPACECOLLECTIONS-9.13.0-001: /api/v1/graph/counts' own
        # independent SingleFlight instance, never shared with /graph/query's.
        counts_singleflight=SingleFlight(limit=GRAPH_SINGLEFLIGHT_LIMIT, executor=executors.slow),
    )
    # task T2.4: repo_root carried separately from the lazily-resolved
    # triple -- see MemoryService's own docstring for why.
    memory_service = MemoryService(
        resource=LazyResolvedResource(memory_resource_factory),
        repo_root=Path(repo_root),
        # AMD10-100: bounds offloaded remember() calls; per-call keys.
        remember_singleflight=SingleFlight(limit=REMEMBER_SINGLEFLIGHT_LIMIT, executor=executors.slow),
    )
    # task T2.11: no LazyResolvedResource -- see NotificationService's own
    # docstring for why (a raw control.db connection, not an Embedder).
    # T3.24-T3.25 (`CODE-004` fix, reconciler merge, dispatch group G-A):
    # repo_root/config threaded through, mirroring ProfileService's own
    # identical two fields ten lines below -- without this, preference
    # resolution defaults to Path(".")/None regardless of the configured
    # repo root (launch-directory-dependent behavior).
    notification_service = NotificationService(
        conn_factory=notification_conn_factory, repo_root=Path(repo_root), config=config
    )
    # tasks T3.4-T3.5: independent resource (repo_root/cfg needed directly,
    # not merely store/embedder) -- see IndexingService's own docstring.
    # ISS-FRESHNESSBLOCKSLOOP-9.13.0-001: /freshness gets its OWN
    # independent, uncached resource + SingleFlight -- never shares
    # `resource` above with /rebuild//dry-run. See
    # `default_freshness_resource_factory()`'s own docstring for why.
    indexing_service = IndexingService(
        resource=LazyResolvedResource(indexing_resource_factory),
        freshness_resource=freshness_resource_factory,
        freshness_singleflight=SingleFlight(limit=FRESHNESS_SINGLEFLIGHT_LIMIT, executor=executors.slow),
        # AMD10-100: coalesces /rebuild + /dry-run cold construction.
        resource_singleflight=SingleFlight(limit=INDEX_RESOURCE_SINGLEFLIGHT_LIMIT, executor=executors.build),
        # AMD10-102a2: the background rebuild job. `active` follows the JobManager (the authority), never a flag.
        job_status=IndexJobStatus(active_probe=lambda: job_manager.has_active_job("index")),
        **({"data_dir_for": index_data_dir_factory} if index_data_dir_factory is not None else {}),
    )
    # task T3.21: no LazyResolvedResource -- mirrors NotificationService's
    # own docstring rationale (a raw control.db connection, not an
    # Embedder). repo_root/config carried alongside conn_factory -- see
    # ProfileService's own docstring for why.
    profile_service = ProfileService(
        conn_factory=profile_conn_factory, repo_root=Path(repo_root), config=config
    )
    # tasks T3.11-T3.14: no LazyResolvedResource wrapper here -- DiagnosticsService
    # itself wraps ONE LazyResolvedResource[Path] internally (see that
    # class's own docstring for why this is a bare Path, not a 4-tuple).
    diagnostics_service = DiagnosticsService(resource=LazyResolvedResource(diagnostics_data_dir_factory))
    # tasks T3.11-T3.14: independent resource (repo_root/cfg needed directly,
    # not merely store/embedder) -- mirrors IndexingService's own docstring
    # rationale exactly; see StorageService's own docstring.
    storage_service = StorageService(
        resource=LazyResolvedResource(storage_resource_factory),
        # AMD10-100: coalescing/bounding for the three offloaded storage routes.
        singleflight=SingleFlight(limit=STORAGE_SINGLEFLIGHT_LIMIT, executor=executors.slow),
    )
    # tasks T3.6-T3.9: none of these four need a Store/Embedder -- see each
    # Service class's own docstring for its own bare-path/tuple resource shape.
    backup_service = BackupService(resource=LazyResolvedResource(backup_resource_factory))
    encryption_service = EncryptionService(resource=LazyResolvedResource(encryption_resource_factory))
    recovery_service = RecoveryService(resource=LazyResolvedResource(recovery_resource_factory))
    reset_service = ResetService(resource=LazyResolvedResource(reset_resource_factory))
    # AMD14-2 (USER rulings D122/D123/D124): none of the three Forget routes
    # need a Store/Embedder constructed here -- ForgetService mirrors
    # ResetService's own bare (repo, cfg) tuple resource shape exactly (see
    # ForgetService's own docstring). `singleflight` (SEC-FORGETSINGLEFLT-
    # 9.13.0-P2-001, AMD10-36): one instance per app, matching
    # query_singleflight/singleflight's own construction shape below exactly.
    forget_service = ForgetService(
        resource=LazyResolvedResource(forget_resource_factory),
        singleflight=SingleFlight(limit=FORGET_SINGLEFLIGHT_LIMIT, executor=executors.slow),
    )
    # task T3.15: no Store/Embedder needed -- mirrors BackupService's own
    # bare-tuple resource shape (see PortabilityService's own docstring).
    portability_service = PortabilityService(resource=LazyResolvedResource(portability_resource_factory))
    # task T3.28 (UI-84): no Store/Embedder needed -- mirrors ResetService's
    # own bare-tuple resource shape (see SiemExportConnectorService's own
    # docstring). siem_dashboard's three read routes need no Service
    # construction of their own (see this function's own docstring above).
    siem_export_connector_service = SiemExportConnectorService(
        resource=LazyResolvedResource(siem_export_connector_resource_factory)
    )
    # P3 wave P3-I dispatch group I-B (task T3.27, closing IMPL-005): no
    # LazyResolvedResource wrapper here -- mirrors ProfileService's/
    # NotificationService's own bare-conn_factory shape (a raw control.db
    # connection, not an Embedder). repo_root/config carried alongside both
    # conn factories -- ThemeService's own docstring.
    theme_service = ThemeService(
        conn_factory=theme_conn_factory,
        brain_conn_factory=theme_brain_conn_factory,
        repo_root=Path(repo_root),
        config=config,
    )
    # task T10.1 (Amendment 4): no LazyResolvedResource, no injectable
    # factory seam -- a bare repo_root Path, mirroring MemoryService's/
    # NotificationService's own plain-Path fields exactly (see
    # SessionDigestService's own docstring for why this domain needs no
    # seam at all).
    session_digest_service = SessionDigestService(repo_root=Path(repo_root))

    routes = (
        [Route(f"{API_V1_PREFIX}/health", _health, methods=["GET"])]
        + auth_routes()
        + event_routes()
        + retrieval_routes()
        + graph_routes()
        + memory_routes()  # task T2.4 -- POST /api/v1/memory/remember, mutate-class
        + research_routes()  # task T2.5 -- POST /api/v1/research/search, reuses retrieval.run_query
        + notification_routes()  # task T2.11 -- GET history + 3 mutate routes
        + indexing_routes()  # tasks T3.4-T3.5, extended T3.11-T3.14 -- rebuild(mutate) + dry-run/freshness(read)
        + release_routes()  # tasks T3.4-T3.5 -- POST /api/v1/release/check, read-class, reuses app.state.retrieval
        + profile_routes()  # task T3.21 -- GET /api/v1/profile + 2 mutate routes (preferences, password)
        + cache_routes()  # tasks T3.11-T3.14 -- GET status(read) + POST clear(mutate), reuses app.state.retrieval
        + diagnostics_routes()  # tasks T3.11-T3.14 -- 4 read routes (doctor/dedup/integrity/posture)
        + storage_routes()  # tasks T3.11-T3.14 -- POST compact(mutate) + GET budgets/eviction-preview(read)
        + backup_routes()  # tasks T3.6-T3.9 -- GET list(read) + POST restore(destructive)
        + encryption_routes()  # tasks T3.6-T3.9 -- GET key-status(read) + POST key(destructive)
        + recovery_routes()  # tasks T3.6-T3.9 -- GET diagnose(read) + POST repair-high-water(destructive)
        + reset_routes()  # tasks T3.6-T3.9 -- POST orphans(destructive)
        + forget_routes()  # AMD14-2 -- POST preview(read) + POST forget(destructive) + POST undo(mutate)
        + portability_routes()  # task T3.15 -- GET status(read) + POST snapshot/export(break_glass) + POST memory/export(mutate)
        + siem_dashboard_routes()  # task T3.28 (UI-81) -- 3 GET routes (timeline/gate-audit/export-status), read-class
        + siem_export_connector_routes()  # task T3.28 (UI-84) -- 7 routes (consent/CRUD/test-send), mutate-class + targeted step-up
        + theme_routes()  # P3 wave P3-I dispatch group I-B (task T3.27, closing IMPL-005) -- 11 routes (accent/gallery/validate/inspect/preview/install/activate/deactivate/remove/revert)
        + session_digest_routes()  # task T10.1 (Amendment 4) -- GET /api/v1/mission-control/session-digest, read-class
    )
    resolved_static_dir = _resolve_static_dir(static_dir)
    if resolved_static_dir is not None:
        # Appended LAST -- see `_build_spa_routes()`'s own docstring for why
        # this ordering is what keeps every existing `/api/v1/*` route
        # (matched earlier in this same list) from ever being shadowed.
        routes = routes + _build_spa_routes(resolved_static_dir)
    exception_handlers = {CortexUIError: _cortex_ui_error_handler}
    # Task IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001 piece 3 ("launcher skip-open
    # when a tab revives"): created here, BEFORE the `Middleware(...)` list
    # below, and threaded into `FirstRequestSignalMiddleware` via
    # constructor injection (see that class's own docstring for why -- a
    # `Middleware` entry is constructed before the `Starlette` app object it
    # wraps exists, so this event cannot be looked up FROM `app.state`
    # inside the middleware itself). Also stashed on `app.state` below so
    # `cortex_ui.launcher._post_ready()` can reach the SAME object.
    first_request_event = asyncio.Event()
    # CorrelationIdMiddleware is the outermost layer (task UI-24) --
    # HTTPSecurityMiddleware remains the outermost SECURITY-relevant layer
    # (first to see raw request headers for Host/Origin/Sec-Fetch-Site
    # checks; correlation-id tagging never inspects or alters that
    # decision). See cortex_ui.service.api.CorrelationIdMiddleware's own
    # docstring for the full ordering rationale. FirstRequestSignalMiddleware
    # sits BETWEEN the two -- still outside HTTPSecurityMiddleware, so it
    # fires even on a request that layer goes on to reject (a Host/Origin-
    # rejected probe from a reviving tab still proves the server is alive,
    # which is exactly what this signal exists to detect).
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-001): the store-wide admission gate,
    # one per app. Its JOB hold is DERIVED from the JobManager (no token to
    # leak); `StoreGateMiddleware` sits INSIDE `HTTPSecurityMiddleware` (last in
    # this list = innermost) so a rejected or unauthenticated request never
    # reaches it, and it owns the scope slot the READ tokens are released from.
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-007, Megumi condition 7): the per-install SERVICE lock is
    # taken BY DEFAULT and fails closed (`ServiceLockHeld`) -- before the gate exists. `service_lock`
    # may be `NO_SERVICE_LOCK` (the explicit test opt-out), `ACQUIRE_SERVICE_LOCK`, or a lock the real
    # launcher already took before it bound the socket. A data directory that does not exist yet
    # defers the acquisition to the first startup handler (the lock never creates the directory).
    service_lock_state = _svc_lock.resolve_for_app(service_lock, repo_root, config)
    store_gate = StoreGate()
    store_gate.bind_service_lock_reporter(service_lock_state.reported)
    store_gate.bind_job_probe(lambda: job_manager.has_active_job("index"))
    # ISS-BACKUPADVISORYSTALL-9.13.0-001: in-process advisory writes (query cache,
    # recall stamp, install stamp) are skipped exactly while this gate holds a COPY
    # or REPLACE -- derived from gate state, never a toggled flag.
    from cortex import advisory as _advisory

    _advisory.bind(store_gate.advisory_suspended)
    # AMD10-102a2: the locked-store mapping consults this to tell "indexing right now" from an outage.
    bind_index_activity_probe(indexing_service.index_busy)
    middleware = [
        Middleware(CorrelationIdMiddleware),
        Middleware(FirstRequestSignalMiddleware, event=first_request_event),
        Middleware(HTTPSecurityMiddleware, policy=security_policy),
        Middleware(StoreGateMiddleware, gate=store_gate),
    ]
    app = Starlette(routes=routes, exception_handlers=exception_handlers, middleware=middleware)
    app.state.auth = auth_service
    # ISS-UICOOKIESHARE-9.13.1-P2-001: browsers do not separate cookies by port, so each server names its own.
    app.state.session_cookie_name = session_cookie_name_for(security_policy)
    app.state.authz = authz_service
    app.state.events = events_service
    app.state.jobs = job_manager  # task AMD10-22
    app.state.store_gate = store_gate  # AMD10-102a1
    app.state.service_lock_state = service_lock_state  # AMD10-102a1: keeps the lock referenced for the app's life
    app.state.health_status_factory = health_status_factory
    # ISS-CORTEXINDEXBLOCKSUI-9.13.0-001: last-known-good `/api/v1/health`
    # body + its wall-clock capture time, consulted ONLY by
    # `_degraded_status_for_bounded_wait()` when a request's bounded wait
    # for a fresh status times out. `None` until the first successful
    # health build this process instance completes.
    app.state.health_cache = {"status": None, "at": None}
    # SEC-CORTEXFLAPPING-9.13.0-P2-001: one `SingleFlight` instance per app
    # (never shared across apps -- each `create_app()` call, including every
    # independent test app, gets its own coalescing/bounding state), see the
    # block comment above `_HEALTH_SINGLEFLIGHT_LIMIT`.
    app.state.health_singleflight = SingleFlight(limit=_HEALTH_SINGLEFLIGHT_LIMIT, executor=executors.fast)
    app.state.executors = executors  # AMD10-116: shut down by the `shutdown` handler below
    # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115): the lane registry behind
    # `singleflight.offload_blocking()` -- dry-run, Gate 4, backup create/restore,
    # diagnostics, portability exports. Lanes run on `executors.slow`.
    app.state.offload = BlockingOffload(executors.slow)
    app.state.retrieval = retrieval_service
    app.state.shared_embedder = shared_embedder  # ISS-SHAREDEMBEDDER-9.13.0-001
    app.state.graph = graph_service
    app.state.memory = memory_service  # task T2.4
    app.state.notifications = notification_service  # task T2.11
    app.state.indexing = indexing_service  # tasks T3.4-T3.5
    app.state.profile = profile_service  # task T3.21
    app.state.diagnostics = diagnostics_service  # tasks T3.11-T3.14
    app.state.storage = storage_service  # tasks T3.11-T3.14
    app.state.backup = backup_service  # tasks T3.6-T3.9
    app.state.encryption = encryption_service  # tasks T3.6-T3.9
    app.state.recovery = recovery_service  # tasks T3.6-T3.9
    app.state.reset = reset_service  # tasks T3.6-T3.9
    app.state.forget = forget_service  # AMD14-2
    app.state.backup_status_checker = backup_status_checker  # tasks T3.6-T3.9
    # tasks T3.17-T3.20 (Vault: Encryption/Recovery/Backup/Reset): a NEW,
    # additive seam -- `POST /api/v1/reset/factory`
    # (cortex_ui/service/api/reset.py::_reset_factory) needs a control.db
    # connection and, until this task, `control_conn_factory` was reachable
    # ONLY via `AuthService`'s own private `_conn_factory` attribute.
    # Storing the SAME factory directly on `app.state` (rather than reaching
    # into `auth_service`'s private internals) matches this module's own
    # established "each new seam gets its own `app.state.*` slot" convention.
    app.state.control_conn_factory = control_conn_factory  # tasks T3.17-T3.20
    app.state.portability = portability_service  # task T3.15
    # task T3.28 (UI-84): SiemDashboardService needs no app.state.* slot of
    # its own (see this function's own docstring) -- only the export
    # connector's Service carries state.
    app.state.siem_export_connector = siem_export_connector_service  # task T3.28 (UI-84)
    app.state.themes = theme_service  # P3 wave P3-I dispatch group I-B (task T3.27, closing IMPL-005)
    app.state.session_digest = session_digest_service  # task T10.1 (Amendment 4)
    app.state.first_request_event = first_request_event
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-003): every store-bearing resource, so a REPLACE
    # (restore, reset) can invalidate them all. The shared Embedder is deliberately NOT in this
    # list: it does not depend on the store file and rebuilding it costs seconds (the row 118 bar).
    app.state.store_resources = _collect_store_resources(
        [retrieval_resource, store_only_resource],
        [
            graph_service, memory_service, indexing_service, diagnostics_service, storage_service,
            backup_service, encryption_service, recovery_service, reset_service, forget_service,
            portability_service,
        ],
        exclude=shared_embedder,
    )
    app.state.invalidate_store_state = lambda: _invalidate_store_state(app)
    app.state.restore_degraded = None
    # ISS-LANECOLDSTART-9.13.0-001: see `_warm_posture_cache_on_startup()`'s
    # own docstring above for the full rationale -- registered as the
    # first `startup` handler this module has ever added (every prior
    # `add_event_handler()` call in this function was `"shutdown"` only).
    # AMD10-95 remediation round 1 (SEC-POSTUREWARM-9.13.0-P2-001): only
    # register this handler when the caller wants it -- see
    # `warm_posture_cache_on_startup`'s own docstring paragraph above for
    # why a caller would ever pass `False`.
    # AMD10-102a1 (Megumi condition 3 / delta item 10): a restore that was interrupted is reconciled
    # BEFORE anything else starts (first startup handler), in the exact-state table only.
    # The service lock's own startup step comes FIRST: a deferred acquisition, the first self-check
    # (a failure aborts the start) and the 30 s timer, all before a restore is reconciled or a route serves.
    app.add_event_handler("startup", _svc_lock.make_startup_handler(app, service_lock_state, repo_root, config))
    app.add_event_handler("startup", _make_restore_reconcile_handler(app))
    if warm_posture_cache_on_startup:
        app.add_event_handler("startup", _warm_posture_cache_on_startup)
    if keep_posture_warm_on_startup if keep_posture_warm_on_startup is not None else ambient_default_intent:
        _posture_keepwarm = _PostureKeepWarm()
        app.add_event_handler("startup", _posture_keepwarm.start)
        app.add_event_handler("shutdown", _posture_keepwarm.stop)
    # AMD10-116 (M1): the real server builds the retrieval resource before it
    # accepts a request -- see the block comment above
    # `_PREWARM_STARTUP_WAIT_SECONDS`. Follows `ambient_default_intent` unless
    # the caller forces it either way.
    if prewarm_retrieval_on_startup if prewarm_retrieval_on_startup is not None else ambient_default_intent:
        app.add_event_handler(
            "startup",
            _make_retrieval_prewarm_handler(
                app,
                # Only a REAL (default) retrieval factory can start a model
                # download; an injected one (every test seam) cannot.
                model_must_be_local=not retrieval_factory_injected,
                repo_root=repo_root,
                config=config,
            ),
        )
    # AMD10-102a2: a running rebuild job is asked to stop FIRST and given a bounded time (15 s, async, so the loop is
    # never blocked) to leave its window, before any pool or lock it uses is torn down; the handler returns
    # regardless of whether it left (a stuck thread is a daemon and its index.lock goes stale in at most 900 s).
    app.add_event_handler("shutdown", make_index_job_shutdown_handler(app))
    app.add_event_handler("shutdown", lambda: unbind_index_activity_probe(indexing_service.index_busy))
    app.add_event_handler("shutdown", auth_service.invalidate_all_sessions)
    app.add_event_handler("shutdown", lambda: _advisory.unbind(store_gate.advisory_suspended))
    # UI-64 (Toji finding IMPL-002 fix, 2026-08-12): `events.py`'s own
    # module docstring (LIFECYCLE CLEARING section) documents this exact
    # wiring for the session-scoped SSE replay-buffer registry, matching
    # the `auth_service.invalidate_all_sessions` precedent immediately
    # above -- a prior UI-64 draft's docstring claimed this line already
    # existed before it actually did; it now does.
    app.add_event_handler("shutdown", events_service.replay_buffers.clear_all)
    # AMD10-116: last, so nothing above can still be waiting on a pool when it
    # is shut down. `wait=False` inside: shutdown returns at once, but a hung
    # worker thread is still joined at interpreter exit (see ServiceExecutors).
    app.add_event_handler("shutdown", executors.shutdown)
    # Last of all: the service lock outlives every worker the service started.
    app.add_event_handler("shutdown", _svc_lock.make_shutdown_handler(service_lock_state))
    return app
