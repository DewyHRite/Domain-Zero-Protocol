"""cortex_ui.service.api.siem_dashboard -- SIEM dashboard routes, UI-81
ONLY (task T3.28, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-
ship, plan row "SIEM dashboard/export UX (USER-ruled IN): UI-81 timeline/
gate-audit/canned-alerts/export-status"). Backs `frontend/cortex-ui/src/
screens/siem/SiemDashboardScreen.tsx`.

SPLIT FROM UI-84 (2026-08-19, mid-session): mirrors
`cortex_ui/facade/siem_dashboard.py`'s own module docstring SPLIT FROM
UI-84 section exactly, at the route layer. This module contains ONLY
`read`-class routes over local data -- it performs no outbound network
action, directly or transitively, and imports nothing from `cortex_ui.
facade.siem_export_connector` or `cortex_ui.service.api.
siem_export_connector`. UI-84's own routes (consent, destination CRUD,
test-send -- the surfaces that use or expand the outbound path governed by
`SEC-SIEM-9.13.0-001`/C2/C3/C5) live entirely in
`cortex_ui/service/api/siem_export_connector.py`, a sibling this module
never imports. Deleting that sibling file (plus its own facade/frontend/
test files and one route-registration line in `create_app()`) removes
UI-84 completely without touching a single line here.

Closes `IMPL-007` (2026-08-19 Toji delta audit, HIGH) for its UI-81 half:
"SIEM dashboard work has no API or frontend vertical" -- `create_app()`
imported and mounted no SIEM dashboard route, and the facade's own
referenced test/route/frontend paths did not exist. This module is that
missing route layer for the local-reads-only surfaces; see
`cortex_ui/facade/siem_dashboard.py`'s own module docstring for the paired
facade-side fix (`IMPL-008` ordering).

NOT WIRED INTO `create_app()` BY THIS TASK (disclosed, matches this wave's
own reconciler discipline): `cortex_ui/service/app.py` is a shared,
single-source-of-truth wiring surface this wave's dispatch explicitly
reserves for one designated reconciler task (T3.22/T3.23/T3.26/T3.27),
never for the individual dispatch groups landing routes/facades this same
wave. `siem_dashboard_routes()` below returns the real `list[Route]` this
module contributes -- byte-for-byte the same `*_routes() -> list[Route]`
convention every sibling route module (`encryption.py`, `profile.py`,
`reset.py`, ...) already follows -- but the actual `app.routes.extend(...)`/
`app.state.siem_dashboard = SiemDashboardService(...)` call is STAGED as an
explicit, copy-pasteable block in this task's own dev-notes.md entry for the
reconciler to apply, exactly like every other concurrent route module this
wave. `tests/cortex_ui/test_api_siem_dashboard.py` (this module's own test
suite) builds a real Starlette `Starlette(routes=siem_dashboard_routes(),
...)` test app directly, independent of `create_app()`, so this module's
own authz/response-contract correctness is fully, mechanically proven
without needing the reconciler's merge to land first.

THREE ROUTES, ALL `read`-CLASS (Gate 0 only, no CSRF, no step-up, no
consent gate -- none of that machinery is meaningful for a pure read):

  - `GET /api/v1/siem/timeline` -- wraps `cortex_ui.facade.siem_dashboard.
    list_siem_timeline`. Response: `{"events": [...]}`, newest-first
    (`IMPL-008` fix).
  - `GET /api/v1/siem/gate-audit` -- wraps `list_siem_gate_audit`.
    Response: `{"events": [...]}`, newest-first, `event_class == "gate"`
    only.
  - `GET /api/v1/siem/export-status` -- wraps `list_export_status`.
    Response: `{"destinations": [...]}` -- each entry carries `tls_verify`
    (C5's own backend evidence field; the frontend renders the persistent
    TLS-off banner from this). Degrades honestly to `destinations: []` on
    an install with none configured, including one where UI-84 has been
    entirely removed -- this route requires nothing from that sibling.

D11 (governing decision): this module never imports or references
`siem_events` in any form -- both timeline routes reach `siem_events` data
exclusively through the facade's own `list_siem_timeline`/`list_siem_gate_
audit`, which themselves call ONLY `audit.py`'s read primitives (see the
facade module's own D11 section). `tests/cortex_ui/test_api_siem_dashboard.
py::TestD11NoDirectSiemEventsWrite` proves this at the grep level, matching
`cortex_ui/service/api/encryption.py`'s own established D11 test pattern.

LOCAL-ONLY (governing the new USER directive, "all aspects of the Cortex UI
must stay local so external users are protected"; condition `LOCAL-1`, a
repo-wide static gate the reconciler/T3.31 owns): this module performs no
outbound network I/O of any kind -- no `requests`/`urllib.request`/`httpx`/
`aiohttp`/`http.client`, no raw `socket`/`ssl` client connect, anywhere in
this file. It reads `control.db` only, via the existing `app.state.
control_conn_factory` seam.

RESOURCE CONSTRUCTION -- mirrors `cortex_ui.service.api.reset.ResetService`:
the `control.db` connection is obtained fresh, once per request, via the
ALREADY-EXISTING `request.app.state.control_conn_factory` seam
(`cortex_ui.service.app.create_app()`'s own T3.17-T3.20 addition) -- closed
in a `finally` block before each route returns, matching `profile.py`'s own
CONNECTION LIFECYCLE discipline. No `LazyResolvedResource`/install-id
resolution is needed here at all (unlike the UI-84 sibling) -- none of
these three routes writes anything, so none needs an `install_id`.
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.siem_dashboard import (
    SiemEventsRequest,
    list_export_status,
    list_siem_gate_audit,
    list_siem_timeline,
)
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError

__all__ = [
    "SiemDashboardService",
    "siem_dashboard_routes",
]

_TIMELINE_PATH = "/api/v1/siem/timeline"
_GATE_AUDIT_PATH = "/api/v1/siem/gate-audit"
_EXPORT_STATUS_PATH = "/api/v1/siem/export-status"


class SiemDashboardService:
    """Per-app configuration marker `create_app()` (via the reconciler's
    STAGED merge -- see module docstring) may store at
    `app.state.siem_dashboard`. Carries NO state of its own -- unlike the
    UI-84 sibling's `SiemDashboardConnectorService`, none of these three
    read routes needs install-id resolution or any other per-app resource,
    so this class exists only so `create_app()` has a consistent
    `app.state.*` marker to set if a future read route here ever needs one
    (kept for naming symmetry with every sibling `*Service` class in this
    package, not because a field is needed today)."""


def _control_conn(request: Request):
    """Opens a fresh `control.db` connection via the ALREADY-EXISTING
    `app.state.control_conn_factory` seam -- see module docstring's
    RESOURCE CONSTRUCTION section."""
    return request.app.state.control_conn_factory()


async def _timeline(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_siem_timeline)

    conn = _control_conn(request)
    try:
        result = list_siem_timeline(SiemEventsRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"events": result.events})


async def _gate_audit(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_siem_gate_audit)

    conn = _control_conn(request)
    try:
        result = list_siem_gate_audit(SiemEventsRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"events": result.events})


async def _export_status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_export_status)

    conn = _control_conn(request)
    try:
        result = list_export_status(SiemEventsRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"destinations": result.destinations})


def siem_dashboard_routes() -> "list[Route]":
    """The three UI-81 read routes this module contributes to
    `create_app()`, matching every sibling `*_routes() -> list[Route]`
    convention. NOT mounted by this task -- see module docstring's own NOT
    WIRED section; this function is what the reconciler's STAGED merge
    (dev-notes.md) calls."""
    return [
        Route(_TIMELINE_PATH, _timeline, methods=["GET"]),
        Route(_GATE_AUDIT_PATH, _gate_audit, methods=["GET"]),
        Route(_EXPORT_STATUS_PATH, _export_status, methods=["GET"]),
    ]
