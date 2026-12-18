"""Cortex mirror: outbox worker projecting non-secret effective-profile
fields into a trusted, system-authored Cortex preference record.

v9.13.0 UI-08, Phase 2 -- governing spec
`docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
§7.3 (mirror semantics), §7.1 (`mirror_outbox` table shape -- owned by UI-05's
`cortex/control/store.py`, "UI-08 owns the worker; this task owns only the
shape"), §7.4 (agent-bootstrap context), §11.3 (preference-update flow: "...
control.db transaction appends revision and outbox entry -> response returns
new EffectiveUserProfile and mirror=pending|synced -> ... -> mirror worker
writes trusted non-secret Cortex projection -> mirror state becomes synced,
or remains visibly pending with retry evidence"). 2026-08-09 engineering plan
UI-08 row.

CORE GUARANTEE (§7.3, literal): "If `brain.db` is unavailable, the preference
update still succeeds in `control.db`, the UI displays 'Cortex mirror
pending,' and the outbox retries with bounded backoff when Cortex recovers.
If the mirror contains a newer or conflicting value, the control-store
revision wins and the discrepancy is recorded." This module implements that
guarantee structurally rather than by conflict-detection-then-resolution:
every write attempt (`project_profile`, `drain_outbox`) re-resolves the
CURRENT `control.db` `EffectiveUserProfile` (via `profile.
resolve_effective_profile`) and unconditionally overwrites whatever the
Cortex-side mirror record currently holds. There is no code path that reads
an existing Cortex-side value and merges it into a write -- an
overwrite-always writer cannot lose a conflict by construction, which is a
stronger property than "detect divergence, then prefer the newer side."
"the discrepancy is recorded" is satisfied by a `_logger.info` line on every
overwrite (revision + outbox id), the same "log, do not silently merge"
posture `profile.py`'s own additive-key-compatibility reader already uses
for unknown/malformed rows. A full read-back-and-diff reader was
DELIBERATELY NOT built for v9.13.0 UI-08 (see the DEVIATION note at the
bottom of this docstring) -- it is not required by the literal guarantee
above and would add an untested content_refs/content join this module has no
other reason to depend on.

RISK REGISTER ITEM 3 (2026-08-09 engineering plan §7) -- THE SEAM CHOICE:
this is "the ONE control module that legitimately reaches toward brain.db,"
per that item's own text, and it does so ONLY through injected/callable
seams, never a hard import dependency:

  - Every public entry point (`project_profile`, `drain_outbox`) accepts an
    optional `cortex_writer` callable. When omitted, `default_cortex_writer`
    (this module's own production implementation) is used.
  - `default_cortex_writer` imports `cortex.store.Store`, `cortex.embedder.
    Embedder`, and `cortex.config` LAZILY, INSIDE its own function body --
    never at this module's top level. `import cortex.control.mirror`
    therefore succeeds, and every OTHER function in this module (`enqueue`,
    `compute_backoff_seconds`, `mirror_status`, `build_mirror_payload`)
    stays fully functional, even on an install where sqlite-vec (or any
    other brain.db-only dependency) is missing entirely -- the same
    "control.db must survive brain.db's absence" property `store.py`'s own
    module docstring establishes for the rest of this package, extended here
    to the one module that has a legitimate reason to reach past it.
  - `default_cortex_writer` NEVER resolves an encryption key and NEVER
    touches the OS keyring (no `cortex.crypto.resolve_key` call, unlike
    `brain.py`'s own `_get_store()` helper). This is a deliberate v9.13.0
    scope limitation, not an oversight: mirrored fields are non-secret by
    construction (`build_mirror_payload` enforces this -- see below), so
    there is no secret-handling reason to add keyring coupling to this
    write path, and every test that touches `credential_ref`/keyring
    surfaces project-wide is required (by standing rule) to mock the
    keyring rather than call the real OS store. Writing a plain sqlite3
    connection against an encryption-enabled `brain.db` fails (SQLCipher
    header mismatch) exactly like any other "brain.db unavailable" cause --
    §7.3's "mirror pending" state is the correct, already-covered outcome
    for that case; a future task can widen `default_cortex_writer` (or
    supply a project-specific `cortex_writer`) to add key-aware writes
    without changing this module's public contract.

Non-secret payload discipline (§7.3: "It does not include credential or
token material"): `build_mirror_payload` defensively re-checks every
projected key against a banned credential-shaped-name pattern and against
the `notifications.*` exclusion §7.2's own amended text states ("not
mirrored to Cortex under §7.3") -- at UI-08's original v9.13.0 authorship
time, `profile.PREFERENCE_ALLOWLIST` could not contain either shape yet
(UI-07's v9.12.0-only allowlist; the `notifications.*` keys were a later,
separately gated UI-68 amendment), so both checks were originally purely
defensive, ahead of need. Both shapes since landed for real: UI-68 added the
`notifications.*` keys, and AMD10-56 phase 2 added
`security.password_reset_ack_event_id`, whose "password" substring collided
with the credential-shaped-name ban and broke every mirrored field on every
install until `_EXCLUDED_KEY_PREFIXES` gained a `"security."` entry
(`ISS-MIRRORPWKEYBAN-9.13.0-001`). This makes the exclusion a property of
the mirror path itself, not merely an absence of coverage upstream -- so
neither `notifications.*` nor `security.*` landing in the allowlist can
silently start mirroring keys of that shape; the credential-shaped-name ban
remains a defense-in-depth backstop behind both prefix exclusions, not the
primary defense.

DEVIATION (disclosed, not silent): the engineering plan's UI-08 row asks for
retry-with-backoff "testable without real sleeps -- inject a clock/sleep
callable." This module accepts an injectable `clock` (a zero-arg callable
returning a timezone-aware `datetime`) on both `project_profile` and
`drain_outbox`, which is sufficient to make backoff-elapsed decisions fully
deterministic in tests -- no function in this module ever calls
`time.sleep`, so there was nothing for a `sleep` seam to replace. A `sleep`
parameter was considered and dropped as dead weight: draining is designed as
a single non-blocking pass (the caller -- a future scheduler/service-layer
loop, not yet built in v9.13.0 -- decides when to call `drain_outbox`
again), not a blocking retry loop owned by this module.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from .. import paths as _paths
from ..errors import (
    CortexError,
    MirrorCortexUnavailableError,
    MirrorPayloadRejectedError,
)
from . import profile as _profile

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Chunk shape written into brain.db for the mirror record (governing §7.3:
# "a dedicated, trusted, system-authored Cortex preference record"). trust=
# "trusted" (NOT memory.py's remember()-path "untrusted" -- this record is
# system-authored from an already-authenticated control-store write, not
# arbitrary agent/user free text).
MIRROR_SOURCE_TYPE = "control_mirror"
MIRROR_MEM_TYPE = "control_mirror"
MIRROR_AGENT = "system:control-mirror"
MIRROR_TRUST = "trusted"

# `mirror_outbox.status` values (store.py's DDL default is the literal
# string 'pending' -- STATUS_PENDING's value is kept identical on purpose).
STATUS_PENDING = "pending"
STATUS_SYNCED = "synced"

# Retry-with-backoff tuning (§7.3: "bounded backoff"). Exponential, capped.
DEFAULT_INITIAL_BACKOFF_SECONDS = 30.0
DEFAULT_BACKOFF_MULTIPLIER = 2.0
DEFAULT_MAX_BACKOFF_SECONDS = 3600.0

# Governing §7.3: "It does not include credential or token material."
# Defensive denylist mirroring the shape of store.py's own
# SIEM_EVENTS_BANNED_COLUMNS guard -- PREFERENCE_ALLOWLIST cannot contain
# these key SHAPES today, but this makes that a build-enforced invariant of
# THIS module rather than an assumption borrowed from profile.py.
_BANNED_PAYLOAD_KEY_SHAPES = (
    "password",
    "token",
    "secret",
    "credential",
    "pepper",
    "verifier",
    "apikey",
    "api_key",
)

# Governing §7.2 (amended text, UI-68's future scope): "not mirrored to
# Cortex under §7.3." Not reachable via UI-07's v9.12.0-only allowlist yet --
# excluded here defensively, ahead of need, per this module's own docstring.
#
# "security." (added ISS-MIRRORPWKEYBAN-9.13.0-001, v9.13.0): server-side
# security-acknowledgement bookkeeping (e.g. `security.
# password_reset_ack_event_id`, AMD10-56 phase 2) is categorically the wrong
# shape of data for this mirror's stated purpose -- whether the owner
# dismissed a password-reset notice is audit state, not agent-relevant
# preference context -- independent of whether any given key also happens to
# collide with `_BANNED_PAYLOAD_KEY_SHAPES` below. It collided: resolved
# profile values always carry every allowlist key (via defaults), so once
# `security.password_reset_ack_event_id` entered `profile.
# PREFERENCE_ALLOWLIST` this fail-closed on every call, taking every mirrored
# field down with it, for every install, until this exclusion was added. See
# `.protocol-state/pending-appends/2026-09-21-megumi-MIRRORPWKEYBAN-ruling.md`
# for the full fix-shape ruling (Shape B: scope-exclude by prefix here,
# rather than renaming the key or excluding it by exact name).
_EXCLUDED_KEY_PREFIXES = ("notifications.", "security.")


def _utc_now_iso(instant: "datetime | None" = None) -> str:
    """RFC 3339 UTC instant, matching the project's time-authority convention
    and the exact strftime shape `profile.py`'s own `_utc_now_iso()` uses --
    reused here rather than reinvented so `mirror_outbox.last_attempt_at`/
    `created_at` sort and parse identically to `profile_revisions.occurred_at`."""
    moment = instant if instant is not None else datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MirrorOutcome:
    """Result of one `project_profile()` call."""

    outbox_id: int
    revision: int
    status: str  # STATUS_PENDING | STATUS_SYNCED
    error: "str | None" = None


@dataclass(frozen=True)
class DrainResult:
    """Result of one `drain_outbox()` sweep."""

    attempted: int
    synced_revision: "int | None"
    still_pending: int
    last_error: "str | None" = None


# ---------------------------------------------------------------------------
# Payload construction (non-secret projection, §7.3)
# ---------------------------------------------------------------------------


def build_mirror_payload(
    values: "Mapping[str, object]",
    *,
    revision: int,
    install_id: str,
) -> dict:
    """Project a non-secret Cortex preference payload from resolved
    `EffectiveUserProfile.values` (governing §7.3: "The mirror includes the
    profile revision, project identity, active mode/theme/persona
    identifiers, accessibility settings, locale/time settings, and
    disclosure state identifiers. It does not include credential or token
    material.").

    `disclosure state identifiers` are NOT projected in v9.13.0: UI-10's
    `disclosure_receipts` table is scaffolding-only this release (no persona
    pack ships, no receipt is ever written) -- there is nothing to project
    yet, and `profile.PREFERENCE_ALLOWLIST` has no disclosure-shaped key for
    this function to read. Adding that projection is UI-10-scope-gated, not
    this task's.

    Raises `MirrorPayloadRejectedError` (fail-closed) if any NON-EXCLUDED
    candidate key matches `_BANNED_PAYLOAD_KEY_SHAPES` -- a defense-in-depth
    backstop behind `_EXCLUDED_KEY_PREFIXES` above, not a claim that it is
    unreachable in production: it WAS reached, for every field of every
    profile, on every install, for 2+ days (`security.
    password_reset_ack_event_id`, added by AMD10-56 phase 2 without this key
    being scope-excluded first -- see `_EXCLUDED_KEY_PREFIXES`'s own comment
    and `ISS-MIRRORPWKEYBAN-9.13.0-001`). It is now defended first by scope
    exclusion (keys that should never reach this check are filtered out
    before it runs) and second by a regression test
    (`tests/brain/test_cortex_control_mirror.py::
    TestBuildMirrorPayloadAgainstLiveAllowlist`) that exercises the LIVE
    `profile.PREFERENCE_ALLOWLIST` on every run, so a future allowlist
    addition that collides with this ban is caught before merge rather than
    discovered as a silent production outage.
    """
    profile_fields: dict[str, object] = {}
    for key, value in values.items():
        if any(key.startswith(prefix) for prefix in _EXCLUDED_KEY_PREFIXES):
            continue
        lowered = key.lower()
        if any(shape in lowered for shape in _BANNED_PAYLOAD_KEY_SHAPES):
            raise MirrorPayloadRejectedError(
                f"preference key {key!r} matches a banned credential-shaped "
                "pattern; refusing to mirror it to Cortex"
            )
        profile_fields[key] = value
    return {
        "revision": revision,
        "install_id": install_id,
        "profile": profile_fields,
    }


# ---------------------------------------------------------------------------
# mirror_outbox CRUD
# ---------------------------------------------------------------------------


def enqueue(conn: sqlite3.Connection, revision: int, payload: dict) -> int:
    """Insert a `mirror_outbox` row for `revision`, status=pending.

    Idempotent per (revision, pending): if a PENDING row already exists for
    this exact revision, its id is returned unchanged rather than inserting
    a duplicate -- calling `project_profile()` twice in a row for the same
    unchanged revision (e.g. an opportunistic retry-on-bootstrap call) never
    grows the outbox. A revision that has already been marked `synced` gets
    a fresh row if re-enqueued (this should not happen in normal operation,
    since a synced revision is never re-resolved as "current" unless
    preferences changed again, which would itself bump the revision) --
    that is intentionally permissive rather than silently dropped, so no
    caller can be surprised by an update it thought it queued.
    """
    existing = conn.execute(
        "SELECT id FROM mirror_outbox WHERE revision = ? AND status = ?",
        (revision, STATUS_PENDING),
    ).fetchone()
    if existing is not None:
        return int(existing["id"])
    now = _utc_now_iso()
    cur = conn.execute(
        "INSERT INTO mirror_outbox "
        "(revision, payload, retry_count, last_attempt_at, status, created_at) "
        "VALUES (?, ?, 0, NULL, ?, ?)",
        (revision, json.dumps(payload, sort_keys=True), STATUS_PENDING, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def _mark_attempt_failed(conn: sqlite3.Connection, outbox_id: int, *, now: datetime) -> None:
    conn.execute(
        "UPDATE mirror_outbox SET retry_count = retry_count + 1, last_attempt_at = ? "
        "WHERE id = ?",
        (_utc_now_iso(now), outbox_id),
    )
    conn.commit()


def _mark_synced_through(conn: sqlite3.Connection, revision: int, *, now: datetime) -> int:
    """Mark every PENDING row with `revision <= revision` as synced in one
    pass. A single successful write always projects the CURRENT resolved
    profile (never a stale per-row payload -- see module docstring), so one
    successful attempt clears the entire backlog up to that revision rather
    than requiring one write per queued row."""
    cur = conn.execute(
        "UPDATE mirror_outbox SET status = ?, last_attempt_at = ? "
        "WHERE status = ? AND revision <= ?",
        (STATUS_SYNCED, _utc_now_iso(now), STATUS_PENDING, revision),
    )
    conn.commit()
    return cur.rowcount


def mirror_status(conn: sqlite3.Connection) -> dict:
    """`"Cortex mirror pending"` observability (governing §7.3 / §11.2's
    `mirror_pending` error code): summarizes the current outbox state for a
    UI/API layer without exposing raw outbox rows."""
    rows = conn.execute(
        "SELECT id, revision FROM mirror_outbox WHERE status = ? ORDER BY revision ASC",
        (STATUS_PENDING,),
    ).fetchall()
    if not rows:
        return {"pending": False, "pending_count": 0, "oldest_pending_revision": None}
    return {
        "pending": True,
        "pending_count": len(rows),
        "oldest_pending_revision": int(rows[0]["revision"]),
    }


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------


def compute_backoff_seconds(
    retry_count: int,
    *,
    initial: float = DEFAULT_INITIAL_BACKOFF_SECONDS,
    multiplier: float = DEFAULT_BACKOFF_MULTIPLIER,
    maximum: float = DEFAULT_MAX_BACKOFF_SECONDS,
) -> float:
    """Exponential backoff, capped. `retry_count <= 0` (never attempted, or
    a freshly enqueued row) is always immediately eligible (0.0)."""
    if retry_count <= 0:
        return 0.0
    backoff = initial * (multiplier ** (retry_count - 1))
    return min(backoff, maximum)


def _earliest_due_at(rows: "list[sqlite3.Row]") -> float:
    """The earliest POSIX timestamp at which ANY pending row becomes
    eligible for a retry attempt. A freshly enqueued row (never attempted,
    `last_attempt_at IS NULL`) is due at 0.0 (the epoch) -- i.e. immediately
    eligible -- so a fresh revision arriving alongside an older backed-off
    revision does not have to wait out the older row's backoff window."""
    due_times: list[float] = []
    for row in rows:
        last_attempt_raw = row["last_attempt_at"]
        if not last_attempt_raw:
            return 0.0
        retry_count = int(row["retry_count"])
        due_times.append(
            _parse_utc_iso(last_attempt_raw).timestamp()
            + compute_backoff_seconds(retry_count)
        )
    return min(due_times) if due_times else 0.0


# ---------------------------------------------------------------------------
# Default (production) Cortex writer -- RISK REGISTER ITEM 3 seam
# ---------------------------------------------------------------------------


def default_cortex_writer(
    payload: dict,
    *,
    repo_root: "str | Path",
    config: "dict | None" = None,
) -> None:
    """Production `cortex_writer` implementation. See this module's own
    header docstring ("THE SEAM CHOICE") for the full contract: every
    brain.db-only import happens INSIDE this function body, never at this
    module's top level, and this function never resolves an encryption key
    or touches the OS keyring.

    Raises `MirrorCortexUnavailableError` (never a bare exception) for ANY
    reason brain.db cannot be written right now -- missing dependency
    (`sqlite-vec`), schema too new, locked/corrupt file, encrypted file with
    no plain-sqlite3 access, or any other `CortexError`/`sqlite3.Error`/
    `OSError`. Callers (`project_profile`, `drain_outbox`) treat this single
    exception type as "brain.db unavailable" and never need to enumerate
    the underlying causes themselves.
    """
    try:
        from .. import config as _cfgmod
        from ..embedder import Embedder
        from ..store import Chunk, Store
    except Exception as exc:  # pragma: no cover - import-time failure path
        raise MirrorCortexUnavailableError(
            f"Cortex domain modules unavailable: {exc}"
        ) from exc

    cfg = config or {}
    try:
        backend = "stub" if _cfgmod.is_stub_model(cfg) else "sqlite_vec"
        install = _paths.install_id(repo_root)
        db_path = _paths.db_path(repo_root, cfg)
        dim = int(cfg.get("dim", 384))
        store_obj = Store(db_path, dim=dim, vector_backend=backend, install_id=install)
        embedder = Embedder("STUB", dim=store_obj.dim)

        text = json.dumps(payload, sort_keys=True)
        storage_key = f"control-mirror:{install}"
        chunk = Chunk(
            id=storage_key,
            source_path=storage_key,
            source_type=MIRROR_SOURCE_TYPE,
            line_start=1,
            line_end=1,
            content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            recorded_date=_utc_now_iso(),
            text=text,
            trust=MIRROR_TRUST,
            suspect=False,
            mem_type=MIRROR_MEM_TYPE,
            agent=MIRROR_AGENT,
            refs=[],
        )
        vector = embedder.embed(text)
        store_obj.upsert([(chunk, vector)])
    except MirrorCortexUnavailableError:
        raise
    except (CortexError, sqlite3.Error, OSError) as exc:
        raise MirrorCortexUnavailableError(f"brain.db unavailable: {exc}") from exc


# ---------------------------------------------------------------------------
# Public worker API
# ---------------------------------------------------------------------------


def project_profile(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    cortex_writer: "Callable[..., None] | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> MirrorOutcome:
    """Resolve the CURRENT `EffectiveUserProfile`, enqueue (or reuse) its
    outbox entry, and attempt an immediate mirror write.

    Governing §11.3's flow: "...control.db transaction appends revision and
    outbox entry -> response returns new EffectiveUserProfile and
    mirror=pending|synced -> ... -> mirror worker writes trusted non-secret
    Cortex projection -> mirror state becomes synced, or remains visibly
    pending with retry evidence." Call this immediately after a
    `profile.update_preference()` commit. It is always safe to call again
    for the SAME revision -- `enqueue()`'s idempotency means a second call
    with no intervening preference change reuses the existing pending row
    rather than duplicating it.
    """
    writer = cortex_writer or default_cortex_writer
    clock_fn = clock or _default_clock

    eup = _profile.resolve_effective_profile(conn, repo_root, config)
    install = _paths.install_id(repo_root)
    payload = build_mirror_payload(eup.values, revision=eup.revision, install_id=install)
    outbox_id = enqueue(conn, eup.revision, payload)

    now = clock_fn()
    try:
        writer(payload, repo_root=repo_root, config=config)
    except MirrorCortexUnavailableError as exc:
        _mark_attempt_failed(conn, outbox_id, now=now)
        _logger.info(
            "Cortex mirror pending: brain.db unavailable at revision %d (%s)",
            eup.revision,
            exc,
        )
        return MirrorOutcome(
            outbox_id=outbox_id, revision=eup.revision, status=STATUS_PENDING, error=str(exc)
        )

    _mark_synced_through(conn, eup.revision, now=now)
    _logger.info(
        "Cortex mirror synced at revision %d (outbox id %d) -- control-store "
        "revision is authoritative; any prior divergent Cortex-side value was "
        "unconditionally overwritten.",
        eup.revision,
        outbox_id,
    )
    return MirrorOutcome(
        outbox_id=outbox_id, revision=eup.revision, status=STATUS_SYNCED, error=None
    )


def drain_outbox(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    config: "dict | None" = None,
    *,
    cortex_writer: "Callable[..., None] | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> DrainResult:
    """Retry sweep over pending `mirror_outbox` rows, honoring exponential
    backoff (via `compute_backoff_seconds`) computed from an INJECTED
    `clock` callable -- no `time.sleep` exists anywhere in this module (see
    the DEVIATION note in the module docstring), so backoff-elapsed logic is
    fully deterministic in tests.

    Never replays a stale, per-row `mirror_outbox.payload` snapshot -- it
    re-resolves the CURRENT `EffectiveUserProfile` before every write
    attempt (identical to `project_profile`), so a successful write clears
    the ENTIRE pending backlog up to the current revision in one pass; there
    is no "oldest revision wins" replay order to reason about.

    Returns immediately with `attempted=0` (no writer call made) if the
    earliest-eligible pending row's backoff window has not yet elapsed.
    """
    writer = cortex_writer or default_cortex_writer
    clock_fn = clock or _default_clock
    now = clock_fn()

    rows = conn.execute(
        "SELECT id, revision, retry_count, last_attempt_at FROM mirror_outbox "
        "WHERE status = ? ORDER BY revision ASC",
        (STATUS_PENDING,),
    ).fetchall()
    if not rows:
        return DrainResult(attempted=0, synced_revision=None, still_pending=0, last_error=None)

    if now.timestamp() < _earliest_due_at(rows):
        return DrainResult(
            attempted=0,
            synced_revision=None,
            still_pending=len(rows),
            last_error="backoff window not yet elapsed",
        )

    eup = _profile.resolve_effective_profile(conn, repo_root, config)
    install = _paths.install_id(repo_root)
    payload = build_mirror_payload(eup.values, revision=eup.revision, install_id=install)

    try:
        writer(payload, repo_root=repo_root, config=config)
    except MirrorCortexUnavailableError as exc:
        for row in rows:
            _mark_attempt_failed(conn, int(row["id"]), now=now)
        _logger.info(
            "Cortex mirror drain: still unavailable at revision %d (%s); "
            "%d row(s) remain pending with incremented retry_count",
            eup.revision,
            exc,
            len(rows),
        )
        return DrainResult(
            attempted=len(rows), synced_revision=None, still_pending=len(rows), last_error=str(exc)
        )

    _mark_synced_through(conn, eup.revision, now=now)
    _logger.info(
        "Cortex mirror drain: synced at revision %d -- control-store revision "
        "is authoritative; any prior divergent Cortex-side value was "
        "unconditionally overwritten.",
        eup.revision,
    )
    remaining = conn.execute(
        "SELECT COUNT(*) FROM mirror_outbox WHERE status = ?", (STATUS_PENDING,)
    ).fetchone()[0]
    return DrainResult(
        attempted=len(rows),
        synced_revision=eup.revision,
        still_pending=int(remaining),
        last_error=None,
    )
