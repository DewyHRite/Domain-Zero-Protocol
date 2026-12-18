#!/usr/bin/env python3
"""
DZP-Train (v9.13.0) -- resume-decision predicate + kill-switch checkpoint
helper.

Governing spec: docs/superpowers/specs/2026-08-12-dzp-train-skill-design.md
  (§2 kill-switch checkpoint-pointer rule, §6 durability model, §6 recovery
  invariants -- called "§5" in the skill's own renumbering).
Governing skill: protocol/skills/dzp-train.md (§2 non-skippable invariant 3,
  §4 durability model / task_ledger schema, §5 "/dzp-train resume --
  recovery invariants").

Scope discipline (spec §7 "Out of scope", explicit -- and CLAUDE.md's Yuuji
task-scope instruction): this module is a DECISION HELPER, never an
orchestrator. It does not read git, does not read dev-notes.md, does not
call any agent, and does not itself mutate `.protocol-state/project-
state.json` or `.dzp-killswitch/checkpoint.json`. Every function here is a
pure computation over caller-supplied inputs (or, for the checkpoint
helper, an explicit dict-in/dict-out merge), so it is trivially testable in
isolation and cannot silently grow into doing the orchestration that the
skill text deliberately leaves to Gojo acting on its own instructions.
"""

from __future__ import annotations

import copy
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

# Mirrors ProjectStateManager._TRAIN_LEDGER_STATES (project_state_manager.py)
# -- duplicated here as a plain constant, NOT imported, so this module stays
# free of ProjectStateManager's import (file-locking, attestation, the
# TimeProvider/timing_policy chain) for a pure decision function that many
# callers -- including tests -- should be able to use without touching any
# state file, lock, or clock dependency at all. Kept in sync manually;
# tests/test_dzp_train_resume.py pins both constants against each other so
# drift between the two copies is caught immediately if either changes.
TASK_LEDGER_STATES: frozenset = frozenset(
    {"pending", "dispatched", "delivered", "approved", "committed"}
)

# The four resume actions named in the spec's acceptance criterion 3 /
# invariant 1 text verbatim.
RESUME_ACTIONS: frozenset = frozenset(
    {"redispatch", "resume_at_review", "resume_at_commit", "no_action"}
)


def resume_action_for_task(
    ledger_state: str,
    dev_notes_entry_present: bool,
    worktree_dirty_for_declared_files: bool,
) -> str:
    """Pure resume-decision predicate: (task_ledger[].state, "does a
    matching dev-notes entry exist for this task?", "is the worktree dirty
    on this task's plan-row declared `files`?") -> one of RESUME_ACTIONS.

    Mirrors protocol/skills/dzp-train.md §5 "recovery invariants" 1 and 2
    verbatim:
      - `pending`   -> "no_action"          (never dispatched yet; nothing
                                              to resume)
      - `committed` -> "no_action"          (task already fully closed)
      - `delivered` -> "resume_at_review"   ("delivered but unreviewed
                                              resumes at Megumi")
      - `approved`  -> "resume_at_commit"   ("approved but uncommitted
                                              resumes at commit" -- the
                                              ledger's own semantics make
                                              "approved" inherently mean
                                              "not yet committed", so this
                                              bucket does not need the
                                              dirty-worktree signal to
                                              disambiguate)
      - `dispatched` is the ambiguous case invariant 2 exists for --
        "never assume an interrupted agent's work is complete; audit the
        working tree against the plan row before accepting it as done."
        A dev-notes entry existing for this task is direct, checkable
        evidence that the implementation reached the checkpoint Yuuji
        writes immediately before tagging @user-review / handing off to
        Megumi -- i.e. the REAL state is closer to "delivered" than the
        ledger's possibly-stale "dispatched" label, so this resumes at
        review rather than re-doing completed work:
          * dev_notes_entry_present=True  -> "resume_at_review"
          * dev_notes_entry_present=False -> "redispatch" (nothing was
            ever delivered for this task -- true whether or not the
            worktree happens to carry partial/dirty changes on its
            declared files; a partial, undocumented WIP edit is not
            safely resumable mid-implementation, so this is the SAME
            "re-dispatched fresh" outcome invariant 1 names literally for
            the no-dev-notes case, regardless of `worktree_dirty_for_
            declared_files`). This is the spec's acceptance-criterion-3
            named minimum fixture (dispatched + no dev-notes + dirty
            worktree -> redispatch), and the identical clean-worktree
            case is asserted to be the SAME action by
            tests/test_dzp_train_resume.py's non-vacuity companion --
            the third input is accepted (per the spec's own 3-input
            framing of this predicate, and retained for future
            audit/logging use by the orchestrator) but does not itself
            split this bucket beyond what dev-notes presence already
            determines, given the spec's own literal invariant-1 text
            never conditions the "dispatched" outcome on worktree
            dirtiness.

    Raises ValueError on an out-of-enum `ledger_state` rather than
    guessing: refusing a corrupt/out-of-enum ledger entry is the
    responsibility of ProjectStateManager's fail-closed
    `_train_tracking_is_internally_consistent()` read contract, which runs
    BEFORE any ledger entry ever reaches this predicate in the real
    `/dzp-train resume` flow -- this is defense-in-depth for direct
    callers (including tests) that bypass that read contract.
    """
    if ledger_state not in TASK_LEDGER_STATES:
        raise ValueError(
            f"resume_action_for_task: {ledger_state!r} is not one of the "
            f"enumerated task_ledger states {sorted(TASK_LEDGER_STATES)!r}. "
            "This predicate must never guess at an out-of-enum state -- "
            "ProjectStateManager's fail-closed read contract "
            "(_train_tracking_is_internally_consistent()) is the layer "
            "responsible for refusing a corrupt ledger before it ever "
            "reaches here."
        )

    if ledger_state in ("pending", "committed"):
        return "no_action"
    if ledger_state == "delivered":
        return "resume_at_review"
    if ledger_state == "approved":
        return "resume_at_commit"

    # ledger_state == "dispatched" (the only remaining enumerated value).
    if dev_notes_entry_present:
        return "resume_at_review"
    return "redispatch"


def resume_decisions_for_task_ledger(
    task_ledger: list,
    dev_notes_entries_present: Dict[str, bool],
    dirty_files_by_task: Dict[str, bool],
) -> Dict[str, str]:
    """Apply resume_action_for_task() INDEPENDENTLY to every entry in
    `task_ledger` -- including entries that share the same
    `dispatch_group` (spec §6 "Concurrency", Sukuna review P1-3): two tasks
    dispatched together are evaluated purely on their OWN individual
    evidence (their own dev-notes-entry-present / worktree-dirty signals),
    never coupled to or gated by a sibling task's outcome. This is a thin
    convenience wrapper, not a new decision rule -- see
    resume_action_for_task() for the actual predicate.

    `task_ledger` is the list under `active_train.task_ledger` (spec §6
    schema v1) -- a list of dicts each carrying at least a `task` id and a
    `state`. `dev_notes_entries_present` / `dirty_files_by_task` are
    caller-supplied task-id -> bool maps (this module never reads
    dev-notes.md or runs `git status` itself -- see the module docstring's
    scope discipline).
    """
    decisions: Dict[str, str] = {}
    for entry in task_ledger:
        task_id = entry["task"]
        decisions[task_id] = resume_action_for_task(
            entry["state"],
            dev_notes_entries_present.get(task_id, False),
            dirty_files_by_task.get(task_id, False),
        )
    return decisions


# ---------------------------------------------------------------------------
# Kill-switch checkpoint helper (spec §2 / protocol/skills/dzp-train.md §2
# non-skippable invariant 3).
# ---------------------------------------------------------------------------

# Verbatim from the spec (§2) and the skill text (§2 non-skippable
# invariant 3) -- a single source of truth so the two documents' quoted
# text and this module's actual runtime value can never silently drift
# apart. tests/test_dzp_train_resume.py pins this constant's value against
# both documents' literal text.
KILLSWITCH_RESUMPTION_INSTRUCTIONS: str = (
    "Run /dzp-train resume — do NOT use Gojo Option 4 alone; the train "
    "ledger in project-state.json::train_tracking is authoritative for "
    "phase/task state."
)

KILLSWITCH_ACTIVE_AGENT_VALUE: str = "dzp-train"


def populate_train_killswitch_checkpoint(
    checkpoint: Dict[str, Any], *, mission: str
) -> Dict[str, Any]:
    """Return a COPY of `checkpoint` (the already-loaded
    `.dzp-killswitch/checkpoint.json` dict) with the train-specific fields
    populated, per the spec §2 / skill §2 non-skippable invariant 3 JSON
    fragment:

        {
          "active_agent": "dzp-train",
          "task_description": "<the train's mission, verbatim>",
          "resumption_instructions": "Run /dzp-train resume ..."
        }

    Populates ONLY fields already declared in checkpoint.json's existing
    schema (`active_agent`, `task_description`, `resumption_instructions`)
    -- adds no new keys, per this task's "populates ... EXISTING fields"
    scope. Every other field already present in `checkpoint` (created_at,
    tier, progress, partial_work, conversation_context, stop_reason,
    checkpoint_version) is preserved UNCHANGED -- this function is
    additive to the standard (non-train) kill-switch checkpoint logic,
    never a replacement for it (spec §2: "This is populated in addition
    to the standard kill-switch protocol ... it does not replace any
    existing kill-switch step").

    Does not read or write `.dzp-killswitch/checkpoint.json` itself -- the
    caller (Gojo, acting on the skill's instructions) is responsible for
    loading the existing checkpoint dict, calling this function, and
    persisting the result. Kept a pure dict-in/dict-out function so it is
    trivially testable without any filesystem or kill-switch-state
    dependency (module scope discipline, see the module docstring).
    """
    updated = dict(checkpoint)
    updated["active_agent"] = KILLSWITCH_ACTIVE_AGENT_VALUE
    updated["task_description"] = mission
    updated["resumption_instructions"] = KILLSWITCH_RESUMPTION_INSTRUCTIONS
    return updated


def killswitch_checkpoint_is_train_active(checkpoint: Dict[str, Any]) -> bool:
    """True iff `checkpoint` (an already-loaded checkpoint.json dict)
    carries `active_agent == "dzp-train"`.

    Backs the skill's "Gojo Option 4 behavior on a train-active
    checkpoint" rule (protocol/skills/dzp-train.md §2): Option 4 MUST
    redirect to `/dzp-train resume` rather than attempting its own generic
    checkpoint restore whenever this returns True -- checkpoint.json is a
    POINTER to the authoritative train state in `train_tracking`, never a
    competing source of truth for phase/task state."""
    return checkpoint.get("active_agent") == KILLSWITCH_ACTIVE_AGENT_VALUE


# ---------------------------------------------------------------------------
# Per-task wellbeing commit gate (spec §3 "Wellbeing enforcement is
# per-operation, not per-phase", Sukuna review P0-2 / spec acceptance
# criterion 8).
# ---------------------------------------------------------------------------


def train_commit_permitted(session_monitor: Any, operation_description: str = "dzp-train per-task commit"):
    """Thin, named, testable wrapper around
    `SessionMonitor.should_block_operation()` for the train's per-task
    commit gate. Consulted before EVERY per-task commit inside RUN, never
    only at phase boundaries (spec §3 / skill §4.5-equivalent): "before
    EVERY per-task commit ... Gojo consults session_monitor.py's
    should_block_operation() scoped to that specific commit."

    Returns `should_block_operation()`'s own `(should_block, reason)`
    tuple UNCHANGED -- this wrapper exists purely so call sites and tests
    have one documented, train-specific name (and a single place to point
    the criterion-8 test at) instead of a bare should_block_operation()
    call with no context about WHY it is being invoked at this exact point
    in the train lifecycle. `session_monitor` is any object exposing
    `should_block_operation(operation: str) -> tuple[bool, str]` --
    typically a real `session_monitor.SessionMonitor` instance; this
    module never imports that module itself (see the module docstring's
    scope discipline -- this function takes the monitor as a parameter
    rather than constructing one, so it never touches live session state
    or the OS keyring on its own)."""
    return session_monitor.should_block_operation(operation_description)


# ---------------------------------------------------------------------------
# Task-ledger row helpers (AMD10-15 -- closes ISS-TRAINLEDGER-9.13.0-001,
# P1, and ISS-TRAINBACKUP-9.13.0-001, deferred).
#
# Both incidents share one root cause: the ledger was mutated by prose
# discipline (dispatch-brief wording, "remember to update the ledger")
# rather than by a single, named, fail-closed code path -- so it was
# possible for a task to be delivered with no row to land in
# (ISS-TRAINLEDGER-9.13.0-001), and for a backup to be taken and then
# reconstructed after the fact because nothing forced the backup path to be
# recorded before the row reached "dispatched" (ISS-TRAINBACKUP-9.13.0-001).
# The three helpers below are pure, list-in/list-in-copy-out functions over
# a bare `task_ledger` -- the same granularity resume_decisions_for_task_
# ledger() already operates at -- so they compose with the existing resume
# predicate without changing its signature or tested behavior, and stay
# free of any project-state.json/file/lock dependency (module scope
# discipline, see the module docstring).
# ---------------------------------------------------------------------------


class LedgerTaskNotFoundError(LookupError):
    """Raised by record_delivery()/record_dispatch() when `task_id` has no
    matching entry in the supplied `task_ledger`.

    Fail-closed per ISS-TRAINLEDGER-9.13.0-001 (Toji DESIGN-001, HIGH):
    delivery/dispatch must never be recorded for a task with no ledger row.
    If a row is legitimately missing, the correct fix is materializing it
    at plan/amendment time (see unmaterialized_plan_rows() below) -- never
    creating it here as an implicit side effect of recording an event that
    presupposes the row already existed. This mirrors resume_action_for_
    task()'s own refusal to guess at an out-of-enum ledger STATE by raising
    ValueError rather than silently defaulting; this exception plays the
    identical role for an out-of-ledger TASK ID."""


def _find_ledger_entry(task_ledger: List[Dict[str, Any]], task_id: str) -> Optional[Dict[str, Any]]:
    for entry in task_ledger:
        if entry.get("task") == task_id:
            return entry
    return None


def record_delivery(
    task_ledger: List[Dict[str, Any]],
    task_id: str,
    *,
    record_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return a NEW task_ledger (deep copy) with the row for `task_id`
    transitioned to `state: "delivered"`, optionally stamping `record_path`
    (the dev-notes/pending-appends record documenting the delivery).

    FAILS CLOSED -- raises `LedgerTaskNotFoundError` -- if no row with that
    task id exists in `task_ledger`; never creates one implicitly. This is
    the direct fix for ISS-TRAINLEDGER-9.13.0-001's failure mode: a
    "delivered" task that persisted as "pending" because the ledger had no
    row to land the transition in. With this helper, that state is no
    longer reachable -- there is no code path that records a delivery
    without a pre-existing row.

    Pure function: the caller's `task_ledger` argument (and its entries)
    are never mutated. The caller (Gojo, acting on the skill's
    instructions) is responsible for assigning the returned list back onto
    `train_tracking["active_train"]["task_ledger"]` and persisting via
    `ProjectStateManager.update_train_tracking()` -- this module never
    touches project-state.json itself (module scope discipline)."""
    updated = copy.deepcopy(task_ledger)
    entry = _find_ledger_entry(updated, task_id)
    if entry is None:
        raise LedgerTaskNotFoundError(
            f"record_delivery: no task_ledger row for task {task_id!r} -- "
            "delivery cannot be recorded for a task with no ledger row "
            "(ISS-TRAINLEDGER-9.13.0-001). Materialize the row at plan/"
            "amendment time (see unmaterialized_plan_rows()) before "
            "dispatching or delivering it -- never create it here."
        )
    entry["state"] = "delivered"
    if record_path is not None:
        entry["record_path"] = record_path
    return updated


def unmaterialized_plan_rows(
    plan_task_ids: List[str], task_ledger: List[Dict[str, Any]]
) -> List[str]:
    """Return the plan-row ids in `plan_task_ids` that have NO matching
    entry in `task_ledger` -- preserving `plan_task_ids`' own order (not
    ledger order, not sorted order), since the plan document is the
    authoritative ordering for reporting a resume refusal to the user.

    This is a ONE-DIRECTIONAL diff (plan -> ledger): a ledger row with no
    matching plan-row id (e.g. an ad-hoc remediation task dispatched
    outside the plan) is never reported as "missing" -- only a plan row
    that never got materialized is a defect, per ISS-TRAINLEDGER-9.13.0-001
    ("plan s15.3 rows A5.4, A5.5, A5.7, A5.8, A5.10-A5.14 were NEVER
    materialized in task_ledger").

    Never mutates either input; never raises -- a caller decides what to do
    with a non-empty result (see resume_refuses_on_unmaterialized())."""
    ledger_task_ids = {entry.get("task") for entry in task_ledger}
    return [task_id for task_id in plan_task_ids if task_id not in ledger_task_ids]


def resume_refuses_on_unmaterialized(
    plan_task_ids: List[str], task_ledger: List[Dict[str, Any]]
) -> "tuple[bool, List[str]]":
    """`/dzp-train resume`'s plan-rows-vs-ledger-rows reconciliation check
    (ISS-TRAINLEDGER-9.13.0-001: "resume diffs plan rows vs ledger rows and
    refuses on a missing row"). Returns `(should_refuse, missing_task_ids)`
    -- the same `(bool, evidence)` shape `train_commit_permitted()` already
    uses for a gate decision, so callers have one consistent tuple
    convention across this module's gate-style helpers.

    `should_refuse` is `True` iff `unmaterialized_plan_rows()` finds at
    least one plan row absent from the ledger; `missing_task_ids` is that
    same list, always returned (empty when not refusing) so a caller can
    report exactly what is missing without a second call. This function
    never mutates state or raises -- Gojo (per the skill's own resume
    prose in protocol/skills/dzp-train.md §5) is responsible for actually
    halting the resume and surfacing the refusal to the USER."""
    missing = unmaterialized_plan_rows(plan_task_ids, task_ledger)
    return (bool(missing), missing)


def record_dispatch(
    task_ledger: List[Dict[str, Any]],
    task_id: str,
    *,
    backup_path: str,
    brief_ref: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return a NEW task_ledger (deep copy) with the row for `task_id`
    transitioned to `state: "dispatched"`, with `backup_path` (and,
    optionally, `brief_ref`) written into the SAME row in the SAME atomic
    call -- so it is never possible to reach `state == "dispatched"`
    through this helper without a non-empty backup path landing in the row
    at the same time. This is the direct fix for
    ISS-TRAINBACKUP-9.13.0-001's recurring failure mode ("back up before
    edit" enforced only by dispatch-brief prose, with retroactive backup
    reconstruction across three prior occurrences): the backup path is now
    written into the row BEFORE the brief that references it can honestly
    be described as issued, because this call is the one that would
    produce that brief's own row state.

    FAILS CLOSED -- raises `ValueError` -- if `backup_path` is `None` or
    empty; raises `LedgerTaskNotFoundError` if no row with that task id
    exists (identical contract to record_delivery()). Neither failure
    mutates the row: on any raise, `task_id`'s entry is left exactly as it
    was passed in.

    Pure function; caller persists via `ProjectStateManager.
    update_train_tracking()` exactly as record_delivery() does."""
    if not backup_path:
        raise ValueError(
            "record_dispatch: backup_path is required and must be "
            "non-empty -- the backup path must be recorded in the SAME "
            "atomic update that marks the row 'dispatched' "
            "(ISS-TRAINBACKUP-9.13.0-001); an empty/None backup_path would "
            "silently reintroduce the retroactive-reconstruction gap this "
            "helper exists to close."
        )
    updated = copy.deepcopy(task_ledger)
    entry = _find_ledger_entry(updated, task_id)
    if entry is None:
        raise LedgerTaskNotFoundError(
            f"record_dispatch: no task_ledger row for task {task_id!r} -- "
            "a dispatch cannot be recorded for a task with no ledger row. "
            "Materialize the row at plan/amendment time (see "
            "unmaterialized_plan_rows()) before dispatching it."
        )
    entry["backup_path"] = backup_path
    entry["state"] = "dispatched"
    if brief_ref is not None:
        entry["brief_ref"] = brief_ref
    return updated


# ---------------------------------------------------------------------------
# Park helpers (FEAT-DZPTRAINPARK-9.13.0-001, train Amendment 16, 2026-09-10 --
# protocol/skills/dzp-train.md section 2 row `/dzp-train park`, section 4.7
# "Park", section 5 resume invariant 4, section 6 status).
#
# A park is USER-ordered rest for a RUN-station train with a scheduled
# resume. Its DURABLE half is `active_train.park` (written through the same
# get/update round-trip every other train field uses); its BEST-EFFORT half
# is a harness wake-up job that is only ever a POINTER back to the ledger --
# resume invariant 3 ("the ledger is authority, the brief is narrative")
# applied to time. Every helper below is pure (dict-in / deep-copy-out) and
# clock-free (the caller supplies `now_utc`), per this module's scope
# discipline: it never reads project-state.json, never schedules anything,
# never runs session_monitor.py -- Gojo does those on the skill's
# instructions, using these helpers for the decisions and the record shape.
# ---------------------------------------------------------------------------

PARK_STATION: str = "run"

# The wake-up providers this protocol knows how to describe honestly. Claude
# Code's CronCreate one-shot lives ONLY in the Claude session that created it
# (it is gone when that session ends -- the skill text says so on every
# print); "none" is a provider with no scheduler at all (Codex, print mode,
# CI), where the park still records and resume is manual.
PARK_WAKE_PROVIDERS: frozenset = frozenset({"claude-code-cron", "none"})

# Who closed the park: the wake-up firing (`wake`), a USER/Gojo resume before
# the wake-up (`manual`), or the USER's "go" at a /session start that found
# the park already expired (`session-start-go`, USER ruling 2026-09-10: a
# cold start OFFERS resume and waits; it never auto-resumes).
PARK_CLOSERS: frozenset = frozenset({"wake", "manual", "session-start-go"})

# Public on purpose (SEC-DZPTRAIN-9.13.0-P3-001): the test asserts park_wake_prompt()
# returns EXACTLY this template formatted -- the function has one legal output shape.
PARK_WAKE_PROMPT_TEMPLATE: str = (
    "DZP-Train park expired for {train_id} (resume_at_utc {resume_at_utc}). "
    "Gojo: run /dzp-train resume. The resume instructions live in "
    "project-state.json::train_tracking.active_train.park and the domain "
    "record; this message deliberately carries none of them."
)


class ParkAlreadyOpenError(RuntimeError):
    """park_train() called while `active_train.park` is still open (closed_utc
    null). Exactly one open park at a time -- a second park order must
    close or supersede the first explicitly, never overwrite it."""


class ParkNotOpenError(RuntimeError):
    """close_park() called with no open park. A wake-up that fires after a
    manual resume lands here; the CALLER turns it into a disclosed no-op
    (skill section 4.7) -- this layer stays loud so a silent double-close is
    not reachable."""


def _parse_utc_instant(value: Any, field: str) -> datetime:
    """Parse an ISO-8601 UTC instant ('...Z' or an explicit offset) into an
    aware datetime in UTC. Naive strings and anything unparseable raise
    ValueError naming the field -- a park must never be computed from an
    ambiguous clock (CLAUDE.md measured-timestamps rule)."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"park: {field} must be a non-empty ISO-8601 UTC instant, got {value!r}")
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"park: {field} is not an ISO-8601 instant: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"park: {field} must carry a UTC offset (naive instant refused): {value!r}")
    return parsed.astimezone(timezone.utc)


def _open_park(active_train: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    park = active_train.get("park")
    if isinstance(park, dict) and park.get("closed_utc") is None:
        return park
    return None


def park_state(active_train: Dict[str, Any], *, now_utc: str) -> str:
    """'none' (no open park), 'open' (resume instant still ahead of
    `now_utc`), or 'expired' (resume instant reached or passed, park not yet
    closed). A closed park is 'none' -- history, not state."""
    park = _open_park(active_train)
    if park is None:
        return "none"
    now = _parse_utc_instant(now_utc, "now_utc")
    resume_at = _parse_utc_instant(park.get("resume_at_utc"), "park.resume_at_utc")
    return "open" if resume_at > now else "expired"


def park_late_night(local_hour: Any, *, threshold_hour: int = 22, end_hour: int = 6) -> bool:
    """SEC-DZPTRAIN-9.13.0-006: True iff a LOCAL clock hour (0-23) falls inside
    the late-night window the session monitor already uses -- `[threshold_hour,
    end_hour)` with midnight wrap when threshold > end (defaults 22:00-05:59,
    `safety.boundaries.late_night_hour` / `late_night_end_hour`). Gojo passes the
    resume instant's local hour (from the envelope's `user_zone`, never a guess)
    and records the result as `park.late_night_resume`, so the promise "a
    late-night resume is allowed but disclosed at park time" has a computation
    behind it. Refuses non-int or out-of-range hours."""
    for name, value in (("local_hour", local_hour), ("threshold_hour", threshold_hour), ("end_hour", end_hour)):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 23:
            raise ValueError(f"park_late_night: {name} must be an int hour 0-23, got {value!r}")
    if threshold_hour > end_hour:
        return local_hour >= threshold_hour or local_hour < end_hour
    return threshold_hour <= local_hour < end_hour


def park_train(
    active_train: Dict[str, Any],
    *,
    now_utc: str,
    resume_at_utc: str,
    resume_at_local: str,
    reason: str,
    wake_provider: str,
    wake_job_id: Optional[str],
    session_id: str,
    resume_script_ref: str,
    late_night_resume: bool = False,
) -> Dict[str, Any]:
    """Return a deep copy of `active_train` with a new OPEN park record.
    `late_night_resume` is the caller's park_late_night() result for the
    resume instant (SEC-DZPTRAIN-9.13.0-006) -- recorded, and disclosed by
    park_status_line() on every print.

    Refuses (fail closed, nothing mutated): a station other than RUN; an
    already-open park (ParkAlreadyOpenError); a resume instant not strictly
    after `now_utc`; an unknown wake provider; a scheduler provider with no
    job id. A previously CLOSED park is moved into `park_history` (never
    overwritten) before the new one is written."""
    if active_train.get("station") != PARK_STATION:
        raise ValueError(
            f"park_train: a train can be parked only at station {PARK_STATION!r}; "
            f"this one is at {active_train.get('station')!r}"
        )
    if _open_park(active_train) is not None:
        raise ParkAlreadyOpenError(
            "park_train: a park is already open (closed_utc null); close it or "
            "let it be resumed before parking again -- one open park at a time."
        )
    now = _parse_utc_instant(now_utc, "now_utc")
    resume_at = _parse_utc_instant(resume_at_utc, "resume_at_utc")
    if resume_at <= now:
        raise ValueError(
            f"park_train: resume_at_utc {resume_at_utc!r} must be strictly after now_utc {now_utc!r}"
        )
    if wake_provider not in PARK_WAKE_PROVIDERS:
        raise ValueError(
            f"park_train: wake_provider {wake_provider!r} is not one of {sorted(PARK_WAKE_PROVIDERS)!r}"
        )
    if wake_provider != "none" and not wake_job_id:
        raise ValueError(
            f"park_train: wake_provider {wake_provider!r} requires a non-empty wake_job_id -- "
            "a scheduled wake-up that cannot be named cannot be verified or cancelled"
        )
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("park_train: reason must be a non-empty string (who ordered the park and why)")
    if not isinstance(resume_script_ref, str) or not resume_script_ref.strip():
        raise ValueError("park_train: resume_script_ref must name where the resume instructions live")

    updated = copy.deepcopy(active_train)
    previous = updated.get("park")
    if isinstance(previous, dict):
        updated.setdefault("park_history", []).append(previous)
    updated["park"] = {
        "at_utc": now_utc,
        "resume_at_utc": resume_at_utc,
        "resume_at_local": resume_at_local,
        "reason": reason,
        "late_night_resume": bool(late_night_resume),
        "wake": {
            "provider": wake_provider,
            "job_id": wake_job_id if wake_provider != "none" else None,
            "session_id": session_id,
        },
        "resume_script_ref": resume_script_ref,
        "closed_utc": None,
        "closed_by": None,
    }
    return updated


def close_park(active_train: Dict[str, Any], *, now_utc: str, closed_by: str) -> Dict[str, Any]:
    """Return a deep copy with the open park closed (closed_utc / closed_by
    stamped). Raises ParkNotOpenError when nothing is open -- a stale wake-up
    after a manual resume must be LOUD here and a disclosed no-op at the
    caller, never a silent second close. `closed_by` must be one of
    PARK_CLOSERS.

    Stated limitation (SEC-DZPTRAIN-9.13.0-P3-002, Megumi 2026-09-10): this
    helper does NOT cross-check `closed_by` against park_state() -- the
    closer/state correspondence (`wake` or `session-start-go` for an
    EXPIRED park, `manual` for an OPEN one) is governed by the skill's
    prose (protocol/skills/dzp-train.md section 5 invariant 4), by design
    of this module's pure-decision scope. Any closer in PARK_CLOSERS is
    accepted here; the prose, not this function, says which one is right."""
    if closed_by not in PARK_CLOSERS:
        raise ValueError(f"close_park: closed_by {closed_by!r} is not one of {sorted(PARK_CLOSERS)!r}")
    _parse_utc_instant(now_utc, "now_utc")
    if _open_park(active_train) is None:
        raise ParkNotOpenError(
            "close_park: no open park on this train (already closed, or never parked). "
            "A wake-up that finds this state reports 'park already closed -- no action' "
            "and does NOT resume anything (skill section 4.7)."
        )
    updated = copy.deepcopy(active_train)
    updated["park"]["closed_utc"] = now_utc
    updated["park"]["closed_by"] = closed_by
    return updated


def park_wake_prompt(train_id: str, *, resume_at_utc: str) -> str:
    """The ONLY text a scheduled wake-up job may carry: a pointer naming the
    train and its resume instant and telling Gojo to run /dzp-train resume.
    Never the resume script, an override name, a command, or a code -- a
    stale job must have nothing to replay."""
    if not isinstance(train_id, str) or not train_id.strip():
        raise ValueError("park_wake_prompt: train_id must be a non-empty string")
    _parse_utc_instant(resume_at_utc, "resume_at_utc")
    return PARK_WAKE_PROMPT_TEMPLATE.format(train_id=train_id, resume_at_utc=resume_at_utc)


def park_break_minutes(now_utc: str, resume_at_utc: str) -> int:
    """Minutes to hand the session monitor's break command for this park:
    the ceiling of the park duration, never the floor (a break is never
    under-recorded). Refuses a non-positive duration."""
    now = _parse_utc_instant(now_utc, "now_utc")
    resume_at = _parse_utc_instant(resume_at_utc, "resume_at_utc")
    seconds = (resume_at - now).total_seconds()
    if seconds <= 0:
        raise ValueError("park_break_minutes: resume_at_utc must be after now_utc")
    return int(math.ceil(seconds / 60.0))


def park_status_line(active_train: Dict[str, Any], *, now_utc: str) -> str:
    """One line for `/dzp-train status` and `/session start` Step 0b. Always
    discloses the wake provider's durability: a Claude Code one-shot is
    session-only; provider 'none' means resume is manual."""
    state = park_state(active_train, now_utc=now_utc)
    if state == "none":
        return "park: none"
    park = active_train["park"]
    wake = park.get("wake") or {}
    provider = wake.get("provider")
    if provider == "claude-code-cron":
        wake_text = (
            f"wake {provider} job {wake.get('job_id')} from {wake.get('session_id')} "
            "[session-only: it dies with the Claude session that scheduled it]"
        )
    else:
        wake_text = "wake none (no scheduler on this provider; resume manually via /dzp-train resume)"
    late = (
        "; resume instant is inside the late-night window (disclosed at park time, SEC-DZPTRAIN-9.13.0-006)"
        if park.get("late_night_resume")
        else ""
    )
    if state == "open":
        return (
            f"park: OPEN until {park.get('resume_at_utc')} ({park.get('resume_at_local')}); "
            f"{wake_text}; reason: {park.get('reason')}{late}"
        )
    return (
        f"park: EXPIRED at {park.get('resume_at_utc')} ({park.get('resume_at_local')}); "
        f"{wake_text}; run /dzp-train resume (a cold /session start OFFERS this and waits for the USER's go){late}"
    )
