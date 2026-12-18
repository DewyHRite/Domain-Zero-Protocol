"""Agent-bootstrap profile projection adapter + live invalidation events.

v9.13.0 UI-09, governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§7.4 ("Agent bootstrap and live invalidation"), reused verbatim from that
section:

    "No agent may rely on semantic recall to discover user preferences.
    Every Claude and Codex session bootstrap must call the profile
    projection adapter and place the current `EffectiveUserProfile` plus its
    revision in the session context before agent-specific presentation
    rules are applied.

    Session transfer and session-update paths carry the profile revision,
    not a hand-copied list of preferences. If the revision changes while an
    agent session is active, the profile service emits an invalidation
    event. Integrations must refresh before the next user-visible response.
    If refresh fails, the agent retains the last confirmed profile, states
    that preference synchronization is degraded when relevant, and never
    invents a replacement preference."

This module IS "the profile projection adapter" that section refers to: one
function, `bootstrap_profile()`, used for BOTH the very first per-session
call (no `previous` profile exists yet) and every later live-session refresh
(`previous=<the profile the caller already holds>`). See that function's own
docstring for the exact contract of each mode.

INVALIDATION EVENTS ARE IN-PROCESS ONLY (task brief, explicit): a plain
typed dataclass (`ProfileInvalidationEvent`) delivered two ways -- an
optional `on_invalidate` callback invoked synchronously, and always also
returned on `BootstrapResult.invalidation` for callers that poll rather than
register a callback. This is deliberately NOT a new IPC/transport scheme; an
SSE/watcher transport (governing spec's later phases, UI-63+ scope) can wrap
this event without this module ever needing to become one itself.

CONTROLLER DESIGN NOTE (carried forward from the UI-08 review, decision
made here): there is a crash window between `profile.update_preference()`'s
commit and `mirror.project_profile()`'s enqueue call that can leave the
Cortex mirror stale with NEITHER a pending NOR a synced `mirror_outbox` row
for the committed revision -- `mirror.mirror_status()` correctly reports
nothing pending in this state, because nothing was ever enqueued. Per that
module's own `enqueue()` docstring, the mirror was designed with exactly
this in mind ("e.g. an opportunistic retry-on-bootstrap call"). DECISION:
bootstrap IS the reconciliation point. Every `bootstrap_profile()` call
(both the initial call and every refresh, default `reconcile_mirror=True`)
performs one opportunistic, non-blocking pass:

  - a known-pending backlog (`mirror_status().pending`) gets one
    `mirror.drain_outbox()` attempt, which honors its own backoff gate and
    is a no-op if the earliest-eligible row is not yet due;
  - the crash-window gap itself (a committed revision > 0 whose highest
    SYNCED outbox row is behind it, with nothing pending) gets one
    opportunistic `mirror.project_profile()` call, which always re-resolves
    and re-enqueues the CURRENT profile -- this is the exact same
    self-healing behavior that already happens on "the next preference
    write" (per the crash-window's own note), simply performed proactively
    at bootstrap instead of waiting for one.

BOUNDARY (non-negotiable, per this task's explicit instruction): reconciliation
NEVER blocks or degrades the profile result. Every step above is wrapped so
that ANY failure -- a raised exception from `mirror_status`/`drain_outbox`/
`project_profile`, or the mirror subsystem being unavailable entirely -- is
logged and swallowed; `BootstrapResult.mirror` degrades to an
unknown-status placeholder in that case, but `BootstrapResult.profile` and
`BootstrapResult.degraded` are computed FIRST and are never affected by a
mirror-side failure. `reconcile_mirror=False` disables this pass entirely
for a caller that wants a strictly read-only bootstrap (e.g. a
diagnostics/dry-run context). `cortex_writer`/`clock` are forwarded verbatim
to `mirror.project_profile`/`mirror.drain_outbox` -- the SAME injectable-fake
seam those functions already define (RISK REGISTER ITEM 3) -- so this
module never needs, and never takes, a brain.db-only import of its own.

RISK REGISTER ITEM 3: this module imports nothing from `cortex.store`,
`cortex.embedder`, or `cortex.config` -- at module level OR inside any
function body. It calls only `mirror.py`'s own already-seamed public API
(`mirror_status`, `drain_outbox`, `project_profile`), which is itself the
ONE module in this package with a legitimate (and already fully seamed)
reason to reach toward `brain.db`. `import cortex.control.bootstrap`
therefore succeeds on an install with no vector/embedding stack at all,
exactly like every other control-store module.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Optional

from ..errors import BootstrapInvalidPreviousProfileError, ControlSchemaTooNewError
from . import mirror as _mirror
from . import profile as _profile
from .profile import EffectiveUserProfile

_logger = logging.getLogger(__name__)

# Exceptions treated as "refresh failed" per §7.4. Deliberately NARROW: only
# genuine control.db-availability failures (a locked/corrupt/closed
# connection, an I/O error, or a schema newer than this engine understands)
# degrade to "retain the previous profile." A `ProfileValidationError` (a
# malformed `preview` dict the CALLER constructed) is a caller bug, not a
# transient availability problem, and is deliberately excluded here so it
# propagates immediately instead of being silently absorbed into the
# degraded-retention path.
_REFRESH_FAILURE_EXCEPTIONS = (sqlite3.Error, OSError, ControlSchemaTooNewError)

# `BootstrapResult.mirror`'s placeholder when even a best-effort
# `mirror.mirror_status()` read fails -- distinct from `mirror_status()`'s
# own real "nothing pending" shape (`pending: False`), so a caller can tell
# "confirmed nothing pending" apart from "mirror state is currently unknown."
_UNKNOWN_MIRROR_STATUS: dict = {
    "pending": None,
    "pending_count": None,
    "oldest_pending_revision": None,
}


def _utc_now_iso() -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    (governing spec §7.5) and the exact strftime shape `profile.py`'s and
    `mirror.py`'s own `_utc_now_iso()` helpers already use."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ProfileInvalidationEvent:
    """The in-process, typed invalidation signal governing §7.4 describes
    ("the profile service emits an invalidation event"). Carries enough for
    an integration to act without a second round trip: both revisions and
    the already-resolved fresh profile."""

    previous_revision: int
    revision: int
    profile: EffectiveUserProfile
    occurred_at: str


@dataclass(frozen=True)
class BootstrapResult:
    """What one `bootstrap_profile()` call hands back to a session-bootstrap
    caller.

    `profile`: the `EffectiveUserProfile` to place in session context --
        either freshly resolved, or (only when `degraded` is `True`) the
        caller's own retained `previous` profile, verbatim.
    `degraded`: `True` only when a live-session refresh's resolve attempt
        failed and the previous profile was retained instead (§7.4).
        Always `False` for an initial bootstrap (`previous=None`), since a
        failure there propagates rather than degrading -- see
        `bootstrap_profile()`'s own docstring.
    `invalidation`: the `ProfileInvalidationEvent` fired THIS call, or
        `None` if the revision did not change (or this was the initial
        bootstrap, which has no previous revision to compare against).
    `mirror`: `mirror.mirror_status()`'s shape (or the unknown-status
        placeholder on a reconciliation failure) -- the controller design
        note's mirror-observability surface, so a caller never has to make
        a second call just to learn whether the Cortex mirror is behind.
    """

    profile: EffectiveUserProfile
    degraded: bool
    invalidation: "Optional[ProfileInvalidationEvent]"
    mirror: dict


def _apply_mirror_exclusions(eup: EffectiveUserProfile) -> EffectiveUserProfile:
    """Excludes every key whose prefix appears in `mirror.py`'s own
    `_EXCLUDED_KEY_PREFIXES` tuple from agent-bootstrap session context --
    NOT only `notifications.*` (this function's name before
    `ISS-MIRRORPWKEYBAN-9.13.0-001`; renamed because reusing the shared
    tuple directly means every prefix `mirror.py` excludes is excluded here
    too, automatically, and a "notification keys" name became inaccurate the
    moment a second prefix (`"security."`) was added to that tuple).

    Currently excludes two prefixes:
    - `notifications.*` (SEC-UINOTIF-9.13.0-010, Megumi's 2026-08-19 review,
      reaffirmed by her 2026-09-15 T8.2 pass 2 Ruling 2): the twelve
      `notifications.*` preference keys must never enter agent-bootstrap
      session context.
    - `security.*` (`ISS-MIRRORPWKEYBAN-9.13.0-001`, Megumi's 2026-09-21
      ruling): server-side security-acknowledgement bookkeeping (e.g.
      `security.password_reset_ack_event_id`) is audit state, not
      agent-relevant preference context, and was leaking into every
      bootstrap session until this exclusion applied to it too.

    Reuses `_mirror._EXCLUDED_KEY_PREFIXES` directly (this module already
    imports `mirror` as `_mirror` for reconciliation) rather than defining a
    second copy of the same prefix tuple, per Megumi's original ruling's
    own single-source-of-truth preference -- this is also exactly why this
    function automatically picked up the `"security."` prefix the moment
    `mirror.py` added it, with no change needed here beyond this docstring.

    Returns a NEW `EffectiveUserProfile` with the SAME `revision` and
    `scope_layers` -- only `values` changes, and only by removing keys; this
    is scoped to `bootstrap_profile()`'s OWN returned profile, never to
    `profile.resolve_effective_profile()` itself, which UI-63's ledger, the
    future UI-68 preferences surface, and `mirror.py`'s own (separately
    filtered) projection all still need the full, unfiltered value for.
    `EffectiveUserProfile` is frozen -- `dataclasses.replace` is the correct
    way to derive a modified copy, matching `profile.py`'s own established
    convention of building `values` as a `MappingProxyType`."""
    filtered = {
        key: value
        for key, value in eup.values.items()
        if not any(key.startswith(prefix) for prefix in _mirror._EXCLUDED_KEY_PREFIXES)
    }
    return replace(eup, values=MappingProxyType(filtered))


def _safe_mirror_status(conn: sqlite3.Connection) -> dict:
    """`mirror.mirror_status(conn)`, but never raises -- a mirror-status read
    failure must never prevent bootstrap from returning the profile it
    already resolved (or retained)."""
    try:
        return _mirror.mirror_status(conn)
    except Exception:
        _logger.warning(
            "bootstrap: mirror_status(conn) failed; reporting mirror state as unknown",
            exc_info=True,
        )
        return dict(_UNKNOWN_MIRROR_STATUS)


def _last_synced_revision(conn: sqlite3.Connection) -> "int | None":
    row = conn.execute(
        "SELECT MAX(revision) FROM mirror_outbox WHERE status = ?",
        (_mirror.STATUS_SYNCED,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return int(row[0])


def _mirror_gap_exists(conn: sqlite3.Connection, current_revision: int) -> bool:
    """See this module's header docstring, "CONTROLLER DESIGN NOTE," for the
    full writeup. Short version: a real committed revision (> 0) whose
    highest SYNCED `mirror_outbox` row is behind it -- with no pending row
    already covering the gap, since callers only reach this check after
    `mirror_status()` reports zero pending rows (see `_reconcile_mirror`)."""
    if current_revision <= 0:
        return False
    last_synced = _last_synced_revision(conn)
    return last_synced is None or last_synced < current_revision


def _reconcile_mirror(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None",
    current_revision: int,
    *,
    cortex_writer: "Callable[..., None] | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> dict:
    """Opportunistic, non-blocking mirror reconciliation performed once per
    `bootstrap_profile()` call (see the CONTROLLER DESIGN NOTE in this
    module's header docstring). ANY failure here is logged and swallowed --
    bootstrap's primary job (returning the profile) is never blocked or
    degraded by a mirror problem, per this task's explicit instruction."""
    try:
        status = _mirror.mirror_status(conn)
        if status.get("pending"):
            _mirror.drain_outbox(
                conn, repo_root, config, cortex_writer=cortex_writer, clock=clock
            )
        elif _mirror_gap_exists(conn, current_revision):
            _logger.info(
                "bootstrap: mirror gap detected at revision %d (no pending or "
                "synced outbox row covers it) -- opportunistically re-enqueuing",
                current_revision,
            )
            _mirror.project_profile(
                conn, repo_root, config, cortex_writer=cortex_writer, clock=clock
            )
    except Exception:
        _logger.warning(
            "bootstrap: opportunistic mirror reconciliation failed; continuing "
            "with the profile already resolved",
            exc_info=True,
        )
    return _safe_mirror_status(conn)


def bootstrap_profile(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    preview: "dict[str, object] | None" = None,
    previous: "EffectiveUserProfile | None" = None,
    on_invalidate: "Callable[[ProfileInvalidationEvent], None] | None" = None,
    reconcile_mirror: bool = True,
    cortex_writer: "Callable[..., None] | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> BootstrapResult:
    """The function every Claude/Codex session bootstrap calls (governing
    §7.4). Two modes, selected by whether `previous` is supplied:

    **Initial bootstrap** (`previous=None`, the default): resolves the
    CURRENT `EffectiveUserProfile` and returns it with `degraded=False` and
    `invalidation=None`. There is no prior state to retain, so a resolution
    failure PROPAGATES to the caller rather than being silently absorbed --
    returning safe defaults while pretending they came from a successful
    resolve would itself be "inventing a replacement preference," which
    §7.4 forbids just as much on the first call as on a later refresh.

    **Live-session refresh** (`previous=<the profile the caller already
    holds>`): resolves the CURRENT profile.

      - If resolution FAILS (a genuine control.db-availability problem --
        see `_REFRESH_FAILURE_EXCEPTIONS`), the PREVIOUS profile is
        returned verbatim with `degraded=True` and `invalidation=None`.
        This call never raises for that case (§7.4: "the agent retains the
        last confirmed profile ... and never invents a replacement
        preference").
      - If resolution succeeds and the revision is UNCHANGED, the fresh
        profile is returned (identical values) with `degraded=False` and
        `invalidation=None` -- no event fires for a no-op refresh.
      - If resolution succeeds and the revision CHANGED, a
        `ProfileInvalidationEvent` is built, `on_invalidate` is invoked
        with it (if supplied), and it is always also returned on
        `BootstrapResult.invalidation`.

    A malformed `previous` (anything other than `None` or an
    `EffectiveUserProfile`) raises `BootstrapInvalidPreviousProfileError`
    immediately -- a caller-contract violation, not a refresh failure; see
    that exception's own docstring for why this must fail closed rather
    than silently degrading to "no previous profile."

    `preview` is forwarded verbatim to `profile.resolve_effective_profile`
    (the same non-persistent preview-tier semantics UI-07 already defines).
    It is never applied when returning a `degraded` retained profile, since
    a preview is by definition volatile per-call state, not something
    carried across a failed refresh.

    `reconcile_mirror` (default `True`), `cortex_writer`, and `clock` govern
    the opportunistic mirror reconciliation pass described in this module's
    "CONTROLLER DESIGN NOTE" header section; `cortex_writer`/`clock` are
    forwarded verbatim to `mirror.project_profile`/`mirror.drain_outbox`
    (the same injected-fake seam those functions already define) and exist
    here purely so callers -- including tests -- never have to let this
    module's default production writer touch a real `brain.db`.
    """
    if previous is not None and not isinstance(previous, EffectiveUserProfile):
        raise BootstrapInvalidPreviousProfileError(
            f"previous must be an EffectiveUserProfile or None, got {type(previous)!r}"
        )

    if previous is None:
        eup = _profile.resolve_effective_profile(conn, repo_root, config, preview=preview)
        eup = _apply_mirror_exclusions(eup)
        mirror_state = (
            _reconcile_mirror(
                conn, repo_root, config, eup.revision, cortex_writer=cortex_writer, clock=clock
            )
            if reconcile_mirror
            else _safe_mirror_status(conn)
        )
        return BootstrapResult(profile=eup, degraded=False, invalidation=None, mirror=mirror_state)

    try:
        eup = _profile.resolve_effective_profile(conn, repo_root, config, preview=preview)
        eup = _apply_mirror_exclusions(eup)
    except _REFRESH_FAILURE_EXCEPTIONS:
        _logger.warning(
            "bootstrap: profile refresh failed; retaining last confirmed "
            "profile at revision %d (degraded)",
            previous.revision,
            exc_info=True,
        )
        return BootstrapResult(
            profile=previous,
            degraded=True,
            invalidation=None,
            mirror=_safe_mirror_status(conn),
        )

    mirror_state = (
        _reconcile_mirror(
            conn, repo_root, config, eup.revision, cortex_writer=cortex_writer, clock=clock
        )
        if reconcile_mirror
        else _safe_mirror_status(conn)
    )

    if eup.revision == previous.revision:
        return BootstrapResult(profile=eup, degraded=False, invalidation=None, mirror=mirror_state)

    event = ProfileInvalidationEvent(
        previous_revision=previous.revision,
        revision=eup.revision,
        profile=eup,
        occurred_at=_utc_now_iso(),
    )
    if on_invalidate is not None:
        on_invalidate(event)
    return BootstrapResult(profile=eup, degraded=False, invalidation=event, mirror=mirror_state)
