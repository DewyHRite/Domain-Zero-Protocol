"""Facade: Notifications domain (task T2.11, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row T2.11).

Governing plan row (`docs/superpowers/plans/2026-08-17-cortex-ui-full-ship-
train-plan.md` line 75): "Notification history route per D5 (ledger read +
mark-read/dismiss mutations)." Governing design decision D5: "the 8th gap
outside the manifest's 7 -- backend ledger is real, no HTTP route serves it."

MANIFEST STATUS (task T2.11, RECONCILED 2026-08-18): "notifications" was not
one of the 18 modules in `cortex_ui.facade.MODULES` at this module's initial
authoring time (the UI-02 brief's Sec10-domain-row manifest, frozen before
the UI-63/UI-64/UI-65 notification addendum existed) -- it has no Sec10
domain row to slot into, the same reason the SIEM/telemetry facade was ALSO
ruled outside that manifest (`cortex_ui/facade/__init__.py`'s own CONTROLLER
RULING). Folding into `diagnostics`/`storage`/`release` was considered and
rejected -- none of the three is a real capability-semantics fit, and
`diagnostics.py`'s own docstring is explicit that "all report-builders...
read throughout", which a `mutate`-class mark-read/dismiss function would
falsify by simply being present there. This module's initial delivery
therefore shipped as a disclosed, known break of `tests/cortex_ui/
test_facade_contract.py::TestModulesManifest::test_no_stray_undeclared_
facade_modules`'s closed-set assertion, flagged for Gojo/Sukuna
reconciliation. **Gojo's wave-reconciliation disposition (2026-08-18,
same-day)**: "The closed set exists to catch undeclared strays; this module
is reviewed and attributed, so the correct fix is declaration, not folding."
`notifications` is now DECLARED as `MODULES`' 19th member
(`cortex_ui/facade/__init__.py`'s own GOJO DISPOSITION docstring section);
`EXPECTED_MODULES` in `test_facade_contract.py` was updated the same
attributed way, and this module now passes every per-module contract check
in that file, same as the pre-existing 18.

Wired directly to `cortex.control.notifications` (UI-63's real ledger/
read-state CRUD -- `record_event()`/`list_events()`/`get_event()`/
`mark_read()`/`set_dismissed()`/`get_read_state()`/`mark_all_read()`/
`get_seen_through()`), the SAME module `cortex_ui/service/events.py` (UI-64)
already imports directly for its own SSE envelope construction -- this
facade adds the missing HTTP-reachable READ + read-state MUTATE surface
`events.py`'s own module docstring explicitly named as NOT this codebase's
job ("the durable record is `cortex.control.notifications`'... `notification_
events` ledger (UI-63), fetched over the authenticated history API (UI-67),
not this buffer").

CAPABILITY CLASSIFICATION (governing Sec6.3, function is the unit of
classification, `cortex_ui.facade.__init__`'s own established convention):
`list_notifications` observes only -- `read`. `mark_notification_read`/
`mark_all_notifications_read`/`dismiss_notification` durably flip a
per-event read-state row (an ordinarily reversible change: dismissed/read
can be flipped back, and the underlying ledger row is never touched by any
of these three) -- `mutate`, the same class `cortex_ui.facade.memory.
remember` already uses for a comparably reversible durable write.

CONN, NOT STORE/EMBEDDER (a disclosed difference from every sibling wired
module in this package): every function here takes a raw `sqlite3.
Connection` against `control.db` -- the SAME connection shape `cortex_ui.
service.auth.AuthService._conn()` already threads through this codebase,
never a `cortex.store.Store`/`cortex.embedder.Embedder` pair (those back the
vector `brain.db`, a wholly different database this domain never touches --
matching `cortex/control/notifications.py`'s own RISK REGISTER ITEM 3 note
that it "never imports `store.py`'s `brain.db` engine").

TASKS T3.24-T3.25 EXTENSION (v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row "Notification settings
(I7, 12 preference keys) + OS desktop notification opt-in"): adds the
preference READ/WRITE surface for the twelve `notifications.*` I7 keys, a
DIFFERENT concern from the ledger/read-state CRUD above (a preference is a
CHOICE, an event/read-state is HISTORY -- addendum A section 5.8's own
closing rule: "Read-state is not on this list and must never be added to
it.").

AUTHORITY: `SEC-UIDESIGN-9.13.0-005` (approved 2026-08-18) -- the governing-
spec section 7.2 allowlist amendment covering these twelve keys was
authorized 2026-08-09 (section 23 amendment record; addendum
`docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara-addendum-
notifications.md` section A5.8 is the authoritative per-key table this
module transcribes verbatim into `NOTIFICATION_PREFERENCE_DEFAULTS`/
`_QUIET_HOURS_TIME_PATTERN` below).

MECHANISM REUSE, NOT REINVENTION (D11-style "one writer choke point"
principle applied to preferences): these twelve keys ride the SAME
`cortex.control.profile` allowlist/revision-conflict/reset-disposition
machinery every other preference already uses (`resolve_effective_profile`/
`update_preference`, `SCOPE_OWNER_GLOBAL`) -- inheriting Sukuna's C7
additive-key rule and the reset dispositions (governing section 6.4: purged
by factory reset, retained by normal/appearance/login reset) for free, per
`SEC-UINOTIF-9.13.0-010`'s own requirement ("inherit Sukuna C7/C9, reset
dispositions"). This module does NOT build a second, parallel preference
store.

CROSS-MODULE DEPENDENCY -- LANDED (2026-08-19, IMPL-004 closure): an earlier
revision of this module disclosed `cortex.control.profile.PREFERENCE_
ALLOWLIST` as a file this task was barred from editing, with the twelve
entries these keys need staged rather than applied. That was true for the
T3.22/T3.23 wave (a different dispatch, whose own file set did not include
`profile.py` for the notification keys). For THIS dispatch (T3.24-25, group
G-A), `profile.py` is directly in this task's own declared file set (the
governing plan's G-A row lists it explicitly) -- `SEC-UIDESIGN-9.13.0-005`
is `approved` and PRC-P1-1 is unblocked (see this module's own AUTHORITY
paragraph above), so the allowlist merge is applied HERE, in the same
change, rather than staged for a reconciler. `cortex.control.profile.
PREFERENCE_ALLOWLIST` now carries all twelve `notifications.*` keys (ten
`"bool"`-kind, two `"str", max_len=5`-kind for the quiet-hours time
strings) -- `update_preference()` no longer raises for any of them.
`get_notification_preferences`'s own read path (see its docstring below)
remains tolerant of an ABSENT key regardless, which is now a defensive
property rather than a live pre-merge condition it depends on.

VALIDATION LIVES HERE, NOT IN `profile.py` (disclosed design choice):
`cortex.control.profile._PreferenceSpec.kind` supports `bool`/`enum`/
`float`/`str`/`json` only -- no `pattern` kind exists for the anchored
quiet-hours time regex A section 5.8 rows 9-10 require, and this module
cannot add one (see the CROSS-MODULE DEPENDENCY note above). The staged
allowlist entries for `notifications.quiet_hours.start`/`.end` therefore
use the weaker `kind="str", max_len=5` bound at the profile.py layer; THIS
module's own `_validate_notification_preference_value()` enforces the
actual anchored pattern BEFORE ever calling `update_preference()`,
satisfying addendum A5.8's "validated server-side before persistence"
requirement (the addendum does not mandate which server-side layer performs
it) as long as this facade module remains the only caller
`cortex_ui.service.api.notifications` routes preference writes through --
which it is (D11-style single writer choke point).

RE.ASCII (Sukuna forward note, binding, `audits/2026-08-18-sukuna-
t3.21a-allowlist-amendment.md`): Python's default `\\d` matches non-ASCII
decimal digits (e.g. U+0661 ARABIC-INDIC DIGIT ONE, U+FF11 FULLWIDTH DIGIT
ONE) under the implicit Unicode mode a `str` pattern uses by default, which
would let a non-ASCII numeral slip through an anchored 5-character time
regex whose intent is exactly `[0-9]`. `_QUIET_HOURS_TIME_PATTERN` is
compiled with `re.ASCII` so `\\d` is restricted to `[0-9]` only -- see
`tests/cortex_ui/test_facade_notifications.py::TestQuietHoursRegexAscii`
for the non-ASCII-digit rejection proof this note mandates (task T3.24-25,
dispatch group G-A -- that test class did not exist before this task added
it, despite this docstring paragraph's own prior claim that it did; see
dev-notes.md for the disclosure).

CONSENT DEFAULTS (binding, Sukuna re-verification): `os_enabled`,
`os.agents`, `quiet_hours.allow_critical`, and `os_prompt_suppressed` all
default `False` in `NOTIFICATION_PREFERENCE_DEFAULTS` below, matching
addendum A5.8 rows 4/6/11/12 exactly -- OS-boundary content requires
explicit opt-in, and enabling OS delivery for the `agents` category is a
SECOND, separate opt-in on top of `os_enabled` (row 6's own default `False`
even though the in-app equivalent, `in_app.agents`, defaults `True`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from cortex.control import notifications as _notifications
from cortex.control import profile as _profile
from cortex.errors import ProfileValidationError

from . import capability


_INSTANT_PATTERN = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$", re.ASCII
)


def _parse_instant(value: Any) -> "datetime | None":
    """An RFC 3339 instant to an aware UTC datetime, or None when it is not one. Written by hand rather than with
    `datetime.fromisoformat` because the supported floor (Python 3.9) does not read a trailing `Z`; accepts a
    fraction of any length (kept to microseconds) and a numeric offset, so two spellings of one instant compare equal."""
    if not isinstance(value, str):
        return None
    match = _INSTANT_PATTERN.match(value)
    if match is None:
        return None
    base, fraction, zone = match.groups()
    try:
        moment = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    moment = moment.replace(microsecond=int((fraction or "0")[:6].ljust(6, "0")))
    if zone == "Z":
        return moment.replace(tzinfo=timezone.utc)
    sign = 1 if zone[0] == "+" else -1
    offset = timedelta(hours=int(zone[1:3]), minutes=int(zone[4:6]))
    if offset >= timedelta(hours=24):
        return None
    return (moment - sign * offset).replace(tzinfo=timezone.utc)


def _covered_by_watermark(occurred_at: Any, seen_through: Any) -> bool:
    """True iff the event happened at or before the owner's "Mark all as read" mark. Compared as instants, not
    as text. When either side cannot be read as an instant the answer is False (never read), so a value this
    code cannot interpret can never hide an unread event."""
    moment, mark = _parse_instant(occurred_at), _parse_instant(seen_through)
    return moment is not None and mark is not None and moment <= mark


def _joined_event(conn: Any, event: dict, seen_through: "str | None" = None) -> dict:
    """Merges one ledger row with its (possibly absent) read-state row --
    `read`/`dismissed` are NOT ledger columns (A§3.3's `notification_read_
    state` is a separate table; `cortex/control/notifications.py`'s own
    module docstring/`NotificationRow.tsx`'s own wire-type docstring both
    state this explicitly) -- absence of any read-state row means unread
    and not-dismissed, mirrored here rather than left for every caller to
    re-derive.

    `read` has two independent sources: the event's own read-state row, and the "Mark all as read" high-water
    mark (`seen_through`, one `schema_meta` value; marking all never writes a row per event). An event is read
    if either says so; an event newer than the mark and without its own row stays unread."""
    read_state = _notifications.get_read_state(conn, event["event_id"])
    merged = dict(event)
    row_read = read_state is not None and read_state["read_at_utc"] is not None
    merged["read"] = row_read or _covered_by_watermark(event.get("occurred_at"), seen_through)
    merged["dismissed"] = bool(read_state["dismissed"]) if read_state is not None else False
    return merged


@dataclass(frozen=True)
class ListNotificationsRequest:
    conn: Any  # sqlite3.Connection against control.db
    limit: "int | None" = None


@dataclass(frozen=True)
class ListNotificationsResult:
    events: list  # list[dict], newest-first, each joined per _joined_event
    seen_through: "str | None"


@capability("read")
def list_notifications(request: ListNotificationsRequest) -> ListNotificationsResult:
    """Ledger history, newest-first, each event joined with its own
    read-state -- cortex.control.notifications.list_events + get_read_state
    + get_seen_through."""
    events = _notifications.list_events(request.conn, limit=request.limit)
    seen_through = _notifications.get_seen_through(request.conn)
    return ListNotificationsResult(
        events=[_joined_event(request.conn, event, seen_through) for event in events],
        seen_through=seen_through,
    )


@dataclass(frozen=True)
class ReadStateResult:
    read_state: dict  # {"event_id", "read_at_utc", "dismissed"} -- get_read_state's own shape


@dataclass(frozen=True)
class MarkNotificationReadRequest:
    conn: Any  # sqlite3.Connection against control.db
    event_id: str


@capability("mutate")
def mark_notification_read(request: MarkNotificationReadRequest) -> ReadStateResult:
    """Marks one ledger event read (idempotent -- a second call against an
    already-read event re-stamps `read_at_utc` to now rather than erroring)
    -- cortex.control.notifications.mark_read. Raises `cortex.errors.
    NotificationValidationError` for an unknown `event_id` -- the caller
    (the API route) maps this to the closed Sec11.2 taxonomy."""
    return ReadStateResult(read_state=_notifications.mark_read(request.conn, request.event_id))


@dataclass(frozen=True)
class DismissNotificationRequest:
    conn: Any  # sqlite3.Connection against control.db
    event_id: str
    dismissed: bool = True


@capability("mutate")
def dismiss_notification(request: DismissNotificationRequest) -> ReadStateResult:
    """Sets (or, with `dismissed=False`, clears) one ledger event's
    dismissed flag -- idempotent, same shape as `mark_notification_read`.
    cortex.control.notifications.set_dismissed. Raises `cortex.errors.
    NotificationValidationError` for an unknown `event_id`, same as
    `mark_notification_read`."""
    return ReadStateResult(
        read_state=_notifications.set_dismissed(request.conn, request.event_id, request.dismissed)
    )


@dataclass(frozen=True)
class MarkAllNotificationsReadRequest:
    conn: Any  # sqlite3.Connection against control.db
    through: str  # RFC 3339 UTC instant -- server-computed, never client-supplied (see API route)


@dataclass(frozen=True)
class MarkAllNotificationsReadResult:
    seen_through: str


@capability("mutate")
def mark_all_notifications_read(request: MarkAllNotificationsReadRequest) -> MarkAllNotificationsReadResult:
    """O(1) high-water-mark write, NEVER one row update per ledger event --
    cortex.control.notifications.mark_all_read. Idempotent: re-marking with
    the same (or an earlier) `through` value is a harmless no-op overwrite
    of the same high-water-mark key."""
    _notifications.mark_all_read(request.conn, through=request.through)
    return MarkAllNotificationsReadResult(seen_through=request.through)


# ---------------------------------------------------------------------------
# Preferences (tasks T3.24-T3.25) -- the twelve I7 `notifications.*` keys.
# See module docstring's TASKS T3.24-T3.25 EXTENSION section for authority,
# mechanism-reuse rationale, the disclosed cross-module staging gap, and the
# RE.ASCII / CONSENT DEFAULTS binding notes.
# ---------------------------------------------------------------------------

# Verbatim transcription of addendum A5.8's per-key table (`docs/superpowers/
# specs/2026-08-09-cortex-ui-design-nobara-addendum-notifications.md`), which
# is the authoritative source for every default below -- do not hand-edit a
# value here without updating that table's own row first.
NOTIFICATION_PREFERENCE_DEFAULTS: "dict[str, object]" = {
    "notifications.in_app.jobs": True,  # row 1
    "notifications.in_app.agents": True,  # row 2
    "notifications.in_app.system": True,  # row 3
    "notifications.os_enabled": False,  # row 4 -- OS boundary: opt-in
    "notifications.os.jobs": True,  # row 5 -- inert while row 4 is False
    "notifications.os.agents": False,  # row 6 -- SECOND opt-in beyond row 4
    "notifications.os.system": True,  # row 7 -- inert while row 4 is False
    "notifications.quiet_hours.enabled": False,  # row 8
    "notifications.quiet_hours.start": "22:00",  # row 9 -- inert while row 8 is False
    "notifications.quiet_hours.end": "07:00",  # row 10 -- inert while row 8 is False
    "notifications.quiet_hours.allow_critical": False,  # row 11
    "notifications.os_prompt_suppressed": False,  # row 12 -- SEC-UINOTIF-9.13.0-006/A5.7(d)
}

# Declared in addendum A5.8 table-row order, matching this codebase's
# established "iteration order mirrors the authoritative table" convention
# (e.g. `cortex.control.profile.PREFERENCE_ALLOWLIST`'s own prose-bullet
# ordering).
NOTIFICATION_PREFERENCE_KEYS: "tuple[str, ...]" = tuple(NOTIFICATION_PREFERENCE_DEFAULTS)

# Addendum A5.8 rows 9-10: "exactly five characters" matching this pattern,
# validated server-side before persistence. See module docstring's RE.ASCII
# section for why `re.ASCII` is mandatory here, not optional hardening.
_QUIET_HOURS_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$", re.ASCII)

_QUIET_HOURS_STRING_KEYS = frozenset(
    {"notifications.quiet_hours.start", "notifications.quiet_hours.end"}
)


def _validate_notification_preference_value(key: str, value: object) -> None:
    """Raises `ProfileValidationError` for an unknown key or an out-of-bounds
    value. Every key in `NOTIFICATION_PREFERENCE_KEYS` other than the two
    quiet-hours time strings is a plain boolean (addendum A5.8's own type
    column) -- checked generically here rather than per-key, since ten of
    the twelve keys share the identical `bool` bound."""
    if key not in NOTIFICATION_PREFERENCE_KEYS:
        raise ProfileValidationError(f"unknown notification preference key: {key!r}")
    if key in _QUIET_HOURS_STRING_KEYS:
        if not isinstance(value, str) or not _QUIET_HOURS_TIME_PATTERN.match(value):
            raise ProfileValidationError(
                f"preference {key!r} must be a string matching "
                r"^([01]\d|2[0-3]):[0-5]\d$ (exactly 5 characters, 24h, "
                f"ASCII digits only), got {value!r}"
            )
        return
    if not isinstance(value, bool):
        raise ProfileValidationError(f"preference {key!r} must be a bool, got {value!r}")


def _extract_notification_preferences(values: "dict[str, object]") -> "dict[str, object]":
    """Projects the twelve `notifications.*` keys out of a resolved
    `EffectiveUserProfile.values` mapping, falling back to
    `NOTIFICATION_PREFERENCE_DEFAULTS` for any key absent from `values` --
    tolerant of BOTH the pre-merge state (see module docstring's DISCLOSED
    CROSS-MODULE DEPENDENCY section: `values` will not contain these keys
    at all until the staged `PREFERENCE_ALLOWLIST` patch lands) and the
    post-merge state (once merged, `values` carries them from
    `profile.SAFE_DEFAULTS`/an owner-global override, and this fallback
    becomes a harmless no-op)."""
    return {
        key: values.get(key, NOTIFICATION_PREFERENCE_DEFAULTS[key])
        for key in NOTIFICATION_PREFERENCE_KEYS
    }


@dataclass(frozen=True)
class GetNotificationPreferencesRequest:
    conn: Any  # sqlite3.Connection against control.db
    repo_root: Any  # str | Path -- project-override scope derivation (unused for owner_global reads, carried for symmetry with update_notification_preference)
    config: "dict | None" = None


@dataclass(frozen=True)
class NotificationPreferencesResult:
    preferences: "dict[str, object]"  # exactly the twelve NOTIFICATION_PREFERENCE_KEYS
    revision: int


@capability("read")
def get_notification_preferences(
    request: GetNotificationPreferencesRequest,
) -> NotificationPreferencesResult:
    """Resolves the twelve `notifications.*` preferences via
    `cortex.control.profile.resolve_effective_profile` (owner-global tier;
    these keys have no project-override UI surface, matching
    `cortex_ui.facade.profile`'s own owner-global-only precedent for its
    T3.21 toggles) and projects out exactly the twelve I7 keys, defaulting
    any not-yet-present key (pre-merge tolerance, see module docstring)."""
    resolved = _profile.resolve_effective_profile(request.conn, request.repo_root, request.config)
    return NotificationPreferencesResult(
        preferences=_extract_notification_preferences(dict(resolved.values)),
        revision=resolved.revision,
    )


@dataclass(frozen=True)
class UpdateNotificationPreferenceRequest:
    conn: Any  # sqlite3.Connection against control.db
    repo_root: Any  # str | Path
    config: "dict | None"
    key: str
    value: object
    actor: str
    expected_revision: int


@capability("mutate")
def update_notification_preference(
    request: UpdateNotificationPreferenceRequest,
) -> NotificationPreferencesResult:
    """Validates `request.key`/`request.value` against this module's OWN
    twelve-key allowlist + quiet-hours pattern (module docstring's
    VALIDATION LIVES HERE section) BEFORE ever calling
    `cortex.control.profile.update_preference` (owner-global scope, same
    optimistic-concurrency `expected_revision` contract every other
    preference write already uses). Raises `ProfileValidationError` for an
    unknown key or an out-of-bounds value, `ProfileRevisionConflictError`
    for a stale `expected_revision` -- both propagate unchanged; the route
    layer maps them, matching `cortex_ui.service.api.profile`'s own
    established mapping precedent for the identical two exceptions."""
    _validate_notification_preference_value(request.key, request.value)
    resolved = _profile.update_preference(
        request.conn,
        request.repo_root,
        request.config,
        scope=_profile.SCOPE_OWNER_GLOBAL,
        key=request.key,
        value=request.value,
        actor=request.actor,
        expected_revision=request.expected_revision,
    )
    return NotificationPreferencesResult(
        preferences=_extract_notification_preferences(dict(resolved.values)),
        revision=resolved.revision,
    )
