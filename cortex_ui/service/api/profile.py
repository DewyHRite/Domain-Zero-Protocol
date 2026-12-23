"""cortex_ui.service.api.profile -- `GET /api/v1/profile`,
`POST /api/v1/profile/preferences`, `POST /api/v1/profile/password` routes
(task T3.21, v9.13.0 dzp-train `train_20260817T210601Z_cortex-ui-full-ship`,
plan row "Appearance/Identity: owner profile, password change, time/locale/
a11y toggles ... via `profile.py::update_preference` -> `effective_
preferences` + `profile_revisions`, `expected_revision` optimistic
concurrency").

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes), Sec7.2 (preference
scopes/allowlist), Sec11.3 (preference update flow -- "Concurrent stale
updates return `revision_conflict` with the latest normalized profile.
There is no last-write-wins behavior across unknown revisions.").

THREE ROUTES:

  - `GET /api/v1/profile` -- `read`-class (Gate 0 only, no CSRF). Wraps
    `cortex_ui.facade.profile.get_effective_profile`. Response:
    `{"profile": {...}, "revision": N, "scope_layers": [...]}`.
  - `POST /api/v1/profile/preferences` -- `mutate`-class (Gate 0 + CSRF).
    Wraps `cortex_ui.facade.profile.update_preference`. Body:
    `{"key": str, "value": <any>, "expected_revision": int}`. Response on
    success mirrors `GET /api/v1/profile`'s own envelope shape (the freshly
    resolved profile after the write).
  - `POST /api/v1/profile/password` -- `mutate`-class (Gate 0 + CSRF), PLUS
    the Tier-3 password-change authz duty (plan row's own mandated test:
    "password-change authz (step-up)"). Wraps `cortex_ui.facade.profile.
    change_password`. Body: `{"current_password": str, "new_password": str}`.

SCOPE IS SERVER-FIXED, NEVER CLIENT-SUPPLIED (disclosed narrowing of the
facade's own `scope` parameter): `_update_preference()` always calls
`update_preference()` with `scope=profile.SCOPE_OWNER_GLOBAL` -- a
`"scope"` key present in the request body is simply never read. T3.21's own
declared toggles (owner profile, time/locale/a11y preferences) are all
owner-global by nature; the project-override tier (governing Sec7.2's
`project_override:<install_id>` scope) has no UI surface built against it
in this task and is out of this task's declared scope -- a future task can
widen this route to accept an explicit, validated scope selector without
breaking this one's own wire contract (this route's body shape is a strict
subset of what the facade already supports).

REVISION-CONFLICT RESPONSE SHAPE -- DISCLOSED GAP (flagged for Megumi/
Inumaki review): governing Sec11.3 says a stale write "returns
`revision_conflict` WITH the latest normalized profile." The existing
shared error envelope this codebase's `cortex_ui.service.app.
_cortex_ui_error_handler` produces (`{"error": {"code": "..."}}`) carries
NO field for arbitrary structured payload beyond the stable code --
`CortexUIError.detail` is documented as "local-diagnostic-only free text
(never shown to the browser verbatim)", so the latest profile cannot be
smuggled there. Extending the shared error envelope to carry an optional
data payload is a system-wide wire-contract change affecting every route in
this codebase, well beyond this task's declared file set
(`cortex_ui/service/app.py`'s error handler, `cortex_ui/service/errors.py`).
This task therefore ships the NARROWER half of governing Sec11.3 only: the
stale write is rejected deterministically with the `revision_conflict` code
(the plan row's own literal mandated-test wording: "stale expected_revision
rejected deterministically") -- the client is expected to re-fetch
`GET /api/v1/profile` (a cheap, already-real, `read`-class round trip) to
obtain the latest profile/revision and retry, rather than receiving it
inline on the 409 response. This is a disclosed, narrower-than-spec
judgment call, not a silent gap.

`actor` (governing Sec11.3's `profile_revisions.actor` column) is ALWAYS
the server-side literal `"owner"` -- this is a single-owner system with no
other authenticated actor identity ever surfaced over HTTP (mirrors
`cortex_ui.service.api.memory`'s own "`agent` is DELIBERATELY NEVER an HTTP
request field" precedent: a value that must not be client-forgeable is
computed server-side, never read from the request body).

PASSWORD-CHANGE AUTHZ / STEP-UP (Tier-3, plan row's own mandated test,
binding condition from the dispatch brief: "the password change MUST be
gated by REAL server-side verification of the current password (step-up),
never a presentation-only gate"): `cortex.control.owner_identity.
change_password()` (reached via `cortex_ui.facade.profile.change_password`)
performs a REAL Argon2id verification of `current_password` against the
stored verifier BEFORE writing any new verifier row -- see that function's
own docstring. This is NOT the governing Sec6.3 FOUR-GATE destructive/
break_glass model (fresh password + terminal step-up code + typed
consequence + backup ack) -- `cortex_ui.facade.profile`'s own module
docstring states this explicitly: password change is `mutate`-class, "the
extra fresh-verification friction... is Phase-3 gate policy layered on top,
not a different capability class." Requiring the terminal step-up code
(`AuthzService.is_step_up_confirmed`) here would be WRONG: that gate has no
consuming out-of-band channel wired for an ordinary mutate action and would
fail closed for every caller, forever (see `authz.py`'s own STEP-UP NEVER
VIA API docstring section) -- this route deliberately does NOT call that
gate.

DISCLOSED REUSE (flagged for Megumi review): this route reuses
`AuthzService`'s existing PER-SESSION fresh-password re-verification
lockout (`is_password_reverify_locked_out`/`record_password_reverify_
failure`/`record_password_reverify_success`, `PASSWORD_REVERIFY_MAX_
ATTEMPTS`/`_WINDOW_SECONDS`/`_LOCKOUT_SECONDS`) -- previously consumed ONLY
by `authorize()`'s own Gate 1 for `destructive`/`break_glass` actions
(`authz.py`'s own module docstring: "fresh-password re-verification for
`destructive`/`break_glass` actions"). This route is a SECOND consumer of
the SAME mechanism for the SAME underlying threat (an unbounded password-
guessing budget against the ONE owner credential), which is exactly the
class of state this lockout already exists to bound -- not a new invention,
and not a repeat of SEC-CORTEXUI-9.13.0-009's per-session-scoping mistake
(the reused state was already fixed per-session from its own first line of
code, per `authz.py`'s own docstring). A genuine system-state failure
(`OwnerNotEnrolledError`/`OwnerVerifierCorruptError`/`OwnerKeyringPepper
UnavailableError`) is mapped to `INTERNAL_FAILURE` and is deliberately NOT
recorded against this budget -- mirrors `auth.py::_login()`'s own identical
"a system fault is not a guessing attempt" posture verbatim.

NEW_PASSWORD MINIMUM LENGTH -- disclosed, matches `auth.py::_enroll()`'s
own precedent exactly (8 characters, a placeholder floor, not a fuller
password-composition policy -- governing Sec6.2 specifies storage, not
composition rules). Checked BEFORE `authorize()`'s current-password
verification ever runs, so a request that fails this shape check never
touches the reverify-lockout budget at all (mirrors this module's own
`_parse_*` validation-before-business-logic ordering established by every
other route module in this codebase).

CONNECTION LIFECYCLE -- mirrors `cortex_ui.service.api.notifications`'s own
`NotificationService` precedent exactly (NOT `LazyResolvedResource`'s
cache-on-success pattern `retrieval.py`/`graph.py`/`memory.py` use for an
`Embedder`, real model-weight cost this domain has none of):
`ProfileService.conn_factory()` is called fresh, once per request, and the
returned `sqlite3.Connection` is closed in a `finally` block before the
route returns.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.control import profile as _profile_mod
from cortex.errors import (
    OwnerKeyringPepperUnavailableError,
    OwnerNotEnrolledError,
    OwnerVerificationFailedError,
    OwnerVerifierCorruptError,
    ProfileRevisionConflictError,
    ProfileUnknownScopeError,
    ProfileValidationError,
)
from cortex_ui.facade.profile import (
    ChangePasswordRequest,
    EffectiveProfileRequest,
    UpdatePreferenceRequest,
    change_password,
    get_effective_profile,
    update_preference,
)
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service._verify_lockout import (
    LockedOutError,
    password_exceeds_cap,
    read_capped_json_body,
    retry_on_pepper_unavailable,
)
from cortex_ui.service.auth import (
    AuthService,
    SessionRecord,
    _cookie_secure_for_request,
    _set_session_cookie,
)
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service.errors import CortexUIError, ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

__all__ = [
    "ProfileService",
    "default_profile_conn_factory",
    "profile_routes",
]

# Single-owner system -- see module docstring's `actor` paragraph.
_OWNER_ACTOR = "owner"

# Matches auth.py::_enroll()'s own disclosed placeholder floor (module
# docstring, NEW_PASSWORD MINIMUM LENGTH).
_MIN_NEW_PASSWORD_LENGTH = 8


def default_profile_conn_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], sqlite3.Connection]":
    """Builds the LAZY `control.db` connection closure `create_app()` hands
    to `ProfileService` by default -- byte-for-byte the same shape as
    `cortex_ui.service.api.notifications.default_notification_conn_factory`
    (this route domain's connection target, `control.db`, is the SAME
    database `AuthService`/`NotificationService` already connect to). The
    `cortex.control.store` import happens INSIDE the closure, never at this
    function's call time, so calling `create_app()` never touches
    `control.db` until an actual profile route request reaches
    `ProfileService.conn_factory()`.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, condition C): the
    exact factory this incident's live write reached. `config` now
    self-heals to `cortex.config.load(repo_root)` when `None`, matching the
    already-safe convention `cortex_ui.service.app._default_control_conn_
    factory`'s own updated docstring names in full. `config={}` (explicit,
    non-`None`) is deliberately NOT self-healed -- see that docstring's same
    disclosed gap.
    """

    def _connect() -> "sqlite3.Connection":
        from cortex import config as _cfgmod
        from cortex.control import store as _control_store

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _control_store.connect(repo, cfg)

    return _connect


@dataclass
class ProfileService:
    """Per-app configuration `create_app()` stores at `app.state.profile`,
    mirroring `NotificationService`'s own shape. `repo_root`/`config` are
    carried alongside `conn_factory` because `resolve_effective_profile()`/
    `update_preference()` need them directly (the project-override scope
    key derivation, governing Sec7.2) -- not derivable from an open
    `sqlite3.Connection` alone."""

    conn_factory: "Callable[[], sqlite3.Connection]"
    repo_root: Path
    config: "dict | None" = None


async def _read_json_body(request: Request) -> dict:
    """Deliberately duplicated from every sibling route module's
    identically-shaped private helper -- matches this codebase's
    established per-module self-contained-helper convention."""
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


def _profile_envelope(result) -> dict:
    """Shared response shape for `GET /profile` and a successful
    `POST /profile/preferences` -- both ultimately surface an
    `EffectiveUserProfile`-shaped facade result."""
    return {
        "profile": result.profile,
        "revision": result.revision,
        "scope_layers": list(result.scope_layers),
    }


def _parse_preference_body(body: dict) -> "tuple[str, object, int]":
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


def _parse_password_body(body: dict) -> "tuple[str, str]":
    current_password = body.get("current_password")
    if not isinstance(current_password, str) or not current_password:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="current_password is required")
    if password_exceeds_cap(current_password):
        # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): no password this service accepts is this long, so it cannot be
        # the current one; refused before the lockout budget or any hash (see `_verify_lockout.MAX_PASSWORD_CHARS`).
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="current_password exceeds the maximum length")
    new_password = body.get("new_password")
    if not isinstance(new_password, str) or len(new_password) < _MIN_NEW_PASSWORD_LENGTH:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"new_password does not meet the minimum length ({_MIN_NEW_PASSWORD_LENGTH})",
        )
    if password_exceeds_cap(new_password):
        # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): a password being CREATED is a validation failure.
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="new_password exceeds the maximum length")
    return current_password, new_password


async def _get_profile(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=get_effective_profile)

    service: ProfileService = request.app.state.profile
    conn = service.conn_factory()
    try:
        result = get_effective_profile(
            EffectiveProfileRequest(conn=conn, repo_root=service.repo_root, config=service.config)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(_profile_envelope(result))


async def _update_preference(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=update_preference)

    body = await _read_json_body(request)
    key, value, expected_revision = _parse_preference_body(body)

    service: ProfileService = request.app.state.profile
    conn = service.conn_factory()
    try:
        # scope is ALWAYS server-fixed to owner_global -- see module
        # docstring's SCOPE IS SERVER-FIXED section. A "scope" key in `body`
        # (if present) is never read.
        result = update_preference(
            UpdatePreferenceRequest(
                conn=conn,
                repo_root=service.repo_root,
                config=service.config,
                scope=_profile_mod.SCOPE_OWNER_GLOBAL,
                key=key,
                value=value,
                actor=_OWNER_ACTOR,
                expected_revision=expected_revision,
            )
        )
    except ProfileRevisionConflictError:
        # See module docstring's REVISION-CONFLICT RESPONSE SHAPE section --
        # disclosed narrower-than-Sec11.3 response (code only, no inline
        # latest-profile payload).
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

    return JSONResponse(_profile_envelope(result))


async def _change_password(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3). Deliberately NOT the
    # four-gate destructive/break_glass model -- see module docstring's
    # PASSWORD-CHANGE AUTHZ / STEP-UP section.
    session = (await authorize(request, auth=auth, authz=authz, facade_fn=change_password)).session

    # SEC-AUTHINPUTBOUND-9.13.0-P3-001 (AMD10-152): the SIZE-CAPPED body reader (an oversized body is refused before it
    # is parsed); the other profile routes carry small preference values and keep the plain reader.
    body = await read_capped_json_body(request)
    # Shape validation BEFORE any lockout/business logic -- see module
    # docstring's NEW_PASSWORD MINIMUM LENGTH paragraph.
    current_password, new_password = _parse_password_body(body)

    # Reused fresh-password re-verification lockout -- see module
    # docstring's DISCLOSED REUSE section.
    if authz.is_password_reverify_locked_out(session.session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)

    service: ProfileService = request.app.state.profile

    # ISS-ARGONSYNCREST-9.13.0-001 (AMD10-100): `change_password` runs TWO
    # Argon2id operations (verify the current password, hash the new one) --
    # the heaviest synchronous call left on the event loop after AMD10-94.
    # It now runs on the dedicated Argon2 pool through the SAME
    # cancellation-safe, per-session-serialized wrapper the other reverify
    # sites use (`AuthzService.verify_fresh_password_locked` ->
    # `_verify_lockout.verify_with_lockout`), with the lockout bookkeeping
    # (`record_password_reverify_success/failure`) running INSIDE the worker
    # so a client disconnect cannot skip it. Two deliberate shape choices:
    #   * the `control.db` connection is opened INSIDE the worker (a
    #     `sqlite3.Connection` is thread-affine), never on the loop thread;
    #   * `OwnerVerificationFailedError` (wrong current password) is turned
    #     into a `False` verdict so the wrapper counts it, exactly like a
    #     failed verify elsewhere; the three system-state errors still
    #     propagate uncounted, as before.
    # The whole call is additionally held under the owner-credential write
    # lock, so a concurrent enroll / password change from another session
    # cannot interleave between the verify and the write (before the offload
    # the event loop serialized these for free).
    #
    # `before_write` refuses the write if the session has ended since the check began. Once it is
    # written, `written` makes the answer say so even if the session ends a moment later.
    #
    # A written change also ends every session, waiting page and return window
    # (ISS-PWCHANGESESSIONS-9.13.1-P2-001). It is queued from the worker, so it happens even if this
    # request is cancelled, and it runs before this coroutine continues. That includes this session,
    # because a copy of its cookie would look the same. Only the answer below, which goes to whoever just
    # proved the current password, carries a new one.
    written = False
    ended: "SessionRecord | None" = None
    loop = asyncio.get_running_loop()

    def _end_sessions() -> None:
        nonlocal ended
        ended = auth.end_sessions_for_password_change(session.session_id)

    def _change() -> bool:
        nonlocal written
        conn = service.conn_factory()
        try:
            change_password(
                ChangePasswordRequest(
                    conn=conn,
                    current_password=current_password,
                    new_password=new_password,
                    before_write=lambda: authz.require_signed_in(session.session_id),
                )
            )
            written = True
            loop.call_soon_threadsafe(_end_sessions)
            return True
        except OwnerVerificationFailedError:
            return False
        finally:
            conn.close()

    try:
        async with auth.owner_credential_write_lock():
            changed = await retry_on_pepper_unavailable(
                lambda: authz.verify_fresh_password_locked(session.session_id, _change), label="profile password change"
            )
    except LockedOutError:
        raise CortexUIError(ErrorCode.RATE_LIMITED) from None
    except (OwnerNotEnrolledError, OwnerVerifierCorruptError, OwnerKeyringPepperUnavailableError):
        # A genuine system-state failure, not a wrong-password guess --
        # mirrors auth.py::_login()'s own identical mapping verbatim, never
        # recorded against the reverify-lockout budget.
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE) from None
    except CortexUIError:
        if not written:
            raise
        changed = True
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw (module docstring)
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    if not changed:
        # record_password_reverify_failure already ran inside the wrapper.
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)
    # record_password_reverify_success already ran inside the wrapper.
    response = JSONResponse({"changed": True})
    replacement = auth.replace_after_password_change(ended) if ended is not None else None
    if replacement is not None:
        _set_session_cookie(
            request, response, replacement.session_id, secure=_cookie_secure_for_request(request)
        )
    return response


def profile_routes() -> "list[Route]":
    """The three profile routes this module contributes to `create_app()`,
    matching every sibling route module's own `*_routes()` -> `list[Route]`
    convention."""
    return [
        Route("/api/v1/profile", _get_profile, methods=["GET"]),
        Route("/api/v1/profile/preferences", _update_preference, methods=["POST"]),
        Route("/api/v1/profile/password", _change_password, methods=["POST"]),
    ]
