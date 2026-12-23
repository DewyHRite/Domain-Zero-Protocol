"""Facade: Profile domain (governing Sec10 row: enroll, login, logout,
effective profile, preference update, mirror state, password change/reset
guidance).

TYPED STUBS THROUGHOUT (pre-T3.21): the control-store backend (`cortex/
control/` -- owner identity, profile revisions, mirror) is net-new and
landed in Phase 2 (UI-05..UI-09, plan Sec2). Login/logout are session
concerns owned by the Phase-3 service auth layer and are NOT facade
operations at all -- they are deliberately absent here. Capability classes
are declared now: reads are `read`; enrollment/preference/password changes
are `mutate` (the extra fresh-verification friction on password change is
Phase-3 gate policy layered on top, not a different capability class).

T3.21 EXTENSION (v9.13.0 dzp-train `train_20260817T210601Z_cortex-ui-full-
ship`, plan row "Appearance/Identity: owner profile, password change,
time/locale/a11y toggles ... via `profile.py::update_preference` ->
`effective_preferences` + `profile_revisions`, `expected_revision`
optimistic concurrency"): flips `get_effective_profile`/`update_preference`/
`change_password` from typed stubs to REAL, wiring the already-built and
already-tested Phase-2 backends directly:

  - `get_effective_profile`/`update_preference` -> `cortex.control.profile.
    resolve_effective_profile()`/`update_preference()` (UI-07, governing
    spec Sec7.2/Sec11.3 -- the `safe defaults < owner global < project
    override < preview` precedence chain, `expected_revision` optimistic
    concurrency).
  - `change_password` -> `cortex.control.owner_identity.change_password()`
    (UI-06, governing spec Sec6.2), which performs a REAL current-password
    Argon2id verification BEFORE writing any new verifier row -- this is
    the "server-side step-up, never a presentation-only gate" duty this
    facade function exists to satisfy (see `owner_identity.change_password`'s
    own docstring: "verifies the CURRENT password first").

`enroll_owner` and `get_mirror_state` remain typed stubs, deliberately
OUT of this task's declared scope: enrollment is `cortex_ui.service.auth.
py`'s own route (`_enroll()`) -- not a facade capability, per this module's
pre-existing docstring above -- and mirror state is Phase 7.3's separate
mirror-worker task.

REQUEST/RESULT SHAPE CHANGES (disclosed): this facade module had NO real
consumer before this task (every function was a typed stub raising
`NotImplementedError`), so widening the three flipped dataclasses to match
their real backend's actual signature is not a breaking change to anything
shipped. `EffectiveProfileRequest` drops the unused `project_id` field and
gains `conn`/`repo_root`/`config` (the real `resolve_effective_profile()`'s
own parameters -- matching `cortex_ui.facade.research`'s own `store: Any`
convention for a caller-opened resource handle). `UpdatePreferenceRequest`
gains the same three plus `actor` (governing Sec11.3's `profile_revisions.
actor` column, attributed by the ROUTE layer -- see `cortex_ui/service/api/
profile.py`'s own docstring for why this is never a client-supplied field).
Both `*Result` dataclasses gain `scope_layers` (governing Sec7.2's own
`EffectiveUserProfile.scope_layers` diagnostic field) alongside the
pre-existing `profile`/`revision` fields.

ERROR TYPES: this module does NOT re-export `cortex.errors.Profile{
RevisionConflict,Validation,UnknownScope}Error`/`cortex.errors.Owner{
VerificationFailed,NotEnrolled,VerifierCorrupt,KeyringPepperUnavailable}
Error` -- `cortex_ui/service/api/profile.py` imports them directly from
`cortex.errors`, matching `cortex_ui/service/api/notifications.py`'s own
established precedent (importing `NotificationValidationError` straight
from `cortex.errors` rather than via a facade re-export) rather than
`cortex_ui/facade/research.py`'s alternate re-export convention -- both
conventions already coexist in this codebase; this task follows the
simpler one since no aliasing is otherwise needed here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from cortex.control import owner_identity as _owner_identity
from cortex.control import profile as _profile_mod

from . import capability, stub_error

_PHASE = "Phase 2 (control store, UI-05..UI-09, plan Sec2 Phase 2)"


@dataclass(frozen=True)
class EffectiveProfileRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db
    repo_root: Any  # str | Path
    config: "dict | None" = None


@dataclass(frozen=True)
class EffectiveProfileResult:
    profile: dict
    revision: int
    scope_layers: "tuple[str, ...]" = ()


@capability("read")
def get_effective_profile(request: EffectiveProfileRequest) -> EffectiveProfileResult:
    resolved = _profile_mod.resolve_effective_profile(request.conn, request.repo_root, request.config)
    return EffectiveProfileResult(
        profile=dict(resolved.values), revision=resolved.revision, scope_layers=resolved.scope_layers
    )


@dataclass(frozen=True)
class EnrollOwnerRequest:
    password: str


@dataclass(frozen=True)
class EnrollOwnerResult:
    enrolled: bool


@capability("mutate", wired=False)
def enroll_owner(request: EnrollOwnerRequest) -> EnrollOwnerResult:
    raise stub_error("profile.enroll_owner", _PHASE)


@dataclass(frozen=True)
class UpdatePreferenceRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db
    repo_root: Any  # str | Path
    key: str
    value: object
    expected_revision: int
    actor: str
    scope: str = "owner_global"
    config: "dict | None" = None


@dataclass(frozen=True)
class UpdatePreferenceResult:
    profile: dict
    revision: int
    scope_layers: "tuple[str, ...]" = ()


@capability("mutate")
def update_preference(request: UpdatePreferenceRequest) -> UpdatePreferenceResult:
    resolved = _profile_mod.update_preference(
        request.conn,
        request.repo_root,
        request.config,
        scope=request.scope,
        key=request.key,
        value=request.value,
        actor=request.actor,
        expected_revision=request.expected_revision,
    )
    return UpdatePreferenceResult(
        profile=dict(resolved.values), revision=resolved.revision, scope_layers=resolved.scope_layers
    )


@dataclass(frozen=True)
class ChangePasswordRequest:
    conn: Any  # sqlite3.Connection, already opened against control.db
    current_password: str
    new_password: str
    before_write: "Callable[[], None]" = lambda: None  # may raise to refuse the write


@dataclass(frozen=True)
class ChangePasswordResult:
    changed: bool


@capability("mutate")
def change_password(request: ChangePasswordRequest) -> ChangePasswordResult:
    # `owner_identity.change_password()` performs the REAL current-password
    # verification itself (raises `OwnerVerificationFailedError` on
    # mismatch) before writing any new verifier row -- see module docstring.
    _owner_identity.change_password(
        request.conn, request.current_password, request.new_password, before_write=request.before_write
    )
    return ChangePasswordResult(changed=True)


@dataclass(frozen=True)
class MirrorStateRequest:
    pass


@dataclass(frozen=True)
class MirrorStateResult:
    state: dict


@capability("read", wired=False)
def get_mirror_state(request: MirrorStateRequest) -> MirrorStateResult:
    raise stub_error("profile.get_mirror_state", _PHASE)
