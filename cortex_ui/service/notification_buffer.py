"""cortex_ui.service.notification_buffer -- session-scoped in-memory ring
buffer for SSE push replay (task UI-64, v9.13.0 Phase 3).

Governing spec `docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara-
addendum-notifications.md` A§4.5 ("Delivery over the existing SSE channel --
replay is a convenience, never an authority"), rules 1-4:

  1. `Last-Event-ID` is client-supplied and MUST NEVER function as an
     authorization primitive. A supplied id is resolved ONLY against the
     buffer belonging to the caller's OWN authenticated session -- unknown,
     foreign, or prior-session ids yield the `partial` state, never a
     replay, never an error that discloses whether the id was valid
     elsewhere.
  2. The buffer is keyed on the STABLE INTERNAL SESSION RECORD, not the raw
     session cookie value. `cortex_ui.service.events._event_stream()` is the
     only caller of this module's public API, and it keys every call by
     `session.session_id` -- the value RETURNED by `auth.require_
     authenticated_session(request)` after that helper has already
     re-validated the request's cookie against `AuthService`'s own session
     store, never the raw `request.cookies` value read directly. See
     "KEYING DESIGN DECISION" below for the full reasoning, flagged
     explicitly as a Megumi review point per this codebase's own convention
     for disclosed judgment calls (`events.py`'s own "DELIBERATELY NOT
     TOUCHED BY HEARTBEATS" precedent).
  3. Bounds: per session, <=200 events OR 5 minutes, WHICHEVER COMES FIRST
     (`BUFFER_MAX_EVENTS_PER_SESSION` / `BUFFER_MAX_AGE_SECONDS`) -- aligned
     with `cortex.control.notifications`' own 200-event ledger cap so there
     is one number to reason about. PLUS a global cap across every session's
     buffer combined (`BUFFER_GLOBAL_MAX_EVENTS`), so a reconnect loop
     cannot grow server memory without bound. Buffer eviction surfaces as
     `partial` -- an evicted id simply stops resolving, exactly like an id
     that was never buffered in the first place (see `ReplayResult`).
  4. The buffer is NON-LOAD-BEARING BY DESIGN. On any doubt at all --
     unknown session, foreign id, evicted id, empty buffer -- this module
     returns the exact same `ReplayResult(status="partial")` shape. The
     caller (`events.py`) drops to a fresh live stream with no replay; the
     durable record is `cortex.control.notifications`' `notification_events`
     ledger (UI-63), fetched over the authenticated history API (UI-67), not
     this buffer.

KEYING DESIGN DECISION (A§4.5 rule 2, in full): governing G§6.1 rotates the
session identifier after authentication and after step-up. In THIS
codebase's current implementation, `AuthService.promote_to_authenticated()`
performs exactly one such rotation (pre-auth -> authenticated); a step-up
rotation is not yet implemented anywhere (`cortex_ui.service.authz`'s
terminal-step-up confirmation is tracked BY the existing `session_id`, with
no id rotation of its own). Because `/api/v1/events` requires an
ALREADY-authenticated session (`require_authenticated_session()`), a buffer
is only ever created for a post-rotation `session_id` -- there is currently
no "old" identifier for an open stream's buffer to survive a rotation
UNDER. This module is nonetheless built to the addendum's STRICTER
guarantee (a buffer keyed on the auth-validated record, never on unvalidated
client input) so that if/when a future step-up-triggered rotation is added,
this module's contract does not need to change: the caller must always
resolve the LIVE `SessionRecord` first (via `auth.get_session()`/
`require_authenticated_session()`) and pass ITS `session_id`, never a value
read directly off the wire.

LIFECYCLE CLEARING (A§4.5 rule 2's "cleared on session end, session expiry,
and service shutdown"): three mechanisms, disclosed. **Revised in a UI-64
re-dispatch (2026-08-12) closing Toji finding IMPL-002** -- rev 1 of this
module CLAIMED all three were wired but only two of the three call sites
actually existed; the claim is corrected here to describe the code that
now exists, not the code originally intended:

  - EAGER, on every observed session-death event while a stream is open:
    `events.py`'s `_generate()` loop already re-checks `auth.get_session(
    session_id) is None` every iteration (the SAME check that closes the
    stream itself) -- on that condition it also calls `clear_session()`.
    This covers explicit logout, inactivity expiry, and absolute expiry for
    any session with a currently open stream. **This was already real in
    the pre-fix draft.**
  - EAGER, at service shutdown: `create_app()` now ACTUALLY wires
    `clear_all` to the same Starlette `on_shutdown` event `AuthService.
    invalidate_all_sessions` is already wired to (see `app.py`'s UI-18
    extension note for that precedent). **IMPL-002: the pre-fix draft's
    docstring claimed this wiring existed; `create_app()` did not in fact
    call it. Fixed by adding the one `add_event_handler("shutdown", ...)`
    line to `app.py` in the same change that corrected this claim.**
  - OPPORTUNISTIC, for a session invalidated/expired with NO open stream:
    `events.py`'s `_event_stream()` route handler calls `replay_buffers.
    prune_dead(is_alive)` on EVERY authenticated connect/reconnect attempt
    (by ANY session, not only the dead one's own) -- `is_alive` is `auth.
    get_session`, the SAME authoritative source of truth every other check
    in this codebase already uses, so this stays a read-only consumer of
    `AuthService`'s existing PUBLIC API rather than a new dependency
    reaching INTO `auth.py` (a direct hook into `AuthService.
    invalidate_session()`/`_logout()` was considered and remains
    DELIBERATELY REJECTED for the same reason as rev 1: it would add a new
    caller into an already Tier-2/3-reviewed, security-sensitive module for
    a benefit this read-only, request-driven sweep already covers). **This
    directly answers IMPL-002's counterexample** (a session invalidated
    while no stream is open previously had no path back to its buffer
    entry except the five-minute age cap or the 1,000-event global cap,
    neither of which is guaranteed to fire under light, single-session
    use). **Honest scope note, not silently overclaimed this time:**
    physical removal is guaranteed the NEXT time `/api/v1/events` is
    reached by ANY authenticated session (not merely the dead session's
    own next attempt, since one prune sweeps every buffer against the
    live-session set) -- but if literally no `/api/v1/events` connection of
    any kind ever occurs again before process exit, the dead entry is
    reclaimed only by the age/global caps above, or by shutdown, not
    strictly within `BUFFER_MAX_AGE_SECONDS` on the wall clock. This is the
    narrowed, accurate version of the "guarantee removal within
    `BUFFER_MAX_AGE_SECONDS` regardless" claim rev 1 made structurally
    (buffer entries were always unreachable via `replay()` the instant a
    session died -- that access-control property was and remains true; it
    is *physical memory reclamation timing*, not access control, that this
    revision corrects).

NO IMPORT-TIME DEPENDENCY ON `events.py` (avoids a circular import: `events.
py` imports THIS module to construct `EventStreamService.replay_buffers`).
This module never imports `EventEnvelope` at runtime -- it only ever reads
`.event_id` off whatever object it is given, structurally described by the
`_HasEventId` `Protocol` below (type-checking only, erased at runtime).

RECORD-ONCE-PER-BROADCAST (Toji finding IMPL-001, UI-64 re-dispatch
2026-08-12 fix): `events.py`'s `_generate()` records every envelope it
delivers into `session_id`'s buffer, and a session may have up to
`events.MAX_CONCURRENT_STREAMS_PER_SESSION` (4) concurrently open streams
(e.g. multiple browser tabs) -- `NotificationGateway._publish()` broadcasts
ONE envelope object to every subscriber, so without a guard EACH open
stream for that session independently records the SAME broadcast, and
`SessionReplayBuffer.replay_since()`'s "stop at the FIRST matching
`event_id`" contract (A§4.5's strictly-after semantics) then replays a
duplicate. `SessionReplayBuffer.append()` below is therefore idempotent
against the SAME `event_id` being appended again within a short, bounded
recent-id window (`_RECENT_ID_DEDUP_WINDOW`) -- generous relative to the
4-stream cap, so every stream's own (near-simultaneous, since `_publish()`
enqueues to all subscriber queues in one synchronous call with no `await`
between them) recording of one broadcast collapses to exactly one buffered
item, while two DIFFERENT envelopes emitted seconds apart (never re-using
an `event_id` -- every real envelope's `event_id` is a fresh `uuid4().hex`,
see `events.job_record_to_notification_envelope()`) are never conflated.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Protocol

if TYPE_CHECKING:  # pragma: no cover - typing only
    pass

__all__ = [
    "BUFFER_MAX_EVENTS_PER_SESSION",
    "BUFFER_MAX_AGE_SECONDS",
    "BUFFER_GLOBAL_MAX_EVENTS",
    "ReplayResult",
    "SessionReplayBuffer",
    "NotificationBufferRegistry",
]


class _HasEventId(Protocol):
    """Structural shape this module requires of a buffered item -- matches
    `events.EventEnvelope.event_id` without importing that class (see module
    docstring's NO IMPORT-TIME DEPENDENCY note)."""

    event_id: str


# A§4.5 rule 3: per-session bounds, aligned with `cortex.control.
# notifications.RETENTION_MAX_EVENTS` (200) so there is one number to reason
# about across the durable ledger and this convenience buffer.
BUFFER_MAX_EVENTS_PER_SESSION = 200
BUFFER_MAX_AGE_SECONDS = 300.0  # 5 minutes, A§4.5 rule 3, literal

# IMPL-001 fix: bounded recent-`event_id` window used by `SessionReplayBuffer.
# append()` to collapse duplicate recordings of the SAME broadcast (multiple
# concurrently open streams for one session each independently recording the
# one envelope `NotificationGateway._publish()` fanned out to all of them --
# see module docstring's RECORD-ONCE-PER-BROADCAST section). Deliberately
# small and independent of `BUFFER_MAX_EVENTS_PER_SESSION` -- this window
# only needs to outlast the handful of near-simultaneous re-recordings one
# broadcast produces (bounded by `events.MAX_CONCURRENT_STREAMS_PER_SESSION`,
# 4), not the whole buffer's retention.
_RECENT_ID_DEDUP_WINDOW = 32

# Global cap across ALL sessions' buffers combined (A§4.5 rule 3: "a
# reconnect loop cannot grow server memory without bound"). A disclosed
# judgment call, flagged for Megumi review (this codebase's established
# convention for numbers not literally specified by the governing spec):
# this is a single-owner, loopback-bound, local tool (governing Sec4.1/
# Sec8) -- concurrent AUTHENTICATED sessions in practice means concurrent
# browser PROFILES/incognito contexts sharing the one owner (ordinary
# multi-tab use in the SAME profile shares one session cookie, and
# therefore one buffer). Five sessions' worth of headroom at the per-session
# cap is generous for that threat model while still being a hard, disclosed,
# test-enforced bound rather than "unbounded in practice."
BUFFER_GLOBAL_MAX_EVENTS = 5 * BUFFER_MAX_EVENTS_PER_SESSION  # 1000


@dataclass(frozen=True)
class ReplayResult:
    """A§4.5 rule 1/4: exactly two possible shapes, deliberately
    indistinguishable in structure between every "doubt" case (unknown
    session, foreign id, evicted id, empty buffer) -- `status="partial"`
    with `events=()` in every one of them. `status="ok"` carries the
    (possibly empty, if the caller was already fully caught up) tuple of
    events strictly AFTER the resolved `last_event_id`."""

    status: str  # "ok" | "partial"
    events: tuple = ()


class SessionReplayBuffer:
    """One session's bounded ring buffer. Never constructed directly by a
    caller outside this module -- `NotificationBufferRegistry` owns
    creation, per-session lookup, and cross-session isolation."""

    __slots__ = ("_items", "_recent_ids")

    def __init__(self) -> None:
        # (monotonic_timestamp, envelope) pairs, oldest first -- a `deque`
        # gives O(1) eviction from the left (age/count) and O(1) append.
        self._items: "deque[tuple[float, _HasEventId]]" = deque()
        # IMPL-001 fix -- bounded recent-`event_id` window, see module
        # docstring's RECORD-ONCE-PER-BROADCAST section and
        # `_RECENT_ID_DEDUP_WINDOW`'s own note.
        self._recent_ids: "OrderedDict[str, None]" = OrderedDict()

    def _evict_expired(self, *, now: float) -> None:
        """A§4.5 rule 3 / C-M6.2-style discipline (matches `cortex.control.
        notifications._evict_over_cap()`'s own "enforced at write time,
        never by a periodic sweeper" convention, deliberately reused here):
        called on EVERY write and EVERY read, never by a background task."""
        cutoff = now - BUFFER_MAX_AGE_SECONDS
        while self._items and self._items[0][0] < cutoff:
            self._items.popleft()

    def append(self, envelope: "_HasEventId", *, now: float) -> None:
        self._evict_expired(now=now)
        if envelope.event_id in self._recent_ids:
            # IMPL-001 fix: the SAME broadcast already recorded by another
            # concurrently open stream for this session -- a no-op, not a
            # second buffered copy (see module docstring's
            # RECORD-ONCE-PER-BROADCAST section).
            return
        self._items.append((now, envelope))
        self._recent_ids[envelope.event_id] = None
        while len(self._recent_ids) > _RECENT_ID_DEDUP_WINDOW:
            self._recent_ids.popitem(last=False)
        while len(self._items) > BUFFER_MAX_EVENTS_PER_SESSION:
            self._items.popleft()

    def pop_oldest(self) -> None:
        """Used only by the registry's global-cap enforcement (A§4.5 rule
        3's "global cap across all buffers"). A no-op on an empty buffer --
        the registry only calls this after confirming non-emptiness, but
        this stays defensive rather than assuming that invariant forever."""
        if self._items:
            self._items.popleft()

    def oldest_timestamp(self) -> "float | None":
        return self._items[0][0] if self._items else None

    def replay_since(self, last_event_id: str, *, now: float) -> ReplayResult:
        """A§4.5 rule 1: resolves `last_event_id` ONLY within THIS session's
        own buffer -- the registry never performs a cross-session search, so
        cross-session isolation holds structurally, not by a filter applied
        after a broader lookup."""
        self._evict_expired(now=now)
        for index, (_, envelope) in enumerate(self._items):
            if envelope.event_id == last_event_id:
                return ReplayResult(
                    status="ok",
                    events=tuple(env for _, env in list(self._items)[index + 1 :]),
                )
        return ReplayResult(status="partial")

    def __len__(self) -> int:
        return len(self._items)


class NotificationBufferRegistry:
    """Process-wide (per-app-instance) collection of `SessionReplayBuffer`s,
    one per LIVE session_id, plus the A§4.5 rule 3 global cap across all of
    them combined. Owned by `cortex_ui.service.events.EventStreamService`
    (constructed via `field(default_factory=...)`, matching that dataclass's
    existing convention) -- a fresh app instance therefore gets a fresh,
    empty registry, the same "restart is structural invalidation" precedent
    `auth.py`'s `AuthService`/`jobs.py`'s `JobManager` already establish for
    their own in-process, never-persisted state.
    """

    def __init__(self) -> None:
        self._by_session: "dict[str, SessionReplayBuffer]" = {}

    # -- write path ---------------------------------------------------

    def record(self, session_id: str, envelope: "_HasEventId", *, now: float) -> None:
        buf = self._by_session.setdefault(session_id, SessionReplayBuffer())
        buf.append(envelope, now=now)
        self._enforce_global_cap(now=now)

    # -- read path ------------------------------------------------------

    def replay(self, session_id: str, last_event_id: str, *, now: float) -> ReplayResult:
        buf = self._by_session.get(session_id)
        if buf is None:
            # A§4.5 rule 1/4: unknown session -- identical shape to a known
            # session presented with a foreign/evicted id, never a
            # distinguishing signal.
            return ReplayResult(status="partial")
        return buf.replay_since(last_event_id, now=now)

    def session_length(self, session_id: str) -> int:
        buf = self._by_session.get(session_id)
        return len(buf) if buf is not None else 0

    def known_session_ids(self) -> "tuple[str, ...]":
        """Every session_id currently holding a (non-empty) buffer entry --
        used only by `prune_dead()` below and by tests; never by the
        `replay()`/`record()` read/write paths, which stay keyed by exact
        `session_id` lookup."""
        return tuple(self._by_session.keys())

    def total_events(self) -> int:
        """Computed on demand (O(sessions), never a separately-maintained
        counter) -- deliberately avoids a second piece of state that could
        drift from the per-session buffers' own eviction bookkeeping. At
        this tool's scale (a handful of concurrent sessions at most,
        single-owner/loopback-bound, see `BUFFER_GLOBAL_MAX_EVENTS`'s own
        note) this is cheap on every call."""
        return sum(len(buf) for buf in self._by_session.values())

    # -- global cap (A§4.5 rule 3) ---------------------------------------

    def _enforce_global_cap(self, *, now: float) -> None:
        while self.total_events() > BUFFER_GLOBAL_MAX_EVENTS:
            oldest_session_id = None
            oldest_ts: "float | None" = None
            for session_id, buf in self._by_session.items():
                ts = buf.oldest_timestamp()
                if ts is None:
                    continue
                if oldest_ts is None or ts < oldest_ts:
                    oldest_ts = ts
                    oldest_session_id = session_id
            if oldest_session_id is None:  # pragma: no cover - defensive, all buffers empty
                break
            self._by_session[oldest_session_id].pop_oldest()
        self._prune_empty_buffers()

    def _prune_empty_buffers(self) -> None:
        empty = [sid for sid, buf in self._by_session.items() if len(buf) == 0]
        for sid in empty:
            del self._by_session[sid]

    # -- lifecycle clearing (A§4.5 rule 2's "cleared on session end,
    #    session expiry, and service shutdown" -- see module docstring's
    #    LIFECYCLE CLEARING section for the full mechanism disclosure) ----

    def clear_session(self, session_id: str) -> None:
        self._by_session.pop(session_id, None)

    def clear_all(self) -> None:
        self._by_session.clear()

    def prune_dead(self, is_alive: "Callable[[str], bool]") -> int:
        """IMPL-002 fix -- the OPPORTUNISTIC lifecycle-clearing mechanism
        (module docstring's LIFECYCLE CLEARING, mechanism 3): removes every
        buffer entry whose `session_id` `is_alive()` reports as no longer
        live. `events.py`'s `_event_stream()` calls this on EVERY
        authenticated connect/reconnect attempt (by any session, not only a
        dead one's own), passing `auth.get_session` -- the same
        authoritative source of truth every other liveness check in this
        codebase already uses, so this stays a read-only consumer of
        `AuthService`'s existing PUBLIC API. Returns the count of pruned
        sessions (used by tests; the caller does not otherwise need it)."""
        dead = [sid for sid in self._by_session if not is_alive(sid)]
        for sid in dead:
            del self._by_session[sid]
        return len(dead)
