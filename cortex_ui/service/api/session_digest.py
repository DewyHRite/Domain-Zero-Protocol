"""cortex_ui.service.api.session_digest -- `GET /api/v1/mission-control/
session-digest` route (task T10.1, v9.13.0 dzp-train
`train_20260817T210601Z_cortex-ui-full-ship`, Amendment 4).

Governing design ruling (Nobara, 2026-08-22): `.protocol-state/pending-
appends/2026-08-22-nobara-session-digest-design.md` Sec2 (API route: "read-
`class` per `profile.py`'s own Gate-0-only precedent -- no CSRF needed for
a read", "response body mirrors the facade result 1:1"), Sec4 (state/error
mapping). Megumi plan-review conditions (2026-08-22, BINDING):

  1. UTC-consistent, degenerate-safe gap math -- discharged at the facade
     layer (`cortex_ui/facade/session_digest.py`'s own docstring).
  2. No partial-result leakage on error paths -- discharged here: this
     route's `try` block never partially constructs `_session_digest_
     envelope()` before an exception is raised; every `except` branch
     raises a fresh `CortexUIError` (mapped by `_cortex_ui_error_handler`
     to `{"error": {"code": ...}}` ONLY) instead of returning anything.
  3. Scoping-leak regression, BLOCKING -- discharged here: `_session_digest_
     envelope()` below is a HAND-ENUMERATED dict literal of exactly the six
     `SessionDigestResult` field names, never `dataclasses.asdict()`/`vars()`
     (which would silently forward any FUTURE field the dataclass gains
     straight to the wire without a review) -- see the test module's own
     scoping-leak regression test.

ONE ROUTE, MATCHES THE LEDGER ROW EXACTLY: `GET /api/v1/mission-control/
session-digest` -- `read`-class (Gate 0 only, matches `GET /api/v1/profile`'s
own precedent in `cortex_ui/service/api/profile.py`).

ERROR MAPPING (disclosed, flagged for Megumi review -- see `cortex_ui.
facade.session_digest`'s own module docstring ERROR MAPPING section for the
full reasoning): `SessionDigestSourceUnavailableError`/`SessionDigestSource
MalformedError` (missing file / malformed JSON) both map to `ErrorCode.
CORTEX_DEGRADED` (503) -- the closed Sec11.2 taxonomy's closest existing
member for "a real, known condition that is neither a validation failure
nor a genuinely unexpected internal fault", mirroring `cortex_ui.service.api
.map_cortex_exception_to_error_code`'s own identical "closest existing
taxonomy member" reasoning for its `CortexError` catch-all branch. This is
reused here for a NON-Cortex data source (Domain Zero Protocol's own
session-tracking state, not DZP Cortex's semantic-memory store) -- a
disclosed semantic stretch, not a hidden one; there is no dedicated
"session-tracking source degraded" code in the closed 20-code taxonomy, and
`INTERNAL_FAILURE` (the only OTHER plausible catch-all) maps to HTTP 500,
which the plan-review condition explicitly forbids for this exact
missing-file/malformed-JSON case ("never raw 500"). Any OTHER, genuinely
unrecognized exception still falls through to `map_cortex_exception_to_
error_code()`'s own catch-all (`INTERNAL_FAILURE`, 500) -- that path is
reserved for truly unexpected failures, never this route's two disclosed,
anticipated conditions.

NO AUTHZ FACTORY SEAM NEEDED (disclosed divergence from every OTHER
Phase-4 business route's own injectable `*_resource_factory`/`*_conn_
factory` convention): `SessionDigestService` below carries a single bare
`repo_root: Path` -- no `LazyResolvedResource` wrapper (there is no
model-weight/Store/Embedder construction cost to amortize; a JSON-file
read is cheap on every call, matching `cortex_ui.facade.session_digest`'s
own module docstring reasoning for why this facade has no typed-stub
phase-gate either) and no `None`-checked injectable factory `create_app()`
resolves lazily (`repo_root` is already a plain, eagerly-available value
at `create_app()` call time for every OTHER service too -- e.g. `Memory
Service`'s/`NotificationService`'s own `repo_root=Path(repo_root)` fields,
which are likewise never behind a seam). Tests exercise different
`project-state.json` fixture states directly on `tmp_path`, matching this
module's own facade-level test precedent, rather than injecting a fake
factory.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.session_digest import (
    SessionDigestRequest,
    SessionDigestResult,
    SessionDigestSourceMalformedError,
    SessionDigestSourceUnavailableError,
    get_session_digest,
)
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode

__all__ = [
    "SessionDigestService",
    "session_digest_routes",
]


@dataclass
class SessionDigestService:
    """Per-app configuration `create_app()` stores at `app.state.
    session_digest`. See module docstring's NO AUTHZ FACTORY SEAM NEEDED
    section for why this is a bare `repo_root: Path`, not a
    `LazyResolvedResource`-wrapped seam like every other business-route
    service in this package."""

    repo_root: Path


def _session_digest_envelope(result: SessionDigestResult) -> dict:
    """HAND-ENUMERATED, exactly the six `SessionDigestResult` field names --
    deliberately never `dataclasses.asdict()` (Megumi plan-review Condition
    3, BLOCKING: a future field added to the dataclass without an explicit
    review of THIS function would otherwise reach the wire automatically)."""
    return {
        "current_session_start": result.current_session_start,
        "previous_session_end": result.previous_session_end,
        "previous_session_duration_minutes": result.previous_session_duration_minutes,
        "previous_session_breaks": result.previous_session_breaks,
        "previous_session_alerts": result.previous_session_alerts,
        "is_first_session": result.is_first_session,
    }


async def _get_session_digest(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3 -- matches `GET /api/v1/
    # profile`'s own precedent, `cortex_ui/service/api/profile.py::_get_
    # profile`).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_session_digest)

    service: SessionDigestService = request.app.state.session_digest
    try:
        result = get_session_digest(SessionDigestRequest(repo_root=service.repo_root))
    except (SessionDigestSourceUnavailableError, SessionDigestSourceMalformedError) as exc:
        # Missing file / malformed JSON -- degraded, NEVER a raw 500 (plan-
        # review condition, mandated test). See module docstring's ERROR
        # MAPPING section. No partial result is ever constructed on this
        # path (Condition 2) -- `result` above never gets assigned.
        raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(_session_digest_envelope(result))


def session_digest_routes() -> "list[Route]":
    """The one route this module contributes to `create_app()`, matching
    every sibling route module's own `*_routes()` -> `list[Route]`
    convention."""
    return [
        Route("/api/v1/mission-control/session-digest", _get_session_digest, methods=["GET"]),
    ]
