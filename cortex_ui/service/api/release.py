"""cortex_ui.service.api.release -- `POST /api/v1/release/check` (tasks
T3.4-T3.5, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship,
plan row 88: "Workflows: Rebuild an index; Prepare a release (inventory gap,
added) ... route wiring tests; workflow e2e"). Also the route T3.16's own
plan row ("Vault: Release readiness (trust floor: Cortex-domain release/
release-check only)") is scoped to reuse, per that row's own "same dir +
`release.py` route" wording -- this module's route is generic (not
Guided-Workflows-specific), built to serve both consumers.

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes -- `read` requires only
Gate 0, owner login), Sec10 (Release domain: "go/no-go and release-check
with server-enforced trust floor").

FACADE ALREADY WIRED -- NO STUB FLIP IN THIS TASK: `cortex_ui/facade/
release.py::go_no_go` is decorated `@capability("read")` with `wired=True`
(the module's own default, verified directly by reading that file), calling
the real `cortex.release.compute_go_no_go` domain function. This task's own
job is the missing HTTP route layer, not a facade backend flip.

CAPABILITY-CLASS DETERMINATION (disclosed): `go_no_go` is `read`-class --
"pure observation over recorded release evidence," per that facade module's
own docstring, no durable side effect. Per design §3.7 G2, the Guided
Workflows wizard for "Prepare a release" therefore sets `requiresConfirmation
=false` too -- there is no destructive-class confirmation surface to compose
in, and no step-up verification duty applies (that duty is scoped to
`destructive`/`break_glass`-class capabilities only).

TRUST FLOOR SCOPE (disclosed, T3.16's own plan row: "trust floor:
Cortex-domain release/release-check only"): this route wraps EXACTLY the
Cortex-domain go/no-go check `cortex.release.compute_go_no_go` already
enforces (SEC-GRAPH-002: 'untrusted' is rejected). It never touches DZP
repo-level release tooling (`scripts/distro/*`) -- deliberately out of
scope, not an oversight. SEC-GRAPH-002's rejection is NOT re-implemented or
duplicated here: `compute_go_no_go` returns it as `{"status": "error",
"error_kind": "trust_floor", "message": ...}`, part of the ordinary verdict
dict, not raised as a Python exception -- this route therefore does no
special-case handling for it at all, simply returning whatever verdict dict
comes back inside the `{"verdict": {...}}` envelope, exactly like every
other (non-error) verdict shape. Duplicating the 'untrusted' check at this
layer would risk the two checks drifting; the single source of truth stays
inside the facade/domain layer, matching this codebase's established
"never re-derive security-sensitive logic in a second place" discipline
(`retrieval.py`'s own module docstring states the same principle for its
own STORE/EMBEDDER CONSTRUCTION section).

AUTHORIZATION (governing Sec6.3): `read`-class, gated via `cortex_ui.
service.authz.authorize()` -- ONLY Gate 0 (owner login) applies; no CSRF
token is required.

RESOURCE SHARING (mirrors `research.py`'s own `_get_store()` precedent
exactly, for the identical reason): `go_no_go` needs only a `Store` (no
`Embedder`), so this route reads `request.app.state.retrieval` -- the SAME
`RetrievalService`/`LazyResolvedResource` instance `create_app()` already
constructs for `/api/v1/retrieval/query` -- rather than constructing an
independent second `Store`. No NEW `cortex_ui.service.app` seam was needed
for this route at all (contrast `indexing.py`, which DOES need its own
independent resource because `IndexRequest` needs `repo_root`/`cfg`
directly, not merely a `Store`). `tests/cortex_ui/test_api_release.py::
TestSharedResource` proves this directly rather than assuming it, mirroring
`test_api_research.py::TestSharedResourceWithRetrieval`.

VALIDATION (defense-in-depth): `release_id` a non-empty string (required);
`trust`, when present, a non-empty string, threaded to `GoNoGoRequest.trust`
verbatim -- the facade's own comma-separated-token parsing
(`compute_go_no_go`'s own `trust.split(",")`) is the single source of truth
for what a valid token list looks like, not re-derived here. Omitted
defaults to `"trusted,semi"`, matching `GoNoGoRequest.trust`'s own facade
default exactly (never re-declared as a second literal that could drift --
`_DEFAULT_TRUST` below is read from that dataclass field's own default).

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_release.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level for both this
module and its wrapped facade (the literal table-name string is
deliberately absent from this module's own source, including this
docstring, so that grep check stays meaningful).
"""
from __future__ import annotations

import dataclasses

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.release import GoNoGoRequest, go_no_go
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.api.retrieval import RetrievalService, resolve_store_offloaded
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode

__all__ = ["release_routes"]

# Read from GoNoGoRequest's own dataclass field default -- never a second,
# independently-typed literal that could silently drift from the facade's
# own default (see module docstring's VALIDATION section).
_DEFAULT_TRUST: str = dataclasses.fields(GoNoGoRequest)[2].default


async def _read_json_body(request: Request) -> dict:
    """Duplicated from `retrieval.py`'s/`research.py`'s identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention (`authz.py`'s own docstring)."""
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


def _parse_check_body(body: dict) -> "tuple[str, str]":
    release_id = body.get("release_id")
    if not isinstance(release_id, str) or not release_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="release_id is required")

    trust = body.get("trust", _DEFAULT_TRUST)
    if not isinstance(trust, str) or not trust:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="trust must be a non-empty string")

    return release_id, trust


async def _get_store(request: Request):
    """AMD10-100 (SEC-CORTEXUILUCKYRESOLVE-9.13.0-P2-001): resolves the SAME
    cached `(store, embedder)` resource `retrieval.py::_query` reads, but OFF
    the event loop through the shared, coalesced, bounded
    `retrieval.resolve_store_offloaded()` (one construction for a cold burst
    across cache/diagnostics/research/release). Call only AFTER `authorize()`
    and inside the handler's own `try:`."""
    return await resolve_store_offloaded(request)


async def _check_release(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- see module docstring's
    # AUTHORIZATION section.
    await authorize(request, auth=auth, authz=authz, facade_fn=go_no_go)

    body = await _read_json_body(request)
    release_id, trust = _parse_check_body(body)

    try:
        store = await _get_store(request)
        result = go_no_go(GoNoGoRequest(store=store, release_id=release_id, trust=trust))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"verdict": result.verdict})


def release_routes() -> "list[Route]":
    """The release route this module contributes to `create_app()`,
    matching `retrieval.py`'s/`research.py`'s own `*_routes()` ->
    `list[Route]` convention."""
    return [Route("/api/v1/release/check", _check_release, methods=["POST"])]
