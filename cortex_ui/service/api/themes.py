"""cortex_ui.service.api.themes -- theme gallery + accent-hue routes (v9.13.0
dzp-train `train_20260817T210601Z_cortex-ui-full-ship`, tasks T3.22-T3.23
+ T3.27).

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes), Sec7.2 (`accent_hue`
preference), Sec7.1 (`theme_installations`), Sec10 (Themes domain row:
"validate, install locally, inspect manifest, preview, activate,
deactivate, remove, and revert to Professional Mode").

NINE ROUTES, matching `cortex_ui/facade/themes.py`'s own nine functions
one-to-one:

  - `GET  /api/v1/themes/accent`     -- `read`-class (Gate 0 only). Wraps
    `get_accent_hue`.
  - `POST /api/v1/themes/accent`     -- `mutate`-class (Gate 0 + CSRF).
    Wraps `set_accent_hue`. Body: `{"value": <number>, "expected_revision":
    int}`.
  - `GET  /api/v1/themes`            -- `read`-class (Gate 0 only). Wraps
    `list_installed_themes` -- the gallery's own listing.
  - `POST /api/v1/themes/validate`   -- `read`-class (Gate 0 only; POST
    because it carries a body, mirrors `cortex_ui.service.api.research`'s
    own `POST /api/v1/research/search` read-class-POST precedent). Wraps
    `validate_theme`. Body: `{"manifest": {...}}`.
  - `GET  /api/v1/themes/inspect`    -- `read`-class (Gate 0 only). Wraps
    `inspect_manifest`. Query param `theme_id`.
  - `GET  /api/v1/themes/preview`    -- `read`-class (Gate 0 only). Wraps
    `preview_theme`. Query param `theme_id`.
  - `POST /api/v1/themes/install`    -- `mutate`-class (Gate 0 + CSRF).
    Wraps `install_theme`. Body: `{"manifest": {...}, "source"?: str}`.
  - `POST /api/v1/themes/activate`   -- `mutate`-class (Gate 0 + CSRF).
    Wraps `activate_theme`. Body: `{"theme_id": str}`.
  - `POST /api/v1/themes/deactivate` -- `mutate`-class (Gate 0 + CSRF).
    Wraps `deactivate_theme`. Body: `{"theme_id": str}`.
  - `POST /api/v1/themes/remove`     -- `mutate`-class (Gate 0 + CSRF) PLUS a
    fresh owner-password re-verification (`authz.require_fresh_password`:
    ISS-THEMEREMOVECLASS-9.13.0-P3-001, USER ruling 2026-10-21). A removed theme
    is reinstallable from its source, so there is NO terminal step-up code,
    NO consequence confirmation and NO backup-status gate. Wraps `remove_theme`.
    Body: `{"theme_id": str, "password": str}`; any other key is ignored.
  - `POST /api/v1/themes/revert`     -- `mutate`-class (Gate 0 + CSRF).
    Wraps `revert_to_professional`. Body: `{}` (no fields read).

NO STARLETTE PATH PARAMETERS (disclosed, deliberate): every route in this
codebase that addresses an individual resource by id uses a flat POST body
field or a GET query-string parameter instead of a `{param}` path segment
(`cortex_ui/service/api/research.py`'s own `investigation_id` convention,
verified directly by reading that module before writing this one) -- this
module follows the SAME established convention rather than introducing the
first `{manifest_id}`-shaped route in this codebase.

`actor` (governing Sec11.3's `profile_revisions.actor` column) is ALWAYS
the server-side literal `"owner"` -- mirrors `cortex_ui.service.api.
profile`'s own identical precedent: a value that must not be
client-forgeable is computed server-side, never read from the request body.

CONNECTION LIFECYCLE -- mirrors `cortex_ui.service.api.profile`'s own
`ProfileService.conn_factory()` precedent exactly: called fresh, once per
request, closed in a `finally` block before the route returns.

TWO CONNECTIONS PER REQUEST FOR FOUR ROUTES (P3 wave P3-I, T3.27a's storage
split): `install`/`inspect`/`preview`/`activate` now ALSO open a `brain.db`
connection (`ThemeService.brain_conn_factory()`, NEW this task) alongside
the existing `control.db` connection -- `install` needs it to satisfy
`cortex.control.themes.install_theme()`'s hard-fail write-order
requirement; `inspect`/`preview`/`activate` need it to resolve and attach
the RENDERABLE content (`cortex_ui.facade.themes._attach_render_content()`)
rather than returning a metadata-only report. `deactivate`/`remove`/
`revert`/the two accent-hue routes do NOT open a `brain.db` connection --
none of their own response shapes need renderable content (see each
route's own inline comment). `default_theme_brain_conn_factory()` reuses
`brain._store(repo, cfg).connect()` (the SAME construction path
`cortex_ui.service.api.retrieval.default_retrieval_resource_factory`
already uses, lazily imported inside the closure per that module's own
established discipline) rather than inventing a second brain.db connection
helper -- this also means encrypted-brain key resolution (`SEC-CORTEX-
ENC-007`) is handled for free, not re-implemented here.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.errors import (
    ProfileRevisionConflictError,
    ProfileValidationError,
    ThemeAlreadyInstalledError,
    ThemeInUseError,
    ThemeNotFoundError,
    ThemeValidationError,
)
from cortex_ui.facade.themes import (
    AccentHueRequest,
    RevertRequest,
    SetAccentHueRequest,
    ThemeGalleryRequest,
    ThemeIdRequest,
    ThemePackageRequest,
    activate_theme,
    deactivate_theme,
    get_accent_hue,
    inspect_manifest,
    install_theme,
    list_installed_themes,
    preview_theme,
    remove_theme,
    revert_to_professional,
    set_accent_hue,
    validate_theme,
)
from cortex_ui.service.api import map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, require_fresh_password
from cortex_ui.service.errors import CortexUIError, ErrorCode

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlite3

__all__ = [
    "ThemeService",
    "default_theme_conn_factory",
    "default_theme_brain_conn_factory",
    "theme_routes",
]

_OWNER_ACTOR = "owner"


def default_theme_conn_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], sqlite3.Connection]":
    """Builds the LAZY `control.db` connection closure `create_app()` hands
    to `ThemeService` by default -- byte-for-byte the same shape as
    `cortex_ui.service.api.profile.default_profile_conn_factory` (this
    route domain's connection target, `control.db`, is the SAME database).
    The `cortex.control.store` import happens INSIDE the closure, never at
    this function's call time, so calling `create_app()` never touches
    `control.db` until an actual themes route request reaches
    `ThemeService.conn_factory()`.

    ISS-TESTLIVECONTROLWRITE-9.13.0-001 (AMD10-57 step 2, condition C):
    `config` now self-heals to `cortex.config.load(repo_root)` when `None`,
    matching the already-safe convention `cortex_ui.service.app._default_
    control_conn_factory`'s own updated docstring names in full. `config={}`
    (explicit, non-`None`) is deliberately NOT self-healed -- see that
    docstring's same disclosed gap."""

    def _connect() -> "sqlite3.Connection":
        from cortex import config as _cfgmod
        from cortex.control import store as _control_store

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return _control_store.connect(repo, cfg)

    return _connect


def default_theme_brain_conn_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], sqlite3.Connection]":
    """Builds the LAZY `brain.db` connection closure `create_app()` hands
    to `ThemeService` by default (P3 wave P3-I, T3.27a). Reuses `brain.
    _store(repo, cfg).connect()` -- the SAME `Store` construction path
    `cortex_ui.service.api.retrieval.default_retrieval_resource_factory`
    already uses (encryption-key resolution included for free, per that
    module's own docstring) -- rather than inventing a second, narrower
    brain.db connection helper. `brain`/`cortex` are imported INSIDE the
    closure, matching this module's own `default_theme_conn_factory`
    (and `retrieval.py`'s own) lazy-import discipline exactly."""

    def _connect() -> "sqlite3.Connection":
        import brain as _cli  # DISCLOSED IMPORT -- see module docstring
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        store = _cli._store(repo, cfg)
        store.init_schema()
        return store.connect()

    return _connect


@dataclass
class ThemeService:
    """Per-app configuration `create_app()` stores at `app.state.themes`,
    mirroring `ProfileService`'s own shape. `repo_root`/`config` are
    carried alongside `conn_factory` because `activate_theme`/`deactivate_
    theme`/`revert_to_professional` need them directly (the `active_theme`
    preference write, via `cortex.control.profile`) -- not derivable from
    an open `sqlite3.Connection` alone. `brain_conn_factory` (NEW, P3 wave
    P3-I, T3.27a) is the SIBLING `brain.db` connection closure -- see
    `default_theme_brain_conn_factory`'s own docstring and this module's
    header comment ("TWO CONNECTIONS PER REQUEST") for which routes use
    it."""

    conn_factory: "Callable[[], sqlite3.Connection]"
    brain_conn_factory: "Callable[[], sqlite3.Connection]"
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


def _parse_theme_id_body(body: dict) -> str:
    theme_id = body.get("theme_id")
    if not isinstance(theme_id, str) or not theme_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="theme_id is required")
    return theme_id


def _parse_manifest_body(body: dict) -> dict:
    manifest = body.get("manifest")
    if not isinstance(manifest, dict):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="manifest (object) is required")
    return manifest


def _map_theme_exception(exc: Exception) -> CortexUIError:
    """Shared exception -> `CortexUIError` translation for every route in
    this module -- mirrors `cortex_ui.service.api.profile`'s own per-route
    `except` chains, consolidated here since every mutate/read route below
    shares the SAME small set of domain exceptions."""
    if isinstance(exc, ThemeValidationError):
        return CortexUIError(ErrorCode.THEME_REJECTED, detail=str(exc))
    if isinstance(exc, ThemeNotFoundError):
        return CortexUIError(ErrorCode.RESOURCE_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ThemeAlreadyInstalledError):
        return CortexUIError(ErrorCode.OPERATION_CONFLICT, detail=str(exc))
    if isinstance(exc, ThemeInUseError):
        return CortexUIError(ErrorCode.OPERATION_CONFLICT, detail=str(exc))
    if isinstance(exc, ProfileValidationError):
        return CortexUIError(ErrorCode.VALIDATION_FAILED, detail=str(exc))
    if isinstance(exc, ProfileRevisionConflictError):
        return CortexUIError(ErrorCode.REVISION_CONFLICT)
    return CortexUIError(map_cortex_exception_to_error_code(exc))


# ---------------------------------------------------------------------------
# Accent hue (T3.22-T3.23)
# ---------------------------------------------------------------------------


async def _get_accent(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_accent_hue)

    service: ThemeService = request.app.state.themes
    conn = service.conn_factory()
    try:
        result = get_accent_hue(AccentHueRequest(conn=conn, repo_root=service.repo_root, config=service.config))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        conn.close()

    return JSONResponse({"accent_hue": result.hue, "revision": result.revision})


async def _set_accent(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=set_accent_hue)

    body = await _read_json_body(request)
    value = body.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="value (number) is required")
    expected_revision = body.get("expected_revision")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="expected_revision (int) is required")

    service: ThemeService = request.app.state.themes
    conn = service.conn_factory()
    try:
        result = set_accent_hue(
            SetAccentHueRequest(
                conn=conn,
                repo_root=service.repo_root,
                config=service.config,
                hue=float(value),
                expected_revision=expected_revision,
                actor=_OWNER_ACTOR,
            )
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        conn.close()

    return JSONResponse({"accent_hue": result.hue, "revision": result.revision})


# ---------------------------------------------------------------------------
# Gallery listing
# ---------------------------------------------------------------------------


async def _list_themes(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=list_installed_themes)

    service: ThemeService = request.app.state.themes
    conn = service.conn_factory()
    try:
        result = list_installed_themes(ThemeGalleryRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        conn.close()

    return JSONResponse({"themes": list(result.themes)})


# ---------------------------------------------------------------------------
# Validate / inspect / preview
# ---------------------------------------------------------------------------


async def _validate(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=validate_theme)

    body = await _read_json_body(request)
    manifest = _parse_manifest_body(body)
    try:
        result = validate_theme(ThemePackageRequest(manifest=manifest))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None

    return JSONResponse({"report": result.report})


async def _inspect(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=inspect_manifest)

    theme_id = request.query_params.get("theme_id")
    if not theme_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="theme_id is required")

    # SEC-CORTEXUI-9.13.0-P2-011 (CWE-404), AMD10-36: both `conn` and
    # `brain_conn` are now opened INSIDE the try (never before it), so a
    # `brain_conn_factory()` failure after `conn_factory()` already
    # succeeded still closes `conn` via the shared `finally` below. UNLIKE
    # `_remove` (SEC-CORTEXUI-9.13.0-P2-007), `brain_conn` is NOT optional
    # for this read path (`inspect_manifest` reads theme package content
    # from brain.db) -- a `brain_conn_factory()` failure is left to
    # propagate as a real error, never a fail-soft `brain_conn=None`
    # degrade (which would silently corrupt the inspect response).
    service: ThemeService = request.app.state.themes
    conn = None
    brain_conn = None
    try:
        conn = service.conn_factory()
        brain_conn = service.brain_conn_factory()
        result = inspect_manifest(ThemeIdRequest(conn=conn, brain_conn=brain_conn, theme_id=theme_id))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        if conn is not None:
            conn.close()
        if brain_conn is not None:
            brain_conn.close()

    return JSONResponse({"report": result.report})


async def _preview(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=preview_theme)

    theme_id = request.query_params.get("theme_id")
    if not theme_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="theme_id is required")

    # SEC-CORTEXUI-9.13.0-P2-011 (CWE-404), AMD10-36: see `_inspect`'s own
    # identical block above for the full rationale -- same fix, same
    # non-optional-brain_conn posture.
    service: ThemeService = request.app.state.themes
    conn = None
    brain_conn = None
    try:
        conn = service.conn_factory()
        brain_conn = service.brain_conn_factory()
        result = preview_theme(ThemeIdRequest(conn=conn, brain_conn=brain_conn, theme_id=theme_id))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        if conn is not None:
            conn.close()
        if brain_conn is not None:
            brain_conn.close()

    return JSONResponse({"report": result.report})


# ---------------------------------------------------------------------------
# Install / activate / deactivate / revert (`mutate`)
# ---------------------------------------------------------------------------


async def _install(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=install_theme)

    body = await _read_json_body(request)
    manifest = _parse_manifest_body(body)
    source = body.get("source", "local")
    if not isinstance(source, str) or not source:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="source, if given, must be a non-empty string")

    # SEC-THEMESCONNORDER-9.13.0-P3-001 (CWE-404), AMD10-36-R: `conn` is opened INSIDE the try (never before it),
    # mirroring `_inspect`/`_preview`'s own SEC-CORTEXUI-9.13.0-P2-011 fix, so a failure after `conn_factory()` still
    # closes it via the shared `finally`.
    #
    # ISS-THEMEINSTALLSTOREHOLD-9.13.0-001 (AMD10-159 round 2, Megumi T3 finding 1): themes/install is manifest class
    # WRITE, so admission only PEEKS the gate; its real hold is taken here. The brain connection (a Store
    # construction, which initialises the schema and opens brain.db) used to be built BEFORE that hold, so a
    # restore, a quarantine or a service-lock loss that began after the peek found brain.db already opened, and a
    # refused hold came only after the open had happened. The hold is now taken FIRST (non-blocking), the brain
    # connection is built INSIDE it, `install_theme` runs, and the brain connection is closed before the hold
    # exits. A refused hold builds and opens nothing in brain.db (it maps to `cortex_degraded`). `brain_conn` stays
    # NON-optional (a factory failure still propagates, mapped through `_map_theme_exception`).
    service: ThemeService = request.app.state.themes
    conn = None
    try:
        conn = service.conn_factory()
        # AMD10-102a1: install needs the brain connection for a hard-fail write-order requirement
        # (revision 1 section 4.3), so it holds a short WRITE (non-blocking, inline on the loop).
        from cortex_ui.service.store_gate import WRITE as _WRITE
        from cortex_ui.service.store_gate import hold_for as _hold_for

        with _hold_for(request, _WRITE, "themes-install", wait=False):
            brain_conn = None
            try:
                brain_conn = service.brain_conn_factory()
                result = install_theme(
                    ThemePackageRequest(conn=conn, brain_conn=brain_conn, manifest=manifest, source=source)
                )
            finally:
                if brain_conn is not None:
                    brain_conn.close()  # closed while the WRITE hold is still held
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        if conn is not None:
            conn.close()

    return JSONResponse({"report": result.report})


async def _activate(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=activate_theme)

    body = await _read_json_body(request)
    theme_id = _parse_theme_id_body(body)

    # SEC-THEMESCONNORDER-9.13.0-P3-001 (CWE-404), AMD10-36-R: see `_install`'s
    # own identical block above for the full rationale -- same fix, same
    # non-optional-brain_conn posture.
    service: ThemeService = request.app.state.themes
    conn = None
    brain_conn = None
    try:
        conn = service.conn_factory()
        brain_conn = service.brain_conn_factory()
        result = activate_theme(
            ThemeIdRequest(
                conn=conn,
                brain_conn=brain_conn,
                theme_id=theme_id,
                repo_root=service.repo_root,
                config=service.config,
                actor=_OWNER_ACTOR,
            )
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        if conn is not None:
            conn.close()
        if brain_conn is not None:
            brain_conn.close()

    return JSONResponse({"report": result.report})


async def _deactivate(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=deactivate_theme)

    body = await _read_json_body(request)
    theme_id = _parse_theme_id_body(body)

    service: ThemeService = request.app.state.themes
    conn = service.conn_factory()
    try:
        result = deactivate_theme(
            ThemeIdRequest(
                conn=conn, theme_id=theme_id, repo_root=service.repo_root, config=service.config, actor=_OWNER_ACTOR
            )
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        conn.close()

    return JSONResponse({"report": result.report})


async def _revert(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=revert_to_professional)

    service: ThemeService = request.app.state.themes
    conn = service.conn_factory()
    try:
        result = revert_to_professional(
            RevertRequest(conn=conn, repo_root=service.repo_root, config=service.config, actor=_OWNER_ACTOR)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        conn.close()

    return JSONResponse({"report": result.report})


# ---------------------------------------------------------------------------
# Remove (`mutate` + fresh password) -- ISS-THEMEREMOVECLASS-9.13.0-P3-001
# (USER ruling 2026-10-21, AMD10-155). Previously `destructive` with the full
# four-gate model; a theme is reinstallable, so that was more friction than the
# action deserves. Now: session + CSRF (the `mutate` gates in `authorize`) and a
# fresh owner-password re-verification taken singly. No step-up, no consequence
# confirmation, no backup gate.
# ---------------------------------------------------------------------------


async def _remove(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz

    decision = await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=remove_theme,
    )

    body = await _read_json_body(request)
    theme_id = _parse_theme_id_body(body)
    await require_fresh_password(
        auth=auth,
        authz=authz,
        session_id=decision.session.session_id,
        body=body,
        label="theme remove",
    )

    # MF-AMD10-30-01 (P2, CWE-400) / SEC-CORTEXUI-9.13.0-039: the facade's remove_theme() forwards `brain_conn` into
    # the module-level orphan-theme_packages GC (AMD10-30 item b), so a real theme-uninstall request opens one.
    #
    # SEC-CORTEXUI-9.13.0-P2-007 (CWE-404), Toji 2026-09-06 CODE-002 (task A13-5): `brain_conn_factory()` is called
    # INSIDE the try (never before it) and degrades to `brain_conn=None` on any failure; remove_theme() treats
    # `brain_conn=None` as "skip the opportunistic orphan-content GC", so a locked or unavailable brain.db can never
    # block a control.db-only removal. `conn` is closed on every exit path by the single `finally` below.
    #
    # SEC-THEMEREMOVESTOREGATE-9.13.0-P2-001 (AMD10-159, Toji 2026-10-23 SEC-TOJI-303, HIGH): this route stays
    # StoreGate-EXEMPT as control-only (`store_gate.py::STORE_EXEMPT`) -- the removal itself writes control.db only and
    # must keep working during a replacement, a quarantine and a service-lock loss -- but the OPTIONAL brain access
    # (building a Store, which initialises the schema, and the orphan-cleanup transaction) is a real brain.db user and
    # used to run with no hold, so it bypassed exclusion. It now takes its OWN non-blocking WRITE hold (the cleanup
    # deletes rows) that covers connection construction, schema init, the cleanup and the connection close, and ALL
    # optional brain access is SKIPPED when that hold cannot be had (a replacement or backup copy holds the store, the
    # store is quarantined, or the service lock was lost): the removal then completes control.db-only and any orphan
    # content is left for a later removal's cleanup, exactly as for an unavailable brain.db.
    #
    # WHY an inline hold and not a deferred, separately gated cleanup worker: the cleanup is a handful of statements
    # that already ran inline in this handler (the same inline, non-blocking WRITE pattern as `_install` above), a
    # deferral would add a queue and a lifetime that has to be drained at shutdown and by a restore for no reader's
    # benefit, and a skipped cleanup is already a supported, self-healing outcome.
    from cortex_ui.service.store_gate import WRITE as _WRITE
    from cortex_ui.service.store_gate import StoreBusy as _StoreBusy
    from cortex_ui.service.store_gate import gate_of as _gate_of

    service: ThemeService = request.app.state.themes
    gate = _gate_of(request)
    conn = service.conn_factory()
    store_hold = None
    brain_conn = None
    try:
        try:
            if gate is not None:
                store_hold = gate.acquire(_WRITE, "themes-remove-cleanup", wait=False)
        except _StoreBusy:
            store_hold = None
            allow_brain = False
        else:
            allow_brain = True  # no gate (a hand-built stub app) or the hold was granted
        if allow_brain:
            try:
                brain_conn = service.brain_conn_factory()
            except Exception:  # noqa: BLE001 - brain.db is optional for removal
                brain_conn = None
        result = remove_theme(ThemeIdRequest(conn=conn, brain_conn=brain_conn, theme_id=theme_id))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise _map_theme_exception(exc) from None
    finally:
        # Megumi AMD10-159 round 2 finding 4: each close is guarded by the next, so a `conn.close()` that raises can
        # never skip closing `brain_conn`, and the hold is released only AFTER both (the hold covers construction,
        # schema init, cleanup and close).
        try:
            try:
                conn.close()
            finally:
                if brain_conn is not None:
                    brain_conn.close()
        finally:
            if store_hold is not None:
                store_hold.release()

    return JSONResponse({"report": result.report})


def theme_routes() -> "list[Route]":
    """The nine theme routes this module contributes to `create_app()`,
    matching every sibling route module's own `*_routes()` -> `list[Route]`
    convention."""
    return [
        Route("/api/v1/themes", _list_themes, methods=["GET"]),
        Route("/api/v1/themes/accent", _get_accent, methods=["GET"]),
        Route("/api/v1/themes/accent", _set_accent, methods=["POST"]),
        Route("/api/v1/themes/validate", _validate, methods=["POST"]),
        Route("/api/v1/themes/inspect", _inspect, methods=["GET"]),
        Route("/api/v1/themes/preview", _preview, methods=["GET"]),
        Route("/api/v1/themes/install", _install, methods=["POST"]),
        Route("/api/v1/themes/activate", _activate, methods=["POST"]),
        Route("/api/v1/themes/deactivate", _deactivate, methods=["POST"]),
        Route("/api/v1/themes/remove", _remove, methods=["POST"]),
        Route("/api/v1/themes/revert", _revert, methods=["POST"]),
    ]
