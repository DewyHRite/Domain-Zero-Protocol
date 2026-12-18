"""Profile revisions + `EffectiveUserProfile` precedence resolver
(v9.13.0 UI-07, governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§7.2 -- the `safe defaults < owner global < project override < preview`
precedence chain -- and §11.3, the `revision_conflict` preference-update
flow).

Persists into `control.db::profile_revisions` / `control.db::effective_preferences`,
whose SHAPES are owned by UI-05's `cortex/control/store.py` (this module owns
only the CRUD/resolution logic on top of those existing tables, matching the
"UI-08 owns the worker; this task owns only the shape" division of labour
already established for `mirror_outbox` in that module's DDL comments).

Project-override scope is keyed by the EXISTING stable Cortex installation
identity (`cortex/paths.py::install_id`) -- not a new identity scheme, per
this task's explicit "reuse, do not invent" instruction.

SCOPE ("v9.12.0 allowlist fields only" per the 2026-08-09 engineering plan's
UI-07 row, EXTENDED 2026-08-19): `accent_hue` was originally excluded here
pending the governing §23 amendment; that amendment was authorized and
applied to the spec on 2026-08-09 (§23), and Sukuna's 2026-08-18 T3.21a
re-verification (`audits/2026-08-18-sukuna-t3.21a-allowlist-amendment.md`)
found the registry-transition gap was the only open item, not a missing
design decision -- see that report and dzp-train
`train_20260817T210601Z_cortex-ui-full-ship` task T3.22-23's own dev-notes
for the full chain. `accent_hue` is therefore now ADDED below (task T3.22,
UI-44's own scope), with the exact validation/canonical-form governing §7.2
specifies: non-finite rejected, finite out-of-range values NORMALIZED
MODULO 360 into `[0, 360)` -- never rejected for being merely out of range,
unlike every other `"float"`-kind key. This needs a DISTINCT validation
`kind` (`"hue"`, see `_validate_and_normalize` below) rather than reusing
`"float"`'s reject-out-of-bounds semantics.

EXTENDED AGAIN 2026-08-19 (task T3.24-25, UI-68, dispatch group G-A): the
twelve `notifications.*` keys (A§5.8 of `docs/superpowers/specs/2026-08-09-
cortex-ui-design-nobara-addendum-notifications.md`) are now ADDED below too.
This closes `IMPL-004` (`audits/2026-08-19-toji-v9-13-0-recent-work-delta.md`):
the notification facade (`cortex_ui/facade/notifications.py`) already defined
and validated these twelve keys, but until this edit `PREFERENCE_ALLOWLIST`
did not permit any of them, so every notification-preference write failed at
this module's `update_preference()` with `ProfileValidationError("unknown
preference key")` regardless of what the facade validated first. Ten of the
twelve are plain `"bool"` kind (identical to every other boolean preference
already here); the two quiet-hours time strings (`notifications.quiet_hours.
start`/`.end`) use `"str"` kind with `max_len=5` -- a WEAKER bound than the
facade's own anchored `^([01]\\d|2[0-3]):[0-5]\\d$` regex, because no `"pattern"`
validation `kind` exists at this layer (only `bool`/`enum`/`float`/`hue`/`str`/
`json`) and adding one is out of this task's scope (a single-key-family regex
kind would be over-fitted machinery for two keys). This is not a gap: `cortex_
ui.facade.notifications._validate_notification_preference_value()` enforces
the real anchored pattern BEFORE ever calling `update_preference()` (see that
module's own "VALIDATION LIVES HERE, NOT IN `profile.py`" docstring section),
so the addendum's "validated server-side before persistence" requirement is
satisfied end-to-end even though this layer's own bound is looser in
isolation. `TestV9_12_0AllowlistScopeOnly` in the sibling test module (its
own `notifications.*`-guard, now vacuous since the keys it guarded against
are legitimately present) is replaced by `TestNotificationPreferenceAllowlist`'s
positive-and-bounded coverage, mirroring `TestAccentHueAllowlist`'s own
precedent for `accent_hue`.

DISCLOSED FILE-OWNERSHIP NOTE (T3.22-23 dispatch, EXTENDED T3.24-25): this
module was outside T3.22-23's originally-declared file set (`cortex_ui/
facade/themes.py`, `cortex_ui/service/api/themes.py`, `cortex_ui/service/
app.py` only) -- editing it there was a necessary, disclosed judgment call:
PRC-P1-1's clearance explicitly authorizes "the real write path" for
`accent_hue` to `control.db`/`effective_preferences`, and that write path's
authoritative allowlist lives here. For T3.24-25 (dispatch group G-A), this
module is explicitly IN this task's own declared file set (the governing
plan's G-A row lists it directly), so no analogous disclosure is needed for
the notification keys' own addition -- `SEC-UIDESIGN-9.13.0-005` is
`approved` and PRC-P1-1 is unblocked for the authoritative write path (see
the T3.24-25 dispatch brief). Both edits are narrow and additive (allowlist
entries only) -- neither touches any existing key's behavior. Flagged for
Megumi review.

Additive-key compatibility (governing §7.2 closing paragraph): readers
IGNORE unknown preference keys (or malformed stored values) with a logged
warning rather than raising -- a row written by a NEWER engine version must
not break an OLDER engine's read path. Writers (including non-persistent
`preview` values, which are validated through the exact same path a
persisted write uses) REJECT any key not in `PREFERENCE_ALLOWLIST` immediately.

RISK REGISTER ITEM 3 (inherited from `store.py`'s and `owner_identity.py`'s
module docstrings, and directly applicable here): this module never imports
`store.py`'s `brain.db` engine, opens a `brain.db` connection, or depends on
the vector/embedding stack. Every function here operates purely on the
`sqlite3.Connection` its caller already opened against `control.db` (e.g.
via `cortex.control.store.connect()`).
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .. import paths as _paths
from ..errors import (
    ProfileRevisionConflictError,
    ProfileUnknownScopeError,
    ProfileValidationError,
)

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Precedence tiers (governing §7.2):
#   safe product defaults < owner global preferences
#                          < current-project overrides
#                          < non-persistent preview values
# ---------------------------------------------------------------------------

TIER_SAFE_DEFAULTS = "safe_defaults"
SCOPE_OWNER_GLOBAL = "owner_global"
SCOPE_PROJECT_OVERRIDE_PREFIX = "project_override"
TIER_PREVIEW = "preview"

PRECEDENCE_TIERS = (
    TIER_SAFE_DEFAULTS,
    SCOPE_OWNER_GLOBAL,
    SCOPE_PROJECT_OVERRIDE_PREFIX,
    TIER_PREVIEW,
)

# The two persisted, writable scope KINDS `update_preference()` accepts.
# `TIER_SAFE_DEFAULTS` is a code-level floor (never written to control.db)
# and `TIER_PREVIEW` is non-persistent by definition -- neither is a valid
# write target, hence not listed here.
_WRITABLE_SCOPE_KINDS = (SCOPE_OWNER_GLOBAL, SCOPE_PROJECT_OVERRIDE_PREFIX)


@dataclass(frozen=True)
class _PreferenceSpec:
    """One `PREFERENCE_ALLOWLIST` entry: default value, validation kind, and
    the kind-specific bounds/choices used by `_validate_and_normalize`."""

    default: object
    kind: str  # "bool" | "enum" | "float" | "hue" | "int" | "str" | "json"
    choices: "tuple[str, ...] | None" = None
    min_value: "float | None" = None
    max_value: "float | None" = None
    max_len: "int | None" = None
    nullable: bool = False


# The preference allowlist. The un-amended v9.12.0 §7.2 bullets are followed
# by the two later, separately gated §23-amendment additions -- `accent_hue`
# (task T3.22) and the twelve `notifications.*` keys (task T3.24-25), both
# now present per this module's own docstring above. Key names for the
# un-amended bullets are this module's own choice: the governing spec
# describes each field in prose, not as a literal key string (unlike
# `accent_hue`/`notifications.*`, which the §23 amendment names explicitly).
PREFERENCE_ALLOWLIST: "dict[str, _PreferenceSpec]" = {
    # "Professional Mode, active visual theme, and active persona pack."
    "professional_mode": _PreferenceSpec(default=False, kind="bool"),
    "active_theme": _PreferenceSpec(
        default="domain-zero-professional", kind="str", max_len=128
    ),
    "active_persona_pack": _PreferenceSpec(
        default=None, kind="str", max_len=128, nullable=True
    ),
    # "Light/dark/system color preference, contrast, reduced motion, text
    # scale, density, and navigation layout."
    "color_scheme": _PreferenceSpec(
        default="system", kind="enum", choices=("light", "dark", "system")
    ),
    "contrast": _PreferenceSpec(
        default="normal", kind="enum", choices=("normal", "high")
    ),
    "reduced_motion": _PreferenceSpec(default=False, kind="bool"),
    "text_scale": _PreferenceSpec(
        default=1.0, kind="float", min_value=0.75, max_value=2.0
    ),
    "density": _PreferenceSpec(
        default="comfortable", kind="enum", choices=("comfortable", "compact")
    ),
    "nav_layout": _PreferenceSpec(
        default="sidebar", kind="enum", choices=("sidebar", "top")
    ),
    # "Accent hue" (governing §7.2, added v9.13.0 by the §23 amendment,
    # T3.22 UI-44): a single bounded float, the owner's chosen OKLCH hue
    # angle (design doc §4.7). Default 196.0 -- the documented "Domain
    # Cyan" primary (§23.4 condition C10). Uses the "hue" validation kind
    # (modulo-360 normalization, never a bounds rejection) -- see
    # `_validate_and_normalize` below.
    "accent_hue": _PreferenceSpec(default=196.0, kind="hue"),
    # "Locale, IANA display time zone, 12/24-hour format, and whether
    # diagnostic views show UTC alongside local time."
    "locale": _PreferenceSpec(default="en-US", kind="str", max_len=35),
    "timezone": _PreferenceSpec(default="UTC", kind="str", max_len=64),
    "time_format": _PreferenceSpec(
        default="24h", kind="enum", choices=("12h", "24h")
    ),
    "show_utc_alongside_local": _PreferenceSpec(default=False, kind="bool"),
    # "Dashboard arrangement and completed guided-workflow checkpoints."
    "dashboard_arrangement": _PreferenceSpec(default=(), kind="json", max_len=8192),
    "completed_checkpoints": _PreferenceSpec(default=(), kind="json", max_len=8192),
    # "Owner-approved non-secret display name and interaction preferences."
    "display_name": _PreferenceSpec(
        default=None, kind="str", max_len=128, nullable=True
    ),
    "interaction_preferences": _PreferenceSpec(default={}, kind="json", max_len=8192),
    # Twelve `notifications.*` keys (governing §7.2, added v9.13.0 by the
    # §23-class amendment, T3.24-25, UI-68). Verbatim transcription of
    # addendum A§5.8's per-key table -- the SAME defaults `cortex_ui.facade.
    # notifications.NOTIFICATION_PREFERENCE_DEFAULTS` already declares (do
    # not hand-edit a default here without updating both places). Ten keys
    # are plain `"bool"`; the two quiet-hours time strings use `"str"` with
    # `max_len=5` -- see this module's own docstring "EXTENDED AGAIN
    # 2026-08-19" section for why that bound is deliberately looser than the
    # facade's own anchored regex, and why that is still correct.
    "notifications.in_app.jobs": _PreferenceSpec(default=True, kind="bool"),
    "notifications.in_app.agents": _PreferenceSpec(default=True, kind="bool"),
    "notifications.in_app.system": _PreferenceSpec(default=True, kind="bool"),
    "notifications.os_enabled": _PreferenceSpec(default=False, kind="bool"),
    "notifications.os.jobs": _PreferenceSpec(default=True, kind="bool"),
    "notifications.os.agents": _PreferenceSpec(default=False, kind="bool"),
    "notifications.os.system": _PreferenceSpec(default=True, kind="bool"),
    "notifications.quiet_hours.enabled": _PreferenceSpec(default=False, kind="bool"),
    "notifications.quiet_hours.start": _PreferenceSpec(
        default="22:00", kind="str", max_len=5
    ),
    "notifications.quiet_hours.end": _PreferenceSpec(
        default="07:00", kind="str", max_len=5
    ),
    "notifications.quiet_hours.allow_critical": _PreferenceSpec(default=False, kind="bool"),
    "notifications.os_prompt_suppressed": _PreferenceSpec(default=False, kind="bool"),
    # Amendment 5, task A5.13 (`UX-002`, dzp-train
    # train_20260817T210601Z_cortex-ui-full-ship): first-run tour completion
    # marker. PROFILE, NEVER localStorage -- per Nobara's Amendment 5
    # session-lifecycle UX ruling §7 (.protocol-state/pending-appends/
    # 2026-08-24-nobara-amendment5-session-lifecycle-ux.md), "versioned, in
    # the authoritative profile". `tour_state` is a plain 3-member enum
    # (same "kind" every other closed-choice preference here already uses,
    # e.g. `color_scheme`/`density`); `tour_seen_version` is the FIRST
    # preference in this allowlist needing a genuine integer -- no existing
    # kind fit ("float" accepts any finite float, including non-integers,
    # which would silently coerce a value like 1.5 rather than reject it,
    # violating this task's own explicit "REJECTED, not coerced" acceptance
    # criterion) -- so a new `kind="int"` is added to
    # `_validate_and_normalize` below, matching `"float"`'s reject-out-of-
    # bounds posture (never `"hue"`'s normalize-instead-of-reject posture --
    # a version counter is not cyclic).
    "onboarding.tour_state": _PreferenceSpec(
        default="unseen", kind="enum", choices=("unseen", "skipped", "completed")
    ),
    "onboarding.tour_seen_version": _PreferenceSpec(default=0, kind="int", min_value=0),
    # ISS-OWNERPASSWORDRECOVERY-9.13.0-001 Phase 2 (v9.13.0), REMEDIATED under
    # SEC-OWNERPWRESETNOTICE-9.13.0-P2-001 (Megumi F2/R2 Ruling A, 2026-09-19):
    # the `event_id` (a `str(uuid.uuid4())`, `cortex.control.audit.
    # record_event()`) of the LAST `crypto.owner_password_reset` SIEM event
    # the owner has acknowledged at their post-login notice. ORIGINALLY this
    # key stored the event's `occurred_at` timestamp instead -- Megumi's
    # security review found that `occurred_at` has only WHOLE-SECOND
    # resolution, so two genuinely distinct reset events landing in the same
    # wall-clock second produced IDENTICAL `occurred_at` strings and the
    # second, unacknowledged reset was silently treated as already
    # acknowledged. `event_id` is always unique per row (never reused), so
    # this collision is now structurally impossible. `insert_seq` (also
    # unique) would have fixed the same defect, but `event_id` was preferred
    # on Megumi's own least-disclosure grounds: `insert_seq` additionally
    # leaks a coarse "how many audit rows exist" ordinal, which an opaque
    # `event_id` does not. This is a RENAME of the key's meaning and name
    # together (no schema change -- still `kind="str"`, `max_len=64`,
    # `nullable=True`; a uuid4 string is 36 characters, well within the
    # bound) -- the OLD key (`security.password_reset_ack_at`) is retired,
    # not migrated: this preference was never shipped/released (v9.13.0 is
    # still pre-release for Cortex UI, see root CLAUDE.md's Cortex UI status
    # note). CORRECTED 2026-09-21 (`ISS-RETIREDPREFKEYWARN-9.13.0-001` --
    # this paragraph previously claimed "no live install can hold a stale
    # value under the old name"; that was false for one maintainer install.
    # CORRECTED AGAIN same day, `SEC-RETIREDKEYCOMMENT-9.13.0-P3-001`: the
    # first correction said "exactly two rows" without naming a table, which
    # read as a claim about `effective_preferences` -- the table this whole
    # module actually operates on -- and was wrong there): one maintainer's
    # live control.db holds TWO append-only `profile_revisions` audit rows
    # under the old name (revisions 28 and 29, both `scope=owner_global`) and
    # exactly ONE current `effective_preferences` row under it (that table's
    # primary key is `(scope, key)`, and `update_preference()`'s persisted
    # write is an upsert on that same pair, so the second write updated the
    # first row in place rather than adding a second one). Both writes were
    # made by the 2026-09-19 `ISS-TESTLIVECONTROLWRITE-9.13.0-001`
    # test-isolation incident (a lane test opened the live database instead
    # of a sandboxed one). The USER ruled, on 2026-09-19 and again on
    # 2026-09-21, to KEEP those rows rather than delete or migrate them --
    # the value was never consumed and is harmless. The old key name is
    # therefore explicitly enumerated in `_RETIRED_PREFERENCE_KEYS` below:
    # `_read_scope_rows` still ignores it and never returns it (identical to
    # any other unrecognized key) but logs it once per process at DEBUG
    # rather than WARNING on every read, and `update_preference` still
    # rejects any write to it exactly like any other key absent from
    # `PREFERENCE_ALLOWLIST` -- a retired key is never writable.
    # Nullable -- absent until the owner's first-ever password reset. Written
    # ONLY through the ordinary, already-existing, authenticated
    # `POST /api/v1/profile/preferences` route -- no NEW HTTP route was added
    # for this feature. `cortex_ui.service.auth._login()` reads this key back
    # (via `resolve_effective_profile()`) to decide whether to surface the
    # notice again on a given login -- see that module's
    # `_password_reset_notice_verdict()` docstring for the exact comparison.
    "security.password_reset_ack_event_id": _PreferenceSpec(
        default=None, kind="str", max_len=64, nullable=True
    ),
}

# Safe product defaults tier -- the code-level floor every EffectiveUserProfile
# starts from, never itself written to control.db.
SAFE_DEFAULTS: "dict[str, object]" = {
    key: spec.default for key, spec in PREFERENCE_ALLOWLIST.items()
}

# Known-retired preference keys (`ISS-RETIREDPREFKEYWARN-9.13.0-001`, v9.13.0).
# A retired key is a key this codebase once wrote/read but has since renamed
# or removed; it is EXPECTED to still turn up in an existing control.db, so
# it must not be treated with the same "something is wrong" severity as a
# key this engine has genuinely never heard of. A retired key is still
# ignored on read and never returned (identical to a truly-unknown key, see
# `_read_scope_rows` below), and it is still REJECTED on write by
# `update_preference` exactly like any other key absent from
# `PREFERENCE_ALLOWLIST` -- retired keys are deliberately never re-added
# there, so a retired key is never writable. The only behavioral difference
# from a truly-unknown key is log severity/volume on read: a retired key
# logs once per process at DEBUG; a truly-unknown key still logs WARNING on
# every read (governing §7.2's additive-key compatibility signal, unchanged).
#
# Currently contains exactly one entry: `security.password_reset_ack_at`,
# renamed to `security.password_reset_ack_event_id` (see that key's own
# allowlist comment above) before this preference was ever shipped/released.
# One maintainer's live control.db holds two append-only `profile_revisions`
# audit rows under this old name and one current `effective_preferences` row
# under it (that table is upserted on its `(scope, key)` primary key -- see
# the exact table breakdown in the allowlist comment above), all written by
# the 2026-09-19 `ISS-TESTLIVECONTROLWRITE-9.13.0-001` test-isolation
# incident; the USER ruled (2026-09-19, 2026-09-21) to KEEP those rows
# rather than delete or migrate them.
_RETIRED_PREFERENCE_KEYS: "frozenset[str]" = frozenset(
    {
        "security.password_reset_ack_at",
    }
)

# Process-lifetime memo of which retired keys have already been logged at
# DEBUG, so a retired key logs at most once per process rather than on every
# read. Module-level by design (it tracks process lifetime, not any single
# connection/scope) -- tests reset it directly
# (`profile._RETIRED_KEYS_LOGGED_THIS_PROCESS.clear()`) so test order and
# test count can never change another test's outcome.
_RETIRED_KEYS_LOGGED_THIS_PROCESS: "set[str]" = set()

# Guards the check-then-add on `_RETIRED_KEYS_LOGGED_THIS_PROCESS`
# (`SEC-RETIREDKEYDEDUP-9.13.0-P3-001`, v9.13.0): a plain `if key not in S:
# S.add(key)` is two separate operations, not one atomic one, so two
# concurrent readers of the same retired key (the ASGI service dispatches
# sync DB-touching handlers through a thread pool) could both observe
# "not yet logged" before either adds it, producing duplicate DEBUG records.
# Scoped ONLY to `_log_retired_key_once` below -- the ordinary
# (non-retired-key) read path in `_read_scope_rows` never touches this lock.
_RETIRED_KEYS_LOG_LOCK = threading.Lock()


@dataclass(frozen=True)
class EffectiveUserProfile:
    """The immutable, resolved preference snapshot governing §7.2 defines.
    `values` is a read-only mapping (`types.MappingProxyType`) -- callers
    receive a value, not a handle into this module's internal state.
    `scope_layers` records which tiers actually contributed a value, in
    precedence order, purely for diagnostics (e.g. a future API response's
    "mirror pending" / debugging surface); it is never used for merge logic
    itself."""

    values: "Mapping[str, object]"
    revision: int
    scope_layers: "tuple[str, ...]"


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    (governing spec §7.5; the same format `owner_identity.py`'s
    `_utc_now_iso()` and `profile_revisions.occurred_at` fixtures already
    use)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def project_scope(repo_root: "str | Path", config: "dict | None" = None) -> str:
    """The `effective_preferences`/`profile_revisions` scope key for THIS
    repo's project-override tier: `"project_override:<install_id>"`. Reuses
    `cortex.paths.install_id()` verbatim -- the SAME stable per-repo identity
    `brain.db`'s own storage namespacing already keys on -- rather than
    inventing a second identity scheme for the control store."""
    return f"{SCOPE_PROJECT_OVERRIDE_PREFIX}:{_paths.install_id(repo_root)}"


def _validate_and_normalize(key: str, value: object) -> object:
    """Validate `value` against `PREFERENCE_ALLOWLIST[key]`'s kind/bounds and
    return its normalized form. Raises `ProfileValidationError` on any
    failure. Assumes `key` is already known to be in the allowlist -- callers
    check that first so the "unknown key" and "invalid value" failure modes
    stay distinguishable."""
    spec = PREFERENCE_ALLOWLIST[key]

    if value is None:
        if spec.nullable:
            return None
        raise ProfileValidationError(f"preference {key!r} does not accept null")

    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise ProfileValidationError(f"preference {key!r} must be a bool")
        return value

    if spec.kind == "enum":
        if not isinstance(value, str) or value not in (spec.choices or ()):
            raise ProfileValidationError(
                f"preference {key!r} must be one of {spec.choices!r}, got {value!r}"
            )
        return value

    if spec.kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ProfileValidationError(f"preference {key!r} must be a number")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ProfileValidationError(
                f"preference {key!r} must be finite (no NaN/Infinity)"
            )
        if spec.min_value is not None and numeric < spec.min_value:
            raise ProfileValidationError(
                f"preference {key!r} value {numeric} is below minimum {spec.min_value}"
            )
        if spec.max_value is not None and numeric > spec.max_value:
            raise ProfileValidationError(
                f"preference {key!r} value {numeric} is above maximum {spec.max_value}"
            )
        return numeric

    if spec.kind == "hue":
        # Governing §7.2 `accent_hue` bullet, verbatim: "the service rejects
        # non-finite values (NaN, +/-Infinity -> validation_failed); finite
        # out-of-range values are normalized modulo 360 into [0, 360); the
        # normalized value is the canonical form used for storage, change
        # detection, and revision-conflict comparison." Deliberately NOT the
        # "float" kind's reject-out-of-bounds behavior above -- a hue is
        # cyclic, so "out of range" is meaningless in the way a bounded
        # linear quantity's range is; only non-finite values are a real
        # error. No hex/free-text entry point exists at this layer (matches
        # design §4.7.5: "No text-entry hex/RGB field") -- this validator
        # only ever accepts a plain number.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ProfileValidationError(f"preference {key!r} must be a number")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ProfileValidationError(
                f"preference {key!r} must be finite (no NaN/Infinity)"
            )
        # Python's `%` on floats always returns a result with the sign of
        # the divisor for a positive divisor, i.e. always in [0, 360) --
        # verified: -10.0 % 360.0 == 350.0, 360.0 % 360.0 == 0.0,
        # 719.5 % 360.0 == 359.5.
        return numeric % 360.0

    if spec.kind == "int":
        # A5.13's own acceptance criterion, verbatim: "an out-of-allowlist
        # or malformed value... is REJECTED, not coerced." `bool` is a
        # Python `int` subtype (`isinstance(True, int) is True`) -- excluded
        # first, exactly as "float"/"hue" above already exclude it, so a
        # bool value is never silently accepted as 0/1. A `float` (even a
        # whole-number one like `1.0`) is REJECTED, never coerced via
        # `int(value)` -- that coercion is precisely what this criterion
        # forbids. Only a real `int` instance is ever accepted.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ProfileValidationError(f"preference {key!r} must be an integer")
        if spec.min_value is not None and value < spec.min_value:
            raise ProfileValidationError(
                f"preference {key!r} value {value} is below minimum {spec.min_value}"
            )
        if spec.max_value is not None and value > spec.max_value:
            raise ProfileValidationError(
                f"preference {key!r} value {value} is above maximum {spec.max_value}"
            )
        return value

    if spec.kind == "str":
        if not isinstance(value, str):
            raise ProfileValidationError(f"preference {key!r} must be a string")
        if spec.max_len is not None and len(value) > spec.max_len:
            raise ProfileValidationError(
                f"preference {key!r} exceeds max length {spec.max_len}"
            )
        return value

    if spec.kind == "json":
        try:
            encoded = json.dumps(value)
        except TypeError:
            raise ProfileValidationError(
                f"preference {key!r} must be JSON-serializable"
            ) from None
        if spec.max_len is not None and len(encoded) > spec.max_len:
            raise ProfileValidationError(
                f"preference {key!r} serialized value exceeds max length {spec.max_len}"
            )
        return json.loads(encoded)

    raise AssertionError(f"unhandled preference kind: {spec.kind!r}")  # pragma: no cover


def _log_retired_key_once(key: str, scope_key: str) -> None:
    """Log a known-retired preference key at DEBUG the first time this
    process sees it, and never again (`_RETIRED_KEYS_LOGGED_THIS_PROCESS`).

    Guarded by `_RETIRED_KEYS_LOG_LOCK` (`SEC-RETIREDKEYDEDUP-9.13.0-P3-001`):
    the check-then-add on the shared module-level set is not atomic on its
    own, and the ASGI service dispatches sync DB-touching handlers through a
    thread pool, so two concurrent reads of the same retired key could both
    observe "not yet logged" before either calls `.add()` without this lock,
    producing more than one DEBUG record and breaking the documented
    at-most-once-per-process contract. Deliberately scoped to ONLY this
    branch -- the lock is never taken on the ordinary (non-retired-key) read
    path, which stays exactly as cheap as before this fix. Log emission
    itself happens AFTER releasing the lock: by the time any caller reaches
    the `_logger.debug` call, the atomic check-and-add already decided
    at most one caller may do so, so holding the lock across the log call
    would only widen the lock's hold time for no correctness benefit."""
    with _RETIRED_KEYS_LOG_LOCK:
        if key in _RETIRED_KEYS_LOGGED_THIS_PROCESS:
            return
        _RETIRED_KEYS_LOGGED_THIS_PROCESS.add(key)
    _logger.debug(
        "ignoring known-retired preference key %r in scope %r "
        "(ISS-RETIREDPREFKEYWARN-9.13.0-001; expected, not a "
        "compatibility warning)",
        key,
        scope_key,
    )


def _read_scope_rows(conn: sqlite3.Connection, scope_key: str) -> "dict[str, object]":
    """Read every `effective_preferences` row for `scope_key`, ignoring (with
    a logged warning, never a raise) any key outside the current allowlist or
    any value that fails to decode -- governing §7.2's additive-key
    compatibility rule, extended defensively to malformed stored values so a
    single corrupt row degrades to "missing" rather than breaking the whole
    resolve."""
    result: "dict[str, object]" = {}
    rows = conn.execute(
        "SELECT key, value FROM effective_preferences WHERE scope = ?", (scope_key,)
    ).fetchall()
    for row in rows:
        key, raw_value = row[0], row[1]
        if key not in PREFERENCE_ALLOWLIST:
            if key in _RETIRED_PREFERENCE_KEYS:
                _log_retired_key_once(key, scope_key)
                continue
            _logger.warning(
                "ignoring unknown preference key %r in scope %r "
                "(additive-key compatibility, governing spec §7.2)",
                key,
                scope_key,
            )
            continue
        try:
            result[key] = json.loads(raw_value)
        except (TypeError, ValueError, json.JSONDecodeError):
            _logger.warning(
                "ignoring malformed stored value for preference key %r in scope %r",
                key,
                scope_key,
            )
            continue
    return result


def _current_revision(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(revision) FROM profile_revisions").fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def resolve_effective_profile(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    preview: "dict[str, object] | None" = None,
) -> EffectiveUserProfile:
    """Compute the immutable `EffectiveUserProfile` for `repo_root` using
    governing §7.2's precedence chain: safe defaults < owner global
    preferences < current-project overrides < non-persistent preview values.

    `preview` values are validated through the exact same
    `_validate_and_normalize` path a persisted write uses (fail closed,
    `ProfileValidationError`) and are NEVER written to `control.db` -- see
    `update_preference()` for the only persisted write path.
    """
    values: "dict[str, object]" = dict(SAFE_DEFAULTS)
    layers: "list[str]" = [TIER_SAFE_DEFAULTS]

    owner_raw = _read_scope_rows(conn, SCOPE_OWNER_GLOBAL)
    if owner_raw:
        values.update(owner_raw)
        layers.append(SCOPE_OWNER_GLOBAL)

    project_raw = _read_scope_rows(conn, project_scope(repo_root, config))
    if project_raw:
        values.update(project_raw)
        layers.append(SCOPE_PROJECT_OVERRIDE_PREFIX)

    if preview:
        normalized_preview: "dict[str, object]" = {}
        for key, value in preview.items():
            if key not in PREFERENCE_ALLOWLIST:
                raise ProfileValidationError(f"unknown preview preference key: {key!r}")
            normalized_preview[key] = _validate_and_normalize(key, value)
        values.update(normalized_preview)
        layers.append(TIER_PREVIEW)

    return EffectiveUserProfile(
        values=MappingProxyType(values),
        revision=_current_revision(conn),
        scope_layers=tuple(layers),
    )


def update_preference(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    scope: str,
    key: str,
    value: object,
    actor: str,
    expected_revision: int,
    _own_transaction: bool = True,
) -> EffectiveUserProfile:
    """Apply one preference write, per governing §11.3's flow: validate ->
    check `expected_revision` against control.db's CURRENT revision inside a
    single `BEGIN IMMEDIATE` transaction -> append an immutable
    `profile_revisions` row -> upsert `effective_preferences` -> return the
    freshly resolved `EffectiveUserProfile`.

    Raises `ProfileRevisionConflictError` (carrying the latest normalized
    profile and its revision) if `expected_revision` no longer matches --
    there is NO last-write-wins behavior across unknown revisions, per §11.3.
    `scope` selects the write target's KIND (`SCOPE_OWNER_GLOBAL` or
    `SCOPE_PROJECT_OVERRIDE_PREFIX`); the caller never has to compute the
    project scope key by hand.

    `_own_transaction` (v9.13.0 T3.27d, `DESIGN-002` -- disclosed, narrow,
    backward-compatible addition; default `True` preserves every existing
    caller's behavior byte-for-byte): when `False`, this function does NOT
    issue its own `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK` -- it assumes the
    CALLER already holds an open transaction on `conn` and will commit or
    roll it back itself. This is what lets `cortex_ui.facade.themes.
    activate_theme()` make the `theme_installations` activation-state write
    and this preference write into ONE atomic transaction (the theme row
    and `effective_preferences.active_theme` must move together, per
    `DESIGN-002`) without this module needing to know anything about
    themes, and without duplicating this function's own validation/
    revision-conflict logic at the call site. On a revision conflict with
    `_own_transaction=False`, this function still raises
    `ProfileRevisionConflictError` but leaves the ROLLBACK to the caller
    (which already owns the transaction and is already in an `except`
    block that will roll back)."""
    if scope not in _WRITABLE_SCOPE_KINDS:
        raise ProfileUnknownScopeError(
            f"scope must be one of {_WRITABLE_SCOPE_KINDS!r}, got {scope!r}"
        )
    if key not in PREFERENCE_ALLOWLIST:
        raise ProfileValidationError(f"unknown preference key: {key!r}")

    normalized = _validate_and_normalize(key, value)
    scope_key = (
        SCOPE_OWNER_GLOBAL if scope == SCOPE_OWNER_GLOBAL else project_scope(repo_root, config)
    )

    if _own_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        current = _current_revision(conn)
        if expected_revision != current:
            latest = resolve_effective_profile(conn, repo_root, config)
            if _own_transaction:
                conn.execute("ROLLBACK")
            raise ProfileRevisionConflictError(latest, current)

        new_revision = current + 1
        now = _utc_now_iso()
        conn.execute(
            "INSERT INTO profile_revisions (revision, scope, changed_fields, actor, occurred_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (new_revision, scope_key, json.dumps([key]), actor, now),
        )
        conn.execute(
            "INSERT INTO effective_preferences (scope, key, value, revision, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(scope, key) DO UPDATE SET "
            " value = excluded.value, revision = excluded.revision, updated_at = excluded.updated_at",
            (scope_key, key, json.dumps(normalized), new_revision, now),
        )
        if _own_transaction:
            conn.execute("COMMIT")
    except ProfileRevisionConflictError:
        raise
    except Exception:
        if _own_transaction:
            conn.execute("ROLLBACK")
        raise

    return resolve_effective_profile(conn, repo_root, config)
