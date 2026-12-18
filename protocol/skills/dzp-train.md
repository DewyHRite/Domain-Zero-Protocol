<!-- [CORE FILE] - Domain Zero Protocol v9.13.0 -->
# DZP-Train Skill
## Bounded Autonomous Multi-Phase Mission (`/dzp-train`)

**Version**: 1.2.0
**Agent(s)**: Gojo (Mission Control) — sole writer of train state, sole invoker of this skill.
Dispatches Yuuji (all implementation), Megumi (plan review + every per-task review + registry
rulings), Nobara/Todo/Maki/Panda/Inumaki (planning crew, conditional), Sukuna (end-of-train
adversarial review), Toji (end-of-train external audit, REPORT-ONLY, outside the hierarchy).
**Category**: Mission Orchestration (multi-session, standing autonomous authority)
**Risk Level**: CRITICAL — this is the only DZP skill that authorizes unattended, per-task git
commits and agent dispatches across a multi-hour/multi-session mission. Read this entire file
before invoking; do not skip sections.
**Feature ID**: `FEAT-DZPTRAIN-9.13.0-001`
**Governing spec**: `docs/superpowers/specs/2026-08-12-dzp-train-skill-design.md` (as amended;
survived Sukuna adversarial review `audits/2026-08-12-sukuna-dzp-train-spec-review.md` and Megumi
Tier-3 collaboration review `.protocol-state/security-review.md` 2026-08-12 `@conditions` →
incorporated). This skill file renders that spec's §2-§8 as executable instructions; the spec is
historical record, this file is what an executing Gojo actually follows. Section numbers below
(`§2`, `§3`, …) refer to the governing spec unless stated otherwise.
**Availability (v9.13.0)**: `/dzp-train` works ONLY in the maintainer repository. It refuses on consumer installs: Station 0 below cannot find the approval record for `FEAT-DZPTRAIN-9.13.0-001` there (a consumer install ships only an empty issue-registry template). Do not expect it to run in a consumer install in this release.
**Status**: APPROVED — `FEAT-DZPTRAIN-9.13.0-001` reached registry state `approved` on 2026-08-12 (Megumi
assembly review + re-review + final clearance, Sukuna adversarial pass, USER final approval; spec §9
criterion 7). Station 0 below is the machine-checkable form of this status: it re-reads the registry state
and refuses to proceed unless it is `approved`. Revisions after that approval (the §4.7 park and the §4.8-§4.10
consolidation sections, skill 1.2.0, `FEAT-DZPTRAINCONSOL-9.13.0-001`) follow the Maintenance rule at the end
of this file: the 1.2.0 sections became live protocol when their Megumi review cleared. Megumi's Tier 2 review
of 2026-10-21 returned `@remediation-required`; the USER-approved round-1 wording was applied and her re-review of
the same day returned `@approved` (review files `.protocol-state/pending-appends/2026-10-21-megumi-AMD10-157-review.md`
and `.protocol-state/pending-appends/2026-10-21-megumi-AMD10-157r1-verify.md`).

---

## Purpose

`/dzp-train` puts the full Domain Zero Protocol into **Auto mode** for one bounded mission: Gojo
collects a specification from the USER, a Gojo-selected agent crew produces an implementation plan
for Yuuji, Megumi approves the plan, the USER activates the train, and the train then executes
phase-by-phase under full DZP ROE with durability checkpoints — surviving session limits and
crashes — until a mandatory end-of-train dual audit (Sukuna + Toji) and a USER disposition gate.

It mechanizes what today exists only as session-to-session convention (standing authorizations,
handoff briefs, manual reconciliation — see the UI-64 orphaned-dispatch recovery of 2026-08-12,
the direct provenance for the resume model in this file), so that any future session can start,
continue, or recover a train deterministically.

A train is also bounded in **overhead**, not only in authority. Left alone, a train accumulates one ledger
row per one-to-three findings and re-verifies the same files row by row; the fixed cost of a row (brief,
reviewer packet, candidate-tree measurement, commit, registry close) then dominates the work. §4.8-§4.10
make consolidation the standing behaviour: place every new id before a row is materialized, plan
verification per batch rather than per row, and review the whole open set at fixed points. These sections
change how work is grouped and when heavy runs are launched. They relax no gate, no tier rule and no
measurement rule.

---

## Prerequisites

- [ ] `.protocol-state/project_state_manager.py` exposes `get_train_tracking()` /
  `update_train_tracking()` / `_default_train_tracking()` (mirroring the five existing namespace
  pairs — `session_tracking`, `agent_invocation_tracking`, `troubleshooting`, `tier_tracking`,
  `work_streak`). **These do not exist until the parallel implementation lands them** — this skill
  is not executable until they do.
- [ ] `.protocol-state/session_monitor.py`'s `SessionMonitor.should_block_operation()` is reachable
  (no dedicated CLI subcommand exists for it as of this writing — see the per-task wellbeing check
  below for the exact invocation to use).
- [ ] `scripts/residentid-sukuna.(sh|ps1)` / `scripts/residentid-gojo.(sh|ps1)` / `scripts/secid.(sh|ps1)`
  available for id minting/state transitions during RUN.
- [ ] `.dzp-killswitch/` present (kill-switch supremacy applies at every station).
- [ ] `tests/test_dzp_train_resume.py` exists and is green (spec §9 criteria 3, 8, 9, 10, 11) before
  this skill is exercised on a mission the USER actually depends on.

**ESCAPE PATH**: If `train_tracking` accessors are missing, refuse to start a train and report the
prerequisite gap — do not attempt to hand-roll ledger state directly in `project-state.json` via ad
hoc JSON edits; that bypasses the fail-closed contract (§6 below) and the atomic-lock discipline
every other namespace already gets.

---

## 0. Non-skippable safety invariants (read this before anything else)

### Station 0 — approval gate (mechanical, checked before ANY station work)

Before ANY work under this skill — Station 1 SPEC included, no exceptions for "just reading the
mission" or "just checking status" — run:

```bash
scripts/secid.sh check FEAT-DZPTRAIN-9.13.0-001
```

(read-only, unsigned — `check`/`list`/`validate` never sign per `scripts/secid.sh`'s own doc
comment). Parse the `state` field of the returned JSON record. If `state != "approved"`, REFUSE to
proceed: report the pending ceremony (spec §9 criterion 7 — Sukuna + Megumi review of this skill
text, then USER final approval) and stop there. This converts what was once a textual "Status: NEW — pending..." notice — real protection only if the full file
happened to be loaded and its notice treated as binding — into a machine-checkable registry gate that fires in
any session with the working tree present, whether this file was read in full or only the stub was.

This section exists because the spec's own P0/P1 findings (Sukuna review) and NEW-1/NEW-2/NEW-3
findings (Megumi review) identified concrete ways an implementer or an executing Gojo could satisfy
the letter of a station's instructions while missing the actual protection. Every item below is a
**MUST**, not a recommendation, and each is restated at its point of use later in this file — this
list is the fast-recall summary, not the only place it appears.

1. **Two-step pathspec commit, every time, no exceptions.** `git add -- <pathspec>` immediately
   followed by `git commit --only -m "<msg>" -- <pathspec>`. Never a bare `git commit`, never
   `git commit --only` alone without the preceding `git add` for that exact pathspec. See §4.4 below
   for why skipping the `git add` step silently defeats three separate guard scripts.
2. **`should_block_operation()` is called before EVERY per-task commit**, not once per phase. A
   phase that never reaches its boundary because it's still mid-RUN is not exempt.
3. **A kill-switch activation during an active train populates `.dzp-killswitch/checkpoint.json`
   with train-specific fields, and Gojo Option 4 on a train-active checkpoint redirects to
   `/dzp-train resume`** — it does not attempt its own generic resume. Two competing "am I stopped"
   authorities is the exact failure class this rule exists to prevent.
4. **Every `DZP_ALLOW_*` override used during RUN is disclosed in three places**: the task's own
   commit message, the phase-close `domain.record.md` entry, and the `train_tracking.overrides_used`
   ledger array. All three, every use, no exceptions for "small" overrides.
5. **The per-task Megumi-review dispatch cites the plan row verbatim** (task id, declared `files`,
   mandated tests, tier) plus any applicable PLAN-REVIEW conditions plus the dev-notes entry / diff
   summary. Megumi's review is scoped to this cited content — a thin or narratively-reframed brief
   is not an acceptable substitute for the actual plan row.
6. **`train_tracking` reads fail CLOSED on corruption** (schema mismatch, unparseable timestamp,
   out-of-enum ledger state) — never silently "no active train, proceed." A genuinely-fresh read and
   a fail-closed read BOTH return `active_train: None`; `get_train_tracking()`'s
   `record['resume_blocked']` (`True` only on the fail-closed path, alongside a transient, read-time-
   only `record['_fail_closed']` marker) is the ONLY field that tells them apart — see §4 "Fail-closed
   contract" for the full check instruction. Only an explicit `/dzp-train resume --force` (or
   equivalent stated force-past) may proceed past a fail-closed read, and doing so is itself logged.
7. **No auto-push, ever.** Every commit inside RUN stays local until the USER explicitly requests a
   push (phase-close offer or direct request).
8. **Exactly one `active_train` at a time.** Starting a second requires closing or aborting the
   first, with a USER-confirmed reason recorded.

---

## 1. Eligibility gate (§2) — evaluated BEFORE Station 1 begins

A mission qualifies for `/dzp-train` only if **either**:

- it is **Tier 3 (Critical)** under the tier decision tree (`protocol/skills/gojo/roe-and-tiers.md`), OR
- **Gojo recommends** train treatment using this heuristic: 3+ plan tasks, OR 2+ phases, OR an
  expected wall-clock beyond one session.

**If neither applies**: Gojo declines `/dzp-train` and routes the request to the normal dual
workflow (Mode 1) or a troubleshooting tier instead. This refusal is **advisory + logged** per the
v8.10.0 tier enforcement model (`protocol/skills/gojo/roe-and-tiers.md` "Enforcement Model") — an
explicit USER override proceeds anyway, with the deviation logged in `domain.record.md` and tier
statistics. Gojo never silently starts a train for an ineligible mission, and never silently refuses
one the USER explicitly overrides into eligibility.

**Exactly-one-active-train check (non-skippable invariant 8) — evaluated in this SAME before-
Station-1 window, immediately after eligibility above, before any spec collection begins**: call
`get_train_tracking()` and check `record['resume_blocked']` FIRST — not merely
`record['active_train'] is None`. A genuinely fresh/absent namespace and a fail-closed (corrupted)
namespace both report `active_train: None` identically; `resume_blocked` is the only field that
distinguishes them (§4 "Fail-closed contract" has the full contract). `resume_blocked: True` means
STOP: do not start a new train here — route to `/dzp-train resume` (or its explicit force-past)
instead, never silently treat the corrupted read as "no train, safe to start." Only once
`resume_blocked` is confirmed `False` does `active_train is None` mean "genuinely no train, safe to
start a new one"; `active_train` holding a real dict means a train is already running, and invariant
8 requires closing or aborting it first, with a USER-confirmed reason recorded, before this one may
begin.

**Kill-switch supremacy (retained at every station, mid-phase included)**: STOP / ABORT / CANCEL /
EMERGENCY STOP / KILL SWITCH / HALT / SHUTDOWN halt the train exactly as they halt any other DZP
work, at any station, mid-task or mid-phase. A plain, non-keyword USER interjection mid-RUN pauses
the train just as surely as an official kill-switch keyword does — Absolute User Authority
(Principle 1) is not conditioned on the USER using one of the seven listed words; the train yields
to the USER's attention the moment it is given, keyword or not.

**Kill-switch checkpoint-pointer rule (non-skippable invariant 3, spec §2 amendment)**: on kill-switch
activation while a train is active, Gojo populates `.dzp-killswitch/checkpoint.json` with:

```json
{
  "active_agent": "dzp-train",
  "task_description": "<the train's mission, verbatim from train_tracking.active_train.mission>",
  "resumption_instructions": "Run /dzp-train resume — do NOT use Gojo Option 4 alone; the train ledger in project-state.json::train_tracking is authoritative for phase/task state."
}
```

This is populated **in addition to** the standard kill-switch protocol (broadcast halt, protection
mode, `state.json` update, activation log) — it does not replace any existing kill-switch step.
(Implemented and tested as `.protocol-state/dzp_train.py`'s `populate_train_killswitch_checkpoint()`
— it sets only the train-specific fields shown above and preserves every other pre-existing
checkpoint field untouched.)

**Gojo Option 4 behavior on a train-active checkpoint**: read `checkpoint.json.active_agent`. If it
is `"dzp-train"`, Option 4 MUST redirect to `/dzp-train resume` rather than attempting its own
generic checkpoint restore — `checkpoint.json` is a **pointer** to the authoritative train state in
`train_tracking`, never a competing source of truth for phase/task state. (The companion predicate,
`dzp_train.py`'s `killswitch_checkpoint_is_train_active()`, is the tested implementation of this
"is it `dzp-train`?" check.) If `active_agent` is anything else (or absent), Option 4 proceeds
exactly as documented elsewhere in `protocol/gojo.agent.md`.

---

## 2. Command surface (§4)

| Command | Entry point |
|---|---|
| `/dzp-train <mission description>` | Start at Station 1 (§3 below) — run the eligibility gate (§1 above) first, before any spec collection begins. |
| `/dzp-train resume` | Re-enter an existing train from persisted state (§5 below): reconcile in-flight work first (the mechanized UI-64 pattern — dev-notes tail + `git status` against the ledger), then continue at the recorded station/phase. |
| `/dzp-train status` | Read-only report: train id, station, phase/task cursor, gates passed, suite baselines, open forward-carries, `overrides_used` count. Never mutates state. |
| `/dzp-train park <duration \| until HH:MM>` | Park a RUN-station train for USER rest with a scheduled resume (§4.7 below, `FEAT-DZPTRAINPARK-9.13.0-001`): write `active_train.park` (durable), record the wellbeing break, schedule the wake-up POINTER where the provider has a scheduler, log the order in `domain.record.md`. The wake-up runs `/dzp-train resume`. Never touches the task ledger; never resumes anything itself. |

Files implementing the command surface: `.claude/commands/dzp-train.md` (thin stub — see that file)
dispatches into this skill; `$ARGUMENTS` carries the subcommand/mission text verbatim.

---

## 3. Lifecycle — five stations, four USER gates

```
SPEC --> PLAN --> PLAN-REVIEW --> [GATE 3: "go"] --> RUN --> FINAL AUDIT --> DISPOSITION
  ^                                                    |
  [GATE 1]        [GATE 2]                             |            [GATE 4 if findings]
```

### Station 1 — SPEC (Gojo + USER)

Gojo collects and organizes the mission specification conversationally (brainstorm-style: purpose,
constraints, success criteria, phase sketch — the same shape as this feature's own governing spec).
Write the output to `docs/superpowers/specs/` (dated, mission-named file).

**GATE 1**: present the spec to the USER and obtain explicit approval before proceeding to Station 2.
Do not infer approval from silence or from the USER moving on to another topic — get an explicit
yes/approve.

On approval: `train_tracking.active_train.gates.spec_approved_utc` is written with a measured
timestamp (never hand-estimated — run the time-envelope check first, per the standing measured-
timestamps rule already in effect project-wide), and `spec_doc` records the path.

### Station 2 — PLAN (Gojo-selected crew)

Gojo deploys a planning crew and synthesizes their outputs into one implementation plan for Yuuji.
Plan rows carry: task id, scope, files, mandated tests, dependencies, tier — the same format used in
`docs/superpowers/plans/`.

**Crew floor (always deployed)**:
- **Yuuji** — feasibility and sequencing.
- **Megumi** — threat model / security requirements per task.
- **Nobara** — **iff** the mission has any user-facing surface; skip otherwise.

**Crew extension (conditional — deploy only when the mission touches the matching domain)**:
- **Todo** — schema/data.
- **Maki** — performance-sensitive work.
- **Panda** — build/CI surface.
- **Inumaki** — API contracts.

Record the crew selection **and its justification** in the plan document itself — this is not
optional bookkeeping; it is how a later reviewer (Megumi at Station 3, Sukuna/Toji at Station 5)
confirms the right expertise was actually consulted. Deploy the floor and any applicable extension
agents in parallel (disjoint reconnaissance, no shared state) per the standing DZP parallel-dispatch
rule (`protocol/skills/dzp-roe.md` section PARALLEL WORKFLOW ENFORCEMENT).

`train_tracking.active_train.plan_doc` records the path once written.

**Plan rows are bundles by construction.** Apply the §4.8 placement test to every known finding and task
BEFORE the plan is written: a plan row is one coherent change set (§4.8 definitions), not one finding. Each
row declares the registry ids it owns (`ids`, §4), its declared `files`, its tier, and the heavy run that
will close it (§4.9). Megumi's Station 3 plan review checks that the plan satisfies the §4.8 hard limits
(risk class, one lane per file set, kept-separate classes) in addition to the checks above.

### Station 3 — PLAN-REVIEW (Megumi, then USER) — two gates in one station

**Plan-review loop**: Megumi reviews the PLAN itself, not code — task tiers correct, security
requirements complete, mandated tests sufficient, gates/forward-carries identified. Record the
verdict. If not `@approved`, the plan iterates (Gojo revises with the crew, Megumi re-reviews) until
it is. Do not proceed to GATE 2 on anything short of Megumi's explicit `@approved`.

**GATE 2**: USER approves the Megumi-approved plan. This is a distinct approval from GATE 1 (spec)
and from GATE 3 below — do not conflate "USER liked the spec" with "USER approved this specific
plan."

**GATE 3 — activation ("go")**: the USER explicitly activates the train with an activation utterance
— e.g. "go" or "activate the train" — **distinct from the GATE 2 plan approval**. A USER saying
"looks good, approved" about the plan is GATE 2, not GATE 3; do not begin Station 4 (RUN) until a
separate, explicit activation utterance is given. Record `gates.activated_utc` with a measured
timestamp when this happens.

On activation, before Station 4 begins: capture `train_tracking.active_train.baselines.head_at_activation`
= current `git rev-parse HEAD`, and `baselines.suite` = the last-green test-suite counts. These are
the immutable anchors Station 5's independent audit will diff against — capture them now, not
retroactively at Station 5.

### Station 4 — RUN (Auto mode)

Yuuji begins the train. **Per task, the full DZP ROE and Tier-2/3 dual workflow apply unchanged**:
backup → TDD implementation → byte-safe dev-notes entry → Megumi review (tier-matched) → in-loop
remediation until `@approved` → commit (feat+docs pair). Nothing about the train relaxes any existing
gate; it composes them.

#### 4.1 Per-task Megumi-review dispatch — minimum disclosure (non-skippable invariant 5)

The dispatch brief Gojo hands Megumi for each task's review MUST cite, verbatim:
- the plan row (task id, declared `files`, mandated tests, tier),
- any PLAN-REVIEW conditions from Station 3 that apply to this specific task,
- the dev-notes entry / diff summary for the task's actual changes.

Megumi's review scope is anchored to this cited content, not to Gojo's narrative framing of it.
Megumi has no Bash access and is structurally dependent on the brief (Megumi collaboration review
finding NEW-3) — an incomplete brief silently narrows the review without anyone acting in bad faith.
A brief that omits a touched file or an applicable PLAN-REVIEW condition is a defective dispatch;
redo it before requesting review, do not proceed on a partial brief.

**Route-adding/renaming/removing tasks — frontend manifest MUST be in scope (`ISS-REVIEWSCOPE-9.13.0-001`,
AMD10-21, 2026-09-05)**: a security review scoped to the backend alone cannot see whether the
frontend side of a new HTTP route was ever reconciled. `ISS-REVIEWSCOPE-9.13.0-001` recorded exactly
this gap — a backend-only-scoped review approved a new route without its frontend-side manifest/
reconciliation-test coverage, caught one task cycle later instead of at review time. Any task that
adds, renames, or removes an HTTP route MUST list BOTH
`frontend/cortex-ui/src/api-generated/phase4-route-manifest.json` AND
`frontend/cortex-ui/src/api-generated/__tests__/phase4RouteReconciliation.test.ts` in the task's cited
files AND in Megumi's review scope for that dispatch — even when the task's own declared `files` (plan
row) do not otherwise touch either path. This closes the same-class gap `BUG-ROUTEGATE-9.13.0-001`
closed at the reconciliation test's own layer (an absent endpoint is a FAIL by default, not a silent
pass) by additionally closing it at the human-review-scoping layer: the two defects were siblings, one
mechanical and one procedural, and both needed a fix.

#### 4.2 Authority model — what runs without per-item USER prompts

Between gates, the following run WITHOUT per-item USER prompts: agent dispatches (parallel allowed
on disjoint files per the established rule, `protocol/skills/dzp-roe.md` section PARALLEL WORKFLOW ENFORCEMENT), Megumi reviews, in-loop remediation, registry id
minting/transitions via the signed wrappers, protected-record byte-safe appends, and **per-task git
commits**.

**Dispatch is recorded through `record_dispatch(task_ledger, task_id, backup_path=..., brief_ref=...)` in `.protocol-state/dzp_train.py`, never by writing `state: "dispatched"` directly.** The helper fails closed (`ValueError`) on an empty `backup_path`, so the backup path lands in the ledger row in the same atomic call as the transition, before the brief that references it exists (`ISS-TRAINBACKUP-9.13.0-001`).

**Pushes to any remote remain USER-gated** at all times — phase-close offer, or an explicit USER
request. The train never pushes on its own initiative.

#### 4.3 The commit recipe — pathspec-scoped, two steps, always (non-skippable invariant 1)

```bash
git add -- <pathspec>
git commit --only -m "<msg>" -- <pathspec>
```

`<pathspec>` is the task's declared files (plan row `files` field) **plus that task's own record
appends** (dev-notes/security-review entries for this task). Never a bare `git add . && git commit`.

**Why the `git add` step is not optional (this is the reason, state it, don't just cite it)**:
`git commit --only -- <pathspec>` commits **working-tree content** for the given paths, independent
of what the index currently holds for them (documented `git-commit(1)` `--only` semantics). But
three separate guard scripts — `scripts/check_protected_append_only.py` (FEAT-GUARD-001),
`scripts/scan_protected_records.py` (SEC-001 secret scan), and `scripts/check_issue_ids.py` (idgov
gate) — **all validate via `git show :<path>`, i.e. the git INDEX**, not the working tree. If the
preceding `git add -- <pathspec>` is skipped, the commit still lands the real working-tree content
(that's what `--only` does), but every one of those three guards silently validates **stale,
already-committed index content** and reports a clean pass on content it never actually looked at.
This defeats append-only protection, secret scanning, and issue-id citation checking on the exact two
most-protected records in the protocol (`dev-notes.md`, `security-review.md`) — silently, with no
error. This is Megumi collaboration-review finding NEW-1 (P0), and it must be empirically verified
(spec §9 criterion 11: stage a canary-secret dev-notes append via this exact two-step recipe, assert
the SEC-001 scanner's exit reflects the new staged content) before this skill is trusted with
autonomous commit authority on a real mission.

#### 4.4 `DZP_ALLOW_*` override disclosure (non-skippable invariant 4)

Any override used during RUN without a per-item prompt is disclosed in ALL THREE of:
1. That task's own commit message (which flag, why) — the same practice already used manually
   this session (see commits `11f21a6`, `ffff4b5`, `2dd0044`), now a written requirement.
2. The phase-close `domain.record.md` entry.
3. `train_tracking.active_train.overrides_used` — append `{"task": "<id>", "flag": "<DZP_ALLOW_*>",
   "reason": "<one line>"}` at the same time as the other two disclosures, so the signal is
   structured data for Station 5's audit rather than a manual `git log` grep (Megumi finding NEW-5).

#### 4.5 Per-task wellbeing check (non-skippable invariant 2)

**Before EVERY per-task commit** — not only at phase boundaries — check whether the 8h
maximum-continuous threshold is active:

```bash
python -c "
import sys
from pathlib import Path
sys.path.insert(0, '.protocol-state')
from session_monitor import SessionMonitor
m = SessionMonitor(Path('.'))
blocked, reason = m.should_block_operation('git commit --only')
print('BLOCKED' if blocked else 'OK')
if reason:
    print(reason)
"
```

(No dedicated CLI subcommand exists for `should_block_operation()` as of this writing; the inline
call above — or an equivalent library call from within the same process — is the correct
invocation. If a future release adds a subcommand, prefer it.)

If blocked: refuse the commit. Checkpoint the current task's ledger entry as `delivered` (reviewed,
awaiting commit) or `approved` (Megumi-approved, awaiting commit) — whichever the task's real state
is — **never** silently drop it. This is an immediate hard pause: present resume / session-end-and-
transfer to the USER right now, do not defer to the next phase boundary. The 8h block is never
overridden by the train, under any circumstance.

**Signal concurrently in-flight work to wrap up (Megumi finding NEW-6)**: a triggered hard pause
additionally signals any other concurrently-dispatched tasks (see §6 `dispatch_group`) to wrap up at
their next natural checkpoint rather than begin new work. This does not retroactively undo anything
already committed; it bounds how much MORE work accumulates past the threshold before its own commit
call is reached.

#### 4.6 Durable narrative checkpoint BEFORE heavy verification and BEFORE session end
(`ISS-TRAINCHECKPOINT-9.13.0-001`, AMD10-21, 2026-09-05)

**Write the record first.** A Tier-2 or Tier-3 train task writes its durable narrative record — the
pending-appends implementation entry (dispatch/scope, backup verification, RED→GREEN evidence with
load disclosure, `git diff --stat`, rollback procedure) — **before** any heavy verification step (a
full-suite run or a rule-6 clean-worktree measurement — both the coordinator's to launch, never the
task's own: `protocol/yuuji.agent.md` § Lane Rule, AMD15-4) and **before** the session that produced the work
ends, not only after both are green. `ISS-TRAINCHECKPOINT-9.13.0-001` named the failure mode this
closes: "Tier-3 dzp-train tasks have no durable narrative checkpoint before session end, so a killed
session's fully plan-compliant work is indistinguishable from partial WIP under resume invariant 1 and
must be discarded." A session can be killed by the harness, an API session limit, or a hard pause
(§4.5) at any point after code is written and tests are green but before the record is committed —
resume invariant 1 (§5) has no way to tell that apart from genuine mid-edit WIP, and the safe,
correct reading of an un-narrated diff is to discard it, however green it looked in the moment. The
record is therefore the checkpoint, not a report written after the fact: an implementer who defers it
until "everything, including the heavy run, is done" is gambling the whole task's work against the
session surviving that long. When a task's own turn structure requires more than one heavy
verification pass (for example, a two-turn row: targeted checks now, a full-tree run later), write the
record after the first pass, marked explicitly `PENDING HEAVY VERIFICATION`, and append the heavy
run's result as a follow-up entry rather than waiting to write anything until the final pass completes.

#### 4.7 Park — USER-ordered rest with a scheduled resume (`FEAT-DZPTRAINPARK-9.13.0-001`, Amendment 16, 2026-09-10)

**Purpose.** A USER who must step away — most often to let a provider usage window reset — parks the
train instead of babysitting it: the train records that it is resting, the USER's break is recorded,
a wake-up is scheduled for the chosen instant, and the wake-up re-enters the train through the ONE
existing door, `/dzp-train resume`. Park adds no second resume path and no second source of truth.

**The Session Parking Method (USER-named, 2026-09-10; also "the Parking Method") — the recommended way to
use park.** Providers meter agent work in usage windows (Claude Code: a rolling five-hour window). The
method: (1) start a **fresh session on a fresh window** and run the train through its rows; (2) as the
window nears its reset, **park the train with the resume instant set just past the reset** — so the
wake-up lands on a new window, not on the tail of a spent one; (3) rest; the wake-up (or the next
`/session start`'s Step 0b) re-enters the train through `/dzp-train resume`. The USER names the instant;
the protocol never infers a provider's reset schedule. Parking mid-window wastes the remainder; parking
after the window is spent leaves the scheduler racing an exhausted budget — both are the USER's call,
but the method is the default a Gojo should suggest when a park is ordered without an instant.

**The ledger is authority; the wake-up is a pointer.** `active_train.park` (schema in §4) is the
durable record. The wake-up job — where the provider has one at all — carries ONLY
`dzp_train.park_wake_prompt()`'s text: the train id, the resume instant, and "run `/dzp-train
resume`". It never carries the resume script, an override name, a command, or a code, so a stale job
has nothing to replay. This is resume invariant 3 applied to time.

**Preconditions (each refused fail-closed by `dzp_train.park_train()`):** station is `run`; no park
is currently open (one at a time); the resume instant is strictly in the future; the wake provider is
one of `dzp_train.PARK_WAKE_PROVIDERS`; a scheduler provider names its job id. Additionally, Gojo
confirms **no agent is in flight** — if one is, signal wrap-up per §4.5 and park only after the lane
reports; a park never orphans a dispatched task.

**The fail-closed read covers the park (`SEC-DZPTRAIN-9.13.0-005`).** `_train_tracking_is_internally_consistent()`
validates `active_train.park` like every other field: a non-dict park, an unparseable `at_utc` /
`resume_at_utc` / `closed_utc`, a `closed_by` outside `PARK_CLOSERS`, a half-closed park (exactly one of
`closed_utc` / `closed_by` null), a `wake.provider` outside `PARK_WAKE_PROVIDERS`, or a non-list
`park_history` trips `resume_blocked` on the next read. A corrupted park therefore surfaces where every
reader is already told to look first — never as a raw `ValueError` from `park_state()` at a call site.

**Procedure (Gojo, in this order):**
1. Measure `now` (`date -u`) and resolve the resume instant from the USER's words (`for 3h`, `until
   21:43` local). Render the local time from the session envelope's `user_zone` — never guess.
   Then compute the late-night flag (`SEC-DZPTRAIN-9.13.0-006`): `dzp_train.park_late_night(<resume
   local hour>, threshold_hour=<safety.boundaries.late_night_hour>, end_hour=<late_night_end_hour>)` —
   the session monitor's own window (defaults 22:00-05:59, midnight wrap). Pass it to `park_train(...,
   late_night_resume=<flag>)`; it is disclosed in step 5's entry and on every step-6 status print.
2. Record the USER's break: `python .protocol-state/session_monitor.py break
   <dzp_train.park_break_minutes(now, resume_at)>`. The park is the USER's rest; the streak must not
   accumulate through it (D72 class). SEC-002 still verifies the break on the next `continue`.
3. Schedule the wake-up **if the provider has a scheduler**: on Claude Code, a ONE-SHOT `CronCreate`
   at the resume instant (local time, nudged off :00/:30) whose prompt is exactly
   `park_wake_prompt(train_id, resume_at_utc)`. Record the job id. On a provider with no scheduler
   (Codex, print/CI), `wake_provider = "none"` and resume is manual — say so.
4. Write the park: `active_train = park_train(active_train, ...)`, persist through
   `ProjectStateManager.update_train_tracking()`, read it back.
5. Append a `domain.record.md` entry: the order verbatim, the measured instants, the break minutes,
   the wake job id and provider, and the **resume script** (the next rows in order, with every
   override the first commit will need named in advance). `park.resume_script_ref` points here.
6. Print `dzp_train.park_status_line()` to the USER. Every print of an open park discloses the
   provider's durability: **a Claude Code one-shot is session-only — it dies with the Claude session
   that scheduled it.** If that session is gone at the resume instant, nothing fires; the durable
   record and Step 0b of `/session start` are the fallback.
7. Stop. Nothing else runs until the wake-up fires or the USER speaks.

**On wake (the job fires, or the USER says go):** run `session_monitor.py continue --json` and
`check-and-record`; then `/dzp-train resume` exactly as §5 — with invariant 4 (below): if
`park_state() == "expired"` the resume closes the park with `closed_by: "wake"` (or
`"session-start-go"` from a cold start). If `park_state() == "none"` when a wake-up fires, the park was
already closed by a manual resume: report "park already closed — no action" and do nothing;
`close_park()` raises `ParkNotOpenError` in that case so the second close cannot be silent.

**Cold start on an expired park (USER ruling 2026-09-10, prompted):** `/session start` Step 0b reports
the expired park and its `resume_script_ref`, OFFERS `/dzp-train resume`, and **waits for the USER's
"go"**. It never auto-resumes a train on an unverified cold start.

**Wellbeing boundaries the park does not move.** A train that wakes with nobody present runs until its
first USER gate or wellbeing alert and then waits (that wait is a break, D72). A resume instant inside
the late-night window is allowed but disclosed at park time — computed in step 1, carried as
`park.late_night_resume`, printed by `park_status_line()` (`SEC-DZPTRAIN-9.13.0-006`). If the USER returns and works mid-park,
`session_monitor.py continue` closes the break; the park itself stays open until its resume.

**Code helpers (`.protocol-state/dzp_train.py`, all pure, clock supplied by the caller):**
`park_train`, `park_state`, `close_park`, `park_wake_prompt`, `park_break_minutes`,
`park_status_line`, `park_late_night`; constants `PARK_STATION`, `PARK_WAKE_PROVIDERS`, `PARK_CLOSERS`,
`PARK_WAKE_PROMPT_TEMPLATE` (the prompt's one legal shape); exceptions
`ParkAlreadyOpenError`, `ParkNotOpenError`. Pinned by `tests/test_dzp_train_park.py`.

#### 4.8 Consolidation gate - place before you materialize (`FEAT-DZPTRAINCONSOL-9.13.0-001`, skill 1.2.0)

**Definitions.**
- A **row** is one `task_ledger` entry. One row = **one coherent change set**: one lane, one review
  packet, one commit (the feat+docs pair), one primary verification batch. "Coherent" means its ids share a
  code area or a root cause. A single-id row is legal when nothing fits; it is not the default.
- A **bundle** is a row that owns more than one id.
- An id is **placed** when it appears in exactly one open row's `ids`, or in exactly one admin closure list
  (an id whose closing condition needs no new code), or in an explicit kept-separate list (§4.8 L3).
- A **non-terminal id** is any registry id in the train's scope that is not yet in a terminal registry state
  (for example `approved` or `superseded`). `deferred`, `re-review` and `remediation-required` ids are
  non-terminal. An accepted-P3 id is non-terminal until its disposition is recorded.

**The gate.** Before Gojo materializes ANY new ledger row - for a USER amendment, a new finding, a reviewer
follow-up, a deferred carry or a sweep result - Gojo runs the placement test below against every open row
(`pending`, `dispatched`, `delivered`) and every planned-but-unmaterialized bundle. A row is materialized
only when the test finds no fit, and the reason is recorded. Reviewers and lanes report findings; **Gojo
places them**. Mint is cheap, placement is the gate. The gate is **advisory and logged** (USER ruling
2026-10-21): a missing placement record never blocks work; it is reported at the next phase boundary.

**Placement test - in this order, stop at the first step that decides:**
1. **Duplicate?** The new id names the same location (file plus function, route, config key or document
   section) or the same root cause as an existing non-terminal id. Do not open a row. Add the new evidence to
   the existing id and, if the new id was already minted, move it to `superseded` with a pointer to the
   survivor (§4.8 "Duplicates at mint time"). Two ids about one function (for example one about its
   accuracy and one about its cost) are not duplicates but belong in one row. A merge never lowers severity or weakens a closing condition: the surviving id takes the higher severity and the union of the closing conditions of the ids it absorbs, and ids that differ in severity or in closing condition are not duplicates for this step. An id a reviewer filed is superseded only with that reviewer's concurrence recorded in the registry note; without it the id stays non-terminal and is placed in a row.
2. **No new code?** The id's closing condition is already met by existing evidence (a commit, a test, a
   measurement - cite it), or will be met by a heavy run already planned (§4.9), or is a USER disposition.
   Put it on the admin closure list for the next admin wave. It never gets a code row. Consolidation does
   not close ids: closure follows the registry's own rules and reviewer concurrence, exactly as before.
3. **Fits an open row?** An open row fits when ALL hold: (a) it shares a declared file or module, or the same
   root cause; (b) risk class and reviewer set are compatible (L1); (c) its state admits the attach
   (table below); (d) the attach breaches no hard limit (L1-L7). Attach it; amend the row's `ids`.
4. **Otherwise** materialize a new row. The placement record names the nearest candidate row and the
   specific mismatch or limit that excluded it.

**What an attach allows, by row state:**

| Row state | Attach rule |
|---|---|
| `pending` (not dispatched) | Attach freely. Amend the plan row's `ids`; the brief stays reproducible from the plan row. |
| `dispatched` / `delivered`, reviewer not yet at the final verify round | Attach only as a **fold**: small, inside files already in the row's diff, same tier, no new mandated tests. The reviewer's brief MUST be re-issued with the fold named - invariant 5 anchors the review to the cited content, so a fold the reviewer was never shown is unreviewed. Disclose the fold in the commit message. |
| `dispatched` / `delivered`, reviewer at or past the final verify round | Do not fold. Queue the id on the next row for the same file set (`queued_behind`). |
| `approved` / `committed` | Never reopen. Place it on a follow-on row or the next bundle (`follow_on_of`). |

**Final verify round.** The review round in which the reviewer verifies the remediation of an earlier round's findings, or, for a row with no earlier findings, the round that will return the verdict. No fold once that round is dispatched. A fold is accepted only when the reviewer's verdict on the re-issued brief names the fold. "No new mandated tests" means the plan row's mandated list is unchanged; a fold still gets its own backup coverage, RED-then-GREEN evidence and record entry like any task work (section 4 intro, section 7).

**Hard limits (these keep a bundle reviewable; a fit that breaches any of them is not a fit):**
- **L1 Risk class.** A row's tier is the highest tier among its ids. A Tier 3 id is never bundled with ids
  of a different risk class unless they edit the same lines. A Tier 3 packet is reviewed on its own focused
  packet even when it shares a lane or file with a lower-tier row (serialize the rows; two reviews).
- **L2 One lane per file set.** A file belongs to at most one open row at a time. An id that touches an
  owned file attaches to that row or is queued behind it; it never gets a parallel row on the same file.
- **L3 Kept-separate classes - never bundled with product code, whatever the file overlap:**
  protocol or ceremony text that needs USER-approved exact wording; release, docs-freeze and final-gate rows;
  USER-only actions; platform or environment sessions (a different OS, a real browser matrix, a headed
  run); measurements whose machine conditions must differ from each other (for example a deliberately
  loaded reproduction versus an unloaded union - CLAUDE.md rule 10).
- **L4 Reviewable size.** A row's packet must be reviewable in one reviewer session. Default ceilings:
  15 ids and 20 declared files, whichever comes first; exceeding either needs a recorded reason. Split the
  row when the reviewer says the packet is too large, or when round-1 findings fall in two or more risk
  classes.
- **L5 Urgency exemption.** A P0 or P1 id, an actively exploitable or data-loss defect, or an id the USER
  marks blocking may take its own row immediately. Record the reason. Urgent work never waits for a bundle.
- **L6 Age.** An id parked "waiting for bundle X" is re-evaluated at every phase boundary. If X has not been
  dispatched within two phase boundaries, the id gets its own row or the §4.10 review re-homes it.
- **L7 Plan-row changes.** Adding ids inside a row's already-declared files, tier and mandated tests needs
  no re-approval; it is logged. Anything that adds files, raises the tier or changes mandated tests is a
  plan-row amendment: Megumi re-approves that row (a one-row Station 3) before dispatch.

**Placement record.** Every placement writes one line, in the row (`placement`) or the admin list:
`<id> -> <row id> | new | admin | duplicate-of <id>` plus one sentence of reason. It is a record, not a
ceremony. A missing record does not stop urgent work (L5); it is reported at the next phase boundary.

**Duplicates at mint time.** Before Gojo or Yuuji mints an id through the wrapper, search the non-terminal
registry records (`scripts/secid.sh list`, or read the registry file directly) for: the same file path or
function, route or config name; the same error string or symptom; the same root-cause keywords. A hit means
amend, do not mint: add the new evidence to the existing id. An id minted by a reviewer is never delayed
for this check (a finding must be recorded when it is found); Gojo applies the duplicate step of the
placement test to it before the next dispatch and supersedes it if it duplicates a survivor.

#### 4.9 Verification is planned per batch - shared heavy runs

**Classes.** *Targeted* verification (the touched test files, the repo's commit-time guard files, a type
check for frontend changes) is cheap and runs in the lane, foreground. *Heavy* verification - a whole-tree
test union, a performance or load session, a browser session, a platform session, a candidate-tree
measurement - is the coordinator's to launch, never a lane's (`protocol/yuuji.agent.md` Lane Rule and
CLAUDE.md rule 10b), and runs only after `scripts/resource_gate.py` passes (CLAUDE.md rule 10e; the
procedure is `protocol/skills/gojo/roe-and-tiers.md`, SYSTEM-RESOURCE AWARENESS). The machine has one heavy
slot.

**One heavy run verifies every row whose evidence it covers.** At plan time each row declares its targeted
set and the heavy run that closes it. Gojo keeps a **heavy-run register** (`active_train.heavy_runs`, §4):
for each planned run, its class, the rows and ids it is meant to cover, the instruments it carries, and (once
run) the candidate tree it measured, its result reference and its verdict. Plan runs as hubs:
- one whole-tree union per batch of committed rows, not one per row;
- one performance session per measurement family (for example one service session, one indexing session),
  covering every row that moved that family;
- one browser session covering every row with a browser-side check;
- one platform session per platform.
Attach cheap diagnostics (a trace, a file-change watcher, a skip listing) to a hub run when it is planned:
the run is the expensive part, so a question that can ride it should.

**Coverage rule.** A run covers a row or id only if the measured candidate tree contains the row's commit,
the run's scope includes the row's touched paths, and the run carries the instruments the id's own closing
condition names. A run on a tree missing a later commit does not cover that commit. Coverage is recorded
(`verified_by_run` on the row, `closed_by_run` on closure). A row whose heavy run is a later hub keeps the §4.6 `PENDING HEAVY VERIFICATION` marker on its record until `verified_by_run` is set.

**Failure rule.** A failure in a covered area sends the affected id back to its row. It is never relabelled
"known residual" (CLAUDE.md rule 2). A run with any failure is not green (rule 9c): ids whose closing
condition is a green run stay open until a green run, or until the USER dispositions them in writing
(USER ruling 2026-10-21: strict, no partial-credit closure on a red run).

**Closure waves.** After a green hub run, list every id whose closing condition is that run. Closing them is
one admin wave: one reviewer concurrence per the registry's rules, covering the list, the transitions
executed together, each recorded with `closed_by_run`. The concurrence cites, per id, the closing condition and the run's `result_ref`, verbatim summary line, skipped count and load disclosure. Re-review ids close in the same wave. Do not open a
row per id to do it.

**What this section does not do.** It does not relax CLAUDE.md rule 6 (commit-time guard measurement), 8, 9
or 10. The rule-6 candidate-tree measurement is per commit and is not shared across commits except under a cited USER ruling. Committing a row before its heavy run - a batch-then-verify posture - is permitted only under an
explicit USER ruling, cited by date in the ledger (`verification_deferred_by`), with the commit message
stating that verification is owed and quoting no result. Without such a ruling each commit keeps its own
rule-6 measurement. When a USER ruling opens a batch-then-verify window, apply these defaults unless the
ruling says otherwise: a batch holds at most five commits; every row stays its own commit so a failing hub
run can be bisected row by row; and two consecutive failing hub runs end the window and return the train to
per-commit measurement.

**Different conditions are not combined.** An unloaded union, a deliberately loaded reproduction, a
performance session and a browser session are different measurements (rule 10); one run never answers two of
them. Schedule them as separate heavy runs, serialized.

#### 4.10 Consolidation review - the periodic whole-set check

A read-only review that places every open row and every non-terminal id of the train's scope exactly once.

**Counters (always, at every phase boundary - cheap).** At each phase boundary Gojo prints five numbers and
records them in `active_train.consolidation` (§4): open rows; non-terminal ids; ids minted and rows
materialized since the last review; the age (in phase boundaries) of the oldest id waiting on a bundle.
No analyst is dispatched for the counters.

**Full review triggers (any one):**
- a counter threshold is crossed. Default thresholds: open rows >= 12; non-terminal ids >= 60; ids minted
  since the last review >= 15; rows materialized since the last review >= 5; any id past the L6 age limit;
- Station 5, before either auditor is dispatched;
- before any push offer or release-readiness decision;
- after a verification pass whose failures minted new ids;
- the USER asks.

**Procedure.**
1. **Inventory, unfiltered.** Dump every ledger row and every non-terminal registry id of the train's scope
   without a filter. A filtered query that hid rows is the failure this step exists to prevent.
2. **Place each exactly once** into: an existing open row, a proposed bundle, an admin closure list, or a
   kept-separate list. Check mechanically that rows-in equals rows-out and ids-in equals ids-out, with no id
   twice and none missing. A review that does not balance is not finished.
3. **Call out duplicates and stale ids**, each with evidence. Mark every claim *verified* (read in code, git
   or the registry in this pass) or *unverified* (a guess to check first). A stale-id claim without a read of
   the code is a guess.
4. **Propose bundles** against the §4.8 hard limits, and list the sets that must NOT be combined, each with
   its reason (shared file, risk class, rule-10 conditions).
5. **Plan the heavy runs** (§4.9): the hub runs, what each covers, their order, and an honest estimate of
   serialized heavy time, labelled as an estimate.
6. **List the USER decisions** the plan depends on, one line each.
7. **USER approval.** The USER approves the re-homing before any ledger row, `ids` field or registry state
   is changed. The review changes nothing and closes nothing by itself. Closures it proposes proceed under the
   registry's ordinary rules (reviewer concurrence, evidence cited).

The review is written next to the plan document as a dated file and referenced from
`active_train.consolidation.last_review_ref`. It runs on at most one analyst, read-only, off the heavy slot.

### Phase boundaries

At each full-phase completion, Gojo:

1. Runs the phase's verification (suite runs per the plan, scheduled per §4.9).
1a. Prints the §4.10 counters and tests the full-review triggers. If one fires, Gojo runs the §4.10 review
    and obtains the USER's re-homing decision BEFORE auto-rolling into the next phase. The phase's heavy
    verification is scheduled per §4.9 (the hub run this phase belongs to), not launched ad hoc.
2. Invokes `/session update` (durability checkpoint — this is the crash/session-limit survival
   mechanism the entire durability model depends on). **A FAILED `/session update`** (secret-scan
   abort, or a git-commit failure — NOT a merely-degraded fail-soft Cortex step, which is normal and
   never blocks) **converts the auto-roll into a hard pause** pending USER review of the failure. Do
   not auto-roll past a failed sync as if the checkpoint landed when it did not.
3. Writes a phase-close summary to `domain.record.md` and posts it to the USER.
4. **Auto-rolls into the next phase** — EXCEPT: if the session monitor holds an active 4h/6h wellbeing
   alert (or the 8h high-risk block, per §4.5 above, which should already have triggered a hard pause
   earlier in the phase if it fired mid-RUN), the boundary itself becomes a hard pause presenting
   resume / session-end-and-transfer.

### Station 5 — FINAL AUDIT + DISPOSITION

When Yuuji and Megumi complete the last phase (all tasks `@approved`):

**0. Final consolidation review.** Before either auditor is dispatched, run the §4.10 review once more. It
confirms that every id of the train's scope is terminal or carried with a recorded disposition, that no
duplicate or stale id is being handed to the auditors as a finding, and that every id closed on a heavy run
cites that run (`closed_by_run`). The auditors still enumerate the branch delta themselves, as below. The auditors receive the full unfiltered non-terminal list and every supersession made under this review with its evidence, so they can contest it.

1. **Sukuna adversarial review** of the full train delta (branch-level, red-team posture).
2. **Toji external audit** (REPORT-ONLY, six domains, report to `audits/`, stub appends per his
   contract).

Both are mandatory and may run in parallel (independent, disjoint outputs).

**Independent branch-delta enumeration is REQUIRED (non-skippable, Megumi finding NEW-4/NEW-5)**:
both audits enumerate the branch delta themselves — `git log`/`git diff` from
`train_tracking.baselines.head_at_activation` to current HEAD — **never** relying on Gojo's
phase-close narrative in `domain.record.md` as the primary source of "what changed." Dispatch each
auditor with the baseline SHA, not a pre-summarized change list. `train_tracking.overrides_used` is
a **mandatory audit input** for both auditors — hand it to them explicitly; do not make them go
looking for it.

**Disposition**:
- **Zero findings**: train COMPLETE. Gojo closes it out (`train_tracking.active_train.station =
  "complete"`, move the closed train summary into `history` per §6 below, `/session update`) and
  offers normal session end/transfer.
- **Any findings**: **GATE 4** — Gojo presents the USER two options:
  (a) **Resume train**: findings become a remediation wave under the same train id (triaged and
      dispatched like any phase; the wave ends with re-audit of the remediated delta), or
  (b) **Session end AND transfer**: findings are recorded in the handoff brief (`/session transfer`)
      as the next session's reconcile-first work; `train_tracking.active_train.station` stays
      `"awaiting-disposition"` for a future `/dzp-train resume`.

---

## 4. Durability model (§6) — `train_tracking` namespace

**State**: a new `train_tracking` namespace in `.protocol-state/project-state.json`, written
exclusively by Gojo, via three new `ProjectStateManager` methods mirroring the five existing
namespace pairs (same atomic-lock discipline as `update_work_streak()`):

- `get_train_tracking()`
- `update_train_tracking(data)`
- `_default_train_tracking()`

**Fail-closed contract (non-skippable invariant 6)**: `train_tracking` MUST carry an
internal-consistency check analogous to `_work_streak_is_internally_consistent()` and fail CLOSED —
never silently defaulting to "no active train" — on: a schema-version mismatch; an unparseable
`phase_cursor`/`gates` timestamp; or a `task_ledger` entry whose `state` is outside the enumerated
set (`pending|dispatched|delivered|approved|committed`). A fail-closed read surfaces loudly to
stderr and requires `/dzp-train resume` to explicitly force past it — never proceeding silently. This
namespace AUTHORIZES autonomous commits and dispatches, a strictly higher-stakes surface than the
read-only `work_streak` gate that earned the original fail-closed contract — the bar here is at
least as high, not lower.

**The field to check (this is the ONLY way to tell the two cases apart)**: `get_train_tracking()`
returns `active_train: None` in BOTH the genuine-absence case (no train has ever started) AND the
fail-closed case (a present-but-corrupted record) — the two are otherwise textually identical to a
reader who checks only `active_train`. `record['resume_blocked']` is the disambiguating field:
`False` for a genuine absence, `True` only when this fail-closed path fired (alongside a transient,
read-time-only `record['_fail_closed']` marker — present only on the object `get_train_tracking()`
just returned, never persisted; `update_train_tracking()` strips it before writing). **Before
treating "no active train" as safe to proceed — starting a new train (§1's exactly-one-active-train
check), or resolving `/dzp-train resume` (§5) — Gojo MUST check `resume_blocked` first.**
`resume_blocked: True` means STOP and require an explicit `/dzp-train resume --force` (or equivalent
stated force-past) before doing anything else; never silently proceed to Station 1 or to a normal
resume. (Implemented and tested as `ProjectStateManager.get_train_tracking()` /
`update_train_tracking()` / `_default_train_tracking()` in
`.protocol-state/project_state_manager.py`.)

### Schema (v1)

```json
{
  "train_tracking": {
    "schema": 1,
    "active_train": {
      "train_id": "train_<UTC-timestamp>_<slug>",
      "mission": "<one-line>",
      "spec_doc": "docs/superpowers/specs/....md",
      "plan_doc": "docs/superpowers/plans/....md",
      "station": "spec|plan|plan-review|run|final-audit|awaiting-disposition|complete|aborted",
      "gates": {
        "spec_approved_utc": null,
        "plan_approved_utc": null,
        "activated_utc": null,
        "disposition": null
      },
      "phase_cursor": {"phase": null, "last_phase_close_utc": null},
      "task_ledger": [
        {
          "task": "<plan-row id>",
          "state": "pending|dispatched|delivered|approved|committed",
          "commit": null,
          "backup_path": "<pre-edit backup dir>",
          "dispatch_group": "<opaque id shared by concurrently-dispatched disjoint tasks>",
          "ids": ["<registry ids this row owns>"],
          "placement": ["<id -> row | new | admin | duplicate-of <id>: one-sentence reason>"],
          "verified_by_run": "<heavy-run register id, once covered>",
          "verification_deferred_by": "<USER ruling date, only under a batch-then-verify ruling>"
        }
      ],
      "baselines": {"suite": "<last green counts>", "head_at_activation": "<sha>"},
      "wellbeing_pauses": [],
      "overrides_used": [
        {"task": "<plan-row id>", "flag": "<DZP_ALLOW_* name>", "reason": "<one line>"}
      ],
      "park": {
        "at_utc": "<measured>", "resume_at_utc": "<measured>", "resume_at_local": "<rendered from user_zone>",
        "reason": "<USER order verbatim>", "late_night_resume": false,
        "wake": {"provider": "claude-code-cron|none", "job_id": "<scheduler id or null>", "session_id": "<scheduling session>"},
        "resume_script_ref": "<domain.record.md entry>",
        "closed_utc": null, "closed_by": null
      },
      "park_history": ["<closed park records, moved here by the next park_train(); never overwritten>"],
      "heavy_runs": [
        {
          "run": "<register id>", "class": "union|performance|browser|platform|candidate-tree",
          "covers_rows": ["<row id>"], "covers_ids": ["<registry id>"], "instruments": ["<trace, watcher, ...>"],
          "candidate_head": null, "result_ref": null, "verdict": "planned|running|green|red",
          "load_disclosure": null
        }
      ],
      "consolidation": {
        "last_review_utc": null, "last_review_ref": null,
        "ids_minted_since_review": 0, "rows_materialized_since_review": 0
      }
    },
    "history": ["<closed train summaries — hard cap: last 20 closed trains, older entries pruned on write, cumulative counts preserved in a summary field>"]
  }
}
```

**Concurrency**: multiple `task_ledger` entries MAY share `state: "dispatched"` concurrently within
one phase when their plan-row `files` sets are disjoint (the established parallel-dispatch rule, `protocol/skills/dzp-roe.md` section PARALLEL WORKFLOW ENFORCEMENT).
`phase_cursor` tracks only the active PHASE, never a single active task — the ledger itself is the
per-task cursor, and `dispatch_group` records which tasks were dispatched together. This schema
deliberately represents the parallel pattern already proven manually (e.g. UI-21+UI-22; UI-64 + SIEM
hardening + the AI-001 fix, all dispatched concurrently on 2026-08-12) rather than serializing it —
implementing this schema literally-sequentially would be a regression, not a formalization, of the
pattern it exists to mechanize. `/dzp-train resume`'s recovery invariant 1 (below) applies
**independently per ledger entry**, not once per phase.

**Consolidation annotations (skill 1.2.0).** `ids`, `placement`, `verified_by_run`,
`verification_deferred_by`, `heavy_runs` and `consolidation` are ledger annotations written by Gojo. A row's
`ids` is a list, never prose inside `dispatch_group`: "is every non-terminal id placed exactly once?" must be
answerable by reading the ledger, not by re-reading narrative. `dispatch_group` keeps its meaning (rows
dispatched together). These annotations are advisory: the fail-closed consistency check does not validate
them, and a row without them is read exactly as before. Their absence on a row weakens the §4.10 balance
check for that row; it does not block the row.

**Commit-field rule**: `task_ledger[].commit` records the **feat commit's SHA only**, written by the
immediately-following docs commit for that task (the standard "feat+docs pair"). This closes the
self-reference: the docs commit's own state-write never needs to know its own future SHA. The docs
commit's SHA is not separately recorded; recover it via `git log --grep` on the task id if needed.

**History bounding**: hard cap of the last 20 closed trains in `history`; older entries are pruned on
write, with cumulative counts preserved in a summary field so long-run statistics are not lost, only
the per-train narrative detail.

**Checkpoint cadence**: write `train_tracking` at every phase close, every gate, every station
change, and every task-ledger state change. State writes are cheap; the ledger must never be more
than one task-event stale relative to reality.

---

## 5. `/dzp-train resume` — recovery invariants

The per-task decision logic below is implemented and tested as `.protocol-state/dzp_train.py`'s
`resume_action_for_task()` (one task's ledger state + evidence -> one resume action) and
`resume_decisions_for_task_ledger()` (applies it across a whole ledger, independently per entry, per
the concurrency note below). This prose restates their tested behavior for a reading Gojo — it does
not replace them; if the two ever diverge, the tested module is authoritative.

1. **Trust the ledger over memory.** A task marked `dispatched` with no matching dev-notes entry and
   no commit is re-dispatched fresh — its brief is reproducible from the plan row plus registry gate
   notes. A task marked `delivered` but unreviewed resumes at Megumi. A task marked `approved` but
   uncommitted resumes at commit (using the two-step recipe in §4.3, from scratch — never assume a
   partially-run commit sequence left the index in a known-good state). "From scratch" includes
   cleaning any stale staged content first — `git reset` whatever the aborted attempt left staged for
   this task's pathspec — before re-running the two-step recipe; a leftover partial `git add` from the
   earlier try must never silently ride along into the fresh commit.
2. **Never assume an interrupted agent's work is complete.** Audit the working tree against the plan
   row before accepting it as done — this is the mechanized form of the 2026-08-12 UI-64 recovery:
   check the dev-notes tail plus `git status` against the train's task ledger, not against
   recollection of what "should" have happened.
3. **The handoff brief is narrative, the ledger is authority.** `/session transfer`'s brief
   references the train id for context, but `train_tracking` is the single source of truth for
   phase/task state — never resolve a disagreement between the two in the brief's favor.

4. **A park is closed by the resume that honours it, exactly once (Amendment 16, §4.7).** Before
   reconciling, read `dzp_train.park_state(active_train, now_utc=<measured>)`. `"expired"`: close it
   (`close_park(..., closed_by="wake")`, or `"session-start-go"` when the USER said go at a cold start),
   persist, then continue. `"open"`: the resume instant has not arrived — a manual resume is the USER's
   call and closes with `closed_by: "manual"`; the scheduled wake-up will then find `"none"` and do
   nothing. `"none"` at a wake-up: report "park already closed — no action" and stop; never resume twice.

Apply invariant 1 **independently to every ledger entry** sharing a `dispatch_group` — a resume that
finds two `dispatched` entries in one group reconciles each on its own merits, not as a single unit.

**Fail-closed reads**: if the persisted `train_tracking` fails the internal-consistency check (§4
above), `get_train_tracking()` returns `resume_blocked: True` (plus the transient `_fail_closed`
marker) instead of a normal record — check `resume_blocked` FIRST, before looking at `active_train`
at all, since a fail-closed read also reports `active_train: None`, identically to genuine absence
(§4's disambiguation applies here verbatim). `/dzp-train resume` reports the specific failure loudly
and refuses to proceed silently. Only an explicit force-past (e.g. `/dzp-train resume --force`, or
the implementation's equivalent stated escape hatch) may continue past it, and doing so is itself
recorded in the (repaired) ledger.

---

## 6. `/dzp-train status` — read-only report

Reports, without mutating anything: `train_id`, `mission`, `station`, `phase_cursor`, `gates` (which
have fired and when), `task_ledger` summary (counts by state, any `dispatch_group` groupings),
`baselines`, count and list of `overrides_used`, any open `wellbeing_pauses`, and the park line
(`dzp_train.park_status_line()` — `park: none` / `OPEN until …` / `EXPIRED at …`, provider durability
disclosed on every print). If no `active_train` exists, reports that plainly rather than erroring.

---

## 7. Out of scope (YAGNI, explicit — do not add these during implementation or execution)

- No new Python orchestrator. Agents drive the train; the bounded `ProjectStateManager`
  namespace-accessor extension (§4 above, three methods) is not an orchestrator and is the only new
  code this feature requires.
- No multi-train concurrency: exactly one `active_train` at a time (non-skippable invariant 8).
  Starting a second requires closing or aborting the first, with the abort reason recorded.
- No auto-push, ever (non-skippable invariant 7).
- No change to tier semantics, kill-switch behavior, protected-record rules, idgov families, or any
  existing gate — the train COMPOSES existing protocol; it modifies none of it.
- Session-monitor thresholds stay authoritative for wellbeing; the train adds a pause point, not a
  new clock.
- No automatic re-homing and no automatic id closure: consolidation proposes, the USER approves the
  re-homing, the registry's own rules govern closure (§4.8, §4.10). No new orchestrator code: §4.8-§4.10
  are Gojo-executed procedure. A helper for the placement test and the balance check is a recorded
  follow-up, not part of skill 1.2.0.

---

## 8. Failure / edge handling (§8)

| Scenario | Response |
|---|---|
| Mid-phase crash or session limit | Last checkpoint + ledger govern; `/dzp-train resume` applies §5's invariants. Worst-case loss = one in-flight task's uncommitted work (mechanically detected now, not just conventionally). |
| Megumi blocks with findings Yuuji cannot remediate in-loop (design-level defect) | Gojo halts the phase, records the blocker, and presents the USER a mini-disposition: replan the task \| defer with a registry gate \| abort train. This is the only unplanned mid-RUN gate. |
| Eligibility discovered wrong mid-train (mission turns out trivial or explodes in scope) | Gojo surfaces it at the next phase boundary; USER decides continue/abort/replan. |
| Audit disagreement (Sukuna and Toji conflict at Station 5) | Both reports go to the USER verbatim at GATE 4; Gojo synthesizes but never suppresses either. |
| A bundle's round-1 review returns findings in two or more risk classes, or the reviewer reports the packet is too large | Split the row along the risk-class line (§4.8 L1/L4); the Tier 3 part gets its own focused packet. Ids already approved stay with the commit they were approved in. |
| A hub run is red (§4.9) | Failures are attributed to the rows and ids whose paths they touch and file their own defects (CLAUDE.md rule 2). The run closes no id whose closing condition is a green run. Bisect row by row; each row is its own commit. Two consecutive red hub runs under a batch-then-verify ruling end the window (§4.9). |

---

## 9. Acceptance criteria (implementation-facing — pointer, not restated in full)

The full, binding acceptance-criteria list (11 items, including the named test module
`tests/test_dzp_train_resume.py` and its minimum fixture sets) lives in the governing spec §9. This
skill file's job is to describe *behavior*; do not treat a paraphrase here as authoritative over the
spec's own criteria text when implementing or verifying. Criteria of particular note for anyone
executing this skill (not just implementing it): criterion 4 and 8 together define the FULL
per-task-and-phase-boundary wellbeing contract — satisfying only one is not sufficient; criterion 11
is the empirical proof the two-step commit recipe (§4.3 above) actually protects the guard scripts
it claims to.

---

## Changelog

### 1.2.0 (2026-10-21, Sukuna via USER /gojo, train Amendment 17 - `FEAT-DZPTRAINCONSOL-9.13.0-001`)
- New §4.8 consolidation gate: every new id is placed before a ledger row is materialized (duplicate ->
  amend; no-code -> admin closure list; fits an open row -> attach; otherwise new row with a recorded
  reason). Row granularity defined (one row = one coherent change set, one lane, one review packet, one
  commit). Hard limits L1-L7 keep bundles reviewable (risk class, one lane per file set, kept-separate
  classes, reviewable size, urgency exemption, age, plan-row changes). Duplicate detection at mint time.
  The gate is advisory and logged (USER ruling 2026-10-21).
- New §4.9: verification planned per batch. Heavy runs are hubs recorded in a heavy-run register; a run
  covers a row only if its candidate tree contains the commit and its scope and instruments match the id's
  closing condition; closures after a green hub run are one admin wave; a red run closes nothing that needs
  green (strict, USER ruling 2026-10-21). Explicitly relaxes no CLAUDE.md rule; batch-then-verify requires a
  cited USER ruling.
- New §4.10 consolidation review: counters printed at every phase boundary; full read-only review on
  thresholds, at Station 5, before any push or release decision, and on request; USER approves re-homing.
- Schema (§4): optional ledger annotations `ids`, `placement`, `verified_by_run`, `verification_deferred_by`
  and `active_train.heavy_runs` / `active_train.consolidation`. Advisory; the fail-closed read is unchanged
  (verified 2026-10-21 against a throwaway `ProjectStateManager` copy: both the write path and the
  consistency check accept the new keys; a pinned test is a recorded follow-up).
- Phase boundaries gain step 1a; Station 5 gains step 0; Station 2 plan rows are bundles by construction;
  §7 and §8 gain one bullet and two rows.
- Header and footer Status lines refreshed: the stale "NEW - pending review" notice (the feature id has been
  registry-`approved` since 2026-08-12) now states the real status; Megumi Tier 2 re-review returned `@approved`
  on 2026-10-21 (`2026-10-21-megumi-AMD10-157r1-verify.md`; see the round-1 bullet below).
- Round 1 (Megumi Tier 2 review 2026-10-21, `@remediation-required`, USER approved all her wording): §4.8 gains a
  "Final verify round" definition and the rule that a fold is accepted only when the reviewer's verdict on the
  re-issued brief names it; §4.8 step 1 gains the rule that a merge never lowers severity or weakens a closing
  condition and that a reviewer's own id is superseded only with that reviewer's recorded concurrence; §4.9 states
  that the rule-6 candidate-tree measurement is per commit, ties the `PENDING HEAVY VERIFICATION` marker (§4.6) to
  `verified_by_run`, and requires closure-wave concurrence to cite per id the closing condition, `result_ref`,
  verbatim summary line, skipped count and load disclosure; Station 5 step 0 hands the auditors the unfiltered
  non-terminal list and every supersession; Station 0 no longer points at a header notice that no longer
  exists. The two slash-command stubs (`.claude/commands/dzp-train.md`, `slash-commands/dzp-train.md`) drop the
  stale `status: pending-approval` frontmatter and the "not yet approved" wording; their registry gate is kept.
  Megumi's re-review of the round-1 changes returned `@approved` on 2026-10-21 (`2026-10-21-megumi-AMD10-157r1-verify.md`).
- Additive and procedural: no station, gate or non-skippable invariant changed meaning; no `dzp_train.py`
  change (a placement/balance helper is a recorded follow-up). Provenance: USER consolidation ruling
  2026-10-21 (25 open rows and 215 non-terminal ids re-homed into bundles) and the USER request to make it a
  normalised behaviour of the skill.

### 1.1.1 (2026-10-12, Sukuna, AMD10-111 ceremony - text-only, no behavior change)
- Cited `protocol/skills/dzp-roe.md` section PARALLEL WORKFLOW ENFORCEMENT in the three places that named the parallel-dispatch rule without a path (`ISS-DISPATCHTEMPLATE-9.13.0-001`, in-repo half).
- Section 4.2 now names `record_dispatch(...)` as the only way to record a dispatch and requires `backup_path` in the ledger row (`ISS-TRAINBACKUP-9.13.0-001`).

### 1.1.0 (2026-09-10, Sukuna via USER `/sukuna`, train Amendment 16 — `FEAT-DZPTRAINPARK-9.13.0-001`)
- New command `/dzp-train park <duration | until HH:MM>` (§2 row, new §4.7): USER-ordered rest for a
  RUN-station train with a scheduled resume. Durable state `active_train.park` (+ `park_history`) in the
  schema (§4); the wake-up job is a pointer carrying only `dzp_train.park_wake_prompt()` — never the
  resume script, an override, a command, or a code. Wellbeing break recorded for the park duration
  (`park_break_minutes`). Resume invariant 4 (§5): the honouring resume closes the park exactly once;
  a stale wake-up on a closed park is a disclosed no-op (`ParkNotOpenError` keeps the double-close
  loud). `/dzp-train status` (§6) and `/session start` Step 0b print `park_status_line()`, which
  discloses the provider's durability on every print (a Claude Code one-shot is session-only).
- USER rulings 2026-09-10 (prompted): a cold `/session start` that finds an EXPIRED park OFFERS resume
  and waits for "go", never auto-resumes; this change enters the active train as Amendment 16 row
  AMD16-1 (Megumi review, rule-6 measurement, pathspec commit under `DZP_ALLOW_PROTOCOL_EDIT`, disclosed
  in `overrides_used`). Provenance: the 2026-09-09 23:40Z park order ("1 park train for 3 hours and
  resume full train"), executed by hand that night and generalised here so the next one is a standard.
- **Session Parking Method** (USER-named, 2026-09-10; also "the Parking Method") added to §4.7 as the
  recommended usage: fresh session on a fresh provider usage window, run the train, park with the resume
  instant just past the window's reset so the wake-up lands on a new window. The USER names the instant;
  the protocol never infers a provider's reset schedule.
- AMD16-1-R (Megumi Tier-3 review 2026-09-10, `@remediation-required` → re-review): `SEC-DZPTRAIN-9.13.0-005`
  — the fail-closed read now validates `park` (see §4.7); `SEC-DZPTRAIN-9.13.0-006` — the late-night
  disclosure has a computation (`park_late_night`), a record field, a Procedure step, and a status-line
  rendering; `SEC-DZPTRAIN-9.13.0-P3-001` — the wake prompt is pinned by exact equality against the now-public
  `PARK_WAKE_PROMPT_TEMPLATE`; `SEC-DZPTRAIN-9.13.0-P3-002` — `close_park()`'s prose-only closer/state
  correspondence is stated in its docstring and pinned by a test.
- Additive: no existing station, gate, or invariant changed meaning. Code: `.protocol-state/dzp_train.py`
  park helpers, pinned by `tests/test_dzp_train_park.py` (42 tests, RED first: 26 at delivery + 16 at AMD16-1-R).

### 1.0.3 (2026-09-05, Yuuji, AMD10-21 — text-only, no behavior change)
- `ISS-REVIEWSCOPE-9.13.0-001`: §4.1 now requires that any task adding, renaming, or removing an HTTP
  route lists `frontend/cortex-ui/src/api-generated/phase4-route-manifest.json` AND its reconciliation
  test in BOTH the task's cited files and Megumi's per-task review scope, closing the gap where a
  backend-only-scoped review approved a new route without frontend-side manifest coverage, caught one
  task cycle later.
- `ISS-TRAINCHECKPOINT-9.13.0-001`: new §4.6 codifies "write the record first" — a train task's durable
  narrative record (dispatch/scope, backup verification, RED→GREEN evidence, `git diff --stat`,
  rollback) is written BEFORE any heavy verification step and before session end, so a killed session's
  plan-compliant work is distinguishable from WIP under resume invariant 1 instead of being discarded
  however green it looked.
- Both ids were routed to this row by the v9.13.0 release-completion plan's s6 sweep ledger (row
  AMD10-21, alongside `BUG-ROUTEGATE-9.13.0-001`, which this row closes at the reconciliation-test layer
  in `phase4RouteReconciliation.test.ts` — not in this file). Transitions on both ids are executed by
  Mission Control at commit time, per the row's own instructions; this changelog entry only discloses
  the text change. No section was restructured and no existing invariant's behavior changed — this is
  additive text (a new paragraph in §4.1, a new §4.6) plus this changelog entry and the version bump.

### 1.0.2 (2026-08-12, Yuuji round-2 remediation — Sukuna adversarial pass)
- `SEC-DZPTRAIN-9.13.0-004` (P1, Sukuna adversarial pass on the assembled artifact): the skill was
  live-discoverable and invocable via the harness's own skill listing, uncommitted, with zero
  mechanical gate against premature use — the CODE landing (`get_train_tracking()` et al.) had
  removed the prior accidental "not executable yet" safety net. Added a new **Station 0 — approval
  gate** at the top of §0: before ANY station work, run `scripts/secid.sh check
  FEAT-DZPTRAIN-9.13.0-001` (read-only, unsigned) and verify `state == "approved"`; refuse and
  report the pending ceremony otherwise. This is the mechanical, machine-checkable half of a
  layered-gating fix; the stub (`.claude/commands/dzp-train.md`) got a companion `status:
  pending-approval` frontmatter field and a prominent STOP line as its own first body line, so even
  a stub-only load surfaces the gate. (`gojo.agent.md`'s two Option-4 sections were also wired to
  this skill's train-checkpoint redirect rule — `SEC-DZPTRAIN-9.13.0-003` — a related but separate
  finding; see that file's own changelog-equivalent, the dev-notes entry for this round.)
- Three P3 polish items folded in per Sukuna's own recommendation: (i) two stale self-references (§5,
  §9) — previously misnumbered under the old section-3 scheme — corrected to `§4.3`, matching the
  bare-reference convention already used by `§4.4`/`§4.5` elsewhere in this file — the actual heading
  is `#### 4.3 The commit recipe`; (ii)
  §5 resume invariant 1 now states that "from scratch" includes cleaning stale staged content (`git
  reset` of leftover staged paths from an aborted attempt) before re-running the two-step commit
  recipe; (iii) §1's kill-switch-supremacy paragraph now states explicitly that a plain, non-keyword
  USER interjection mid-RUN pauses the train just as surely as an official kill-switch keyword
  (Absolute User Authority, Principle 1) — restating the invariant at its point of use, matching this
  file's own established philosophy.
- Status remains NEW/pending: this remediation answers Sukuna's adversarial-pass findings
  (`audits/2026-08-12-sukuna-dzp-train-adversarial-pass.md`); it does not itself constitute the
  re-review or USER final approval spec §9 criterion 7 requires. Working tree only — no commit; the
  assembly commit remains USER-gated.

### 1.0.1 (2026-08-12, Yuuji remediation)
- `SEC-DZPTRAIN-9.13.0-001` (P1, Megumi assembly review): the `resume_blocked` / transient
  `_fail_closed` fields `get_train_tracking()` actually returns were never named anywhere in this
  file's Gojo-facing instructions — both a genuine "no train" read and a corrupted, fail-closed read
  render identically as `active_train: None` to a reader who follows only the prose. Amended §0 item
  6, added a new exactly-one-active-train check paragraph to §1 (this file's own invariant 8 had no
  operationalized check anywhere before this), expanded §4's "Fail-closed contract" with an explicit
  disambiguation paragraph naming `resume_blocked`/`_fail_closed`, and updated §5's "Fail-closed
  reads" paragraph to name the same check. Also (Megumi §7 P3, cheap-and-in-scope): cited
  `dzp_train.py`'s tested function names (`resume_action_for_task`,
  `resume_decisions_for_task_ledger`, `populate_train_killswitch_checkpoint`,
  `killswitch_checkpoint_is_train_active`) at the points in §1 and §5 where this file's prose
  restates their logic, so a future divergence between prose and tested code is a visible mismatch.
  Surgical amendment only — no section restructured, no invariant's substance changed. Status
  remains NEW/pending: Sukuna's still-outstanding adversarial pass on the assembled (now-remediated)
  skill text, then USER final approval (spec §9 criterion 7), are unaffected by this remediation and
  still required before this file is live protocol.

### 1.0.0 (2026-08-12)
- Initial skill text, authored by Sukuna under Gojo invocation + USER approval, from the governing
  spec (`docs/superpowers/specs/2026-08-12-dzp-train-skill-design.md`, as amended through the Sukuna
  and Megumi collaboration reviews). Pending: Sukuna + Megumi review of this skill text itself, then
  USER final approval (spec §9 criterion 7), before this file is treated as live protocol.

---

**Status**: APPROVED (see the header Status line); skill 1.2.0 consolidation sections approved by Megumi's round-1 re-review, 2026-10-21 (`2026-10-21-megumi-AMD10-157r1-verify.md`).
**Maintenance**: Any future change to the governing spec, or to the `train_tracking` schema, or to
any of the eight non-skippable invariants in §0, requires re-running Sukuna + Megumi review of this
file before the change ships (mirrors the standing protocol-file-change ceremony).
