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
state.json` or `.dzp-killswitch/checkpoint.json`. Each train helper above the read-only CLI is a
pure computation over caller-supplied inputs (or, for the checkpoint
helper, an explicit dict-in/dict-out merge), so it is trivially testable in
isolation and cannot silently grow into doing the orchestration that the
skill text deliberately leaves to Gojo acting on its own instructions.
The read-only CLI at the end of the file is the exception: Station 0 and the
release check read the registry, and --self-check reads git, the hook and the
guards. None of them writes to the project.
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


# Read-only CLI. Keep filesystem access outside the pure train helpers above.
_TRAIN_ID = "FEAT-DZPTRAIN-9.13.0-001"
_APPROVED_AT = "2026-08-13T01:20:35Z"
_DEFAULT_REGISTRY = ".protocol-state/issue-registry.jsonl"
_INSTALL_HOOKS = "run scripts/install-git-hooks.sh (or .ps1 on Windows)"


class _Refusal(ValueError):
    """A refusal whose text is written here and is safe to print."""


def _regular_file(path):
    import stat

    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise _Refusal(f"{path.name} is a link; replace it with an ordinary file")
    if not stat.S_ISREG(info.st_mode):
        raise _Refusal(f"{path.name} is not a regular file")
    if info.st_nlink != 1:
        raise _Refusal(f"{path.name} is hard-linked to another file; replace it with its own copy")
    return info


def _stamp(path):
    """What tells one version of a file from another. Reading can change atime, so that is left out."""
    info = _regular_file(path)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read_unchanged(path, read):
    """Return (read(path), its stamp), refusing an unsafe file or one that changed while it was read."""
    before = _stamp(path)
    value = read(path)
    if before != _stamp(path):
        raise _Refusal(f"{path.name} changed while it was read; run the check again")
    return value, before


# The ID tools ignore a larger settings file and use the default registry (check_issue_ids.py), so the
# registry named in it would not be the one they write.
_MAX_CONFIG_BYTES = 1_000_000


def _config(root):
    try:
        import yaml
    except ImportError:
        raise _Refusal("PyYAML is missing, so protocol.config.yaml cannot be read; install PyYAML") from None

    try:
        path = root / "protocol.config.yaml"
        if path.stat().st_size > _MAX_CONFIG_BYTES:
            raise _Refusal("protocol.config.yaml is larger than 1 MB, so the ID tools ignore it; make it smaller")
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        raise _Refusal("protocol.config.yaml is missing, unreadable or malformed") from None
    if not isinstance(data, dict):
        raise _Refusal("protocol.config.yaml is empty or not a mapping")
    return data


def _local_idgov(root):
    """This installation's own ID engine, never another package of the same name."""
    import importlib.util
    import sys

    for name in [name for name in sys.modules if name.split(".")[0] == "idgov"]:
        del sys.modules[name]
    folder = root / "scripts" / "idgov"
    spec = importlib.util.spec_from_file_location(
        "idgov", str(folder / "__init__.py"), submodule_search_locations=[str(folder)])
    package = importlib.util.module_from_spec(spec)
    sys.modules["idgov"] = package
    spec.loader.exec_module(package)
    from idgov import engine, registry

    return engine, registry


def _registry_path(root):
    """(path, may_be_absent) for the registry the bootstrap and the commit gate use."""
    config = _config(root)
    block = config.get("issue_governance", {})
    if not isinstance(block, dict):
        raise _Refusal("issue_governance in protocol.config.yaml is not a mapping")
    name = block.get("registry_path")
    if name is None or name == "":
        name = _DEFAULT_REGISTRY
    if not isinstance(name, str) or not name.strip():
        raise _Refusal("issue_governance.registry_path is not a file path")
    path = root / name
    try:
        resolved, default = path.resolve(), (root / _DEFAULT_REGISTRY).resolve()
        resolved.relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        raise _Refusal("issue_governance.registry_path is invalid or outside the project") from None
    # Only the default location may be absent: a fresh install has no registry yet.
    return path, resolved == default


def _is_absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _require_same_registry(root, path, stamp):
    """Asked just before every "yes": the settings still name this registry, and it is still the file
    that was read, or still absent. An approval withdrawn during the check must not be missed."""
    if _registry_path(root)[0] != path:
        raise _Refusal("issue_governance.registry_path changed during the check; run the check again")
    if stamp is None:
        if not _is_absent(path):
            raise _Refusal("a registry appeared during the check; run the check again")
    elif _is_absent(path) or _stamp(path) != stamp:
        raise _Refusal("the registry changed during the check; run the check again")


def _check_train_rows(rows):
    """The fields the approval depends on, which the ID engine does not check: every event is complete,
    its revision is a number, and it starts from the state the history has really reached."""
    state = None
    for index, row in enumerate(rows):
        needed = ("family", "subsystem", "seq") if index == 0 else ("prev_state",)
        if (any(type(row.get(key)) is not int for key in ("schema", "rev")) or row["schema"] != 1
                or any(row.get(key) in (None, "") for key in needed)
                or (index and row["prev_state"] != state)):
            raise _Refusal(f"the registry history is not valid (event {index + 1} of {_TRAIN_ID} is incomplete or "
                           "does not follow the one before it); run scripts/issue_id.py validate")
        state = row["state"]


def _registry_events(root):
    """(events, path, stamp): the whole registry from one read, checked with the ID engine's own rules.

    events is None when there is no registry, which only the default location allows. Once
    the file has been seen, losing it is an error and never counts as "no registry".
    """
    path, may_be_absent = _registry_path(root)
    if _is_absent(path):
        if not may_be_absent:
            raise _Refusal("the configured issue_governance.registry_path does not exist; "
                           f"{_INSTALL_HOOKS} to create it, or correct the path")
        return None, path, None
    engine, registry = _local_idgov(root)
    events, stamp = _read_unchanged(path, lambda p: registry.read_events(p, strict=True))
    for event in events:
        if not isinstance(event, dict) or any(
            not isinstance(event.get(key), str) or not event[key].strip()
            for key in ("id", "state")
        ):
            raise _Refusal("invalid registry event")
    # A stale, forged or out-of-order row must not restore an approval that was withdrawn.
    problems = engine.validate_events(events)
    if problems:
        raise _Refusal(f"the registry history is not valid ({len(problems)} problem(s), the first at "
                       f"{ascii(problems[0].split(':')[0])}); run scripts/issue_id.py validate")
    _check_train_rows([event for event in events if event["id"] == _TRAIN_ID])
    return events, path, stamp


def _owner_approval_stands(rows):
    """The recorded owner approval is in the train's history and every later row keeps it."""
    for index, row in enumerate(rows):
        if (row["state"] == "approved" and row.get("event") == "transition"
                and row.get("assigned_at") == _APPROVED_AT
                and str(row.get("note", "")).startswith("USER final approval recorded 2026-08-12")):
            return all(later["state"] == "approved" for later in rows[index:])
    return False


def _shipped_approval(path):
    """The SHA-256 of the approval file (with LF line endings) when it is exactly the owner's approval,
    else None. A release compares the packaged file with this, never with a second read of the source."""
    import hashlib
    import json

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate approval field")
        return obj

    text, _ = _read_unchanged(path, lambda p: p.read_text(encoding="utf-8"))
    approved = json.loads(text, object_pairs_hook=unique) == {
        "id": _TRAIN_ID, "state": "approved", "approved_by": "owner",
        "approved_on": "2026-08-12", "assigned_at": _APPROVED_AT,
    }
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if approved else None


# ---------------------------------------------------------------------------
# --self-check: proves on this installation what the skill relies on. It never
# writes to the project. The guard check works in a temporary repository.
# ---------------------------------------------------------------------------


def _need(ok, what, fix):
    if not ok:
        raise _Refusal(f"{what}. Fix: {fix}")


def _check_train_state():
    """Resume decisions, and corrupt train state must block instead of reading as "no train"."""
    import contextlib
    import io
    from project_state_manager import ProjectStateManager

    fix = "reinstall .protocol-state from the release"
    cases = {
        "pending": "no_action", "dispatched": "redispatch",
        "delivered": "resume_at_review", "approved": "resume_at_commit",
        "committed": "no_action",
    }
    _need(all(resume_action_for_task(key, False, False) == value for key, value in cases.items())
          and resume_action_for_task("dispatched", True, True) == "resume_at_review",
          "resume decisions are wrong", fix)
    _need(all(callable(getattr(ProjectStateManager, name, None)) for name in
              ("get_train_tracking", "update_train_tracking", "_default_train_tracking")),
          "the train tracking accessors are missing", fix)

    # No __init__: it would open the project's real state.
    manager = object.__new__(ProjectStateManager)

    def blocked(record):
        manager.load_project_state = lambda: {"train_tracking": record}
        with contextlib.redirect_stderr(io.StringIO()):
            return manager.get_train_tracking()["resume_blocked"]

    def train(**fields):
        return dict(manager._default_train_tracking(), active_train=dict(station="plan", **fields))

    _need(blocked({}) is False and blocked(train()) is False,
          "valid train state is reported as corrupt", fix)
    _need(all(blocked(record) is True for record in (
        dict(train(), schema="corrupt"),
        train(task_ledger=[{"task": "T1", "state": "corrupt"}]),
        train(gates={"spec_approved_utc": "corrupt"}),
        dict(train(), active_train={"station": "run", "gates": {}}),
    )), "corrupt train state does not block a resume", fix)


def _check_kill_switch():
    original = {"active_agent": None, "stop_reason": "kept"}
    stopped = populate_train_killswitch_checkpoint(original, mission="mission")
    _need(original == {"active_agent": None, "stop_reason": "kept"}
          and stopped.get("stop_reason") == "kept" and stopped.get("task_description") == "mission"
          and "/dzp-train resume" in str(stopped.get("resumption_instructions"))
          and killswitch_checkpoint_is_train_active(stopped)
          and not killswitch_checkpoint_is_train_active(original),
          "the kill-switch checkpoint does not redirect to /dzp-train resume",
          "reinstall .protocol-state from the release")


def _check_session_limit(root):
    from session_monitor import SessionMonitor

    # No __init__: it would create the project's session state file.
    monitor = object.__new__(SessionMonitor)
    monitor.config_file = root / "protocol.config.yaml"
    _need(monitor._load_enabled_flag(), "session monitoring is off, so the 8-hour block cannot stop a commit",
          "set safety.session_tracking.enabled to true in protocol.config.yaml")
    monitor.enabled = True

    def blocked(minutes):
        monitor.load_state = lambda: {
            "current_session": {"session_active": True, "high_risk_operations_blocked": False},
            "session_metrics": {"total_duration_minutes": 0},
            "thresholds": {"max_continuous_minutes": 480},
        }
        monitor._calculate_current_duration = lambda state: minutes
        return train_commit_permitted(monitor)[0]

    _need(blocked(480) is True and blocked(479) is False, "the 8-hour block does not stop a train commit",
          "reinstall .protocol-state from the release")


def _run(args, cwd, env=None):
    import subprocess

    return subprocess.run([str(arg) for arg in args], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60)


def _git(root, *args):
    """git's output as text without its line end, or None when it fails. A name may begin or end with a space."""
    import os

    result = _run(["git", *args], root)
    return os.fsdecode(result.stdout[:-1] if result.stdout.endswith(b"\n") else result.stdout) if result.returncode == 0 else None


def _is_ignored(root, name):
    """check-ignore answers 0 for ignored and 1 for not ignored. Anything else is not an answer."""
    code = _run(["git", "check-ignore", "-q", "--", name], root).returncode
    _need(code in (0, 1), f"git could not say whether {name} is ignored", "repair the git repository (git status)")
    return code == 0


# How the system may start a hook. An option such as -n would make the real hook do nothing.
_HOOK_INTERPRETER = r"#!(?:/bin/|/usr/bin/|/usr/bin/env )(?:sh|bash)(?: -[eux]+)?"


def _hook_text(path):
    """The exact text of a hook, for the copy that is run. Bytes that are not text are kept as they are."""
    data = path.read_bytes()
    _need(b"\r" not in data.replace(b"\r\n", b"\n") and b"\0" not in data,
          f"{path.name} (the pre-commit hook) has a control character that shells do not agree on",
          "save it again as plain text with ordinary line ends")
    return data.decode("utf-8", "surrogateescape")


def _same(text, other):
    """The same hook, whichever line ends git gave each copy."""
    return text.replace("\r\n", "\n") == other.replace("\r\n", "\n")


def _commands(text):
    """Shell lines with blank lines and comment lines removed. str.splitlines() and str.strip() would also act on
    characters that a shell reads as ordinary text."""
    lines = (line.strip(" \t") for line in text.replace("\r\n", "\n").split("\n"))
    return [line for line in lines if line and not line.startswith("#")]


def _dzp_hook_call(text, run_by_husky):
    """The hook up to its call of the DZP hook, or None when that is not the first command.

    That part is returned exactly as written, comments included, so the check runs what git runs.
    The system obeys its first line, which must start a plain shell. Husky 9
    starts the file itself with `sh -e`, so there that line is only a comment.

    Only plain forms whose failure stops the commit are recognised. Anything else is refused,
    because a condition or an earlier exit could skip the guards. The project's own later
    steps are left out, so the self-check never runs them.
    """
    import os
    import re

    first = text.replace("\r\n", "\n").split("\n", 1)[0].rstrip(" \t")
    if run_by_husky:
        first = "#!/bin/sh"
    elif not re.fullmatch(_HOOK_INTERPRETER, first):
        return None
    lines = _commands(text)
    # A blank line that ends in CRLF is still a blank line.
    written = text.split("\n")
    places = [number for number, line in enumerate(written) if _commands(line.rstrip("\r"))]
    count, strict = 0, False  # an -e on the first line does not count: Git for Windows starts the shell without it
    while lines and (re.fullmatch(r"set -[eux]+", lines[0])
                     or re.fullmatch(r'\. "\$\(dirname (--)? ?"\$0"\)/_/husky\.sh"', lines[0])):
        line = lines.pop(0)
        # Bash outside Windows reads `set -e` with a carriage return as an unknown option and goes on without it.
        kept = os.name == "nt" or not written[places[count]].endswith("\r")
        strict = strict or (kept and line.startswith("set ") and "e" in line[4:])
        count += 1
    call = lines and re.fullmatch(
        r"(?P<exec>exec )?(?:(?:sh|bash) )?"
        r"(?P<quote>\"?)(?:\./|\$\(git rev-parse --show-toplevel\)/)?scripts/git-hooks/pre-commit(?P=quote)"
        r"(?: \"\$@\")?(?P<stop> \|\| exit (?:1|\$\?))?", lines[0])
    if not call or not (call["exec"] or call["stop"] or strict or len(lines) == 1):
        return None
    return "\n".join([*written[:places[count] + 1], ""])


def _check_hook(root):
    """The files git runs for a commit here, as {path below a hooks folder: text}, and its folder."""
    import os
    from pathlib import Path

    source = root / "scripts" / "git-hooks" / "pre-commit"
    _need(source.is_file(), "scripts/git-hooks/pre-commit is missing", "reinstall scripts from the release")
    wanted = _hook_text(source)

    # git answers for core.hooksPath, Husky and linked worktrees alike.
    folder = _git(root, "rev-parse", "--git-path", "hooks")
    _need(folder, "git did not report its hooks folder", "check core.hooksPath")
    hook = Path(os.path.join(str(root), folder)) / "pre-commit"
    _need(hook.is_file(), "the DZP pre-commit hook is not installed for this checkout", _INSTALL_HOOKS)
    _need(os.name == "nt" or os.access(str(hook), os.X_OK),
          "the installed pre-commit hook is not executable, so git ignores it", f"{_INSTALL_HOOKS}, or chmod +x it")
    text = _hook_text(hook)
    if _same(text, wanted):
        return {"pre-commit": text}, "."
    _need(os.environ.get("HUSKY") != "0" or "husky" not in str(hook) + text,
          "HUSKY=0 turns the commit guards off", "unset HUSKY")
    files, active = {}, "."
    if _commands(text) == ['. "${0%/*}/h"']:
        # Husky 9: .husky/_/pre-commit sources h, which runs .husky/pre-commit.
        runner, target = hook.with_name("h"), hook.parent.parent / "pre-commit"
        _need(runner.is_file() and target.is_file(), "Husky has no working pre-commit hook",
              "reinstall Husky and add sh scripts/git-hooks/pre-commit || exit 1 to .husky/pre-commit")
        files, active = {"_/pre-commit": text, "_/h": _hook_text(runner)}, "_"
        text = _hook_text(target)
    elif (hook.parent / "_" / "husky.sh").is_file():
        files = {"_/husky.sh": _hook_text(hook.parent / "_" / "husky.sh")}
    call = text if _same(text, wanted) else _dzp_hook_call(text, run_by_husky=active == "_")
    _need(call, "the active pre-commit hook is not this version's DZP hook and does not run it first",
          f"{_INSTALL_HOOKS}, or start it with #!/bin/sh and make sh scripts/git-hooks/pre-commit || exit 1 "
          "its first command")
    return dict(files, **{"pre-commit": call}), active


def _scratch_parent(root):
    """The system's temporary folder, refused when it is inside the project."""
    import os
    import tempfile
    from pathlib import Path

    def outside(folder):
        parent = Path(folder).resolve()
        _need(root.resolve() not in (parent, *parent.parents), "the temporary folder is inside the project",
              "point TMP, TEMP or TMPDIR at a folder outside it")
        return str(parent)

    # gettempdir() tries these by writing a file in each, and the current folder last, so look at them first.
    for name in ("TMPDIR", "TEMP", "TMP"):
        if os.environ.get(name):
            outside(os.environ[name])
    current = os.getcwd()
    try:
        os.chdir(Path(__file__).resolve().anchor)
        return outside(tempfile.gettempdir())
    finally:
        os.chdir(current)


def _check_guards(root, hook_files, hook_folder):
    """Commit in a separate repository with this project's scripts, settings and active hook.

    A refused commit must name its guard and leave HEAD alone, and a clean append must
    move HEAD. Returns a note for the owner, or "".
    """
    import os
    import shutil
    import tempfile
    from pathlib import Path

    allowed = sorted(name for name in os.environ if name.startswith("DZP_ALLOW_") and os.environ[name])
    _need(not allowed, f"{', '.join(allowed)} is set and would weaken the commit guards",
          "unset it; an override is for one command only")
    governance = _config(root).get("issue_governance")
    opted_out = isinstance(governance, dict) and governance.get("opt_out") is True

    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    records = [f".protocol-state/{name}" for name in ("dev-notes.md", "security-review.md")]
    first = "# Record\n\nfirst entry\n"
    with tempfile.TemporaryDirectory(prefix="dzp-self-check-", dir=_scratch_parent(root)) as folder:
        temp = Path(folder) / "repo"
        skip = shutil.ignore_patterns("__pycache__", "*.pyc")
        shutil.copytree(str(root / "scripts"), str(temp / "scripts"), ignore=skip)
        shutil.copyfile(str(root / "protocol.config.yaml"), str(temp / "protocol.config.yaml"))
        # The hook also validates the state file, so it needs that, the helpers and the secret scan's rules.
        # The records stay out.
        (temp / ".protocol-state").mkdir()
        for path in (root / "protocol" / "validation-rules.yaml",
                     root / ".protocol-state/brain/cortex/secret_values.py", *(root / ".protocol-state").iterdir()):
            if (path.suffix in (".py", ".yaml") or path.name == "project-state.json") and path.is_file():
                target = temp / path.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(path), str(target))
        for name, text in hook_files.items():
            path = temp / ".git-hooks-under-test" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8", "surrogateescape"))
            path.chmod(0o755)

        def git(*args):
            return _run(["git", "-c", "user.name=dzp", "-c", "user.email=dzp@localhost",
                         "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
                         "-c", f"core.hooksPath=.git-hooks-under-test/{hook_folder}", *args], temp, env)

        def prepared(*args):
            result = git(*args)
            _need(result.returncode == 0, "git could not prepare the temporary guard check",
                  "check that git works and the temporary folder is writable")
            return os.fsdecode(result.stdout).strip()

        def commit(record, text):
            """The train's own two steps. (HEAD moved, everything the hook printed)."""
            before = prepared("rev-parse", "HEAD")
            (temp / record).write_bytes(text.encode("utf-8"))
            prepared("add", "-f", "--", record)
            result = git("commit", "--only", "-m", "self-check", "--", record)
            moved = prepared("rev-parse", "HEAD") != before
            _need(moved == (result.returncode == 0), "git reported a commit that did not match HEAD",
                  "check that git works")
            return moved, (result.stdout + result.stderr).decode("utf-8", "replace")

        def stopped(record, text, *guard):
            """No commit, and the output holds the guard's own words for exactly this refusal."""
            moved, output = commit(record, text)
            return not moved and all(words in output for words in guard)

        prepared("init", "-q")
        branch = _git(root, "symbolic-ref", "-q", "HEAD")
        if branch:
            prepared("symbolic-ref", "HEAD", branch)
        for record in records:
            (temp / record).write_bytes(first.encode("utf-8"))
        prepared("add", "-f", "--", "protocol.config.yaml", *records)
        prepared("commit", "-q", "--no-verify", "-m", "first")
        for record in records:
            # Refusals first: they prove the hook runs before a pass is allowed to mean anything.
            name = record.rsplit("/", 1)[1]
            # Built in two parts so that this file never holds a key-shaped string.
            _need(stopped(record, first + "AKIA" + "Q7ZT2MWK9XPB4RNE" + "\n", "[protected-secret-scan] COMMIT BLOCKED"),
                  f"the commit hook did not stop a fake key in {name}", _INSTALL_HOOKS)
            _need(stopped(record, "# Record\n", "[protected-guard] COMMIT BLOCKED"),
                  f"the commit hook did not stop an overwrite of {name}",
                  f"check protected_documents in protocol.config.yaml, or {_INSTALL_HOOKS}")
            moved, output = commit(record, first + "second entry\n")
            said = [line.strip() for line in output.splitlines() if any(word in line for word in ("BLOCKED", "ERROR", "CRITICAL"))]
            _need(moved, f"the commit hook refuses a clean append to {name} ({ascii((said or ['no reason given'])[0])})",
                  "correct what the hook reports, or reinstall DZP from the release")
        if not opted_out:
            # Warnings and crashes of the gate carry its name too, so ask for the refusal and its reason.
            _need(stopped(records[0], first + "second entry\nsee ISS-DZPSELFCHECK-999\n",
                          "[idgov-gate] COMMIT BLOCKED", "cited 'ISS-DZPSELFCHECK-999' has no registry row"),
                  "the commit hook did not stop an unregistered ID",
                  f"set issue_governance.enabled to true in protocol.config.yaml, or {_INSTALL_HOOKS}")
    return "; the ID gate is opted out in protocol.config.yaml" if opted_out else ""


def _check_repository(root):
    import os
    import re
    import shutil

    _need(shutil.which("git"), "git is not installed or not on PATH", "install git")
    top = _git(root, "rev-parse", "--show-toplevel")
    _need(top, "this project is not a git repository", "run git init and make a first commit")
    _need(os.path.samefile(top, str(root)), "the project folder is not the top of its git repository",
          "install DZP at the top of the repository, because the commit guards look there")
    _need(_git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}"), "the git repository has no commit",
          "make a first commit")
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD") or ""
    _need(branch != "release" and not re.match(r"DZP-v[0-9]", branch),
          f"the pre-commit hook skips the append-only guard on branch {ascii(branch)}", "work on another branch")
    for name in ("dev-notes.md", "security-review.md"):
        # check-ignore reports nothing for a tracked file, which the guards do see.
        _need(not _is_ignored(root, f".protocol-state/{name}"),
              f".protocol-state/{name} is ignored by git, so no commit guard can see it",
              "remove the ignore rule for it")


def _self_check(root):
    """Raise _Refusal naming the first prerequisite that is not met. Returns a note, or ""."""
    _config(root)
    _check_train_state()
    _check_kill_switch()
    _check_session_limit(root)
    _need(all((root / "scripts" / f"{name}.{suffix}").is_file()
              for name in ("residentid-sukuna", "residentid-gojo", "secid") for suffix in ("sh", "ps1")),
          "a resident ID or security ID wrapper is missing from scripts", "reinstall scripts from the release")
    _check_repository(root)
    return _check_guards(root, *_check_hook(root))


def _main(args):
    import sys
    from pathlib import Path

    state = Path(__file__).resolve().parent
    root = state.parent
    # Last, so that a project file such as scripts/json.py cannot replace a standard module.
    sys.path.append(str(root / "scripts"))
    source = "registry"
    try:
        if args == ["--self-check"]:
            source = "self-check"
            note = _self_check(root)
            return True, ("self-check passed: resume, corrupt state, kill switch, 8-hour block, "
                          "ID wrappers, and the commit hook refused and accepted real commits" + note)
        if args not in (["--station-0"], ["--check-release"]):
            return False, "usage: dzp_train.py --station-0 | --self-check | --check-release"
        events, path, stamp = _registry_events(root)
        rows = [event for event in events or () if event["id"] == _TRAIN_ID]
        release = args == ["--check-release"]
        if rows:
            if rows[-1]["state"] != "approved":
                return False, "registry refused: latest state is not approved"
            if not release:
                _require_same_registry(root, path, stamp)
                return True, "registry approved: latest state is approved"
        if release and not _owner_approval_stands(rows):
            return False, "registry refused: owner approval transition missing or changed"
        source = "shipped approval"
        digest = _shipped_approval(state / "dzp-train-approval.json")
        if not digest:
            return False, "shipped approval refused: invalid or unapproved record"
        source = "registry"
        _require_same_registry(root, path, stamp)
        if release:
            return True, f"registry and shipped approval agree on owner approval (approval sha256 {digest})"
        return True, "shipped approval accepted: no project record"
    except _Refusal as exc:
        return False, f"{source} {'failed' if source == 'self-check' else 'refused'}: {exc}"
    except Exception as exc:
        if source == "self-check":
            return False, (f"self-check failed: a prerequisite could not be tested ({type(exc).__name__}). "
                           "Fix: reinstall DZP from the release and run it again")
        return False, f"{source} refused: missing, unsafe or invalid input ({type(exc).__name__})"


if __name__ == "__main__":
    import sys

    sys.dont_write_bytecode = True
    ok, message = _main(sys.argv[1:])
    print(message)
    sys.exit(0 if ok else 1)
