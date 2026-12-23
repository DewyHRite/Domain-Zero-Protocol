"""cortex_ui.service.api -- API shell wiring (task UI-24, v9.13.0 Phase 3
close, governing Sec11.1/Sec11.2).

This is the "backend-only, running, authenticated, empty-of-business-
content /api/v1 shell" plan Sec2 describes for Phase 3's own closing row:
Phase 4's business routes attach here later; this module supplies the
cross-cutting shell primitives every one of those future routes will share,
so they are built ONCE, reviewed ONCE, and never reinvented per-route.

Five deliverables, each a direct transcription of one governing Sec11.1
contract-rule bullet:

  1. `API_V1_PREFIX` -- "Base path: /api/v1." A single source of truth
     `cortex_ui.service.app` now derives its own health-route path from,
     rather than a hand-typed literal (see that module's UI-24 extension
     note). `auth.py`'s `auth_routes()` and `events.py`'s `event_routes()`
     keep their own pre-existing hand-typed `"/api/v1/..."` literals
     unchanged -- retrofitting every already-shipped Phase-3 route module
     to import this constant is optional polish outside this (S)-sized
     task's scope; `tests/cortex_ui/test_api_shell.py`'s
     `TestApiV1PrefixWiring` suite instead proves the invariant
     STRUCTURALLY, against the real `create_app()` route table, so drift
     is still mechanically caught either way.

  2. `CorrelationIdMiddleware` -- "The server returns a correlation
     identifier safe for local diagnostics." See the class's own docstring
     for the full design rationale, in particular why the id is delivered
     as a response HEADER (`x-correlation-id`) rather than embedded in any
     JSON body: `app.py`'s `CortexUIError` handler and `http_security.py`'s
     own CSRF-rejection envelope are a pre-existing, cross-checked
     consistency invariant
     (`tests/cortex_ui/test_http_security.py::TestRejectionEnvelopeConsistency
     ::test_rejection_body_shape_matches_the_app_error_handler_envelope`);
     a header-only delivery satisfies Sec11.1 in full without reopening
     either module's already-tested body shape.

  3. `ERROR_HTTP_STATUS` / `ERROR_USER_MESSAGE` -- "the reviewed per-code
     HTTP status + user-message mapping is task UI-24's job" (`app.py`'s own
     UI-16-era docstring, written in anticipation of this task).
     `ERROR_HTTP_STATUS` is now the CANONICAL, single-source-of-truth home
     for the status mapping: `app.py`'s `_PROVISIONAL_STATUS_BY_CODE` name
     is kept (back-compat with the pre-existing test suite, which reads it
     by that name) but is now a plain alias -- `_PROVISIONAL_STATUS_BY_CODE
     = api.ERROR_HTTP_STATUS`, same dict object, not a hand-maintained copy
     that could drift. `ERROR_USER_MESSAGE` is new: governing Sec11.2's own
     closing sentence -- "The UI maps every code to a reviewed user
     message" -- assigns that mapping to the UI (frontend) layer, not the
     wire body; this module supplies the REVIEWED mapping FOR that future
     frontend/generated-types consumer (Sec11.1's "Enumerations and
     discriminated unions are generated into frontend types") without
     embedding message text in any HTTP response today.

  4. RFC 3339 UTC helper -- "Dates are RFC 3339 UTC instants in the
     contract." `utc_now_rfc3339()` / `RFC3339_UTC_PATTERN` duplicate the
     exact `%Y-%m-%dT%H:%M:%SZ` format `cortex_ui.service.jobs`'s and
     `cortex_ui.service.events`'s own `_utc_now_iso()` helpers already use
     -- this codebase's established per-module self-contained-helper
     convention (see `jobs.py`'s own docstring note citing `authz.py`'s
     `_read_json_body` precedent), not a new format invented here.

  5. Cursor pagination scaffold -- "Pagination has stable cursors and
     bounded page sizes." `DEFAULT_PAGE_SIZE` / `MAX_PAGE_SIZE` /
     `clamp_page_size()` / `encode_cursor()` / `decode_cursor()`. SCAFFOLD
     ONLY: no route calls any of these yet (no business routes exist until
     Phase 4, plan Sec2's own Phase-3/Phase-4 boundary) -- exercised
     directly by `tests/cortex_ui/test_api_shell.py` today, and by a real
     paginated route's own tests once one exists.

Also carries `StrictModel`/`LenientModel`'s sibling `cortex_ui.service.
schemas` package (task UI-24's other named deliverable, "unknown-field
rejection for security-sensitive operations") -- imported from there, not
duplicated here; see that package's own docstring.

TASK IMPL-CORTEXUIREAD-9.13.0-001 EXTENSION (v9.13.0, Phase 4 read-slice --
the first task to actually wire a `cortex_ui.facade` function to a live
HTTP route): adds two further cross-cutting shell primitives, per this
module's own stated purpose ("built ONCE, reviewed ONCE, and never
reinvented per-route") --

  6. `map_cortex_exception_to_error_code()` -- the ONE exception->ErrorCode
     mapping every facade-backed route (`cortex_ui/service/api/retrieval.py`,
     `.../graph.py`, and `cortex_ui.service.app._health`'s new real body)
     shares, so "what does a locked/unavailable/degraded Cortex brain map to
     over HTTP" is decided and reviewed exactly once, not independently
     per route (unlike this module's OTHER small helpers -- `_read_json_
     body`, `_utc_now_iso` -- which this codebase deliberately duplicates
     per-module as tiny, low-drift-risk helpers; this mapping is neither
     tiny nor low-risk to get subtly wrong in two different places, so it
     lives here instead, imported, not copied). See that function's own
     docstring for the exact, disclosed mapping table -- flagged for
     Megumi review directly, since none of it is spec-mandated verbatim.
  7. `LazyResolvedResource` -- a tiny "resolve once on success; retry on
     the NEXT call after a failure" cache, used by `retrieval.py`/`graph.py`
     to avoid rebuilding an expensive `Embedder` (model weights) on every
     single query request while still recovering automatically if a
     transient failure (e.g. an encryption-locked brain unlocked mid-
     session via the CLI in another terminal) later resolves, without
     requiring a `cortex-ui` service restart.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import math
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Final, Generic, Optional, Sequence, TypeVar, Union

from cortex.errors import CortexError, CortexKeyUnavailableError, QueryUnavailable
from cortex_ui.service.errors import CortexUIError, ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = [
    "API_V1_PREFIX",
    "CORRELATION_ID_HEADER",
    "new_correlation_id",
    "CorrelationIdMiddleware",
    "FirstRequestSignalMiddleware",
    "ERROR_HTTP_STATUS",
    "ERROR_USER_MESSAGE",
    "RFC3339_UTC_PATTERN",
    "utc_now_rfc3339",
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "clamp_page_size",
    "encode_cursor",
    "decode_cursor",
    "map_cortex_exception_to_error_code",
    "is_database_locked_error",
    "bind_index_activity_probe",
    "unbind_index_activity_probe",
    "LazyResolvedResource",
    "SHARED_EMBEDDER_BUILD_BACKOFF_SECONDS",
    "default_shared_embedder_factory",
    "store_only_dim",
]

# ---------------------------------------------------------------------------
# 1. Base path (governing Sec11.1: "Base path: /api/v1.")
# ---------------------------------------------------------------------------

API_V1_PREFIX: Final[str] = "/api/v1"


# ---------------------------------------------------------------------------
# 2. Correlation identifiers (governing Sec11.1: "The server returns a
#    correlation identifier safe for local diagnostics.")
# ---------------------------------------------------------------------------

CORRELATION_ID_HEADER: Final[bytes] = b"x-correlation-id"


def new_correlation_id() -> str:
    """Opaque per-request id. `uuid.uuid4().hex` matches `cortex_ui.service.
    watcher.ProtocolEventWatcher`'s own `id_factory` default -- no new id
    convention invented here; "safe for local diagnostics" per Sec11.1
    means unguessable-but-content-free, which a random UUID already is."""
    return uuid.uuid4().hex


class CorrelationIdMiddleware:
    """Pure ASGI middleware -- matching `cortex_ui.service.http_security.
    HTTPSecurityMiddleware`'s own precedent, deliberately never `starlette.
    middleware.base.BaseHTTPMiddleware`, so a streaming response (in
    particular `cortex_ui.service.events`'s authenticated SSE stream, task
    UI-23) is never buffered or reconstructed by this layer.

    Installed by `cortex_ui.service.app.create_app()` as the OUTERMOST
    entry of the `middleware=` list -- one layer further out than
    `HTTPSecurityMiddleware` (Starlette's own `Starlette.
    build_middleware_stack()` wraps `reversed(user_middleware)` around the
    router, so list index 0 is the outermost ASGI layer; verified directly
    against the pinned Starlette 0.50.0 source, not assumed). This ordering
    is deliberate, not incidental: it makes governing Sec11.1's "the server
    returns a correlation identifier" hold for EVERY response this service
    ever sends, including a request `HTTPSecurityMiddleware` rejects BEFORE
    routing ever runs (a CSRF/Host/Origin rejection is exactly the kind of
    event an operator most wants a correlation id to look up in local
    logs), a `CortexUIError`-mapped error response, and an ordinary success
    response -- one single generation point covers all three, rather than
    three independent one-off implementations.

    Generates one id per HTTP request (`new_correlation_id()` by default,
    injectable via `id_factory=` the same way `cortex_ui.service.watcher`
    already threads its own `id_factory` seam), stores it at
    `scope["state"]["correlation_id"]` (Starlette's `HTTPConnection.state`
    property reads exactly this dict -- verified against the pinned
    Starlette source -- so a future route or exception handler can read
    `request.state.correlation_id` with no extra plumbing), and appends it
    as the `x-correlation-id` response header via the same `send`-message
    wrapping pattern `HTTPSecurityMiddleware` already uses for its own
    static security headers -- including on a response an exception
    handler produced further inside the stack, since this middleware wraps
    everything `HTTPSecurityMiddleware`/`ExceptionMiddleware`/the router
    can ever produce.

    Deliberately does NOT embed the id inside any JSON response body --
    see this module's own docstring's item 2 for why: the error envelope's
    exact shape is a pre-existing, cross-checked invariant between two
    already-shipped modules, and a header-only delivery satisfies Sec11.1
    in full without reopening either one's tested body shape.
    """

    def __init__(
        self,
        app: "ASGIApp",
        *,
        id_factory: "Callable[[], str]" = new_correlation_id,
    ) -> None:
        self._app = app
        self._id_factory = id_factory

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] != "http":
            # Non-HTTP scopes (`lifespan`, and any future `websocket`) pass
            # through untouched -- matching HTTPSecurityMiddleware's own
            # precedent; a correlation id is an HTTP-response concept only.
            await self._app(scope, receive, send)
            return

        correlation_id = self._id_factory()
        scope.setdefault("state", {})["correlation_id"] = correlation_id
        header_value = correlation_id.encode("ascii")

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [
                    *message.get("headers", ()),
                    (CORRELATION_ID_HEADER, header_value),
                ]
            await send(message)

        await self._app(scope, receive, send_wrapper)


class FirstRequestSignalMiddleware:
    """Pure ASGI middleware, task IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001 piece
    3 ("launcher skip-open when a tab revives"). Sets an `asyncio.Event`
    the FIRST time any HTTP-scope request reaches this app -- regardless of
    path, method, or eventual auth/rejection outcome (even a request
    `HTTPSecurityMiddleware` itself rejects, e.g. a Host/Origin mismatch,
    still counts: this signal only answers "did a client reach this
    server", never "was the request authorized" -- a reviving parked tab's
    same-origin revival probe, `GET /api/v1/health`, is the expected real
    trigger, but this middleware is deliberately generous about what counts
    rather than trying to distinguish that probe from any other request;
    see `cortex_ui.launcher._post_ready()`'s own docstring for how the
    signal is consumed and why being generous here carries no security
    cost -- the worst case is skipping one browser-open attempt, and the
    bootstrap URL/step-up code are still fully delivered via the SAME
    existing fallback channels either way).

    Deliberately NOT a `starlette.middleware.base.BaseHTTPMiddleware`,
    matching `CorrelationIdMiddleware`'s own precedent immediately above --
    a streaming response (the authenticated SSE stream, task UI-23) must
    never be buffered or reconstructed by this layer.

    Constructor-injected `event` (an `asyncio.Event`, never looked up via
    `app.state` from inside `__call__`) -- `cortex_ui.service.app.
    create_app()` creates the event BEFORE building the `Middleware(...)`
    list (a Starlette `Middleware` instance is constructed before the
    `Starlette(...)` app object it will eventually wrap exists, so an
    `app.state` lookup from inside this class would be a chicken-and-egg
    problem), passes it into this middleware via
    `Middleware(FirstRequestSignalMiddleware, event=first_request_event)`,
    and ALSO stashes the SAME object at `app.state.first_request_event` --
    `cortex_ui.launcher._post_ready()` reaches that state attribute via the
    identical `server.config.app.state.*` + `contextlib.suppress(Exception)`
    reach-through pattern already established for
    `app.state.auth.issue_bootstrap_token()`."""

    def __init__(self, app: "ASGIApp", *, event: "asyncio.Event") -> None:
        self._app = app
        self._event = event

    async def __call__(self, scope: "Scope", receive: "Receive", send: "Send") -> None:
        if scope["type"] == "http" and not self._event.is_set():
            self._event.set()
        await self._app(scope, receive, send)


# ---------------------------------------------------------------------------
# 3. Reviewed error-taxonomy -> HTTP status / user-message mapping
#    (governing Sec11.2, closing sentence: "The UI maps every code to a
#    reviewed user message and preserves the correlation identifier.")
# ---------------------------------------------------------------------------

# Canonical, single-source-of-truth status mapping. `cortex_ui.service.app`
# imports this directly (`_PROVISIONAL_STATUS_BY_CODE = ERROR_HTTP_STATUS`,
# same dict object) rather than hand-maintaining its own copy -- see this
# module's own docstring item 3. Values are UNCHANGED from the pre-UI-24
# provisional map (`app.py`'s own review confirmed each one is already the
# reviewed, correct status for its code; UI-24's job was to promote the
# mapping to a canonical shared home and pair it with reviewed messages,
# not to change any status value).
ERROR_HTTP_STATUS: Final["dict[ErrorCode, int]"] = {
    ErrorCode.AUTHENTICATION_REQUIRED: 401,
    ErrorCode.AUTHENTICATION_FAILED: 401,
    ErrorCode.SESSION_EXPIRED: 401,
    ErrorCode.CSRF_REJECTED: 403,
    ErrorCode.CAPABILITY_DENIED: 403,
    ErrorCode.STEP_UP_REQUIRED: 403,
    ErrorCode.VALIDATION_FAILED: 400,
    ErrorCode.RESOURCE_NOT_FOUND: 404,
    ErrorCode.REVISION_CONFLICT: 409,
    ErrorCode.OPERATION_CONFLICT: 409,
    ErrorCode.CORTEX_UNAVAILABLE: 503,
    ErrorCode.CORTEX_LOCKED: 503,
    ErrorCode.CORTEX_DEGRADED: 503,
    ErrorCode.MIRROR_PENDING: 503,
    ErrorCode.JOB_NOT_CANCELLABLE: 409,
    ErrorCode.BACKUP_REQUIRED: 428,
    ErrorCode.LEGAL_ACCEPTANCE_REQUIRED: 428,
    ErrorCode.THEME_REJECTED: 400,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.INTERNAL_FAILURE: 500,
}

# Reviewed, generic, non-leaking one-line messages -- deliberately vague
# about internals (never a path, a stack detail, or a secret-shaped value;
# `CortexUIError.detail` remains local-diagnostic-only and is never used to
# build one of these). Consumed by a future generated-frontend-types
# pipeline (Sec11.1's "Enumerations and discriminated unions are generated
# into frontend types"), per governing Sec11.2's closing sentence assigning
# the code->message mapping to the UI layer -- not embedded in any HTTP
# response body today (see `CorrelationIdMiddleware`'s own docstring for
# the matching reasoning on why the correlation id is header-only).
ERROR_USER_MESSAGE: Final["dict[ErrorCode, str]"] = {
    ErrorCode.AUTHENTICATION_REQUIRED: "Sign in to continue.",
    ErrorCode.AUTHENTICATION_FAILED: "That username or password wasn't recognized.",
    ErrorCode.SESSION_EXPIRED: "Your session has expired. Please sign in again.",
    ErrorCode.CSRF_REJECTED: "This request could not be verified and was rejected for your safety.",
    ErrorCode.CAPABILITY_DENIED: "You don't have permission to perform this action.",
    ErrorCode.STEP_UP_REQUIRED: "Additional verification is required before this action can continue.",
    ErrorCode.VALIDATION_FAILED: "Some of the submitted information wasn't valid.",
    ErrorCode.RESOURCE_NOT_FOUND: "The requested item could not be found.",
    ErrorCode.REVISION_CONFLICT: "This item changed since you last loaded it. Refresh and try again.",
    ErrorCode.OPERATION_CONFLICT: "This action conflicts with another operation already in progress.",
    ErrorCode.CORTEX_UNAVAILABLE: "Cortex is currently unavailable. Please try again shortly.",
    ErrorCode.CORTEX_LOCKED: "Cortex is locked. Unlock it to continue.",
    ErrorCode.CORTEX_DEGRADED: "Cortex is running in a degraded state; some features may be limited.",
    ErrorCode.MIRROR_PENDING: "Your change was saved and is syncing; some views may lag briefly.",
    ErrorCode.JOB_NOT_CANCELLABLE: "This job can no longer be cancelled.",
    ErrorCode.BACKUP_REQUIRED: "A verified backup is required before this action can continue.",
    ErrorCode.LEGAL_ACCEPTANCE_REQUIRED: "Please review and accept the required disclosure to continue.",
    ErrorCode.THEME_REJECTED: "This theme could not be applied because it failed validation.",
    ErrorCode.RATE_LIMITED: "Too many attempts. Please wait a moment and try again.",
    ErrorCode.INTERNAL_FAILURE: "Something went wrong on our end. Please try again.",
}


# Optional sub-reasons a `CortexUIError(..., reason=...)` may carry in the response body (stable keys, reviewed
# one-line messages, nothing environment-specific). Only keys listed here are ever emitted.
ERROR_REASON_MESSAGE: Final["dict[str, str]"] = {
    "insufficient_disk_space": (
        "There is not enough free disk space to make the backup. Free some space and try again."
    ),
    # AMD10-109 part B (`ISS-AUTHZPEPPERRETRY-9.13.0-001`): the two persistent causes of a
    # `cortex_unavailable` from the owner-password check. Both are fixable by the owner.
    "keyring_pepper_missing": (
        "Your sign-in password is protected by a keyring entry that is missing or unusable, so it cannot be "
        "checked. In a terminal, run: python dzp.py cortex-ui --reset-owner-password"
    ),
    "keyring_unreadable": (
        "Your operating system's keyring could not be read just now. Unlock it or check that it is "
        "available, then try again."
    ),
    # AMD10-131 (`ISS-LEGACYRESTORECONSENT-9.13.0-001`): a legacy (older-method) backup restored without the
    # owner's explicit consent. Copy designed by Nobara; refusal fires before any staging, so nothing changed.
    "legacy_backup_consent_required": (
        "This backup was made by an older method and can't be fully checked. "
        "Restoring it needs your explicit consent. Nothing was changed."
    ),
    # AMD10-142 (`ISS-FORGETDEGRADEDREASON-9.13.0-001`): the four causes of a Forget `cortex_degraded`, each named so
    # the Daily Workspace can say which one happened. Final owner copy by Nobara (review 2026-10-23); the same four
    # lines are held by `DailyWorkspaceScreen.tsx` as FORGET_DEGRADED_REASON_MESSAGES and a test pins that the two
    # agree byte for byte. They render in a Cancel-only dialog, so each one tells the owner to cancel it. "Cancel
    # this dialog" is acceptable here because the Daily Workspace is the only consumer of the Forget route. No
    # digit, path or other environment value may ride in these lines.
    "forget_backup_failed": (
        "Forget could not make a current backup, so it stopped and nothing was removed. "
        "Cancel this dialog, then free up disk space and check that Cortex is healthy before you start Forget again."
    ),
    "too_many_sessions": (
        "Too many pages are signed in to this project. Sign out of one, or wait for one to time out, then sign in again."
    ),
    "forget_retry_backup_failed": (
        "Your memory changed while Forget was working, and the new backup Forget then needed could not be made. "
        "Forget stopped and nothing was removed. "
        "Cancel this dialog, then free up disk space and check that Cortex is healthy before you start Forget again."
    ),
    "forget_write_race": (
        "Your memory kept changing while Forget was working, so Forget stopped to stay safe and nothing was removed. "
        "Cancel this dialog and let other activity finish, then start Forget again."
    ),
    "forget_wait_exceeded": (
        "Forget is taking longer than expected and may still finish in the background. "
        "Cancel this dialog, wait a minute, then look at the list to see whether this record is gone "
        "before you start Forget again."
    ),
    # ISS-FORGETSCHEMA-9.13.1-P2-001: DRAFT copy, for Nobara to confirm.
    "forget_schema_behind": (
        "Forget needs a newer Cortex format than this project has, so it stopped and nothing was removed. "
        "Mission Control shows the upgrade command. Stop Cortex UI before you run it, then start Forget again."
    ),
    # Lane 2 item B (Megumi D-1, 2026-12-18): why a browser full reset refused, and the one thing the owner can do. The
    # store is left exactly as it was. No digit, path or other environment value may ride in these lines (a test pins that).
    "reset_needs_terminal_unreadable": (
        "Cortex could not read this store's record of which installation owns it, so a browser reset was not "
        "attempted and nothing was deleted. To wipe it anyway, use the terminal: run the brain reset command "
        "with --scope all."
    ),
    "reset_needs_terminal_shared": (
        "This store is shared with another installation, or is not registered only to this one, so a browser "
        "reset will not wipe it and nothing was deleted. To wipe it, use the terminal: run the brain reset "
        "command with --scope all."
    ),
    # AMD10-152 (`ISS-RESEARCHSCHEMAV4-9.13.0-001`): a research route on a brain whose schema is BEHIND (the research tables
    # do not exist yet and the engine never upgrades a brain silently). DRAFT owner copy by Yuuji, for Nobara to confirm: it
    # states the cause and that memory is unaffected, and promises no command because the upgrade is not offered by the app
    # yet. No digit, path or other environment value may ride in this line (a test pins that).
    "brain_schema_behind": (
        "Saved investigations need a newer brain format than yours. Your brain has not been upgraded, because an "
        "upgrade changes the brain file and is never run automatically, so this feature is unavailable for now. "
        "Your memory itself is not affected."
    ),
}


# ---------------------------------------------------------------------------
# 4. RFC 3339 UTC dates (governing Sec11.1: "Dates are RFC 3339 UTC
#    instants in the contract; localization occurs at the presentation
#    boundary.")
# ---------------------------------------------------------------------------

RFC3339_UTC_PATTERN: Final[re.Pattern] = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def utc_now_rfc3339() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority
    convention (`cortex_ui.service.jobs`'s and `cortex_ui.service.events`'s
    own `_utc_now_iso()` helpers, `cortex/control/profile.py`'s and
    `cortex/control/owner_identity.py`'s helpers of the same name --
    duplicated here per this codebase's established per-module
    self-contained-helper convention, not a new format)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# 5. Cursor pagination scaffold (governing Sec11.1: "Pagination has stable
#    cursors and bounded page sizes.") -- SCAFFOLD ONLY, no route wired to
#    this yet (Phase 4+); see module docstring item 5.
# ---------------------------------------------------------------------------

DEFAULT_PAGE_SIZE: Final[int] = 50
MAX_PAGE_SIZE: Final[int] = 200

# The JSON-safe scalar types a sort-key component may hold. Deliberately
# narrow (no nested list/dict) -- a cursor is a flat sort-key tuple, never
# an arbitrary payload; a future route with a composite sort key still
# expresses it as a flat tuple of scalars (e.g. `(occurred_at, event_id)`,
# matching the `insert_seq`/`occurred_at` ordering convention already
# established in `cortex/control/siem_export.py`'s cursor).
CursorScalar = Union[str, int, float, bool, None]


def clamp_page_size(requested: "Optional[int]") -> int:
    """Governing Sec11.1's "bounded page sizes": `None`/omitted defaults to
    `DEFAULT_PAGE_SIZE`; a request above `MAX_PAGE_SIZE` is silently
    CAPPED (a conservative, harmless, standard REST convention -- the
    caller receives a smaller page, never an error, never more than the
    server is willing to return); a non-positive or non-integer request is
    a genuine caller error and is REJECTED via the closed Sec11.2 taxonomy
    (`validation_failed`) rather than silently coerced, since a caller
    that asked for a zero or negative page almost certainly has a bug
    worth surfacing rather than papering over.
    """
    if requested is None:
        return DEFAULT_PAGE_SIZE
    if isinstance(requested, bool) or not isinstance(requested, int):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"page size must be an integer, got {type(requested).__name__}",
        )
    if requested < 1:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"page size must be >= 1, got {requested}",
        )
    return min(requested, MAX_PAGE_SIZE)


def encode_cursor(sort_key: "Sequence[CursorScalar]") -> str:
    """Encode an opaque, URL-safe pagination cursor from a flat sort-key
    tuple. "Opaque" per governing Sec11.1's file-reference precedent
    ("File references are opaque identifiers resolved against server-side
    allowlists") -- the caller must never construct or interpret a cursor's
    contents, only round-trip it through `decode_cursor()`. Base64url
    (no padding) over a compact JSON array keeps the value URL-safe without
    inventing a bespoke serialization format.
    """
    payload = json.dumps(list(sort_key), separators=(",", ":"), sort_keys=False).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple:
    """Decode a cursor produced by `encode_cursor()`. ANY malformed input
    (bad base64 padding/alphabet, invalid JSON, or a JSON value that is not
    a flat array of scalars) raises `CortexUIError(ErrorCode.
    VALIDATION_FAILED)` -- never a bare `ValueError`/`TypeError`/
    `binascii.Error` escaping this function, per this codebase's "every
    facade/service error path... raises CortexUIError" discipline
    (`errors.py`'s own docstring). A blank/empty cursor is ALSO rejected
    here (callers requesting the first page must omit the cursor argument
    entirely, never pass an empty string) -- kept as a single validation
    path rather than a silent special case a caller could rely on
    accidentally.
    """
    if not cursor:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="cursor must not be empty")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="cursor is not valid base64") from exc
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="cursor is not valid JSON") from exc
    if not isinstance(decoded, list) or any(isinstance(v, (list, dict)) for v in decoded):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="cursor must decode to a flat array of scalars",
        )
    return tuple(decoded)


# ---------------------------------------------------------------------------
# 6. Cortex-exception -> ErrorCode mapping (task IMPL-CORTEXUIREAD-9.13.0-001)
#    -- shared by every facade-backed route. See this module's own docstring
#    extension note for why this lives here (imported, not duplicated).
# ---------------------------------------------------------------------------


# AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001 closure item 3): "database is locked" while an index job or a
# fresh indexing `index.lock` is the KNOWN cause is a transient state, not an outage. The mapping function has no
# request, so `create_app()` binds ONE process-wide probe (the same pattern as `cortex.advisory.bind`): a callable
# answering "is an index run in progress right now". Unbound (a hand-built app, a unit test) it answers False and
# the mapping is exactly what it was.
_index_activity_probe: "Optional[Callable[[], bool]]" = None


def bind_index_activity_probe(probe: "Callable[[], bool]") -> None:
    global _index_activity_probe
    _index_activity_probe = probe


def unbind_index_activity_probe(probe: "Callable[[], bool]") -> None:
    """Unbinds only if `probe` is the one currently bound (an older app shutting down must not unbind a newer one).
    `==`, not `is`: a bound method is a fresh object on every attribute access, but equal to itself."""
    global _index_activity_probe
    if _index_activity_probe == probe:
        _index_activity_probe = None


def _index_is_busy() -> bool:
    probe = _index_activity_probe
    if probe is None:
        return False
    try:
        return bool(probe())
    except Exception:  # noqa: BLE001 - a failing probe must never change an error mapping
        return False


def is_database_locked_error(exc: BaseException) -> bool:
    """True for a SQLite or SQLCipher "database is locked" OperationalError (the two drivers raise different
    classes with the same name and message)."""
    return type(exc).__name__ == "OperationalError" and "database is locked" in str(exc).lower()


def map_cortex_exception_to_error_code(exc: BaseException) -> ErrorCode:
    """Maps a real `cortex.*` exception (raised by Store/Embedder
    construction or a facade function itself) to the closed Sec11.2
    taxonomy. DISCLOSED, NOT SPEC-MANDATED (flagged for Megumi review):

      - `CortexKeyUnavailableError` (encryption key cannot be resolved --
        `cortex.errors`, exit_code=8 at the CLI layer) -> `CORTEX_LOCKED`.
        Mirrors `cortex.health.build_status()`'s own `encryption_status`
        vocabulary directly: "locked" means the key, not the data, is the
        blocker.
      - `QueryUnavailable` (`cortex.errors` -- "store is missing or
        empty") -> `CORTEX_UNAVAILABLE`. There is genuinely nothing to
        serve, the same class of absence `missionControlState.ts`'s own
        "unavailable" banner treatment already exists for.
      - AMD10-102a2: "database is locked" (either driver) while an index
        run is KNOWN to be in progress (`bind_index_activity_probe`) ->
        `CORTEX_DEGRADED`, the transient "warming" state, not an outage.
      - `sqlite3.OperationalError` (e.g. "database is locked" by another
        process, or any other operational SQLite failure reaching this
        layer) -> `CORTEX_UNAVAILABLE`. Deliberately NOT `CORTEX_LOCKED`
        -- that code is reserved for the ENCRYPTION-key meaning above (the
        frontend's own `HealthEncryptionStatus`/`SealHealthState` treat
        "locked" as an encryption-specific state); a raw SQLite-level lock
        contention is a transient unavailability, not that.
      - Any OTHER `cortex.errors.CortexError` subclass (schema mismatch/
        too new, a dependency error, an unsafe path, etc.) -> `CORTEX_
        DEGRADED`. A real, known Cortex-level condition that is neither
        "no data" nor "encryption-locked" -- `CORTEX_DEGRADED` is the
        closest existing taxonomy member (mirrors `missionControlState.ts`'s
        own "degraded" reused-screen-state treatment for the analogous
        `cortex_degraded` code).
      - Anything else (an exception this mapping does not recognize at
        all) -> `INTERNAL_FAILURE`. Never left to propagate raw past a
        route boundary -- matches this codebase's "every facade/service
        error path... raises CortexUIError" discipline (`errors.py`'s own
        docstring), extended here to a THIRD kind of caller (a facade-
        backed business route) beyond the auth/authz routes that
        established it.

    Order matters: `CortexKeyUnavailableError`/`QueryUnavailable` are
    checked BEFORE the broader `CortexError` catch-all so their more
    specific codes are never shadowed by it.
    """
    if isinstance(exc, CortexKeyUnavailableError):
        return ErrorCode.CORTEX_LOCKED
    if isinstance(exc, QueryUnavailable):
        return ErrorCode.CORTEX_UNAVAILABLE
    # AMD10-102a2: a locked store while an index run is in progress is the "warming" state, not an outage
    # (either driver's OperationalError; the SQLCipher class is not a sqlite3 subclass).
    if is_database_locked_error(exc) and _index_is_busy():
        return ErrorCode.CORTEX_DEGRADED
    if isinstance(exc, sqlite3.OperationalError):
        return ErrorCode.CORTEX_UNAVAILABLE
    if isinstance(exc, CortexError):
        return ErrorCode.CORTEX_DEGRADED
    return ErrorCode.INTERNAL_FAILURE


# ---------------------------------------------------------------------------
# 7. LazyResolvedResource (task IMPL-CORTEXUIREAD-9.13.0-001) -- see this
#    module's own docstring extension note.
# ---------------------------------------------------------------------------

_T = TypeVar("_T")

# ISS-EXECUTORISOLATION-9.13.0-001 (Maki AMD10-100 F3): the longest a caller
# waits for ANOTHER thread's in-progress `factory()` before giving up with a
# `cortex_degraded` error instead of holding its pool thread indefinitely. It
# equals the routes' own bounded-wait ceiling (30.0 s,
# `retrieval._RETRIEVAL_FAST_TIMEOUT_SECONDS`), the figure derived from the
# measured cold-build cost plus headroom: a waiter that outlasts the route's own
# ceiling can no longer be answered usefully anyway, so its thread is released
# when the route stops waiting. A disclosed judgment call, not a measurement.
_RESOURCE_LOCK_WAIT_SECONDS: Final[float] = 30.0


class LazyResolvedResource(Generic[_T]):
    """Calls `factory()` at most once SUCCESSFULLY; a raised exception is
    NEVER cached, so the next `resolve()` call retries construction fresh
    from scratch.

    THREAD-SAFETY (SEC-CORTEXUIRESOLVERACE-9.13.0-P3-001, AMD10-100). The
    pre-AMD10-100 docstring claimed a construction race was "not reachable
    on a single-threaded asyncio event loop". That stopped being true when
    `retrieval.py`'s two `SingleFlight` instances (and, since AMD10-100,
    every store-resolving route) began calling `resolve()` from
    `loop.run_in_executor()` worker threads: two threads can each observe
    `_resolved is None` and each run `factory()`, constructing a second,
    redundant `Embedder`/`Store` (idempotent and non-corrupting, but a real
    duplicated multi-second construction). `resolve()` is now double-checked
    locked: the fast path (already resolved) is one lock-free attribute
    read; only a first-ever resolution takes `_lock`, and a thread that lost
    the race re-checks inside the lock and returns the winner's object. A
    `factory()` that raises leaves `_resolved` unset and releases the lock,
    so the "a failure is never cached" contract above is unchanged.

    A `threading.Lock`, not an `asyncio.Lock`, is the correct primitive: the
    race is between OS threads in the executor, which an `asyncio.Lock`
    (which only orders coroutines on ONE loop) cannot exclude.

    INVARIANT the lock does NOT remove, stated so it is not rediscovered
    the hard way: `resolve()` may block for the whole duration of
    `factory()` (seconds, for an `Embedder`). Therefore EVERY caller of
    `resolve()` on an instance that any executor-offloaded caller also uses
    must itself be executor-offloaded -- a synchronous call on the event
    loop thread would block the loop on the lock for as long as another
    thread is constructing. Every instance in `cortex_ui.service.api` today
    is either used only from executor threads, or is cheap (bare
    `Path`/tuple factories) and used only on the loop thread; no instance is
    contended from both. `tests/cortex_ui/test_loopblock_offload.py` pins
    the loop-side half of that (the store-resolving routes never call
    `resolve()` on the loop thread).

    BOUNDED LOCK WAIT (ISS-EXECUTORISOLATION-9.13.0-001, Maki F3). The lock is
    held for the whole of `factory()`, so a factory that never returns (an
    embedder download with no network) used to leave every other resolver
    blocked on the lock INSIDE a pool thread for as long as the factory hung.
    A waiter now gives up after `_RESOURCE_LOCK_WAIT_SECONDS` with a
    `cortex_degraded` `CortexUIError` and releases its thread; the thread that
    is actually running the factory is unaffected and a later `resolve()`
    still finds (or retries) the resource, so the timeout is never cached.

    `peek()` (same finding, F2): the resolved value or None, one lock-free
    attribute read. Callers on the event loop use it to skip an executor hop
    when the resource is already warm; only a cold resolve needs a thread."""

    # NEGATIVE CACHE / BACKOFF (OPT-IN, AMD10-122, ISS-INDEXADMISSION-9.13.0-001; Maki and Megumi
    # AMD10-118). A failed build is still never cached as a RESOURCE, but with `failure_backoff` (a
    # ladder of seconds) a failure arms a retry WINDOW: until it passes, `resolve()` raises
    # `cortex_degraded` ("<label> failed (<ExceptionType>) <n>x; retrying in <s>s") WITHOUT calling the
    # factory. The window is checked twice, once lock-free before queueing and once inside the lock, so
    # callers queued behind a failing build do not each re-run it (a multi-second download apiece).
    # Two rules: a window never calls the factory, and the lock-wait timeout above is NOT a build
    # failure and never arms one. Success clears all failure state. Without `failure_backoff` nothing
    # changes (the store resources need immediate retry: a locked vault must succeed on the very next
    # call after the key is set); only the shared Embedder opts in.

    def __init__(
        self,
        factory: "Callable[[], _T]",
        *,
        failure_backoff: "Sequence[float] | None" = None,
        failure_label: str = "resource construction",
        clock: "Callable[[], float]" = time.monotonic,
    ) -> None:
        self._factory = factory
        self._resolved: "_T | None" = None
        self._lock = threading.Lock()
        self._backoff: "tuple[float, ...] | None" = tuple(failure_backoff) if failure_backoff else None
        self._failure_label = failure_label
        self._clock = clock
        self._failures = 0
        self._retry_not_before = 0.0
        self._last_failure_type = ""
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-003, Megumi condition 9a): bumped by `invalidate()`.
        self._epoch = 0

    def invalidate(self) -> None:
        """Drops the cached resolved value so the next `resolve()` rebuilds it (called after a
        store REPLACE: restore, reset). Bumps an EPOCH first: a build that is already in flight
        and finishes under an older epoch is DISCARDED, never installed (a plain clear races it).
        Takes no lock, so it can never block behind a long build. The shared Embedder is never
        registered for invalidation (the model does not depend on the store file)."""
        self._epoch += 1
        self._resolved = None
        self._failures = 0
        self._retry_not_before = 0.0

    def _raise_if_in_window(self) -> None:
        if self._backoff is None or not self._failures:
            return
        remaining = self._retry_not_before - self._clock()
        if remaining > 0:
            raise CortexUIError(
                ErrorCode.CORTEX_DEGRADED,
                detail=(
                    f"{self._failure_label} failed ({self._last_failure_type}) {self._failures}x; "
                    f"retrying in {math.ceil(remaining)}s"
                ),
            )

    def _record_failure(self, exc: BaseException) -> None:
        if self._backoff is None:
            return
        self._failures += 1
        step = self._backoff[min(self._failures - 1, len(self._backoff) - 1)]
        self._retry_not_before = self._clock() + step
        self._last_failure_type = type(exc).__name__  # class name only: the message can carry paths
        logging.getLogger(__name__).warning(
            "%s failed (%s), failure %d; the next attempt is allowed in %.0fs",
            self._failure_label, self._last_failure_type, self._failures, step,
        )

    def peek(self) -> "_T | None":
        """The resolved value, or None while unresolved or mid-construction.
        Never takes the lock, never blocks, never constructs."""
        return self._resolved

    def resolve(self) -> _T:
        resolved = self._resolved
        if resolved is None:
            self._raise_if_in_window()  # lock-free: never queue behind a build that just failed
            # Module-global read at call time (not a default argument) so a
            # test can shrink the bound.
            if not self._lock.acquire(timeout=_RESOURCE_LOCK_WAIT_SECONDS):
                raise CortexUIError(
                    ErrorCode.CORTEX_DEGRADED,
                    detail=(
                        "resource construction is still in progress on another "
                        f"thread after {_RESOURCE_LOCK_WAIT_SECONDS}s"
                    ),
                )
            try:
                resolved = self._resolved
                if resolved is None:
                    self._raise_if_in_window()  # a waiter queued behind a failing build
                    for _attempt in range(3):
                        epoch_before = self._epoch
                        try:
                            built = self._factory()
                        except Exception as exc:
                            self._record_failure(exc)
                            raise
                        # Megumi finding 14 (AMD10-102a1 round 1): compare the epoch BEFORE installing, so a
                        # lock-free `peek()` or fast-path `resolve()` can never hand out a build that is
                        # about to be discarded. The epoch is checked again after installing, closing the
                        # remaining window in which an invalidation lands between the check and the store.
                        if self._epoch == epoch_before:
                            self._resolved = built
                            if self._epoch == epoch_before:
                                resolved = built
                                self._failures = 0
                                self._retry_not_before = 0.0
                                break
                        # invalidated while this build was in flight: discard it, never install it
                        self._resolved = None
                    else:
                        raise CortexUIError(
                            ErrorCode.CORTEX_DEGRADED,
                            detail="the resource was invalidated repeatedly while it was being built",
                        )
            finally:
                self._lock.release()
        return resolved


# ---------------------------------------------------------------------------
# 8. The ONE shared Embedder (ISS-SHAREDEMBEDDER-9.13.0-001, AMD10-118).
#
# Before this section the retrieval, memory and indexing resources each built
# their own `Embedder`: the startup prewarm covered only the retrieval one, so
# the first /memory/remember and the first /indexing call each paid a 0.2-0.3 s
# GIL stall (onnxruntime session init, Maki AMD10-116 R1) and up to three
# sessions of the same model stayed resident. `create_app()` now builds ONE
# `LazyResolvedResource` over `default_shared_embedder_factory()` and hands its
# `resolve` to the three default resource factories; it is also published at
# `app.state.shared_embedder` so a later consumer (the AMD10-102 rebuild job)
# reuses it instead of constructing its own.
#
# BUILT ONCE: `LazyResolvedResource` is double-checked locked, so three cold
# first requests arriving together build exactly one Embedder, and a failed
# build is never cached (the next caller retries, and only a SUCCESS is kept).
# The retrieval factory still resolves the encryption key BEFORE asking for the
# Embedder (`cortex.retrieval.build_query_store`), so a locked vault still costs
# no model load. Lock order is always "a resource's own lock, then this one",
# never the reverse, so the two layers cannot deadlock.
#
# THREAD CAP (AMD10-122, ISS-INDEXADMISSION-9.13.0-001; USER ruling 2026-10-06): the ONE session is
# built with the SAME static intra-op cap the CLI `index` command has always used
# (`cortex.index_admission.static_thread_cap()`: `safety.resource_gate.cortex_thread_cap`, else
# `max(1, cpu_count // 4)`). onnxruntime fixes the cap at session creation, so it cannot follow load
# or a per-run grant; the `ui` admission grant instead reports the cap THIS session actually has.
# THE USER RULED (2026-10-06) THAT THE SHARED-SESSION CAP ALSO CAPS UI QUERY AND REMEMBER EMBEDS.
# That amends the 2026-09-22 "query and remember stay uncapped" rule for the UI only (CLI query/
# remember and the trigger's recall embedder are separate processes and stay uncapped). It is the
# intended consequence of one shared session, not a leak. The cap is explicit, not separately
# budgeted: query shares the index's pool.
#
# FAILED BUILDS: this resource (and only this one) opts in to the negative cache on
# `LazyResolvedResource`: after a failed model build, callers are told `cortex_degraded` with a
# retry time instead of each re-running the failing build (see that class's docstring).
#
# CONCURRENT USE: retrieval, remember and an index run can embed on the shared
# instance from different worker threads at once. No lock is added around the
# embed calls: `Embedder.embed`/`embed_many` read only immutable state set in
# `__init__` and call `fastembed.TextEmbedding.embed`, whose ONNX Runtime
# `InferenceSession.run` is documented thread-safe; see the AMD10-118 dev-notes
# entry for the measured concurrent-equivalence check behind that statement.
# ---------------------------------------------------------------------------

# Seconds a failed shared-model build blocks the next attempt, by consecutive failure
# (the last step holds). Judgment values (Maki AMD10-122 review, accepted), not measurements:
# the 60 s ceiling is the longest a user waits after the network returns.
SHARED_EMBEDDER_BUILD_BACKOFF_SECONDS: Final["tuple[float, ...]"] = (5.0, 15.0, 30.0, 60.0)


def store_only_dim(cfg: dict) -> int:
    """SEC-CORTEXUISTOREDIM-9.13.0-P3-001 (AMD10-149): the vector dimension a STORE-ONLY `Store` (one built with no
    Embedder: the retrieval store-only resource, the health factory, the freshness factory) must be built with.

    Such a Store used to take its dimension from the config (default 384), while the Embedder it later works with
    takes the dimension of the MODEL, so on a new database with a wider model the first store-only open created the
    `content_vectors` table at the wrong width. Both paths now ask `cortex.embedder.resolve_model_dim`: the STUB model
    keeps the configured dimension (its vectors are synthetic and sized by the config), a model fastembed lists gets
    its own dimension, and a model it does not list keeps the configured dimension (or 384), exactly as before."""
    from cortex import config as _cfgmod
    from cortex import embedder as _embedder_mod

    configured = int(cfg.get("dim", 384))
    if _cfgmod.is_stub_model(cfg):
        return configured
    return _embedder_mod.resolve_model_dim(str(cfg.get("model", "")), default=configured)


def default_shared_embedder_factory(repo_root: "str | Path", config: "dict | None") -> "Callable[[], Any]":
    """Builds the lazy closure `create_app()` wraps in the app's one shared
    `LazyResolvedResource`. `brain`/`cortex` are imported INSIDE the closure,
    never at import time, and `brain._embedder` is looked up at call time (like
    every sibling factory), so simply calling `create_app()` never touches the
    model cache or the filesystem."""

    def _build() -> Any:
        import brain as _cli  # DISCLOSED IMPORT -- see cortex_ui.service.api.retrieval's module docstring
        from cortex import config as _cfgmod

        from cortex import index_admission as _ia

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        cap = _ia.static_thread_cap()  # evaluated lazily, at the build, never at import
        for warning in cap.warnings:
            logging.getLogger(__name__).warning("shared Embedder thread cap: %s", warning)
        return _cli._embedder(repo, cfg, allow_unsafe=False, threads=cap.cap)

    return _build
