"""cortex_ui.service.api.siem_export_connector -- SIEM export-connector
routes, UI-84 ONLY (task T3.28, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row "SIEM dashboard/export
UX (USER-ruled IN): ... UI-84 opt-in UX with fresh-password step-up on the
3 transitions"). Backs `frontend/cortex-ui/src/screens/siem/
ExportConnectorPanel.tsx`.

THE ONE GOVERNED, DISCLOSED OUTBOUND-EXCEPTION SURFACE (USER ruling,
2026-08-19, superseding an interim mid-session descope inquiry): the new
standing USER directive -- "all aspects of the Cortex UI must stay local so
external users are protected" -- put `SEC-SIEM-9.13.0-001`'s previously-
approved outbound TCP+TLS exception under active re-review. The USER's
final ruling: **UI-84 STANDS, in full.** The export connector remains the
ONE governed exception to the local-only default posture, precisely
BECAUSE it is off by default, explicitly operator-configured (an owner
must create a destination and provide an endpoint before anything can ever
be sent), and gated by the targeted step-up + C2/C3/C5 conditions this
module and its facade sibling (`cortex_ui.facade.siem_export_connector`)
implement below -- those conditions are not merely "nice to have" anymore;
per the ruling, they are the ENTIRE justification for the carve-out
surviving a directive that would otherwise have removed it. C3 in
particular (explainer acknowledged before ANY outbound attempt, including
a "test" send) is singled out by the ruling as "the path most likely to be
missed" -- see `_test_send()` below for the exact point it is enforced.

STRUCTURALLY SEPARATE FROM UI-81 (kept even though the descope did not
happen -- per the ruling: "good hygiene rather than insurance... a
governed exception should be legible as a distinct thing, not diffused
through the dashboard"): this module is the ENTIRE outbound-exception
route surface. `cortex_ui/service/api/siem_dashboard.py` (UI-81, local
reads only) never imports anything from this file, and this file never
imports anything from that one except the shared `map_cortex_exception_to_
error_code`/`authorize`/error-taxonomy primitives every route module in
this package already shares. See dev-notes.md's own "UI-84 outbound-
exception dependency" section for the authoritative, permanent list of
every file this exception comprises -- the list `LOCAL-1`'s own printed
allowlist (once that gate lands) must stay consistent with.

LOCAL-1 COMPLIANCE (the new repo-wide static gate, owned by the reconciler/
T3.31, not built by this task): `LOCAL-1` asserts no module under
`cortex_ui/` performs outbound network I/O, with EXACTLY ONE named
allowlist entry -- `.protocol-state/brain/cortex/control/siem_export.py`.
This module (and its facade sibling) is NOT and must never become a second
allowlist entry: neither file imports `requests`/`urllib.request`/`httpx`/
`aiohttp`/`http.client`, nor opens a raw `socket`/`ssl` client connection,
anywhere. Every outbound byte this feature ever sends leaves the process
through exactly one call site -- `siem_export.default_sender()`
(`.protocol-state/brain/cortex/control/siem_export.py`) -- reached
transitively through `siem_export.deliver_pending()`, which THIS module
calls via the facade, never directly. If any future change to this module
appeared to require an outbound call anywhere outside that one file, that
would widen the exception the USER ruling approved -- exactly what the
directive forbids -- and must be flagged rather than written.

SEVEN ROUTES:

  - `GET /api/v1/siem/export-consent` -- `read`-class. Wraps `get_export_
    consent_status`. Response: `{"acknowledged": bool, "acknowledged_at":
    str|None}`.
  - `POST /api/v1/siem/export-consent/acknowledge` -- `mutate`-class (Gate 0
    + CSRF only -- acknowledging the explainer is itself risk-neutral, not
    an outbound attempt). Wraps `acknowledge_export_consent`. Response:
    `{"ok": true, "acknowledged_at": str}`.
  - `POST /api/v1/siem/export-destinations` -- `mutate`-class PLUS the
    targeted step-up gate (ALWAYS, `SEC-SIEM-9.13.0-017`'s `create`
    transition). Wraps `create_export_destination`.
  - `POST /api/v1/siem/export-destinations/{destination_id}/enable` --
    `mutate`-class PLUS the targeted step-up gate (ALWAYS, `enable`
    transition). Wraps `enable_export_destination`.
  - `POST /api/v1/siem/export-destinations/{destination_id}/disable` --
    ordinary `mutate`-class, NO step-up (risk-reducing). Wraps
    `disable_export_destination`.
  - `PATCH /api/v1/siem/export-destinations/{destination_id}` -- `mutate`-
    class PLUS the targeted step-up gate ONLY when the body changes
    `endpoint`/`credential_secret` (the `change-endpoint-or-credential`
    transition) or turns certificate checking off (`tls_verify: false`).
    Wraps `update_export_destination`.
  - `POST /api/v1/siem/export-destinations/{destination_id}/test-send` --
    `mutate`-class, NO step-up (test-send is not one of the three named
    step-up transitions), but the C3 consent gate applies (enforced INSIDE
    the facade function, BEFORE `siem_export.deliver_pending` is ever
    called -- the exact "before ANY outbound attempt including a test send"
    enforcement point the USER ruling calls out by name). Wraps
    `send_test_export_event`.

TARGETED STEP-UP -- REAL SERVER-SIDE, NOT THE FOUR-GATE MODEL (governing
ruling `SEC-SIEM-9.13.0-017`, "the first of the four `break_glass` gates,
taken singly"; standing Megumi duty #2 for this task, "REAL server-side
fresh-password step-up behind `onConfirm` -- not a client-side gate"):
`siem_export.py`'s own `StepUpConfirmationToken` is STRUCTURAL-only (it
cannot itself verify a password -- see that module's own docstring). The
REAL Argon2id verification happens HERE, in `_require_fresh_password()`
below, reusing `AuthService.verify_owner_password()` and `AuthzService`'s
EXISTING per-session fresh-password re-verification lockout
(`is_password_reverify_locked_out`/`record_password_reverify_failure`/
`record_password_reverify_success`) -- the SAME reuse precedent `cortex_ui.
service.api.profile._change_password()` already establishes for an
analogous "mutate-class action with extra fresh-verification friction
layered on top, not the full four-gate destructive/break_glass model"
situation (see that module's own docstring's "DISCLOSED REUSE" section,
copied here almost verbatim because the shape of the problem is identical:
`AuthzService`'s terminal step-up gate -- `is_step_up_confirmed`/`mark_
step_up_confirmed_out_of_band` -- is deliberately NEVER touched by this
module, for the SAME reason `profile.py`'s docstring gives: "that gate has
no consuming out-of-band channel wired for an ordinary mutate action and
would fail closed for every caller, forever"). This is a DELIBERATE
DEVIATION from the literal "read commit `5260a43` (T3.6-T3.9 four-gate
step-up)" instruction in this task's own dispatch brief: `5260a43`'s
four-gate model is for `destructive`-class capabilities (Sec6.3's full
password + terminal step-up + consequence + backup model); the SEC-SIEM
ruling explicitly classifies destination CRUD as `mutate`-class PLUS ONLY
the first gate, taken singly -- applying the FULL four-gate model here
would be over-scoped relative to the ratified condition, and would
additionally require a terminal step-up channel this action has no
business demanding (mirrors `profile.py`'s own identical reasoning for
password-change). Flagged here explicitly for Megumi's review, not
silently substituted.

`StepUpConfirmationToken` CONSTRUCTION -- only AFTER `_require_fresh_
password()` succeeds: `fresh_password_verified_at=utc_now_rfc3339()`,
`issued_by_install_id=<the SAME install_id this request resolves and
passes to the facade call>` -- never client-suppliable, matching
`siem_export.StepUpConfirmationToken`'s own docstring ("`issued_by_
install_id`: must match the `install_id` the mutation call itself is made
under").

REFUSAL -> ERROR-CODE MAPPING (disclosed design choice, for Megumi review):
this codebase's stable Sec11.2 taxonomy has no dedicated "refused" body
shape distinct from its closed `ErrorCode` set (module docstring precedent:
`profile.py`'s own "REVISION-CONFLICT RESPONSE SHAPE" section makes the
identical choice for an analogous problem). Rather than inventing a new,
ad hoc `{"ok": false, "refusal_reason": ...}` 200-status success-shaped
body for a facade-level REFUSAL (C2/C3/step-up-shape), this module maps
each `ExportDestinationMutationResult.refusal_reason` (or
`TestExportSendResult.refusal_reason`) prefix to the closest-fit EXISTING
`ErrorCode` and raises `CortexUIError` with the reason preserved verbatim
as `detail` (local-diagnostic-only, never shown to the browser verbatim,
per `errors.py`'s own discipline) -- `_refusal_to_error()` below is the
single mapping point. `export_consent_required` -> `LEGAL_ACCEPTANCE_
REQUIRED` (428) is the closest existing taxonomy fit for "must review and
accept an explainer before this action can proceed" -- no dedicated
"consent" code exists in the closed 20-code taxonomy. `endpoint_unsafe_
address_class` -> `VALIDATION_FAILED` (400, ordinary bad-input shape). Any
OTHER refusal reason (a `siem_export.py`-originated step-up-token-shape
refusal) -> `STEP_UP_REQUIRED` (403) -- the closest fit for "the step-up
gate this action requires was not satisfied."

D11 (governing decision): this module never writes `siem_events` -- it
reaches `siem_export_destinations`/`siem_export_state`/`schema_meta`
exclusively through the facade's own `create_export_destination`/`enable_
export_destination`/`disable_export_destination`/`update_export_
destination`/`send_test_export_event`/`acknowledge_export_consent`, which
themselves call ONLY `cortex.control.siem_export`. `tests/cortex_ui/
test_api_siem_export_connector.py::TestD11NoDirectSiemEventsWrite` proves
this at the grep level.

RESOURCE CONSTRUCTION -- mirrors `cortex_ui.service.api.reset.ResetService`
exactly: a bare `(repo, cfg)` pair via `LazyResolvedResource`, used ONLY for
`resolve_install_id()` (imported from `cortex_ui.facade.reset`, the SAME
SEC-ACCESS-008-FOLLOWUP-3-validated resolution every other install-id-
needing route in this codebase already reuses -- never re-derived here).
The `control.db` connection itself is obtained fresh, once per request, via
the ALREADY-EXISTING `request.app.state.control_conn_factory` seam
(`cortex_ui.service.app.create_app()`'s own T3.17-T3.20 addition,
`reset.py`'s `_reset_factory()` route's own established precedent for
reusing it directly rather than threading a second, redundant conn_factory
through this module's own service dataclass) -- closed in a `finally`
block before each route returns, matching `profile.py`'s own CONNECTION
LIFECYCLE discipline.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex.control.siem_export import StepUpConfirmationToken, update_needs_step_up
from cortex.errors import (
    OwnerKeyringPepperUnavailableError,
    OwnerNotEnrolledError,
    OwnerVerifierCorruptError,
)
from cortex_ui.facade.reset import ResolveInstallIdRequest, resolve_install_id
from cortex_ui.facade.siem_export_connector import (
    CreateExportDestinationRequest,
    DisableExportDestinationRequest,
    EnableExportDestinationRequest,
    ExportConsentRequest,
    SendTestExportEventRequest,
    UpdateExportDestinationRequest,
    acknowledge_export_consent,
    create_export_destination,
    disable_export_destination,
    enable_export_destination,
    get_export_consent_status,
    send_test_export_event,
    update_export_destination,
)
from cortex_ui.service.api import (
    LazyResolvedResource,
    map_cortex_exception_to_error_code,
    utc_now_rfc3339,
)
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize
from cortex_ui.service._verify_lockout import LockedOutError, retry_on_pepper_unavailable
from cortex_ui.service.errors import CortexUIError, ErrorCode

__all__ = [
    "SiemExportConnectorService",
    "default_siem_export_connector_resource_factory",
    "siem_export_connector_routes",
]

_EXPORT_CONSENT_PATH = "/api/v1/siem/export-consent"
_EXPORT_CONSENT_ACK_PATH = "/api/v1/siem/export-consent/acknowledge"
_EXPORT_DESTINATIONS_PATH = "/api/v1/siem/export-destinations"
_EXPORT_DESTINATION_ENABLE_PATH = "/api/v1/siem/export-destinations/{destination_id}/enable"
_EXPORT_DESTINATION_DISABLE_PATH = "/api/v1/siem/export-destinations/{destination_id}/disable"
_EXPORT_DESTINATION_PATH = "/api/v1/siem/export-destinations/{destination_id}"
_EXPORT_DESTINATION_TEST_SEND_PATH = "/api/v1/siem/export-destinations/{destination_id}/test-send"


def default_siem_export_connector_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, dict]]":
    """Builds the lazy `(repo, cfg)` closure `SiemExportConnectorService`
    wraps in a `LazyResolvedResource` -- byte-for-byte `reset.py`'s own
    `default_reset_resource_factory` shape (used ONLY for install_id
    resolution here, never for a `Store`/`Embedder`)."""

    def _build() -> "tuple[Path, dict]":
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return repo, cfg

    return _build


@dataclass
class SiemExportConnectorService:
    """Per-app configuration `create_app()` (via the reconciler's STAGED
    merge -- see module docstring) stores at `app.state.
    siem_export_connector`, mirroring `ResetService`'s own shape exactly."""

    resource: "LazyResolvedResource[tuple[Path, dict]]"


async def _read_json_body(request: Request) -> dict:
    """Duplicated from every sibling route module's own identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention."""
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


def _control_conn(request: Request):
    """Opens a fresh `control.db` connection via the ALREADY-EXISTING
    `app.state.control_conn_factory` seam -- see module docstring's
    RESOURCE CONSTRUCTION section for why this module never builds its own
    second conn_factory."""
    return request.app.state.control_conn_factory()


def _resolve_install_id(service: SiemExportConnectorService) -> str:
    repo, cfg = service.resource.resolve()
    return resolve_install_id(
        ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
    ).install_id


def _refusal_to_error(refusal_reason: str) -> CortexUIError:
    """Single mapping point, `refusal_reason` (a facade-level typed
    refusal) -> `CortexUIError` -- see module docstring's REFUSAL ->
    ERROR-CODE MAPPING section for the full disclosed rationale."""
    if refusal_reason.startswith("export_consent_required"):
        return CortexUIError(ErrorCode.LEGAL_ACCEPTANCE_REQUIRED, detail=refusal_reason)
    if refusal_reason.startswith("endpoint_unsafe_address_class"):
        return CortexUIError(ErrorCode.VALIDATION_FAILED, detail=refusal_reason)
    return CortexUIError(ErrorCode.STEP_UP_REQUIRED, detail=refusal_reason)


async def _require_fresh_password(
    request: Request, *, auth: AuthService, authz: AuthzService, session_id: str, body: dict
) -> None:
    """The REAL server-side fresh-password re-verification for the three
    SEC-SIEM-9.13.0-017-named step-up transitions -- see module docstring's
    TARGETED STEP-UP section for the full rationale and the `profile.py`
    precedent this reuses. Raises `CortexUIError` on any failure; returns
    `None` (no value) on success, having already recorded the reverify
    success/failure against the SAME per-session `AuthzService` budget
    `authorize()`'s own Gate 1 uses for `destructive`/`break_glass`
    actions."""
    password = body.get("password")
    if not isinstance(password, str) or not password:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="password is required for this action (fresh re-verification, "
            "SEC-SIEM-9.13.0-017)",
        )
    if authz.is_password_reverify_locked_out(session_id):
        raise CortexUIError(ErrorCode.RATE_LIMITED)
    try:
        # AMD10-94 (`ISS-LIGHTLOGINLOAD-9.13.0-001`): the SAME off-event-loop
        # move as `auth.py::_login()`'s / `authz.py::authorize()`'s
        # identically-shaped calls -- see `auth.py::_login()`'s own comment
        # for the full rationale (verbatim-reused, never re-explained
        # divergently).
        #
        # AMD10-94 ROUND 1 (`SEC-ARGONOFFLOAD-9.13.0-P1-001` / `-P2-001`):
        # SAME cancellation-safe, per-`session_id`-serialized wrapper as
        # `auth.py::_login()`'s / `authz.py::authorize()`'s own round-1 fix
        # -- see `AuthzService.verify_fresh_password_locked()`'s own
        # docstring and `cortex_ui.service._verify_lockout`'s module
        # docstring for the full rationale (verbatim-reused, never
        # re-explained divergently). This is the SAME `AuthzService`
        # instance and lock registry `authorize()` Gate 1 uses, so a
        # concurrent attempt from either caller against the same
        # session_id is serialized against the other, not just against
        # itself. `record_password_reverify_success`/`record_password_
        # reverify_failure` are now called INSIDE this wrapper, not
        # separately below.
        verified = await retry_on_pepper_unavailable(
            lambda: authz.verify_fresh_password_locked(session_id, lambda: auth.verify_owner_password(password)),
            label="siem export step-up",
        )
    except LockedOutError:
        raise CortexUIError(ErrorCode.RATE_LIMITED) from None
    except (
        OwnerNotEnrolledError,
        OwnerVerifierCorruptError,
        OwnerKeyringPepperUnavailableError,
    ):
        # A genuine system-state failure, not a wrong-password guess --
        # mirrors auth.py::_login()'s / authz.py::authorize()'s own
        # identical mapping verbatim, never recorded against the
        # reverify-lockout budget.
        raise CortexUIError(ErrorCode.INTERNAL_FAILURE) from None
    if not verified:
        # record_password_reverify_failure already ran inside
        # verify_fresh_password_locked.
        raise CortexUIError(ErrorCode.AUTHENTICATION_FAILED)
    # Recheck the original session after the awaited verification, as the
    # shared freshness check does. No egress mutation has run yet.
    session = auth.get_session(session_id)
    if session is None or session.stage != "authenticated":
        raise CortexUIError(ErrorCode.SESSION_EXPIRED)


def _build_step_up(install_id: str) -> StepUpConfirmationToken:
    return StepUpConfirmationToken(
        fresh_password_verified_at=utc_now_rfc3339(), issued_by_install_id=install_id
    )


# ---------------------------------------------------------------------------
# Consent (C3)
# ---------------------------------------------------------------------------


async def _export_consent_status(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=get_export_consent_status)

    conn = _control_conn(request)
    try:
        result = get_export_consent_status(ExportConsentRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"acknowledged": result.acknowledged, "acknowledged_at": result.acknowledged_at})


async def _export_consent_acknowledge(request: Request) -> JSONResponse:
    """`POST /api/v1/siem/export-consent/acknowledge` -- mutate, NO step-up
    (acknowledging the explainer is itself risk-neutral, not an outbound
    attempt)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 + CSRF (mutate-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=acknowledge_export_consent)

    conn = _control_conn(request)
    try:
        result = acknowledge_export_consent(ExportConsentRequest(conn=conn))
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"ok": result.ok, "acknowledged_at": result.acknowledged_at})


# ---------------------------------------------------------------------------
# Destination CRUD -- mutate, step-up on the 3 named transitions.
# ---------------------------------------------------------------------------


def _parse_create_body(body: dict) -> dict:
    type_ = body.get("type")
    if not isinstance(type_, str) or not type_:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="type is required")
    endpoint = body.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="endpoint is required")
    credential_secret = body.get("credential_secret")
    if credential_secret is not None and not isinstance(credential_secret, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="credential_secret must be a string")
    tls_verify = body.get("tls_verify", True)
    if not isinstance(tls_verify, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="tls_verify must be a bool")
    min_severity = body.get("min_severity")
    event_classes = body.get("event_classes")
    enabled = body.get("enabled", False)
    if not isinstance(enabled, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="enabled must be a bool")
    return {
        "type": type_,
        "endpoint": endpoint,
        "credential_secret": credential_secret,
        "tls_verify": tls_verify,
        "min_severity": min_severity,
        "event_classes": event_classes,
        "enabled": enabled,
    }


async def _create_destination(request: Request) -> JSONResponse:
    """`POST /api/v1/siem/export-destinations` (`mutate`-class + ALWAYS
    step-up, `create` transition)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: SiemExportConnectorService = request.app.state.siem_export_connector

    session = (
        await authorize(request, auth=auth, authz=authz, facade_fn=create_export_destination)
    ).session

    body = await _read_json_body(request)
    fields = _parse_create_body(body)
    await _require_fresh_password(request, auth=auth, authz=authz, session_id=session.session_id, body=body)

    conn = _control_conn(request)
    try:
        install_id = _resolve_install_id(service)
        result = create_export_destination(
            CreateExportDestinationRequest(
                conn=conn,
                step_up=_build_step_up(install_id),
                install_id=install_id,
                **fields,
            )
        )
        if not result.ok:
            raise _refusal_to_error(result.refusal_reason or "refused")
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"ok": True, "destination_id": result.destination_id})


async def _enable_destination(request: Request) -> JSONResponse:
    """`POST /api/v1/siem/export-destinations/{destination_id}/enable`
    (`mutate`-class + ALWAYS step-up, `enable` transition)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: SiemExportConnectorService = request.app.state.siem_export_connector
    destination_id = request.path_params["destination_id"]

    session = (
        await authorize(request, auth=auth, authz=authz, facade_fn=enable_export_destination)
    ).session

    body = await _read_json_body(request)
    await _require_fresh_password(request, auth=auth, authz=authz, session_id=session.session_id, body=body)

    conn = _control_conn(request)
    try:
        install_id = _resolve_install_id(service)
        result = enable_export_destination(
            EnableExportDestinationRequest(
                conn=conn,
                destination_id=destination_id,
                step_up=_build_step_up(install_id),
                install_id=install_id,
            )
        )
        if not result.ok:
            raise _refusal_to_error(result.refusal_reason or "refused")
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"ok": True, "destination_id": result.destination_id})


async def _disable_destination(request: Request) -> JSONResponse:
    """`POST /api/v1/siem/export-destinations/{destination_id}/disable`
    (ordinary `mutate`-class, NO step-up -- risk-reducing)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: SiemExportConnectorService = request.app.state.siem_export_connector
    destination_id = request.path_params["destination_id"]

    await authorize(request, auth=auth, authz=authz, facade_fn=disable_export_destination)

    conn = _control_conn(request)
    try:
        install_id = _resolve_install_id(service)
        result = disable_export_destination(
            DisableExportDestinationRequest(conn=conn, destination_id=destination_id, install_id=install_id)
        )
        if not result.ok:
            raise _refusal_to_error(result.refusal_reason or "refused")
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"ok": True, "destination_id": result.destination_id})


def _parse_update_body(body: dict) -> dict:
    fields: dict = {}
    if "endpoint" in body:
        endpoint = body.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint:
            raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="endpoint must be a non-empty string")
        fields["endpoint"] = endpoint
    if "credential_secret" in body:
        credential_secret = body.get("credential_secret")
        if not isinstance(credential_secret, str) or not credential_secret:
            raise CortexUIError(
                ErrorCode.VALIDATION_FAILED, detail="credential_secret must be a non-empty string"
            )
        fields["credential_secret"] = credential_secret
    if "tls_verify" in body:
        tls_verify = body.get("tls_verify")
        if not isinstance(tls_verify, bool):
            raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="tls_verify must be a bool")
        fields["tls_verify"] = tls_verify
    if "min_severity" in body:
        fields["min_severity"] = body.get("min_severity")
    if "event_classes" in body:
        fields["event_classes"] = body.get("event_classes")
    return fields


async def _update_destination(request: Request) -> JSONResponse:
    """`PATCH /api/v1/siem/export-destinations/{destination_id}`
    (`mutate`-class; step-up ONLY when `endpoint`/`credential_secret` is
    present in the body -- the `change-endpoint-or-credential` transition --
    or `tls_verify` is false)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: SiemExportConnectorService = request.app.state.siem_export_connector
    destination_id = request.path_params["destination_id"]

    session = (
        await authorize(request, auth=auth, authz=authz, facade_fn=update_export_destination)
    ).session

    body = await _read_json_body(request)
    fields = _parse_update_body(body)
    needs_password = update_needs_step_up(
        endpoint=fields.get("endpoint"),
        credential_secret=fields.get("credential_secret"),
        tls_verify=fields.get("tls_verify"),
    )

    conn = _control_conn(request)
    try:
        install_id = _resolve_install_id(service)
        step_up = None
        if needs_password:
            await _require_fresh_password(
                request, auth=auth, authz=authz, session_id=session.session_id, body=body
            )
            step_up = _build_step_up(install_id)
        result = update_export_destination(
            UpdateExportDestinationRequest(
                conn=conn,
                destination_id=destination_id,
                install_id=install_id,
                step_up=step_up,
                **fields,
            )
        )
        if not result.ok:
            raise _refusal_to_error(result.refusal_reason or "refused")
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse({"ok": True, "destination_id": result.destination_id})


async def _test_send(request: Request) -> JSONResponse:
    """`POST /api/v1/siem/export-destinations/{destination_id}/test-send`
    (`mutate`-class, NO step-up -- test-send is not a named step-up
    transition -- but the C3 consent gate is enforced INSIDE the facade
    call, BEFORE `siem_export.deliver_pending` ever runs. This is the exact
    "before ANY outbound attempt including a test send" enforcement point
    the USER ruling singles out by name -- see module docstring's own
    header)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: SiemExportConnectorService = request.app.state.siem_export_connector
    destination_id = request.path_params["destination_id"]

    await authorize(request, auth=auth, authz=authz, facade_fn=send_test_export_event)

    conn = _control_conn(request)
    try:
        install_id = _resolve_install_id(service)
        result = send_test_export_event(
            SendTestExportEventRequest(conn=conn, destination_id=destination_id, install_id=install_id)
        )
        if not result.ok and result.refusal_reason is not None:
            raise _refusal_to_error(result.refusal_reason)
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        conn.close()

    return JSONResponse(
        {
            "ok": result.ok,
            "delivered": result.delivered,
            "gap_detected": result.gap_detected,
            "last_error": result.last_error,
        }
    )


def siem_export_connector_routes() -> "list[Route]":
    """The seven UI-84 routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention. NOT
    mounted by this task -- see module docstring's own NOT WIRED section
    (`cortex_ui/service/api/siem_dashboard.py`'s own copy of that section
    for the identical reconciler-discipline rationale); this function is
    what the reconciler's STAGED merge (dev-notes.md) calls, as ONE
    self-contained addition removable by omitting exactly this one call."""
    return [
        Route(_EXPORT_CONSENT_PATH, _export_consent_status, methods=["GET"]),
        Route(_EXPORT_CONSENT_ACK_PATH, _export_consent_acknowledge, methods=["POST"]),
        Route(_EXPORT_DESTINATIONS_PATH, _create_destination, methods=["POST"]),
        Route(_EXPORT_DESTINATION_ENABLE_PATH, _enable_destination, methods=["POST"]),
        Route(_EXPORT_DESTINATION_DISABLE_PATH, _disable_destination, methods=["POST"]),
        Route(_EXPORT_DESTINATION_PATH, _update_destination, methods=["PATCH"]),
        Route(_EXPORT_DESTINATION_TEST_SEND_PATH, _test_send, methods=["POST"]),
    ]
