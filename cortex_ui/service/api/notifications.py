"""cortex_ui.service.api.notifications -- notification-history HTTP routes
(task T2.11, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship).

Governing plan row (`docs/superpowers/plans/2026-08-17-cortex-ui-full-ship-
train-plan.md` line 75): "Notification history route per D5 (ledger read +
mark-read/dismiss mutations)." Governing design decision D5 (verbatim): "the
8th gap outside the manifest's 7 -- backend ledger is real, no HTTP route
serves it. DESIGN-001's app-state layer needs backfill-on-load." Also
governed by D11: "No new vertical writes `siem_events` directly: all SIEM
emission via `audit.py::record_event()`" -- inapplicable here directly (this
route never touches `siem_events`), but its underlying principle ("one
writer choke point per ledger, never a second ad hoc write path") is exactly
why every route below calls `cortex.control.notifications`'s own real
CRUD -- via the `cortex_ui.facade.notifications` wrappers -- and never
constructs its own INSERT/UPDATE against `notification_events`/
`notification_read_state`.

FOUR ROUTES:

  - `GET  /api/v1/notifications/history` -- `read`-class (governing Sec6.3),
    Gate 0 only, no CSRF. Returns the ledger, newest-first, each event
    joined with its own read-state (`read`/`dismissed`) -- matches
    `frontend/cortex-ui/src/screens/shell/NotificationRow.tsx`'s own
    `NotificationEvent` wire-shape docstring field-for-field (that file's
    own comment: "mirrors, field-for-field, the REAL wire/storage shape...
    `read` is this component's OWN addition... the caller is expected to
    have already joined ledger + read-state"). `phase4-route-manifest.json`'s
    `notifications.center` entry explicitly declined to assume a route
    shape ("There is deliberately no ASSUMED route entry here... the
    frontend task itself declined to invent one") -- this task is the FIRST
    to define this wire contract; there is no prior frontend assumption to
    reconcile against.
  - `POST /api/v1/notifications/{event_id}/read` -- `mutate`-class, CSRF
    required. Idempotent (a second call against an already-read event
    re-stamps `read_at_utc`, never errors) -- see `cortex_ui.facade.
    notifications.mark_notification_read`'s own docstring.
  - `POST /api/v1/notifications/read-all` -- `mutate`-class, CSRF required.
    `NotificationCenter.tsx`'s own `onMarkAllRead: () => void` prop takes no
    event id or instant -- this route computes `through` SERVER-SIDE (the
    newest ledger event's own `occurred_at`, or `utc_now_rfc3339()` if the
    ledger is empty), never trusting a client-supplied instant for the
    high-water mark (mirrors `cortex_ui.service.api.memory`'s own `agent`
    attribution precedent: a value that must not be client-forgeable is
    computed server-side, never read from the request body).
  - `POST /api/v1/notifications/{event_id}/dismiss` -- `mutate`-class, CSRF
    required. Optional JSON body `{"dismissed": bool}` (default `true`) --
    the single mutate route in this module that DOES read a body field,
    because dismiss is deliberately two-way (set AND clear) per `cortex.
    control.notifications.set_dismissed`'s own signature, unlike mark-read
    (one-way: there is no "mark unread" ledger operation to expose).

UNKNOWN event_id -> RESOURCE_NOT_FOUND (disclosed mapping, flagged for
Megumi review, per this codebase's established convention for a choice not
literally forced by the governing spec): `cortex.control.notifications.
mark_read()`/`set_dismissed()` raise `NotificationValidationError` (a
`cortex.errors.CortexError` subclass) for an unknown `event_id` -- the
SHARED `cortex_ui.service.api.map_cortex_exception_to_error_code()` has no
case for it and would fall through its `CortexError` catch-all to `CORTEX_
DEGRADED` (503), which is the wrong semantic here: nothing about Cortex is
degraded, the caller simply named an id that does not exist (evicted by the
200-event/30-day retention cap, or never real). This module therefore
catches `NotificationValidationError` LOCALLY, ahead of the shared mapper,
in exactly the two route handlers that can raise it for this one specific
reason (`_mark_read`/`_dismiss` -- never `_mark_all_read`, whose own
`through` value is server-computed, never client-supplied, so it can never
hit this same failure mode for a different reason). Mirrors `cortex_ui.
service.api.map_cortex_exception_to_error_code()`'s own "order matters: more
specific codes are checked before the broader catch-all" discipline, applied
here at the route layer instead of the shared mapper because this specific
narrowing (unknown-event_id -> not-found) is true for THESE two call sites
only, not for every `NotificationValidationError` a hypothetical future
caller of `cortex.control.notifications` might raise.

CONNECTION LIFECYCLE -- mirrors `cortex_ui.service.auth.AuthService._conn()`
exactly (NOT `cortex_ui.service.api.LazyResolvedResource`'s cache-on-success
pattern `retrieval.py`/`graph.py`/`memory.py` use for an `Embedder`, real
model-weight cost this domain has none of): `NotificationService.conn_
factory()` is called fresh, once per request, and the returned `sqlite3.
Connection` is closed in a `finally` block before the route returns --
cheap to open repeatedly against the same on-disk `control.db` file, exactly
as `auth.py`'s own module docstring states for its identical pattern.

TASKS T3.24-T3.25 EXTENSION (v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship): adds two further routes for
the twelve I7 `notifications.*` preference keys --

  - `GET  /api/v1/notifications/preferences` -- `read`-class, Gate 0 only.
    Wraps `cortex_ui.facade.notifications.get_notification_preferences`.
    Response: `{"preferences": {...twelve keys...}, "revision": N}`.
  - `POST /api/v1/notifications/preferences` -- `mutate`-class, Gate 0 +
    CSRF. Wraps `cortex_ui.facade.notifications.
    update_notification_preference`. Body: `{"key": str, "value": <bool|
    str>, "expected_revision": int}`. Response on success mirrors the GET
    envelope shape (the freshly resolved preferences after the write) --
    matches `cortex_ui.service.api.profile`'s own `POST /profile/
    preferences` envelope-reuse precedent exactly.

`NotificationService` gains `repo_root`/`config` fields for these two
routes ONLY (`resolve_effective_profile`/`update_preference` need them
directly, same as `cortex_ui.service.api.profile.ProfileService`'s own
identical two fields) -- the four pre-existing ledger routes above never
read either field, so this is a strictly additive change to the dataclass,
not a behavior change to any pre-existing route.

SCOPE IS SERVER-FIXED, ACTOR IS SERVER-FIXED (disclosed, mirrors `cortex_ui.
service.api.profile`'s own two identical precedents in SPIRIT, though not in
mechanism -- see the correction below): `_update_preferences()` always calls
`update_notification_preference()` with `actor="owner"`. Scope is fixed one
layer DOWN from where `cortex_ui.service.api.profile._update_preferences()`
fixes it: `cortex_ui.facade.notifications.UpdateNotificationPreferenceRequest`
has NO `scope` field at all (unlike `profile.py`'s sibling request type) --
`update_notification_preference()` hardcodes `scope=_profile.SCOPE_OWNER_
GLOBAL` internally, one call frame further in, before ever reaching `cortex.
control.profile.update_preference()`. This route must therefore never pass a
`scope=` keyword when constructing `UpdateNotificationPreferenceRequest`
(CODE-002, `audits/2026-08-19-toji-v9-13-0-recent-work-delta.md`: an earlier
revision of this route did exactly that, against a dataclass with no such
field, raising `TypeError` unconditionally for every write). A `"scope"`/
`"actor"` key present in the request body is, either way, simply never read.
These twelve keys have no project-override UI surface (addendum A5.8's own
table has no project-scope column), and this is a single-owner system with
no other authenticated actor identity ever surfaced over HTTP.

REVISION-CONFLICT RESPONSE SHAPE -- same disclosed narrower-than-Sec11.3
gap `cortex_ui.service.api.profile`'s own module docstring discloses for
its identical `ProfileRevisionConflictError` mapping: the stale write is
rejected deterministically with the `revision_conflict` code; the client
re-fetches `GET /api/v1/notifications/preferences` to obtain the latest
revision and retry, rather than receiving it inline on the 409.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.control.notifications import RETENTION_MAX_EVENTS
from cortex.errors import (
    NotificationValidationError,
    ProfileRevisionConflictError,
    ProfileUnknownScopeError,
    ProfileValidationError,
)
from cortex_ui.facade.notifications import (
    DismissNotificationRequest,
    GetNotificationPreferencesRequest,
    ListNotificationsRequest,
    MarkAllNotificationsReadRequest,
    MarkNotificationReadRequest,
    UpdateNotificationPreferenceRequest,
    dismiss_notification,
    get_notification_preferences,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    update_notification_preference,
)
from cortex_ui.service.api import map_cortex_exception_to_error_code, utc_now_rfc3339
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

__all__ = [
    "NotificationService",
    "default_notification_conn_factory",
    "notification_routes",
]

# Single-owner system -- see module docstring's SCOPE IS SERVER-FIXED,
# ACTOR IS SERVER-FIXED section; matches profile.py's own `_OWNER_ACTOR`.
_OWNER_ACTOR = "owner"


def default_notification_conn_factory(
    repo_root: "str | object", config: "dict | None"
) -> "Callable[[], sqlite3.Connection]":
    """Builds the LAZY `control.db` connection closure `create_app()` hands
    to `NotificationService` by default -- byte-for-byte the same shape as
    `cortex_ui.service.app._default_control_conn_factory()` (this route
    domain's connection target, `control.db`, is the SAME database
    `AuthService` already connects to). Deliberately its OWN function rather
    than a shared import: matches this codebase's established "each service
    module keeps its own small, self-contained default-factory helper"
    convention (`cortex_ui.service.api.memory.default_memory_resource_
    factory`/`cortex_ui.service.api.retrieval.default_retrieval_resource_
    factory`'s own precedent) rather than reaching into `app.py`'s
    underscore-prefixed internal. The `cortex.control.store` import happens
    INSIDE the closure, never at this function's call time -- so calling
    `create_app()` never touches `control.db` until an actual notifications
    route request reaches `NotificationService.conn_factory()`.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, condition C):
    `config` now self-heals to `cortex.config.load(repo_root)` when `None`,
    matching the already-safe convention `cortex_ui.service.app._default_
    control_conn_factory`'s own updated docstring names in full. `config={}`
    (explicit, non-`None`) is deliberately NOT self-healed -- see that
    docstring's same disclosed gap.
    """

    def _connect() -> "sqlite3.Connection":
        from cortex import config as _cfgmod
        from cortex.control import store as _control_store

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _control_store.connect(repo, cfg)

    return _connect


@dataclass
class NotificationService:
    """Per-app configuration `create_app()` stores at `app.state.
    notifications`, mirroring `MemoryService`'s/`RetrievalService`'s own
    `app.state.*` convention. `conn_factory` is called fresh per request
    (see module docstring's CONNECTION LIFECYCLE section) -- this dataclass
    carries no cached resource, unlike its `LazyResolvedResource`-backed
    siblings.

    `repo_root`/`config` (T3.24-T3.25 addition) mirror `ProfileService`'s
    own identical two fields -- needed directly by `resolve_effective_
    profile()`/`update_preference()`, not derivable from an open
    `sqlite3.Connection` alone. Default to `Path(".")`/`None` so every
    PRE-EXISTING `NotificationService(conn_factory=...)` call site (the
    four ledger routes' own tests) keeps working unchanged."""

    conn_factory: "Callable[[], sqlite3.Connection]"
    repo_root: Path = Path(".")
    config: "dict | None" = None


async def _read_json_body_or_empty(request: Request) -> dict:
    """Deliberately duplicated from `auth.py`'s/`authz.py`'s/`memory.py`'s
    identically-shaped private helper rather than imported -- matches those
    modules' own established per-module self-contained-helper precedent.
    UNLIKE those siblings, an EMPTY body is accepted here (returns `{}`) --
    `_dismiss()`'s body is wholly optional (defaults to `dismissed=true`
    when omitted), the only route in this module for which that is true."""
    raw = await request.body()
    if not raw:
        return {}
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


def _parse_limit_query(request: Request) -> "int | None":
    raw = request.query_params.get("limit")
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail=f"limit must be an integer, got {raw!r}"
        ) from None
    if value < 1 or value > RETENTION_MAX_EVENTS:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"limit must be between 1 and {RETENTION_MAX_EVENTS}, got {value}",
        )
    return value


def _parse_dismissed_body(body: dict) -> bool:
    if "dismissed" not in body:
        return True  # default: dismiss (the common case -- clearing is the explicit opt-in)
    value = body["dismissed"]
    if not isinstance(value, bool):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="dismissed must be a boolean when present"
        )
    return value


async def _history(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3) -- mirrors _health()'s/
    # retrieval.py's/graph.py's own first-statement convention.
    await authorize(request, auth=auth, authz=authz, facade_fn=list_notifications)

    limit = _parse_limit_query(request)

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        result = list_notifications(ListNotificationsRequest(conn=conn, limit=limit))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"events": result.events, "seen_through": result.seen_through})


async def _mark_read(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # mutate-class: CSRF required, governing Sec6.3 -- checked by authorize()
    # BEFORE any business logic below ever runs.
    await authorize(request, auth=auth, authz=authz, facade_fn=mark_notification_read)

    event_id = request.path_params["event_id"]

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        result = mark_notification_read(MarkNotificationReadRequest(conn=conn, event_id=event_id))
    except NotificationValidationError:
        # See module docstring's UNKNOWN event_id section -- checked ahead
        # of the shared map_cortex_exception_to_error_code() catch-all.
        raise CortexUIError(
            ErrorCode.RESOURCE_NOT_FOUND, detail=f"unknown event_id: {event_id!r}"
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(result.read_state)


async def _mark_all_read(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=mark_all_notifications_read)

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        # See module docstring's `read-all` bullet: `through` is ALWAYS
        # server-computed -- the newest ledger event's own occurred_at, or
        # "now" if the ledger is empty -- never read from the request body.
        latest = list_notifications(ListNotificationsRequest(conn=conn, limit=1))
        through = latest.events[0]["occurred_at"] if latest.events else utc_now_rfc3339()
        result = mark_all_notifications_read(
            MarkAllNotificationsReadRequest(conn=conn, through=through)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"seen_through": result.seen_through})


async def _dismiss(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=dismiss_notification)

    event_id = request.path_params["event_id"]
    body = await _read_json_body_or_empty(request)
    dismissed = _parse_dismissed_body(body)

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        result = dismiss_notification(
            DismissNotificationRequest(conn=conn, event_id=event_id, dismissed=dismissed)
        )
    except NotificationValidationError:
        # See module docstring's UNKNOWN event_id section.
        raise CortexUIError(
            ErrorCode.RESOURCE_NOT_FOUND, detail=f"unknown event_id: {event_id!r}"
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(result.read_state)


def _preferences_envelope(result) -> dict:
    """Shared response shape for `GET /notifications/preferences` and a
    successful `POST /notifications/preferences` -- mirrors `cortex_ui.
    service.api.profile._profile_envelope()`'s own identical role."""
    return {"preferences": result.preferences, "revision": result.revision}


def _parse_preference_body(body: dict) -> "tuple[str, object, int]":
    """Deliberately duplicated from `cortex_ui.service.api.profile._parse_
    preference_body`'s identically-shaped private helper rather than
    imported -- matches this codebase's established per-module self-
    contained-helper convention."""
    key = body.get("key")
    if not isinstance(key, str) or not key:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="key is required")
    if "value" not in body:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="value is required")
    value = body["value"]
    expected_revision = body.get("expected_revision")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="expected_revision (int) is required"
        )
    return key, value, expected_revision


async def _get_preferences(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_notification_preferences)

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        result = get_notification_preferences(
            GetNotificationPreferencesRequest(
                conn=conn, repo_root=service.repo_root, config=service.config
            )
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(_preferences_envelope(result))


async def _update_preferences(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=update_notification_preference)

    body = await _read_json_body_or_empty(request)
    key, value, expected_revision = _parse_preference_body(body)

    service: NotificationService = request.app.state.notifications
    conn = service.conn_factory()
    try:
        # scope/actor are ALWAYS server-fixed -- see module docstring's
        # SCOPE IS SERVER-FIXED, ACTOR IS SERVER-FIXED section. A "scope"/
        # "actor" key in `body` (if present) is never read.
        #
        # NO `scope=` kwarg here (CODE-002 fix, `audits/2026-08-19-toji-v9-
        # 13-0-recent-work-delta.md`): `UpdateNotificationPreferenceRequest`
        # is a frozen 7-field dataclass (conn, repo_root, config, key, value,
        # actor, expected_revision) -- it has NO `scope` field by design,
        # because `update_notification_preference()` (`cortex_ui.facade.
        # notifications`) already fixes `scope=_profile.SCOPE_OWNER_GLOBAL`
        # internally before calling `profile.update_preference()`. Passing an
        # eighth `scope=` keyword here raised `TypeError` unconditionally --
        # every notification-preference write failed before validation or
        # persistence ever ran. See `TestUpdatePreferencesRoute::
        # test_update_preferences_constructs_a_valid_request_object_not_a_
        # typeerror` (`tests/cortex_ui/test_api_notifications.py`) for the
        # regression test proving this against the REAL dataclass boundary.
        result = update_notification_preference(
            UpdateNotificationPreferenceRequest(
                conn=conn,
                repo_root=service.repo_root,
                config=service.config,
                key=key,
                value=value,
                actor=_OWNER_ACTOR,
                expected_revision=expected_revision,
            )
        )
    except ProfileRevisionConflictError:
        # See module docstring's REVISION-CONFLICT RESPONSE SHAPE section.
        raise CortexUIError(ErrorCode.REVISION_CONFLICT) from None
    except ProfileUnknownScopeError as exc:  # pragma: no cover - defensive, scope is server-fixed above
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except ProfileValidationError as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc)) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(_preferences_envelope(result))


def notification_routes() -> "list[Route]":
    """The six notification routes this module contributes to
    `create_app()` (four T2.11 ledger routes + two T3.24-T3.25 preference
    routes), matching `memory.py`'s/`graph.py`'s own `*_routes()` ->
    `list[Route]` convention."""
    return [
        Route("/api/v1/notifications/history", _history, methods=["GET"]),
        Route("/api/v1/notifications/{event_id}/read", _mark_read, methods=["POST"]),
        Route("/api/v1/notifications/read-all", _mark_all_read, methods=["POST"]),
        Route("/api/v1/notifications/{event_id}/dismiss", _dismiss, methods=["POST"]),
        Route("/api/v1/notifications/preferences", _get_preferences, methods=["GET"]),
        Route("/api/v1/notifications/preferences", _update_preferences, methods=["POST"]),
    ]
