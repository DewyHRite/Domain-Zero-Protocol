"""Tier-1 staging-file ingester: bridges `scripts/siem_emit.py`'s staging
file into the authoritative `control.db::siem_events` table.

v9.13.0 UI-79, engineering plan row UI-79 (size M),
`docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md`.

Governing documents:
  - `docs/superpowers/specs/2026-08-03-cortex-browser-control-plane-v9-12-design.md`
    §7.1 (`siem_events` declaration).
  - `docs/superpowers/specs/2026-08-10-siem-integration-design-megumi.md`
    §4.2 (two-tier physical design; the ingester's DELIBERATE divergence
    from the notification-center watcher -- see "BACKFILL-ON-STARTUP"
    below), §4.3 (`system.telemetry_gap` honesty), §4.5 (at-least-once
    delivery, `event_id` cross-hop dedupe key), §3.5 (staging file is
    machine-generated, already-structured JSON -- but still UNTRUSTED
    input to this module; see "RE-VALIDATION" below).

Authoritative Tier-2 writer this module forwards through, UNMODIFIED:
`cortex/control/audit.py` (UI-10) -- "closed signature, closed enums" per
this task's own dispatch. Tier-1 producer this module reads, UNMODIFIED:
`scripts/siem_emit.py` (UI-72).

===========================================================================
RE-VALIDATION (SIEM design §4.2/§3.5): the staging file is UNTRUSTED input
===========================================================================
Every line in the staging file already passed `siem_emit.build_envelope()`'s
validation ONCE, at emission time -- but this module never trusts that. Each
line is forwarded to `audit.record_event()`, the SAME authoritative writer
every other Tier-2 direct-write emission point uses, which re-runs its own
independent closed-enum/bounded-text validation before any row lands in
`siem_events`. A staging line that fails THAT validation (a hand-edited
file, a future siem_emit.py bug, bit rot) is dropped and counted, never
force-written -- this module has no bypass path into `siem_events` that
skips `audit.py`'s own checks.

===========================================================================
IDEMPOTENCY (`event_id`) -- how it is actually achieved
===========================================================================
`siem_events.event_id` IS declared `TEXT PRIMARY KEY` in `store.py`'s DDL
(so it already carries a UNIQUE constraint at the schema level -- this task's
dispatch asked to check, and the answer is yes). This module's idempotency
mechanism is nonetheless an EXPLICIT pre-insert existence check
(`audit.get_event(conn, event_id)`), not a bare reliance on the DDL
constraint, for two reasons: (1) `audit.record_event()`'s own INSERT is a
plain `INSERT` (no `OR IGNORE` clause) -- calling it twice for the same
`event_id` raises `sqlite3.IntegrityError`, which is a valid but noisier
signal than a clean "already present" check; (2) `audit.py` is this task's
dispatch-declared CLOSED writer ("closed signature, closed enums") --
adding `OR IGNORE` there is out of this task's scope. So: check first, skip
if present (the normal, expected re-ingest-of-the-same-line path); the
`sqlite3.IntegrityError` catch around the `record_event()` call itself is
kept as a defense-in-depth safety net for a benign check-then-insert race
(this module is not expected to run with concurrent writers against the
same `conn`, so this is belt-and-suspenders, not the primary mechanism).

===========================================================================
BACKFILL-ON-STARTUP -- the deliberate divergence from the notification
watcher (SIEM design §4.2, quoted): "the ingester backfills on startup
rather than anchoring at EOF. The notification watcher's 'emit nothing for
pre-existing content' rule exists because dev-notes.md/security-review.md
are organic prose the watcher must not misclassify. The staging file is
different: it is machine-generated, already-structured JSON emitted by
THIS PIPELINE'S OWN WRITER, so there is no misclassification risk to defend
against, and skipping pre-existing rows on startup would silently drop real
gate events that fired while the UI service happened to be closed."
===========================================================================
This module honors that divergence structurally, not as an afterthought:
`ingest()` does not track a byte offset and does not anchor at EOF on a
cold start. Every call re-reads the ENTIRE staging file (bounded by
`siem_emit.py`'s own MAX_EVENTS=2000-line FIFO cap -- a full reread is the
SAME "V1 approach... acceptable ONLY because the file is itself capped"
disclosure `siem_emit.py`'s own `_rotate_if_needed()` docstring (D4) already
makes for its own full read-and-rewrite) and forwards every valid envelope
still present, whether this is the very first call ever made or the
ten-thousandth. Idempotency (above) is what makes repeated full backfill
passes safe rather than duplicative.

===========================================================================
GAP DETECTION -- what is provably detected, and what is honestly disclosed
as undetectable (SIEM design §4.2: "the one gap this design cannot fully
close")
===========================================================================
Because every pass re-reads and re-forwards the ENTIRE staging file, the
ONLY way an event can be permanently lost is if it is BOTH appended AND
evicted by `siem_emit.py`'s own FIFO cap ENTIRELY BETWEEN two `ingest()`
calls -- i.e. the ingester's own process was not running/behind, and enough
churn happened in that window that some event never appeared in ANY pass's
read at all. This case is, categorically and information-theoretically,
UNDETECTABLE by content inspection alone: an event that was never observed
leaves no trace anywhere this module can look (not in the state file, not
in `siem_events`, not in the staging file itself once evicted). That
residual is disclosed here, exactly as the design's own §4.2 discloses it,
not silently narrowed.

What IS provably, deterministically detected: an event this module DID
observe in a prior pass (so its `event_id` was persisted to the small
`pending_event_ids` cursor below) that hit a TRANSIENT write failure that
pass (so it never reached `siem_events`), and has since been evicted from
the staging file before a later pass could retry it. `audit.get_event()`
confirms it truly never landed. This is the honest, closeable subset of the
design's disclosed gap, and it is what
`tests/brain/test_cortex_control_telemetry_ingest.py::
TestRotationGapDetection` exercises.

Ordinary FIFO churn of events that WERE already durably ingested (the
overwhelming common case -- a healthy pipeline that keeps up) is explicitly
NOT reported as a gap: `pending_event_ids` only ever contains ids whose
outcome was genuinely uncertain (a write failed), never ids that were
successfully forwarded. See `TestRotationGapDetection::
test_healthy_fifo_churn_of_already_ingested_events_is_not_a_gap`.

===========================================================================
`gap_reason` HAS NO DEDICATED SCHEMA COLUMN -- a disclosed, scaffolding-
stage judgment call
===========================================================================
SIEM design §3.4's type catalogue names `gap_reason` (enum:
`staging_evicted_before_ingest` | `ingestion_restarted`) as the
`system.telemetry_gap` event's "key field." `store.py`'s 17-column closed
`siem_events` DDL (UI-05/UI-71, ratified before this task and NOT modified
by it) predates that exact field and has no column for it -- the same
situation `system.integrity_drift`'s `finding_kind` key field is in
(neither ever became a real column in v9.13.0 scaffolding).

This task's dispatch explicitly forbids touching `store.py`'s DDL and
frames `audit.py`'s enums as closed. `error_detail_code` COULD be extended
to carry gap-reason-shaped values (its own docstring in `audit.py` invites
exactly this: "Extending this set is a deliberate code change... not a
caller-supplied bypass") -- but doing so risks a concurrent collision with
UI-77 (running in parallel against `host_integrity`/`doctor`/`repair-perms`
emission, which needs an analogous encoding for ITS OWN `finding_kind`
values) touching the exact same `_API_ERROR_TAXONOMY`/`ERROR_DETAIL_CODES`
surface in `audit.py` AND `siem_emit.py` (both would need editing in
lockstep to keep `TestAuditParity` green). Given the explicit "Do not touch
UI-77's files" instruction and that `audit.py`/`siem_emit.py` were not
declared shared-collision files for this pairing, this module makes the
disclosed, lower-risk choice: it distinguishes the three
`system.telemetry_gap` causes via `severity` ALONE, not a dedicated enum
value:

  - `severity="info"`    -- `ingestion_restarted` (a cold start backfilling
                             pre-existing content; expected/benign, purely
                             informational -- "telemetry coverage begins
                             here").
  - `severity="warning"` -- a malformed/invalid staging line was dropped
                             (a data-hygiene signal worth investigating,
                             not an emergency).
  - `severity="error"`   -- `staging_evicted_before_ingest` (a real,
                             permanent, provable loss of a security-relevant
                             record -- the most operationally significant
                             of the three).

Flagged here explicitly, in the same "not a silent substitution" spirit
`audit.py`'s own "issue_id design decision" note establishes, for the
Megumi checkpoint and for whichever future task jointly ratifies
`gap_reason`/`finding_kind` as real schema columns (at which point this
module's severity-only encoding should be revisited).

RISK REGISTER ITEM 3: this module never imports `store.py`'s `brain.db`
engine, opens a `brain.db` connection, or depends on the vector/embedding
stack. It operates purely on the `sqlite3.Connection` its caller already
opened against `control.db` (via `cortex.control.store.connect()`), exactly
like `audit.py`/`disclosure.py`/`mirror.py`/`bootstrap.py`. It DOES import
`cortex.paths` at module level -- `mirror.py`, `bootstrap.py`, and
`store.py` already establish that as safe/expected for this package
(`paths.install_id()` is, per `siem_emit.py`'s own D2 disclosure, "a single
pure expression... with zero Cortex-specific dependencies of its own");
this is a different constraint from `scripts/siem_emit.py`'s OWN
dependency-free-of-the-`cortex`-package requirement, which does not apply
to a `cortex.control` package module.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .. import paths as _paths
from ..errors import AuditValidationError, TelemetryIngestError
from . import audit as _audit

# ---------------------------------------------------------------------------
# Staging-file location -- disclosed value-mirror of `scripts/siem_emit.py`'s
# own `STAGING_DIR_NAME`/`STAGING_FILE_NAME` constants (D1/D2-style
# duplication, same convention `siem_emit.py` itself uses to avoid a
# `cortex.control` package importing `scripts/*` at runtime -- see
# `audit.py`'s own "issue_id design decision" precedent for why a
# shipped library module does not reach into `scripts/`). Parity pinned by
# `tests/brain/test_cortex_control_telemetry_ingest.py::TestPathMirrorParity`.
# ---------------------------------------------------------------------------

STAGING_DIR_NAME = ".protocol-state/telemetry"
STAGING_FILE_NAME = "gate-events.jsonl"
INGEST_STATE_FILE_NAME = "gate-events.ingest-state.json"

# Fields `audit.record_event()` accepts, in the exact order this module
# forwards them -- deliberately enumerated (not a blind `**envelope`
# unpack) so a staging-file envelope carrying `schema_version` (a real
# envelope key `siem_emit.build_envelope()` always emits, but NOT a
# `record_event()` parameter -- see that function's own docstring: "not
# caller-settable in scaffolding") can never be passed through by accident
# and trip the keyword-only `TypeError` boundary that IS this project's
# metadata-only enforcement mechanism.
_FORWARD_FIELDS = (
    "event_class",
    "type",
    "severity",
    "source_component",
    "install_id",
    "event_id",
    "occurred_at",
    "session_id",
    "correlation_id",
    "issue_id",
    "outcome",
    "error_detail_code",
    "path_scope",
    "override_reason",
    "git_ref",
)

_GAP_TYPE = "system.telemetry_gap"
_GAP_SOURCE_COMPONENT = "siem_pipeline"
_GAP_EVENT_CLASS = "system"

# severity-only gap-cause encoding -- see module docstring's "gap_reason
# HAS NO DEDICATED SCHEMA COLUMN" section for the full disclosure.
_SEVERITY_RESTARTED = "info"
_SEVERITY_MALFORMED = "warning"
_SEVERITY_EVICTED = "error"


def _utc_now_iso(instant: "datetime | None" = None) -> str:
    moment = instant if instant is not None else datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def staging_path(repo_root: "str | Path") -> Path:
    """The Tier-1 staging file path for `repo_root` -- the same location
    `scripts/siem_emit.py::staging_path()` resolves to for a discovered
    repo root (see `TestPathMirrorParity`)."""
    return Path(repo_root) / STAGING_DIR_NAME / STAGING_FILE_NAME


def ingest_state_path(repo_root: "str | Path") -> Path:
    """This module's own local cursor file -- the small `pending_event_ids`
    watermark (see module docstring's "GAP DETECTION" section). Lives
    alongside the staging file, inside the same already-gitignored
    `.protocol-state/telemetry/` directory (this module never adds a
    `.gitignore` entry of its own -- that directory-level entry, added by
    UI-72, already covers it)."""
    return Path(repo_root) / STAGING_DIR_NAME / INGEST_STATE_FILE_NAME


@dataclass(frozen=True)
class IngestResult:
    """Result of one `ingest()` pass.

    `ingested`: new rows this pass successfully wrote to `siem_events`.
    `skipped_duplicate`: staging lines whose `event_id` already had a row
        (the idempotency path -- expected and normal on every re-ingest of
        an unchanged backlog).
    `dropped_malformed`: staging lines dropped because they failed JSON
        parsing, envelope-shape checks, or `audit.py`'s own re-validation.
    `gap_events_emitted`: `system.telemetry_gap` rows this pass wrote to
        `siem_events` (0-3 per pass: restarted / malformed / evicted).
    `error`: the last transient infrastructure error encountered this pass
        (e.g. a `sqlite3.Error` writing a specific row, or an `OSError`
        persisting the cursor file), or `None` if the pass completed
        cleanly. A non-`None` error does not mean the WHOLE pass failed --
        per-line failures are isolated (see module docstring); this field
        surfaces the most recent one for caller-side observability.
    """

    ingested: int
    skipped_duplicate: int
    dropped_malformed: int
    gap_events_emitted: int
    error: "str | None" = None


def _load_pending_state(state_path: Path) -> "set[str] | None":
    """Returns the persisted `pending_event_ids` set, or `None` if no
    usable prior state exists (state file absent, unreadable, or
    malformed -- all three are treated identically as "cold start": there
    is nothing to distinguish a genuinely-first-ever run from a state file
    that was lost, and conflating them is the honest choice -- both cases
    get the SAME backfill-and-report-restart treatment, never a silent
    guess at what the lost state might have been)."""
    try:
        raw = state_path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        obj = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    pending = obj.get("pending_event_ids")
    if not isinstance(pending, list):
        return None
    return {p for p in pending if isinstance(p, str)}


def _save_pending_state(state_path: Path, pending_ids: "set[str]", *, now: datetime) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "ingest_state_version": 1,
        "pending_event_ids": sorted(pending_ids),
        "last_run_at": _utc_now_iso(now),
    }
    state_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _parse_staging_lines(raw_lines: "list[str]") -> "tuple[list[dict], int]":
    """Returns `(valid_envelopes, structurally_malformed_count)`.

    A line is structurally valid here if it is valid JSON, is a dict, its
    `schema_version` matches `audit.SCHEMA_VERSION`, and it has a non-empty
    string `event_id`. This is a CHEAP, first-pass filter -- it does NOT
    replace `audit.record_event()`'s own re-validation (see module
    docstring's "RE-VALIDATION" section); a line that passes this filter
    can still be dropped later for an invalid enum value or an
    out-of-bounds field."""
    valid: "list[dict]" = []
    malformed = 0
    for line in raw_lines:
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            malformed += 1
            continue
        if not isinstance(obj, dict):
            malformed += 1
            continue
        if obj.get("schema_version") != _audit.SCHEMA_VERSION:
            malformed += 1
            continue
        event_id = obj.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            malformed += 1
            continue
        valid.append(obj)
    return valid, malformed


def _emit_gap_event(
    conn: sqlite3.Connection,
    *,
    install_id: str,
    severity: str,
    clock_fn: "Callable[[], datetime]",
) -> bool:
    """Self-report one `system.telemetry_gap` event directly to
    `siem_events` (Tier-2 direct write, `source_component=siem_pipeline`,
    per SIEM design §5.1's table). Fail-soft around the write itself: a
    failure to record the SELF-REPORT must never be treated as a reason to
    fail an otherwise-successful ingest pass (the real events it already
    forwarded stay forwarded either way)."""
    try:
        _audit.record_event(
            conn,
            event_class=_GAP_EVENT_CLASS,
            type=_GAP_TYPE,
            severity=severity,
            source_component=_GAP_SOURCE_COMPONENT,
            install_id=install_id,
            occurred_at=_utc_now_iso(clock_fn()),
            path_scope=f"{STAGING_DIR_NAME}/{STAGING_FILE_NAME}",
        )
        return True
    except Exception:
        return False


def ingest(
    conn: sqlite3.Connection,
    repo_root: "str | Path",
    *,
    staging_path: "str | Path | None" = None,
    state_path: "str | Path | None" = None,
    clock: "Callable[[], datetime] | None" = None,
) -> IngestResult:
    """Bridge `scripts/siem_emit.py`'s Tier-1 staging file into the
    authoritative `control.db::siem_events` table for one pass.

    Safe to call repeatedly (idempotent; see module docstring) and safe to
    call for the very first time against a staging file that already has a
    long backlog (backfill-on-startup; see module docstring) -- both are
    the SAME code path, not special-cased.

    `staging_path`/`state_path` default to the real, repo-relative
    locations (`staging_path()`/`ingest_state_path()` above); a caller
    supplies them explicitly only to redirect I/O in tests, exactly the
    `_staging_path_override` convention `siem_emit.py` itself established.
    """
    clock_fn = clock or _default_clock
    now = clock_fn()

    resolved_staging = (
        Path(staging_path)
        if staging_path is not None
        else Path(repo_root) / STAGING_DIR_NAME / STAGING_FILE_NAME
    )
    resolved_state = Path(state_path) if state_path is not None else ingest_state_path(repo_root)

    prev_pending = _load_pending_state(resolved_state)
    cold_start = prev_pending is None
    if cold_start:
        prev_pending = set()

    raw_lines: "list[str]" = []
    last_error: "str | None" = None
    if resolved_staging.exists():
        if resolved_staging.is_dir():
            # A caller/config error, not a data-quality problem -- raised
            # internally and immediately caught, never crossing this
            # function's own boundary (mirrors LegacyMigrationVerificationError's
            # "raised INTERNALLY... never crosses a public function's
            # boundary" convention in this same package).
            try:
                raise TelemetryIngestError(
                    f"staging path is a directory, not a file: {resolved_staging}"
                )
            except TelemetryIngestError as exc:
                return IngestResult(0, 0, 0, 0, error=str(exc))
        try:
            raw_lines = [
                ln for ln in resolved_staging.read_text(encoding="utf-8").splitlines() if ln.strip()
            ]
        except OSError as exc:
            return IngestResult(0, 0, 0, 0, error=f"failed to read staging file: {exc}")

    valid_envelopes, malformed_count = _parse_staging_lines(raw_lines)
    current_ids = {env["event_id"] for env in valid_envelopes}

    # -- Gap flags decided BEFORE mutating any state, using the state as it
    # existed at the START of this pass (see module docstring's "GAP
    # DETECTION" section for the full algorithm and its disclosed limits).
    evicted_gap = False
    if prev_pending:
        lost = prev_pending - current_ids
        if lost:
            evicted_gap = any(_audit.get_event(conn, eid) is None for eid in lost)

    restarted_gap = cold_start and bool(valid_envelopes)

    # -- Forward every currently-valid envelope, idempotently.
    ingested = 0
    skipped_duplicate = 0
    new_pending: "set[str]" = set()

    for env in valid_envelopes:
        event_id = env["event_id"]
        try:
            already = _audit.get_event(conn, event_id)
        except sqlite3.Error as exc:
            new_pending.add(event_id)
            last_error = str(exc)
            continue
        if already is not None:
            skipped_duplicate += 1
            continue

        kwargs = {field: env.get(field) for field in _FORWARD_FIELDS}
        try:
            _audit.record_event(conn, **kwargs)
            ingested += 1
        except AuditValidationError:
            malformed_count += 1
        except sqlite3.IntegrityError:
            skipped_duplicate += 1
        except sqlite3.Error as exc:
            new_pending.add(event_id)
            last_error = str(exc)

    malformed_gap = malformed_count > 0

    # -- Self-report, fail-soft, install_id resolved once for all gap rows.
    gap_events_emitted = 0
    try:
        install_id = _paths.install_id(repo_root)
    except Exception:
        install_id = "unknown"

    if restarted_gap:
        if _emit_gap_event(
            conn, install_id=install_id, severity=_SEVERITY_RESTARTED, clock_fn=clock_fn
        ):
            gap_events_emitted += 1
    if malformed_gap:
        if _emit_gap_event(
            conn, install_id=install_id, severity=_SEVERITY_MALFORMED, clock_fn=clock_fn
        ):
            gap_events_emitted += 1
    if evicted_gap:
        if _emit_gap_event(
            conn, install_id=install_id, severity=_SEVERITY_EVICTED, clock_fn=clock_fn
        ):
            gap_events_emitted += 1

    try:
        _save_pending_state(resolved_state, new_pending, now=now)
    except OSError as exc:
        if last_error is None:
            last_error = f"failed to persist ingest cursor: {exc}"

    return IngestResult(
        ingested=ingested,
        skipped_duplicate=skipped_duplicate,
        dropped_malformed=malformed_count,
        gap_events_emitted=gap_events_emitted,
        error=last_error,
    )
