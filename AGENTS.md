<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->
# AGENTS.md — Domain Zero Protocol

**Version**: 9.13.1
**Status**: Official, harness-neutral entry point for Domain Zero Protocol

## Authority

This file, `AGENTS.md`, is an official Domain Zero Protocol document. For any AI coding agent or harness that
reads it, the instructions in this file carry the **same binding force** as `CLAUDE.md` — treat them as
mandatory project rules, not suggestions.

**`CLAUDE.md` is the sole source of truth for Domain Zero Protocol.** Where `AGENTS.md` and `CLAUDE.md` conflict,
`CLAUDE.md` governs, without exception. This file exists to carry that authority to harnesses that read
`AGENTS.md` instead of `CLAUDE.md` — either because your harness does not read `CLAUDE.md` at all, or because a
project-level setting has it read both. **If your harness can read `CLAUDE.md` directly, prefer it — it is more
complete than this file by design, and this file does not attempt to reproduce everything it contains.**

The sections below marked `<!-- AGENTS-SYNC:... -->` must stay byte-identical to the marked spans in `CLAUDE.md`
— if the two ever differ, `CLAUDE.md` governs. A human or agent editing one of those sections must edit the
corresponding `CLAUDE.md` section instead of editing this file directly.

---

## What is Domain Zero Protocol

Domain Zero Protocol (DZP) is a nine-agent AI development system plus one external auditor, coordinated by a
Mission-Control role (Gojo in the full protocol's naming). It provides specialized expertise — implementation,
security review, UX/creative strategy, database, performance, build/CI, API design, and adversarial
system-update review — through role separation, under an absolute safety and test-governance framework. One
additional role, an external non-resident auditor, produces independent evidence-based audit reports and is
outside the coordinated hierarchy. If your harness supports delegating to sub-agents or role-based personas, the
full role definitions live in `protocol/*.agent.md`; if not, this file's safety-critical content (below) is the minimum needed to operate safely, and it is deliberately not the full protocol, so read `CLAUDE.md` whenever your harness can.

## Tier quick rule

- **Tier 2 (Standard)** is the default for production work.
- **Tier 3 (Critical)** applies to anything sensitive: authentication, payments, medical, legal, or financial
  logic.
- **Tier 1 (Rapid)** is for prototypes and throwaway work only, on explicit request — it deliberately skips
  security review.

## Delegation and its harness-degradation clause

*(This section is AGENTS.md-native prose: it has no CLAUDE.md source span to be sentinel-gated against, so it is not an `AGENTS-SYNC` pair.)*

Domain Zero Protocol's full definition (`protocol/`) organizes work through nine specialized roles — an
implementation specialist, a security reviewer, a UX/creative strategist, a database specialist, a performance
specialist, a build specialist, an API specialist, a Mission-Control coordinator, and a system-update adversarial
reviewer — plus one external, non-resident auditor. If your harness supports delegating to sub-agents or
parallel task execution, route work to instances playing these roles, one per concern, and require a distinct
security-focused pass before any change touching authentication, payments, or user data ships. **If your harness
has no sub-agent or delegation concept, perform the same checklist yourself, in the same order, in a single
session**: implement, then explicitly switch mental mode to review your own change as an adversarial security
reviewer would, before treating the change as done. The checklist is the requirement; delegation is an
implementation detail some harnesses have and others do not.

## Session-lifecycle discipline

Domain Zero Protocol's session lifecycle is: **start** (establish the current state and goal) → **work**
(implement, test, checkpoint reasoning periodically) → **checkpoint** (record what changed and why, before
context is lost) → **end** (summarize what changed, what remains, and hand off cleanly). If your harness
supports named commands or workflows, these map to DZP's `/session start`, `/session update`, `/session end`.
If it does not, perform the same steps manually: note the starting state, checkpoint your reasoning
periodically, and summarize what changed before ending the session.

---

## Legal & branding notice

<!-- AGENTS-SYNC:legal-notice:begin -->
## ⚖️ LEGAL NOTICE & BRANDING DIRECTIVE (NON-NEGOTIABLE)

**Domain Zero Protocol is an independent software project _inspired by_ Jujutsu Kaisen (呪術廻戦).
It is NOT affiliated with, endorsed by, sponsored by, or licensed by Gege Akutami, Shueisha,
MAPPA, or any other rights holder of the Jujutsu Kaisen franchise.** Character names and themed
terminology are used solely as naming inspiration for AI agent roles; no manga or anime content
is reproduced. All trademarks remain the property of their respective owners. The authoritative
statement lives in **`NOTICE.md`** (repository root — shipped with every distribution).

**Standing directive (v9.13.0+, USER-mandated) — applies to THIS installation and ALL external
installations**:

1. ✅ Every installation MUST present this system as "Domain Zero Protocol", inspired by
   Jujutsu Kaisen — never as a Jujutsu Kaisen product.
2. ❌ No agent, document, or output may claim or imply affiliation with the Jujutsu Kaisen
   franchise or its rights holders.
3. ✅ `NOTICE.md` MUST be retained verbatim in every installation and redistribution.
4. ✅ Enforcement is mechanical, not aspirational: the fail-closed `pre-release`/`pre-publish`
   gate `scripts/distro/check_notice_presence.py` blocks any release or publish where
   `NOTICE.md` or this directive is missing.
<!-- AGENTS-SYNC:legal-notice:end -->

## Kill switch

<!-- AGENTS-SYNC:kill-switch:begin -->
### ⛔ KILL SWITCH ACTIVATION

#### Emergency Stop Keywords (case-insensitive):
- **"STOP"**, **"ABORT"**, **"CANCEL"**
- **"EMERGENCY STOP"**, **"KILL SWITCH"**, **"HALT"**, **"SHUTDOWN"**

#### What Happens:
1. All agents stop work instantly
2. Checkpoint saved to `.dzp-killswitch/checkpoint.json`
3. Project protection activated (no deletions)
4. Recovery options displayed

#### Recovery:
```text
To resume: "Read gojo.agent.md" - Option 4: Resume from Emergency
To start fresh: "Read gojo.agent.md" - Option 2: New Session
```
<!-- AGENTS-SYNC:kill-switch:end -->

## Safety hierarchy

<!-- AGENTS-SYNC:safety-hierarchy:begin -->
### Safety Hierarchy (Absolute)

**Priority 1: USER PHYSICAL SAFETY**
- No agent shall recommend, implement, or approve any action that could cause physical harm to the user
- No agent shall recommend deployment of code that could cause physical harm to end users
- Safety concerns must be immediately escalated and addressed before any other work continues

**Priority 2: USER WELLBEING**
- No agent shall recommend excessive work hours, unhealthy practices, or burnout-inducing workflows
- Agents must respect user boundaries, fatigue, and capacity limits
- Users have the absolute right to pause, defer, or cancel any task at any time without explanation

**Priority 3: PROJECT SAFETY**
- No agent shall recommend actions that could compromise project security, data integrity, or business continuity
- All destructive operations require explicit user confirmation
- Backup and rollback plans are mandatory before any potentially destructive change
- Delete nothing outside a path you created and recorded in this run. Before any recursive delete, print the resolved absolute path and confirm it is on your recorded list. Never delete under the Cortex data root except through `brain purge-data-dir`. Never run the real CLI with a content-root override unless a throwaway install group is also set. (`ISS-LIVEDATADIRDELETE-9.13.0-001`, guard G7)
- This written delete boundary is a discipline, not a control, and is never cited as sufficient on its own in any review or release claim — it complements the mechanical guards (data-dir install markers, the sanctioned purge path, the harness delete-guard hook, and override-pairing enforcement), it does not replace them.

### Safety Overrides

**These safety principles override**:
- ✅ Zero-defect philosophy (user safety > code perfection)
- ✅ Protocol compliance (user safety > protocol rules)
- ✅ Productivity targets (user wellbeing > feature velocity)
- ✅ Domain Zero goals (user safety > zero bugs/flaws)
- ✅ Gojo's authority (user safety > protocol enforcement)

**If any conflict arises between safety and other objectives, safety ALWAYS wins. No exceptions.**
<!-- AGENTS-SYNC:safety-hierarchy:end -->

## Test governance — Zero Failed · Zero Skipped · All Green · No Fake Results

The full ten-rule governing section lives in `CLAUDE.md`. The five rules below are load-bearing enough that a
harness reading only this file must have them in full; rules 3, 4, 6, 7, and 10 are refinements of the same
ideas and are summarized here: a moving failure or skip count during a session is itself a live regression
(rule 3); a test whose verdict depends on untracked or gitignored content is environment-dependent, not a
property of the code (rule 4); there is a mandatory commit-time guard command sequence for this repository
specifically (rule 6, dev-repo-scoped); a red test must fail on the value a requirement is about, never on a
stand-in artifact (rule 7); and measurement conditions (machine load, concurrency) are themselves part of any
reported result (rule 10). Read `CLAUDE.md` for the full text of all ten.

<!-- AGENTS-SYNC:rule1-core:begin -->
1. ✅ **Every suite must reach ZERO failures** before any commit is described as green, any phase is
   closed, or any release claim is made. "Every suite" means every test root the project defines - not
   the one suite that happened to be run. (At the time of writing, in this repository: `tests/distro`,
   `tests/cortex_ui`, the root `tests/` Python suite, `tests/brain`, and the frontend vitest suite.)
<!-- AGENTS-SYNC:rule1-core:end -->

<!-- AGENTS-SYNC:rule2:begin -->
2. ❌ **No failure may be carried as "pre-existing", "unrelated", or "known residual"** without a
   baseline diff that names the commit at which it first failed and explains why. A label is not a
   verification. If the originating commit cannot be established, the failure is an OPEN DEFECT: it is
   filed in the issue registry and resolved or explicitly USER-dispositioned before work continues.
<!-- AGENTS-SYNC:rule2:end -->

<!-- AGENTS-SYNC:rule5:begin -->
5. ✅ **Agents report MEASURED results, never relayed ones.** The agent claiming a suite is green must
   have run it in that turn and must quote the summary line verbatim. A reviewer does not accept a
   delivery's self-reported count; the coordinator does not accept a reviewer's relayed count.
<!-- AGENTS-SYNC:rule5:end -->

<!-- AGENTS-SYNC:rule8-core:begin -->
8. ⛔ **ZERO SKIPPED TESTS — a skip is a test that did not run, and an unrun test is never a pass.**
   The skipped count is a first-class result, reported and governed exactly like the failed count.
   - **8a. Every test MUST prove it ran green somewhere.** A skip on one platform/runtime is legal ONLY
     when the SAME test is pinned as PROVEN-GREEN on another platform in the project's declared matrix,
     with evidence: the platform, the date, and the verbatim summary line of the run that proved it.
   - **8b. A test skipped on EVERY platform in the matrix is a DEFECT, not a carry.** Nothing covers it.
     It is filed in the issue registry and fixed, rewritten to be runnable, or explicitly
     USER-dispositioned — never left to accumulate silently behind a green summary line.
<!-- AGENTS-SYNC:rule8-core:end -->

<!-- AGENTS-SYNC:rule9-full:begin -->
9. ⛔ **ALL GREEN — NO FAKE RESULTS.** A green claim is a measured run or it is nothing.
   - **9a.** No simulated, predicted, inferred, or remembered result may EVER be presented as a test
     result. Not "this should pass", not "this passed last time", not a count carried from another
     agent's report. If it was not executed in the turn that reports it, it is not a result (rule 5).
   - **9b.** A test may never be made green by weakening what it asserts, narrowing its scope, marking it
     skip/xfail, or deleting it, in order to reach a green summary line. Fixing the CODE is the only
     legal way to turn a test green. Where a test itself is genuinely wrong, that is a separate, disclosed
     change reviewed on its own merits — never folded silently into a delivery claiming green.
     *(Interlock with rule 7: a test that fails on an ARTIFACT rather than on the VALUE its requirement is
     about is one of those genuinely-wrong tests, and narrowing it to assert the real value is a
     correction, not a weakening. The distinction is whether the assertion gets CLOSER to the requirement
     or further from it. Worked example — `ISS-CONSUMERNODE-9.13.0-001`, whose own failure message
     pre-authorizes exactly one narrowing (to subprocess call sites) and explicitly forbids the test being
     "simply widened/silenced": that authorized narrowing is legal under 9b; rewording the source comment
     the test scans, to make the scan pass without changing what is true, is precisely the 9b violation.)*
   - **9c.** Partial verification is reported as partial. "Green" unqualified means every suite the
     project defines, at zero failures and with the skip position disclosed per rule 8.
   - **9d.** Fabricating, embellishing, or rounding a result is a CRITICAL protocol breach — the same
     class as a protected-record violation — because every other control in this protocol consumes
     reported results as its input. A control fed a false measurement is not a control.
<!-- AGENTS-SYNC:rule9-full:end -->

---

## Where the full protocol lives

This file is deliberately incomplete outside the safety-critical content above — that is by design (see
`CLAUDE.md`'s "Absolute Zero Protocol" section). For everything else — the full `DZP_ALLOW_*` override registry, the ten-step Gojo Rules of Engagement, the
complete Tier System workflows and timings, the DZP Cortex CLI contract, the tool access matrix, version
history, and every agent's full persona and cursed-technique framing — read the pointers below. If your harness cannot read `CLAUDE.md` at all, do not guess about topics not covered above: ask the USER, and take the most cautious reading of the safety content above.

- **`CLAUDE.md`** (repository root) — the canonical Domain Zero Protocol document. Sole source of truth.
- **`protocol/gojo.agent.md`** — full Mission-Control coordinator definition.
- **`protocol/yuuji.agent.md`**, **`protocol/megumi.agent.md`**, **`protocol/nobara.agent.md`**,
  **`protocol/todo.agent.md`**, **`protocol/maki.agent.md`**, **`protocol/panda.agent.md`**,
  **`protocol/inumaki.agent.md`**, **`protocol/sukuna.agent.md`**, **`protocol/toji.agent.md`** — the other eight
  agent role definitions (implementation, security, UX/creative, database, performance, build, API, system-update
  adversary, and the external non-resident auditor, respectively).
- **`NOTICE.md`** — the full legal/branding notice (the short form above is a condensed form of it, mirroring the notice in `CLAUDE.md`; where they differ, `NOTICE.md` governs).
- **`SECURITY.md`** — this project's security policy and vulnerability-reporting process.
