# Changelog - Domain Zero Protocol

All notable changes to the Domain Zero Protocol will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

Nothing yet.

## [Released]

## [9.13.1] - 2026-12-23

### Patch release: upgrade problems, Cortex UI and secret checks

Fixes the problems reported from the first v9.13.0 installs and upgrades. Test results are in the GitHub release
notes for `DZP-v9.13.1`, each with the commit it was measured on.

#### Installing and upgrading

- Shell files in the release zip have LF line endings, so the commit hook runs on Linux and macOS, and
  `scripts/.gitattributes` keeps them that way (`ISS-PAYLOADCRLF-9.13.1-P1-001`).
- A new install can commit. The state file it ships with failed the commit check until it was edited by hand
  (`ISS-NEWINSTALLSTATE-9.13.1-P1-001`).
- The time migration fills in a session setting that older state files lack. Without it every commit was blocked
  (`ISS-LATENIGHTMIGRATE-9.13.1-P1-001`).
- `upgrade-schema` refuses to run on a store shared through an install group until the owner confirms the group
  (`ISS-SCHEMAGROUPPEER-9.13.1-P1-001`).
- A session starts when the Cortex store is empty, and the recall at session start no longer creates a store
  (`ISS-EMPTYSTORESTART-9.13.1-P1-001`). Recall prints characters outside the Windows console code page
  (`ISS-RECALLCODEPAGE-9.13.1-P3-001`).
- The upgrade instructions no longer overwrite a project's own files, and they cover projects with their own
  `CLAUDE.md`, the time migration and old integrity baselines (`ISS-AIINSTRUPGRADE-9.13.1-P1-001`,
  `ISS-PROJECTCLAUDEMD-9.13.1-P2-001`, `ISS-MIGRATIONGUIDEGAPS-9.13.1-P3-001`, `ISS-GUIDEOLDFOLDER-9.13.1-P3-001`).
- The setup guides use one tested install block that copies the whole release and adds its ignore rules first. The hook
  steps no longer replace a project's own commit hook. The guides now say that Git keeps the domain record unless the
  project ignores it.
- `validate-protocol.py --check` names each failing file (`ISS-CHECKNAMESFILE-9.13.1-P3-001`).
- `/dzp-train` works in consumer installs. The project's own approval record decides first
  (`ISS-DZPTRAINGATE-9.13.1-P2-001`).

#### Cortex

- An install inside another git repository uses its own memory, and the update check reads its own version
  (`ISS-NESTEDINSTALLROOT-9.13.1-P2-001`).
- `brain status` shows how far a running index has got (`ISS-INDEXBLIND-9.13.1-P2-001`).

#### Cortex UI

- Two projects can have Cortex UI open at the same time, each with its own port and sign-in
  (`ISS-UIPORTSHARE-9.13.1-P1-001`, `ISS-UICOOKIESHARE-9.13.1-P2-001`).
- Start-up no longer stays on "migrating", and the health check reads the database less often
  (`ISS-MIGRATINGSTUCK-9.13.1-P1-001`, `ISS-HEALTHSLOW-9.13.1-P2-001`).
- Forget says when the store needs a format upgrade first (`ISS-FORGETSCHEMA-9.13.1-P2-001`).
- **Changed defaults:** sign-out after 2 hours without activity (was 30 minutes), a warning 30 minutes before, a final
  warning 2 minutes before, and 12 hours to sign back in on the same page (was 15 minutes). The longest session stays at
  12 hours. All are settings under `cortex_ui` in `protocol.config.yaml` (`ISS-UISESSIONTIMES-9.13.1-P2-001`).
- A refused rebuild gives the real reason when another index is running (`ISS-LEASECODEUI-9.13.0-001`).
- Changing the owner password ends every session and closes sign-ins that were waiting. The browser that made the
  change gets a new session and stays signed in; other open sign-in pages must be reloaded
  (`ISS-PWCHANGESESSIONS-9.13.1-P2-001`).
- After a restart, an open tab reconnects only to the install it was signed in to.
- Mission Control shows "Since you were last here" above System health.

#### Security and fixed checks

- Sensitive changes to log export settings now require owner confirmation.
- The commit check and Cortex indexing share one set of secret rules, which cover more cases and raise fewer false alarms
  (`ISS-SCANEXPECTED-9.13.1-P3-001`, `ISS-INGESTFALSEPOS-9.13.1-P3-001`).
- A domain record that a project commits gets the same commit checks as the other two records
  (`ISS-SCANDOMAINRECORD-9.13.1-P2-001`, `ISS-DOMAINARCHIVEGUARD-9.13.1-P3-001`).
- Record rotation checks for a git-ignored archive folder, linked files and an incomplete archive history before it
  changes anything (`ISS-ROTATEIGNOREDARCHIVE-9.13.1-P2-001`). If a rotation is interrupted, running the same command again finishes it.
  Rotation also stops, with nothing changed, when an earlier rotation is not committed yet.
  An unfinished rotation no longer blocks commits.
- The commit check blocks the commit when Git can't read the protected records, instead of treating them as absent.
- Frontend development tools updated; none of them ship (`ISS-FRONTENDDEVDEPAUDIT-9.13.0-001`).

## [9.13.0] - 2026-12-22

### Minor release — Cortex browser UI and indexing resource-pressure fixes

The release candidate includes the local browser control plane, the packaged UI bundle, and the
Cortex indexing resource-pressure work in AMD10-163. The browser interface includes owner
authentication, Mission Control, Daily Workspace, Research Studio, Knowledge Graph, and the
local SIEM dashboard. The release also includes the committed protocol and tooling updates
documented below.
Whole-codebase indexing and Collections filters are planned for later releases. This version
indexes configured sources.

The distribution resets development train state so new installs start with a fresh train history.
The packaging step refuses unreadable or invalid project state.

The engineering notes under Added, Fixed and Security below were written at the August branch
checkpoint and extended through the December final-candidate remediation. Counts, suite results and
review scope in them are labelled with the checkpoint or commit they were measured at. The section
"Release verification and disclosed carries" states what the final candidate's verification does and
does not show, and the Known Issues section was regenerated from the issue registry for the final
candidate.

#### Release verification and disclosed carries

Every figure in this section names the commit it was measured on. A figure measured on an earlier commit is
not a claim about the final commit, and results are quoted from the recorded run logs, never rounded.

**Verification position.** The whole-suite figures below were measured on `8eb55434` in section G, unless a figure
names another commit. The candidate `c266656b` differed from `8eb55434` only in `.protocol-state/dev-notes.md`,
`.protocol-state/issue-registry.jsonl`, `.protocol-state/security-review.md` and the release plan document
(`git diff --name-only 8eb55434 c266656b`), and `9df382eb` differs from `8eb55434` only in those records plus release
documents (`AI_INSTRUCTIONS.md`, `CHANGELOG.md`, `CLAUDE.md`, `README.md`, `VERSION.md`, `protocol.config.yaml` and
`protocol/SUKUNA-REPORT.md`). **The release commit is not documentation only.** The consumer-benefit audit of `9df382eb`
was BLOCKED (see "Review" below), and the fix changes files that can affect an installation: `requirements-cortex-ui.txt`,
`scripts/distro/distro.gitignore`, `.gitignore`, one comment in `scripts/distro/publish-manifest.yaml`, two new tests
(`tests/test_consumer_requirements_coverage.py` and `tests/distro/test_distro_gitignore_runtime_files.py`), and labels in
`README.md`, `protocol/skills/dzp-train.md`, `protocol/skills/SKILL_REGISTRY.md` and the two `dzp-train` command files. No
Cortex UI service, frontend or engine source file differs from `8eb55434`. The Python and frontend whole-suite figures below
are `8eb55434` measurements and do not include the two new tests.

The release-readiness gate binds the browser evidence archive to the exact commit it was measured on, so a commit's own
browser, merge and gate figures cannot appear in that commit's own text. By the owner's decision of 2026-12-17 (verbatim,
"Freeze, then re-run (Recommended)") the text is frozen first and the three-browser matrix, merge and gate are then run at
that commit. The release commit's own figures are therefore published in the GitHub release notes for `DZP-v9.13.0`, each
with the commit it was measured on, and nothing in this file is a measurement of the release commit. Every figure here
names its own commit, and a figure from an earlier commit is not a claim about a later one.

**Re-run history at the frozen text (Ubuntu WebKit unless stated).** At `172a1259`, WebKit printed `1 failed`,
`1 skipped`, `6 did not run` and `193 passed (18.7m)`. The failure is the rebuild-cadence check
`ISS-REBUILDLATECADENCE-9.13.0-001` (open; see "Known Issues / Carried Forward"), and the Windows phase of that run was
stopped because its evidence would be stale at the next commit. At `9df382eb` the unchanged test failed again on an
unloaded machine (`1 failed`, `193 passed`). A direct measurement then showed the WSL wall clock stepping by about 1.7 s in
both directions. After the Windows clock was resynchronized, a clock log showed 0 steps. The first attempt after that was
refused at the frame-rate admission check before any test ran (headed mean 16.898 ms against a limit under 16.7 ms); the
second printed `1 skipped` and `200 passed (24.9m)`, and the unchanged test passed. Windows Chromium and Firefox at
`9df382eb`: 401 expected, 1 skipped, 0 unexpected, 0 flaky. The merge exited 0 (603 collected cases matched across 3
browser projects; merged 601 expected, 2 skipped, 0 unexpected, 0 flaky; both skips are the `artifacts.spec.ts` lane skip,
covered by another project) and the readiness gate printed `RELEASE READINESS OK`. That evidence is bound to `9df382eb`,
which is not the release commit.

**Conditions before publication (stated, not claimed as met for the release commit).**

1. The serialized three-browser matrix, the merge and the readiness gate pass at the release commit, with their output
   saved and quoted in the GitHub release notes.
2. Toji's delta audit of `c266656b` concluded NO-GO, and that verdict stands; he has issued no later one. His conditions
   1 to 3 (the freeze-and-re-run path, the owner dispositions with the "4 of 4" reword, and the document guards on the final
   tree) were met at `9df382eb`, and condition 4 (Sukuna's final read-only look at the committed text) was met there as
   well, with carries. All four must be met again for the release commit. Condition 5 (the publish steps) is open: the
   staging dry run passed at `9df382eb`, the consumer-benefit audit was BLOCKED there, and no payload has been built.
3. Megumi's review of the four consumer-install fixes (`ISS-UIARGONDEP-9.13.0-001`,
   `ISS-DISTROIGNOREKEY-9.13.0-001`, `ISS-DZPTRAINCONSUMER-9.13.0-001`, `ISS-UITZDATADEP-9.13.0-001`), including her second
   round on the `tzdata` fix, is `approved`.

- **Python, whole tree. Not an all-green result.** Windows 11, `8eb55434`, a fresh process:
  `=== 15560 passed, 197 skipped, 77 warnings, 1 error in 11938.87s (3:18:58) ====`. There is **1 setup error** and it
  is disclosed, not hidden: a `WinError 1784` in pytest's shared per-user temporary root, most likely caused by a different pytest
  session running on the same machine (not proven). An isolated rerun printed `31 passed in 1.52s`. The owner accepted
  this result with that disclosure, verbatim, "Accept with disclosure". Tracked as `ISS-PYTESTTEMPROOT-9.13.0-P3-001`
  (`accepted-p3`, a run-unique temporary root for the release runner). It is not summarised as green anywhere in this release
  note. An earlier whole-tree run at `8eb55434` (`1 failed`) is void: the browser runner's `DZP_CORTEX_KEY` leaked into
  the same process, and a fresh process showed that test failing with the key and passing without it
  (`ISS-CORTEXKEYHERMETIC-9.13.0-P3-001`, `accepted-p3`). The 197 skips are accounted for under "Skip position" below.
- **Frontend.** On `8eb55434`: `Tests  9646 passed (9646)`, `npx tsc -b` exit 0, `build:size` PASS (unloaded host).
  The packaged bundle's source hash is `7bdd0a8a`.
- **Browsers, measured on `8eb55434`.** Ubuntu 24.04 under WSL, WebKit, the full release project:
  `1 skipped` and `200 passed (24.0m)`. Windows Chromium (project `cortex-ui`) and Firefox, with the display held on:
  `1 skipped` and `401 passed (40.0m)`. The merge reported "Matched all 603 collected cases across 3 browser projects."
  An earlier Windows run at the same commit printed `2 failed` (both Firefox Seal pacing cases, with both arms of the
  comparison near 31 ms per frame); the owner confirmed the monitor had gone to sleep, which throttles frame timing, and
  the run was repeated with the display held on. Disclosed carries: Ubuntu WebKit Seal pacing failed in the full runs at
  `6817dd38` and `aaccff04` (and once in an isolated rerun at `aaccff04`). At `8eb55434` it passed in **one full run**
  and in **three isolated reruns of the spec** (each `3 passed`). That is one like-for-like full-run sample, not a
  4-of-4 result, and the cause of the earlier failures is **not established** (`ISS-SEALPACINGFULLRUN-9.13.0-001`, open,
  unexplained). Windows Firefox failed the Seal driver frame cost once at `571b4db1` right after a host-gate wait; it
  passed at `8eb55434` and the cause is **not established** (`ISS-SEALFIREFOXGPUCOST-9.13.0-001`, open, unexplained). The
  owner accepted `ISS-SEALPACINGFULLRUN-9.13.0-001` as a disclosed carry to v9.13.x on 2026-12-17 (verbatim, "Close 3,
  accept 7 (Recommended)") and, after Megumi's closure check left them open, `ISS-SEALFIREFOXGPUCOST-9.13.0-001` and
  `ISS-REBUILDJOBFAILFIREFOX-9.13.0-001` the same way (verbatim, "Accept as carries"); those are dispositions of the
  carries, not fixes. At `9df382eb` the Seal preflight printed `3 passed (41.6s)`; the release commit's own Seal pacing
  result is in the GitHub release notes. The copied-state revert test (`ISS-E2ECOPIEDREVERTRACE-9.13.0-001`) was re-reviewed by Megumi and is
  `approved`. A fourth open carry, `ISS-REBUILDLATECADENCE-9.13.0-001`, was found by the `172a1259` WebKit re-run (see the
  re-run history above and "Known Issues / Carried Forward"); it has a probable cause, not a proven one.
- **Release-readiness gate.** `scripts/distro/check_cortex_ui_release_readiness.py` exited 0 on the merged archive of
  `8eb55434`. The gate defect it had at `771f1d1b` (it read only the first per-browser entry) was fixed in `5a2085fe`.
- **Clean documented install (2026-12-18, `9df382eb` plus the consumer-install fixes, before this commit).** A new Python 3.12
  environment holding only `requirements-cortex-ui.txt`, `requirements-brain.txt` and the test harness, without the optional
  `requirements-enc.txt`, ran the whole Cortex UI service suite: `43 failed, 4074 passed, 133 skipped, 1 warning in 2106.56s (0:35:06)`.
  **This is not a green result.** All 43 failing tests need the optional packages (`cryptography`, `pywin32`, `sqlcipher3`): with
  `requirements-enc.txt` added and nothing else changed, the same 43 printed `43 passed, 1 warning in 36.26s`. An interrupted
  earlier run of the same suite also hit one test-fixture setup error (`ISS-BALLASTCALIBRATION-9.13.0-P3-001`). In the same
  environment without the optional packages, and with the Cortex configuration that ships, a real browser completed owner
  enrollment, relaunch, login and reload against the real service: `3 passed (25.2s)` (Chromium, Windows). Another session was
  active on the machine during these runs.
- **Review.** The `771f1d1b` candidate was reviewed by Sukuna (ratified with conditions, 2026-12-16) and audited by
  Toji (not ready to publish, 2026-12-16). Toji's delta audit of `c266656b` (2026-12-17) concluded **NO-GO until five
  conditions are met**, with one HIGH (the readiness gate binds the evidence archive to the release commit, so the
  matrix must be re-run at the frozen commit), two MEDIUM (the Seal pacing wording and the unexplained failures; ten
  ids without an owner disposition) and six LOW. It closed or reduced every 2026-12-16 finding and found no false
  statement in the draft release text. His NO-GO stands; no later verdict exists. At `9df382eb`, his conditions 1 to 3 were met and
  Sukuna's final read-only review (condition 4) ratified the committed text with carries. That review found one false
  sentence (that every measured polling interval in the `172a1259` run "was on design"; one early gap was 0.236 s), one
  owner quote attached to the wrong id (corrected above), a missing disclosure of the WebKit failure and the refused attempt at `9df382eb`
  (now in the re-run history), and "evidence is pending" wording that would be stale after release (replaced). Sukuna's
  consumer-benefit audit of `9df382eb` was **BLOCKED**: following the documented UI install on a clean Python 3.12
  environment, first-time owner enrollment failed because `argon2-cffi` was not installed
  (`ISS-UIARGONDEP-9.13.0-001`); the audit's reproduction showed that package only. Megumi's review of that fix then found
  that the documented install also lacked `tzdata`, so on Windows every time zone was refused and enrollment would still
  have failed with argon2 present (`ISS-UITZDATADEP-9.13.0-001`). The audit also found that the shipped `.gitignore` template omitted local secret and handoff
  files (`ISS-DISTROIGNOREKEY-9.13.0-001`) and that `/dzp-train` refuses on consumer installs
  (`ISS-DZPTRAINCONSUMER-9.13.0-001`). Nothing had been pushed or published. The owner approved fixing before
  release and using the actual publish date ("Approved, fix it now and use the actual publish date"); the four fixes are in this commit and are `approved` on Megumi's review. Toji's conditions, Sukuna's final review and
  the consumer-benefit audit must be met again for the release commit; they are release gates and are not claimed here.

**Skip position (rule 8).** 197 tests are skipped in the Windows whole-tree run. The skipped count is not zero, and
it is reported beside the failed count.

- **126 pending-route parity skips.** The parametrized `test_parity[<operation_id>]` cases in
  `tests/cortex_ui/parity/` skip on every platform because no runner is wired for that operation. The owner
  dispositioned them for 9.13.0 only, verbatim: "Disposition only these 126 skips for 9.13.0 if the mapped successor
  checks pass". The condition was re-verified for the final candidate on `8eb55434` (`legacy_unproved` 0,
  `unexpected_legacy_skips` 0). This is a disposition, not a proof: those cases do not run anywhere, so the parity
  suite does not prove every facade function. Tracked by `ISS-LEGACYPARITYSKIP-9.13.0-001` (`accepted-p3`; owner choice,
  verbatim, "Close to match (Recommended)"). The disposition is conditional, and the condition held on the final tree.
- **64 skips proven green on Ubuntu.** They skip on Windows (platform-gated) and pass on Ubuntu 24.04 under WSL with
  Python 3.13.15, on a tree identical to `c309982c` (git tree `a23c507ef63d5aa8c842e3cb3495be915bb828d8`). The
  targeted run of those test ids printed `======================= 193 passed, 1 warning in 29.28s ========================`.
  Re-run on `8eb55434` (Python 3.13.15): `193 passed in 29.19s`.
- **7 special skips.** Four were run once and passed on `771f1d1b`: `3 passed in 2.53s` (runtime security
  artifacts and the two time-schema migration checks, with their gitignored inputs supplied temporarily) and
  `1 passed in 151.95s (0:02:31)` (the opt-in real-model memory ceiling). Two are by-design governed exceptions the
  owner approved (the facade contract for `session_digest`, and the LOCAL-1 network-gate exception for
  `cortex_ui\launcher.py`, USER ruling D31). One, the BUG-SESSION anchor
  (`test_blocked_live_subsystem_can_now_mint[BUG-SESSION-yuuji]`), skips on every platform because the defect state
  it anchors was consumed by a later mint and can never run again; the owner accepted it as an exception for 9.13.0
  ("Approve all routes"). `ISS-SKIPANCHORCONSUMED-9.13.0-001` is `accepted-p3` (owner choice, verbatim, "Close to match
  (Recommended)"); retiring or rewriting the test is carried to v9.13.x.
- **Not shown running on any platform:** 129 tests (126 + 2 + 1), none proven green, every one owner-dispositioned as above.
  The owner chose, verbatim, "Run them on Ubuntu (Recommended)" for the two by-design special skips. That run was made on
  `8eb55434` and printed `285 passed, 2 skipped in 4.85s`: the two skip on Linux as well, by design, on every platform, so
  they remain by-design exceptions and the count stays 129.
- **Playwright.** One project-scoped skip per run: the artifact-channel-off requirement in `artifacts.spec.ts` applies
  to the `cortex-ui` project only, where it passes (rule 8a).

**What the evidence does not show.**

- **GPU.** Every WebKit run reports `glRenderer="Apple GPU" gpuBound=masked-unverified gpuAttested=false`, including the
  final run on `8eb55434`. The Seal pacing gate compares the app against a control animation loop in headed WebKit under
  Xvfb on WSL, with relative bounds (3 percentage points, 1.0 ms). On `8eb55434` the app mean was 16.64 and 17.22 ms against
  a control of 17.42 and 17.48 ms (`passed=true`), which supports "no pacing regression against an empty control in this
  environment". It does not support a claim about GPU-accelerated Seal cost on real hardware, which remains unmeasured.
  The gate has also failed unexplained in earlier full runs (`ISS-SEALPACINGFULLRUN-9.13.0-001`, open, unexplained, an
  owner-accepted disclosed carry to v9.13.x), so a green pacing result is not a guarantee it will pass on every run. All WebKit evidence is Ubuntu under WSL.
- **POSIX.** The POSIX test runner for 9.13.0 is WSL Ubuntu 24.04 with Python 3.13. The owner accepted this in
  writing, verbatim "Accept WSL Ubuntu". No hosted CI run exists; `ISS-POSIXCIPROOF-9.13.0-001` is `deferred` and a
  hosted Linux lane is a disclosed carry.
- **Screen readers.** The copy-feedback changes were fixed structurally (a single announcement, stable button names,
  no status nested inside an alert) and covered by unit tests. They have not been verified with
  a real screen reader (NVDA, VoiceOver).
- **Cortex UI status.** The Cortex UI is a local, loopback-only control plane. Its packaged-bundle freshness, the
  three-browser matrix and the release gates must all hold on the final commit before publication; the bullets above
  are the record of what they show.
- **Open work.** The registry position, every id that is not yet terminal, and the deferrals are in "Known Issues /
  Carried Forward" and "Deferred to v9.13.x".

#### Added — Cortex UI (new subsystem, Phases 1-4)

- **Phase 1 — domain extraction & parity contract** (`UI-01` through `UI-01h`, `UI-02`, `UI-03`,
  `UI-04`): `cortex_ui/` created as a dedicated package; `dzp.py`'s Cortex CLI logic
  progressively relocated into `cortex_ui/*.py` modules across 8 extraction passes (relocate,
  never rewrite-in-place, per the governing engineering plan) — REPL/cross-cutting, Reset/Backup,
  Recovery, Portability/Encryption, and 4 earlier clusters. `UI-02` built the `cortex_ui.facade`
  skeleton: 18 modules, 72 typed functions, each classified `read`/`mutate` and `wired`/`unwired`
  by a `@capability(...)` decorator — the single seam every later API route calls through.
  `UI-03` added a CLI/API parity fixture harness (`tests/cortex_ui/parity/`) that defines the contract each
  facade function must keep against its originating CLI behavior. It does not prove every facade function: 126 of
  its parametrized cases skip on every platform because no runner is wired for that operation, and the owner
  dispositioned those skips for 9.13.0 only (see "Release verification and disclosed carries"). `UI-04` established the stable
  `ErrorCode` taxonomy Phase 3's API shell later maps to HTTP. Phase 1 close: Megumi cumulative
  Tier-3 `@approved`.
- **Phase 2 — control-plane data model & identity** (`UI-05`/`UI-71`, `UI-06` through `UI-11`,
  `UI-12`): new `control.db` schema + migrations (SQLite, separate from the Cortex vector store);
  owner identity via Argon2id verification (`UI-06`, Tier 3); `EffectiveUserProfile` precedence
  resolver (`UI-07`); Cortex mirror plus disclosure/audit write paths (`UI-08`/`UI-10`); bootstrap
  adapter and macOS legacy-install migration (`UI-09`/`UI-11`). Four in-loop remediations closed
  during this phase: `SEC-CORTEXUI-9.13.0-001` (independent `WALK_MAX_DELTA` ground truth),
  `SEC-CORTEXUI-9.13.0-003` (`SEC-SIEM-9.13.0-018` closed envelope restored), `SEC-CORTEXUI-9.13.0-
  004`/`-005` (migration hardening + symlink rejection), `SEC-CORTEXUI-9.13.0-006` (fd-bound
  TOCTOU-safe hardening, closing a pathname-based verify-then-chmod race the codebase had already
  fixed elsewhere). Phase 2 close: Megumi cumulative Tier-3 `@approved`, PHASE 2 COMPLETE.
- **Phase 2.5 — design tokens** (`UI-13`, `UI-14`, `UI-15`): the frontend scaffold, a snapshot-
  tested static design-token set, the accent-ramp color-derivation algorithm, and an in-memory
  (non-persistent, `SEC-UIDESIGN-9.13.0-003`-scoped) ramp cache — the visual foundation every
  Phase 4 screen consumes.
- **Phase 2.6 — SIEM telemetry backend** (`UI-72` through `UI-88`, 14 tasks): a full append-only
  security-event pipeline built backend-first, ahead of any UI surface consuming it — Tier-1
  emission shim + fail-soft contract harness; gate-emitter wiring (`UI-73`/`UI-74`); host-integrity
  emitters + staging ingester (`UI-77`/`UI-79`); kill-switch emission (`UI-78`); Tier-2 direct-write
  crypto/index/recovery emitters (`UI-75`, Tier 3); `prev_hash` hash-chain integrity + export
  serializers (`UI-80`/`UI-82`); negative-corpus testing plus an injection-fix (`UI-85`) and ledger
  purge/`break_glass` (`UI-88`, Tier 3); SIEM export connectors (`UI-83`, Tier 3); manifest-gate
  Scope 8 plus an inline-comment false-negative fix (`UI-86`); phase-close verification (`UI-87`).
  Phase 2.6 close: Megumi cumulative Tier-3 `@conditions` — PHASE 2.6 BACKEND CLOSED.
- **Phase 3 — service, auth, and real-time surface** (`UI-16` through `UI-24`, `UI-63`
  through `UI-65`): loopback-only ASGI app scaffold (`UI-16`); the Cortex-UI launcher with
  session-start autolaunch (`UI-17`, Tier 3 — see Security below for its P1 remediation);
  authentication (`UI-18`) and authorization with a four-gate destructive-action model (`UI-19`),
  both Tier 3; HTTP security — Host/Origin gates and headers (`UI-20`, Tier 3); keyring capability
  + job manager (`UI-21`/`UI-22`); authenticated SSE event stream (`UI-23`); the API shell —
  correlation-id middleware, canonical `ErrorCode`→HTTP mapping, `StrictModel`/`LenientModel`
  schema bases, cursor pagination (`UI-24`, Tier 3); notification ledger + taxonomy schema v2
  (`UI-63`); notification SSE emission with coalescing, rate limits, bounded fan-out, and a
  session replay buffer (`UI-64`); a read-only protocol-events watcher with a full compensating-
  control stack (`UI-65`, Tier 3). Phase 3 close (combined with `UI-24`): Megumi Tier-3
  `@approved`, cumulative Phases 1-3.
- **Phase 4 — frontend** (`UI-25` through `UI-32`, `UI-66`/`UI-67`): shell & navigation plus
  Nobara's neural-Seal implementation (`UI-25`, Phase 4 opener); `TrustedContentRenderer` — the
  single sanitizing render path (`UI-26`, Tier 3, `SEC-UIDESIGN-9.13.0-001`); auth/enrollment
  screens A1-A5 (`UI-27`, Tier 3); `NotificationBell` + unread badge (`UI-66`); Mission Control
  C1 — health grid, 4 banner states, Seal color-state logic (`UI-28`; the shipping-disposition gate on its
  Seal/crimson visual motif, `SEC-UIDESIGN-9.13.0-006`, was closed on 2026-08-18 — see Known Issues below); `NotificationCenter` non-modal popover
  (`UI-67`); Daily Workspace — `EvidenceCard`/`TrustBadge` + `AppScreens` dispatcher (`UI-29`);
  Research Studio — query builder, virtualized results, investigations, study views, export
  bundle (`UI-30`); Knowledge Graph — browse/detail/graph modes, a zero-new-deps SVG canvas plus
  a keyboard-accessible `GraphTable` alternative (`UI-31`); phase-close — a route-reconciliation
  harness (real-vs-assumed API manifest, 32/32) plus a hand-rolled DOM-level a11y pass across all
  five Phase-4 screens at default and extreme accent hues, finding and fixing 5 real WCAG
  1.3.1/4.1.2 violations (unlabeled placeholder-only inputs) (`UI-32`). Phase 4 close: Megumi T2
  `@approved` — **PHASE 4 CLOSED**. Frontend suite at close: 77 files / 2,092 tests (from a 70/1,982
  baseline).
- **Cortex UI goes live**: single-live-tab dedupe (dead-server self-parking + `BroadcastChannel`
  newer-wins, `IMPL-CORTEXUITABS-9.13.0-001`), interim dev-mode SPA serving (`StaticFiles` + SPA
  fallback, API 404s unchanged, `IMPL-CORTEXUISERVE-9.13.0-001`), and real read-slice backend API
  wiring — `/health`, retrieval/query, graph/query routes (`IMPL-CORTEXUIREAD-9.13.0-001`).
  Yuuji TDD, Megumi `@approved`, USER-approved.
- **Dala Re-Cut P1** (`IMPL-CORTEXUIDALA-9.13.0-001`): design-token swap, self-hosted Inter
  typography, a global CSS reset, an explicit accent default, and a set of drift/WCAG fixes.
  Yuuji TDD, Megumi Tier-2 `@approved` zero findings, USER-approved.
- **Fixed-origin design** (`IMPL-CORTEXUIFIXEDORIGIN-9.13.0-001`): a stable, deterministically-
  derived default port (**65234**, landing in IANA's dynamic/private range) replacing the prior
  ephemeral-port default that made cross-relaunch tab dedupe impossible; parked-tab self-revival
  (a dead-server-parked tab probes `/health` with backoff and reloads on any resolved response);
  and launcher skip-open when a reviving tab is detected within a 2.5s grace window (a new
  `FirstRequestSignalMiddleware`), so a relaunch reconnects the existing tab instead of opening a
  new one. Windows-specific `EADDRINUSE`/`EACCES` bind-conflict fallback to an OS-assigned
  ephemeral port, confirmed against a real reproduced bind conflict. Yuuji TDD, Megumi Tier-2
  `@approved` (1 new accepted-P3, `SEC-CORTEXUI-9.13.0-028`), USER-approved;
  `DZP_ALLOW_PROTOCOL_EDIT` scoped for the `protocol.config.yaml` port-default change.

#### Added — Other new capability

- **`brain upgrade-schema` command**: upgrades an existing Cortex database (schema v4 or later) to the current
  schema. A database stays at its old schema when the new engine opens it, and Saved investigations and Forget need the
  newer tables, so an existing store must be upgraded with this command. With no flag it only reports what it would do.
  With `--i-have-upgraded-all-installs` it takes a verified backup first and applies the change in one transaction.
  It refuses while Cortex UI is running for the store and while another registered installation still reports
  older schema support. See "Upgrade an existing Cortex database" in `docs/guides/MIGRATION_v9.13.0.md`.

- **Cortex local config layer** (git-ignored `.protocol-state/brain/brain.config.local.yaml`, read by
  `cortex.config.load`): lets a repository whose path changed point at its existing Cortex data
  directory without an environment variable. It accepts only `data_dir` (a literal absolute path to
  an existing directory), refuses links, oversized or malformed files and any other key, and ranks
  between `brain.config.yaml` and `DZP_CORTEX_DATA_DIR`. Never committed and never shipped
  (`forbid_tokens`). Covered by unit tests only; no live-install proof recorded yet. The three legacy
  `migrate_cortex_*` utilities refuse to run when the file exists. See
  `docs/guides/CORTEX_DATA_SAFETY.md`.
- **`/dzp-train` skill** (`FEAT-DZPTRAIN-9.13.0-001`, Tier 3): a bounded Auto-mode mission
  ceremony — spec, plan, plan-review, run, and final-audit stations — with durable resume
  (`go`/`resume`/`status` via arguments), reached USER final approval after a dual-adversarial
  ceremony: Sukuna's own spec review (3 P0 / 4 P1 / 5 P2, all incorporated) plus a Megumi
  collaboration round (`@conditions` → all conditions incorporated) plus a full assembly review
  (Megumi `@approved` x2 + a dedicated Sukuna adversarial pass, `audits/2026-08-12-sukuna-dzp-
  train-adversarial-pass.md`). Ships with its own state layer (`get_train_tracking()`/
  `update_train_tracking()` on `ProjectStateManager`) and checkpoint-redirect wiring in both of
  `gojo.agent.md`'s Option-4 sections (see `SEC-DZPTRAIN-9.13.0-003` under Security).
- **`IMPL-NOTICE-9.13.0-001` — JJK→DZP branding & legal compliance sweep**: new `NOTICE.md`
  (repo root) stating Domain Zero Protocol is *inspired by* Jujutsu Kaisen and is NOT affiliated
  with, endorsed by, sponsored by, or licensed by any JJK rights holder, plus a 3-rule directive
  binding every installation/redistribution; new fail-closed `scripts/distro/check_notice_
  presence.py` gate (no override — three checks: `NOTICE.md` content, manifest inclusion,
  `CLAUDE.md` heading presence), wired into both `pre-release` and `pre-publish`
  (`fail_soft: false`), proven wired via `TestReleaseGateWiring`; 29 new tests
  (`tests/distro/test_notice_presence.py`). Root `CLAUDE.md` gained the "⚖️ LEGAL NOTICE &
  BRANDING DIRECTIVE (NON-NEGOTIABLE)" section this sweep enforces. Megumi Tier-2 `@approved`
  (4 P3 backlog findings, all carried — see Known Issues).
- **`IMPL-SESSIONTIME-9.13.0-001`**: every session-lifecycle CLI command (`session-start`,
  `session-status`, `session-break`, `session-continue`, `session-end`, `check-and-record`) now
  prints a measured "Current Time" line (UTC + resolved local zone), closing a class of
  hand-estimated-timestamp error the project's own standing lesson (measured-timestamps rule)
  exists to prevent.

#### Fixed

- **CodeRabbit review follow-ups (2026-12-21)**: re-authentication now finishes its status read before it uses up the
  one-time grant, so a transient failure leaves the session able to retry; the browser full reset (`all` and
  `unrecoverable`) refuses and deletes nothing when the store's installation record cannot be read or the store is
  shared with another installation, and names the terminal `brain reset --scope all` instead; Forget rechecks the
  backup's content generation and restore epoch inside its own database write before deleting, and takes a fresh
  backup and retries a bounded number of times on a mismatch; every writing `brain index` run now takes the index lock,
  not only runs started with the lock option; the delete-guard hook launcher now works on Windows PowerShell 5.1 (it
  passes interpreter arguments correctly and forwards the hook payload as bytes with any byte-order mark removed, so
  a command it should block is no longer allowed); session record appends take the protected-record rotation lock so an
  append cannot interleave with a rotation, and the append-only commit guard blocks a commit that changes an archive
  already in a rotation chain; "Mark all as read" in notifications is a high-water mark compared as instants, so an
  event at or before the mark reads as read and a newer one stays unread. Documentation corrections in the same pass:
  the roll-back and in-place backup steps now cover every release-owned part, `--repo` is placed before the rotation
  subcommand, `genesis` is documented as not staging its outputs and not firing `post-rotation`, `/session update` is
  documented as the `python dzp.py event session-update` path (the `session_monitor.py sync` command alone skips the
  resource gate and the Cortex index), the retry for an interrupted `/session transfer` now says when the Cortex steps
  must be run first, the step-up code is documented as readable until redeemed or expired, `/dzp-train` is labelled
  maintainer-only, and the release-promotion text now describes `main` plus a `DZP-vX.Y.Z` tag.

- **Further fixes from the same review (2026-12-21)**: `upgrade-schema` also creates the content counter that Forget and
  reset need, so both work straight after an upgrade; the unused-install clean-up (`brain reset --scope orphans` and the
  same reset in the UI) never removes the data folder in use, also when its location is overridden; the backup mirror is
  written under a temporary name first, and recovery from the mirror picks the newest copy that matches its manifest;
  the resource gate can measure memory and CPU on macOS, where it previously waited until it gave up and so blocked the
  required session steps (tested with sample command output, not on a real Mac); the delete guard now also checks
  `.`, `..` and absolute paths, which means a recursive delete aimed at the project root itself is blocked; a stale
  security-event lock no longer keeps a commit waiting for ever, and trimming that event file works on Python 3.9;
  a session end or checkpoint is still recorded when the rotation module cannot be loaded; the shared rotation verifier
  and the AGENTS.md sync check are now protected paths; the UI shows the reason when a reset is refused; and the full
  license text of the bundled Inter font now ships in `cortex_ui/service/THIRD_PARTY_LICENSES.md`.

- **`ISS-ISOLATION-9.13.0-001` — mechanical public-push guard** (Sukuna, USER-approved): closes
  the prose-only dev/release isolation gap that let the 2026-08-13 mispush incident happen (no
  pre-push hook existed, and `origin` was bound to the PUBLIC repo — a single plain `git push`
  bypassed the entire isolation directive). Three-layer fix: (1) clone remotes re-bound
  (`origin` = private `Domain-Zero.git`, `public-release` = public repo, redundant remote
  removed, prior config backed up); (2) new fail-closed POSIX pre-push hook
  (`scripts/git-hooks/pre-push`) refusing any non-`DZP-v*` ref pushed to the public repo
  (case-insensitive URL match, trailing-slash-tolerant, `DZP-v*` deletions refused / non-release
  deletions allowed with a loud notice), `DZP_ALLOW_PUBLIC_PUSH` loud override registered in
  `CLAUDE.md`'s override table; installers updated with an announced consumer skip; (3) a
  server-side branch-creation ruleset prepared for USER application. Megumi's light check found
  and closed a P1 manifest over-inclusion before ship: `scripts/git-hooks/` is a whole-directory
  manifest include, so the new hook would otherwise have shipped to consumers — the exact
  over-inclusion class `distro-manifest-completeness` already documents — fixed via a targeted
  `exclude_subpaths` entry (maintainer-only tooling correctly excluded).
- **`BUG-CORTEXALLOWUNSAFE-9.13.0-001`**: `build_compact_result()` called `db_path()` without
  `allow_unsafe` while `data_dir()` two lines later DID receive it — both resolve through the same
  underlying path validator, so an explicit `allow_unsafe=True` override still raised
  `UnsafePathError` from the unguarded leg. One-line fix; TDD RED-first regression test plus a
  211-test regression sweep across the compact/store-adjacent surface, 0 failures.
- **`BUG-GOJOPROMPT-9.13.0-001`** (Toji `AI-001`/`AI-002`): Save & Break checkpoint scope
  isolation — the checkpoint recipe could leak state across an unrelated concurrent scope.
- **`BUG-GOJOPROMPT-9.13.0-002`** (Toji `AI-001`, **CRITICAL**, 2026-08-13 audit): the checkpoint
  failure path could deterministically erase a user's pre-existing staged Git selection — a
  failed commit reset staged blobs and hunk selection to `HEAD` instead of preserving them, a
  direct data-loss risk in an AI-directed Git operation. Fixed same-day the finding was reported.
- **SIEM telemetry hardening** (Toji 2026-08-12 audit, 2 HIGH): `insert_seq`-based durable export
  cursor replacing the prior timestamp-only cursor, which permanently skipped valid events
  inserted later with an older caller-supplied `occurred_at` (backfill/late-arrival ordering
  defect — `DESIGN-001` in that audit); concurrency-safe staging-file rotation replacing an
  unlocked read-modify-write reachable from concurrent gate processes. Both closed same-day;
  Megumi Tier-2 `@approved`.
- **Toji 2026-08-13 remediation wave** (11 findings: 1 CRITICAL — see `BUG-GOJOPROMPT-9.13.0-002`
  above — 3 HIGH, 7 MEDIUM): `SEC-AUTH-9.13.0-001` (HIGH — the authenticated status-poll endpoint
  was renewing the server-side inactivity clock on every poll, defeating idle-session expiry
  without genuine user activity); `SEC-TRAIN-9.13.0-001` (HIGH — the DZP-Train state validator
  accepted a `RUN` station with no plan-approval or activation timestamp, even though that state
  authorizes autonomous dispatches and commits); `SEC-SIEM-9.13.0-019` (HIGH — the SIEM stale-lock
  recovery path could unlink a replacement owner's lock through a TOCTOU/ABA race);
  `SEC-UINOTIF-9.13.0-019` (proxy-minted alongside); plus an `AI-003` label-accuracy rider. All
  6 registry ids from this wave closed `@approved` in Megumi's follow-up review.
- **Final-candidate remediation (2026-12-16; Sukuna review, Megumi review, Toji audit).**
  - **`ISS-PUBLISHSTATEPATHLEAK-9.13.0-001`** (`2ac5879d`, `febc6847`; Toji `SEC-TOJI-504`; Tier 3): the shipped
    `project-state.json` kept the `script_orchestration` namespace, whose recorded stderr holds the maintainer's absolute
    path in JSON-escaped form. The publish scrub never reset it, and both the scrub pattern and the content audit
    expected a single path separator, so the path would have published undetected. `scrub_state` now works from a
    keep-list (a top-level key not kept ships empty, so a new namespace is scrubbed by default). Kept namespaces ship as
    the state manager's own fresh-install defaults, read from the staged tree in an isolated subprocess, and a probe
    failure aborts the publish. The content audit also checks a separator-normalised view and the decoded strings of
    every JSON file, including list values and duplicate-key losers. The defaults probe runs without bytecode, which had
    carried the staging path, and every kept preference is reset to its shipped default. A consumer first session on the
    scrubbed state is covered by a test. Megumi Tier 3 `@approved` after a first round that was
    `@remediation-required` on a measured consumer first-session failure.
  - **`ISS-PURGEUNLOCKED-9.13.0-001`** (`2ac5879d`; Toji `SYS-TOJI-509`; Tier 3): a `brain purge-data-dir` that cannot
    take the install-guard lock now fails closed. It returns `install-lock-unavailable`, deletes nothing and exits 2,
    instead of proceeding unlocked. Owner decision: "Fail closed". Recovery is in `docs/guides/CORTEX_DATA_SAFETY.md`.
  - **`ISS-READINESSMERGEDSPEC-9.13.0-001`** (`5a2085fe`; Toji `IMPL-TOJI-501`; maintainer-only gate): the release-readiness
    gate now reads every per-browser entry of a merged Playwright archive, and requires every `cortex-ui` entry to be a
    clean pass, so a passing duplicate cannot hide a failing one.
  - **Copy feedback** (`72ce9c62`, `67db8959`; Toji `UX-TOJI-507`; Tier 2): the notification and error banners show
    "Copied" only after the clipboard write resolved and show a visible, plain-language failure otherwise
    (`ISS-COPIEDFEEDBACK-9.13.0-001`). Feedback is announced once, resets when its id changes, reverts after 4.5 s and
    no longer nests a status inside an alert (`ISS-COPYSTATESTALE`, `ISS-COPYSTATUSINALERT`, `ISS-COPYSUCCESSANNOUNCE`,
    `ISS-COPYREFUSALCOPY`, `ISS-COPYUXPOLISH`, all `-9.13.0-001`). The `document.execCommand` fallback and its
    user-agent sniffing were removed (owner decision "Remove it"); only `navigator.clipboard` remains.
  - **`ISS-E2ECOPIEDREVERTRACE-9.13.0-001`** (`050c779b`; test-only): the jump-to-origin end-to-end spec confirms the
    copy before the 4.5 s revert can land. Passed in the three-browser run on `8eb55434`; Megumi Tier 2 re-review
    `approved` on 2026-12-17.
  - **Rebuild failure log line** (`6817dd38`, `ISS-REBUILDJOBFAILFIREFOX-9.13.0-001`; Tier 2; shipped service code
    `cortex_ui/service/index_job.py`): a rebuild job that ends failed now writes one warning line to the service log
    naming the stop reason, the error code and the exception class name, from closed sets only. It never carries an
    exception message, a path, a job id or a request value, never raises, and does not change the job's outcome or the
    text the browser shows. It is a diagnostic only: the failure that prompted it is **not** explained or fixed, and the id stays `open`
    as an owner-accepted disclosed carry (see Known Issues). The two follow-on end-to-end changes (`aaccff04`: the failure capture no longer attaches a
    secret, `SEC-REBUILDCAPSECRET-9.13.0-P2-001`; the keyboard Cancel check holds the Stopping state,
    `ISS-REBUILDCANCELRACE-9.13.0-001`) change maintainer test code only.

  - **Consumer-install fixes** (found by the consumer-benefit audit of `9df382eb` before v9.13.0 was published; the
    `.gitignore` gap below already exists in the v9.12.1 template; each id is `approved` on Megumi's review; the `tzdata` gap was found by that review, not by the audit):
    - **`ISS-UIARGONDEP-9.13.0-001`**: the documented Cortex UI install (`requirements-cortex-ui.txt` with
      `--require-hashes`, plus `requirements-brain.txt`) did not install `argon2-cffi`, which first-time owner
      enrollment imports (`argon2.low_level`). A new consumer install therefore could not create an owner login; the
      service reported a bare operation-conflict error. Gojo reproduced it in a clean Python 3.12 environment; the full
      HTTP enrollment flow was not run by the audit. Argon2 was not the whole gap: see `ISS-UITZDATADEP-9.13.0-001` below.
      `requirements-cortex-ui.txt` now pins `argon2-cffi`,
      `argon2-cffi-bindings`, `cffi` and `pycparser` with hashes copied from `requirements-enc.txt`; `pycparser` carries a
      Python-version marker (3.0 on 3.10 and later, 2.23 on 3.9) so the file stays installable on the 3.9 floor. A new
      test, `tests/test_consumer_requirements_coverage.py`, checks that every third-party module the shipped Cortex and
      Cortex UI code imports is provided by the documented requirements files or sits on a reasoned optional-import
      list, that shared pins match `requirements-enc.txt`, and that the check is not vacuous.
    - **`ISS-UITZDATADEP-9.13.0-001`**: the documented UI install also lacked `tzdata`. The enrollment screen always sends a
      time zone and the service checks it against `zoneinfo.available_timezones()`; Windows (and minimal Linux images) ship
      no system zone database, so without `tzdata` that set is empty and every zone, UTC included, is refused. First-time
      owner enrollment therefore failed on Windows even with `argon2-cffi` present. Found in Megumi's review of the argon2
      fix, before release; never published. In a clean Python 3.12 environment holding only the two documented requirements
      files plus the test harness, `tests/cortex_ui/test_auth.py` printed "1 failed, 200 passed" without `tzdata` and
      "201 passed" with it. `requirements-cortex-ui.txt` now pins `tzdata` 2026.3 with the hashes from
      `requirements-clock.txt`, with no platform marker so minimal Linux images are covered, and the coverage test gains a
      check that any shipped code importing `zoneinfo` has a `tzdata` pin in the documented install. `approved` on
      Megumi's second-round review.
    - **`ISS-DISTROIGNOREKEY-9.13.0-001`**: the `.gitignore` template that ships to consumers
      (`scripts/distro/distro.gitignore`) did not ignore `.protocol-state/.attestation.key`, `.attestation.json`,
      `.attestation.lock`, the `/session transfer` handoff files, or `.protocol-state/brain/brain.config.local.yaml`, so a
      consumer's `git add -A` could have committed the write-attestation key or a private handoff brief. The v9.12.1
      template has the same gap; this release adds the lines for new installs, and an existing install adds them to its own
      `.gitignore`. A new test, `tests/distro/test_distro_gitignore_runtime_files.py`, proves the paths are ignored with
      `git check-ignore` and that no shippable file becomes ignored.
    - **`ISS-DZPTRAINCONSUMER-9.13.0-001`**: `/dzp-train` is now **labelled** maintainer-only in `README.md`, its skill
      file, its two command files and the skill registry. The command is **not** made to work on consumer installs: it
      still refuses there, because its approval record is absent from the empty shipped issue registry. The gate's
      behaviour is unchanged.

#### Security

Full review chain this release: at the August checkpoint **67 registry ids had reached `approved`** across
Tier-2/Tier-3 cycles for every Cortex UI phase, `/dzp-train`, NOTICE.md, and both Toji remediation waves; as of
2026-12-21 the registry shows 1,242 approved v9.13.0-scoped ids (see Known Issues; the complete per-id record is
`.protocol-state/security-review.md`). Headline items beyond those already covered under Fixed:

- **`SEC-CORTEXUI-9.13.0-007`** (P1) — the Cortex-UI launcher's session-start autolaunch path was
  found to risk the bootstrap secret (URL + step-up code) reaching logs; fixed so the secret never
  reaches any log sink, re-verified end-to-end against a real file object (not a mock) on every
  later branch that touches the launcher (including the Fixed-Origin revival path above). Closing
  this P1 unblocked the DZP-Train assembly review chain.
- **`SEC-DZPTRAIN-9.13.0-003`/`-004`** (P1 x2, Sukuna adversarial pass): `gojo.agent.md`'s two
  Option-4 sections both now check `checkpoint.json`'s `active_agent` field and redirect to
  `/dzp-train resume` before any generic checkpoint restore; and the skill's pre-approval
  discoverability gap (live-invocable in the working tree with the prior "fails loudly"
  accidental safety net removed by the CODE-layer landing) closed with layered gating.
- **`SEC-UIDESIGN-9.13.0-001`/`-007`/`-008`/`-009`** — `TrustedContentRenderer` acceptance gate,
  the auth/enrollment surface, and the neural-Seal `SEC-UIDESIGN-9.13.0-002` reopen-arc all
  closed `@approved` after in-loop remediation.
- **`SEC-UINOTIF-9.13.0-018`** — notification ledger review closed after in-loop remediation
  (1 accepted-P3 remainder, see Known Issues).
- **`ISS-LIVEDATADIRDELETE-9.13.0-001`** (Cortex data-directory destruction guards, AMD10-55) — a
  2026-09-18 incident in which an ad hoc `rm -rf` destroyed the repo's LIVE Cortex data directory,
  including its only backup and the encryption salt, mistaking it for a throwaway install; recovery
  succeeded only by luck. Answered with eight independent, defense-in-depth guards (G1-G8), **all now
  shipped** (see below for detail on each and the commit(s) that shipped it): an install marker
  distinguishing live from throwaway data directories (G1, `af9c263a`); a sanctioned delete path,
  `brain purge-data-dir`, that refuses live/markerless/own-default/escaping targets (G2, `af9c263a`);
  an off-directory backup mirror with salt escrow, containment-checked against living inside the data
  it protects (G3, `ee8938f8`); a vanished-install tripwire (`CortexDataDirVanishedError`) checked
  against BOTH the primary and mirror install ledgers before any re-creation (G4, `ee8938f8`; it
  fires ONLY when the data directory is missing or has no plausible `brain.db`, and then on a
  ledger record showing the install held data OR, since the 2026-09-30 USER ruling
  `SEC-ENROLLLEDGER-9.13.0-P3-007`, on an UNREADABLE primary or mirror ledger, which it can neither
  trust nor treat as "no record" — `DZP_ALLOW_CORTEX_REINIT=1` bypasses both causes, loudly; a
  `brain.db` that is zero bytes or not a plausible database no longer counts as present
  (`SEC-ENROLLLEDGER-9.13.0-P3-016`), while one that exists but cannot be read still does
  (`SEC-ENROLLLEDGER-9.13.0-P3-020`); and the `brain purge-data-dir` sustained-use gate and the
  LIVE/THROWAWAY label fail closed on an unreadable ledger as well, reading BOTH the primary AND the
  mirror ledger and treating a record with missing or unparseable timestamps as unknown rather than
  as short use, `SEC-ENROLLLEDGER-9.13.0-P1-001`, `SEC-ENROLLLEDGER-9.13.0-P3-018`,
  `SEC-ENROLLLEDGER-9.13.0-P3-019`); a
  harness `PreToolUse` delete-guard hook for Claude Code installs that blocks a delete verb naming a
  protected root, including one hidden behind a variable set earlier in the same command or a
  PowerShell `-EncodedCommand` (G5, `2ff0d0ba`); refusal of an unpaired `DZP_CORTEX_UI_REPO_ROOT`
  override plus a LIVE/THROWAWAY/UNMARKED install label on both `--print-launcher-dir` and the
  interactive launcher's own startup banner, computed from one shared resolver so the two surfaces
  can never independently drift (G6, four commits: the `--print-launcher-dir` LIVE/THROWAWAY label
  itself, shipped inside G1/G2's own commit `af9c263a`, whose `launcher.py` diff is comment-tagged
  "AMD10-55 batch 1 (G6 remainder...)"; the override-pairing refusal `d828014b`, pulled forward of
  this spec's approval per Megumi's 2026-09-18 ruling, which touches only `dzp.py` and — on its own —
  did not close this issue; the launcher-banner remainder `d3f41996`, AMD10-84 (that commit's own
  message says "only the flag had shipped (`d828014b`)" — inaccurate, since `d828014b` never touched
  `launcher.py`; the flag shipped in `af9c263a`, stated correctly here rather than repeated); the
  label hardened to fail toward LIVE by checking the same four live signals `brain purge-data-dir`
  itself enforces before trusting the marker `35cb2802`, AMD10-86 — G6 is complete only as of this
  fourth commit); a written delete
  boundary landed verbatim in `CLAUDE.md`/`AGENTS.md` and every agent file with real shell access —
  Yuuji, Gojo, Sukuna — plus Gojo's dispatch-brief template (G7, `4fc71ad4`); and, for an encrypted
  install, key-escrow protection against total key loss (G8, spec Revision 2): the keyring-delete
  block (`cmdkey /delete`, `keyring del`, and equivalent calls naming the Cortex service, refused by
  G5's hook) shipped inside G5's commit `2ff0d0ba`, and the reporting half — `brain key
  escrow-status`, a `brain status`/session-start warning when an encrypted install has no verified
  escrow, and an explicit-acknowledgement gate on `brain key set` and `brain encrypt --execute` —
  shipped in `0de3441d`. New `DZP_ALLOW_CORTEX_REINIT` break-glass override registered in
  `CLAUDE.md`'s override table (single-invocation, always printed to stderr). Full manifest:
  `protocol/SUKUNA-REPORT.md` `PATCH-DATADIRGUARD-9.13.0-001` (corrected by train row AMD10-83; its
  original entry shipped while G5 and G8 were still in flight, and its G6 attribution to `af9c263a`
  alone was incomplete rather than wrong — `af9c263a` did ship part of G6 (the `--print-launcher-dir`
  label), it just wasn't the whole of G6 — see the entry's three appended correction notes, the third
  of which corrects the second's own overcorrection (`CODE-DATADIRGUARDDOC-9.13.0-P2-003`).
  **Disclosed limits, not silent gaps, carried alongside this closure by explicit USER ruling
  (2026-09-24T14:20:31Z), both deferred to v9.14.0**: the spec's `--live` deletion ceremony (part of
  G3's scope) is not implemented — `purge-data-dir --live` stays refused unconditionally regardless
  of mirror state; and G3's off-directory mirror is wired only into `brain reset`/`brain restore`,
  not into every remaining internal `backup_db()` call site. As measured on this project's own live
  install (2026-09-25T00:35Z UTC, `brain status --json`, read-only): its G3 mirror is currently
  **EMPTY** — `mirror_health: missing`, 3 primary backups (most recent `2026-09-18T13:37:48`), 0
  mirrored. Full detail: `docs/guides/CORTEX_DATA_SAFETY.md` §1/§4/§7 (v1.5.6). **All eight guards are
  shipped; this closes `ISS-LIVEDATADIRDELETE-9.13.0-001`** in the sense stated above — all eight
  guards ship, and the two items above are USER-approved disclosed deferrals, not unaddressed
  defects. The registry transition to `approved` was recorded after
  Megumi's re-verification of this corrected text.

- **Final-candidate security items (2026-12-16).**
  - **Publish scrub** (`SEC-TOJI-504`): see `ISS-PUBLISHSTATEPATHLEAK-9.13.0-001` under Fixed. A maintainer's absolute path
    in shipped state would have been published undetected; it is now scrubbed by a keep-list and caught by a decoded
    JSON audit.
  - **Hidden characters in copied paths** (`SEC-COPYPATHCONTROLCHARS-9.13.0-P3-001`, `SEC-COPYPATHSEPCHARS-9.13.0-P3-001`):
    the Daily Workspace evidence card refuses to copy a path containing Unicode control, format (bidi, zero-width) or
    line and paragraph separator characters, and says why.
  - **Legacy citation backfill and exemption** (`c6bef9e2`; Toji `IMPL-TOJI-505`, Sukuna `P2-1`): 32 legacy registry rows and a
    29-occurrence exemption pinned by path, line, token and line hash, failing closed if the manifest hash changes (a
    distribution without the manifest gets no exemptions). Owner authorization, verbatim: "Yes, I authorized it". Megumi
    Tier 3 `@approved`.
  - **Folder name in the tab title** (`SEC-PROJECTNAMETITLE-9.13.0-P3-001`): the authenticated status payload carries the
    project folder's leaf name, shown after sign-in. Owner decision "Keep folder name"; accepted P3. Megumi Tier 2
    `@approved` the new authentication and frontend code.
  - **Registry attribution** (`SEC-REGISTRYATTRIB-9.13.0-P2-001`): an approval was recorded under Megumi's name for a
    change she had not reviewed. A provenance correction is appended to the security record, Megumi confirmed it, and
    `SEC-IDGOVWRITERBINDING-9.13.0-P3-001` tracks the root cause.

#### Known Issues / Carried Forward (registry-derived, `.protocol-state/issue-registry.jsonl`)

Regenerated on 2026-12-17 for the release candidate (registry after the 2026-12-17 owner dispositions) and re-derived on 2026-12-18 after the
four consumer-install ids and the ids from Megumi's review of that fix were filed. It replaces the August checkpoint list, which named
ids that have since closed and described a fixed defect as live.

**2026-12-18 CodeRabbit review.** The noncritical findings of that review (264 of them) are not fixed in
v9.13.0. They are logged and carried to v9.13.x by the owner's decision, under `ISS-CRPARTONECARRY-9.13.0-P3-001`,
`ISS-CRPARTTWOCARRY-9.13.0-P3-001`, `ISS-CRPARTTHREECARRY-9.13.0-P3-001` and `ISS-CRPARTFOURCARRY-9.13.0-P3-001`.

**Registry position, as of 2026-12-21.** Counts come from `scripts/registry_report.py --version 9.13.0` run on the
`.protocol-state/issue-registry.jsonl` (no union of registries is involved). 1,645 ids
are scoped to v9.13.0: 1,242 `approved`, 151 `accepted-p3`, 35 `superseded`, and
**217 not yet terminal** (203 `open`, 11 `re-review`, 3 `deferred`). Ids without a
v9.13.0 scope, including historical citations backfilled as legacy occurrences, are outside these counts. Each
`accepted-p3` id carries its written acceptance reason in the registry; the not-yet-terminal ids are listed here in
full, none omitted. The three ids that tracked the 2026-12-16 release-note corrections
(`ISS-CHANGELOGSTALE-9.13.0-001`, `ISS-PARITYCLAIM-9.13.0-001`, `ISS-RELEASEDOCSDISCLOSURE-9.13.0-001`) and
`ISS-E2ECOPIEDREVERTRACE-9.13.0-001` are `approved` and no longer on the list, as are the four consumer-install ids
(`ISS-UIARGONDEP-9.13.0-001`, `ISS-DISTROIGNOREKEY-9.13.0-001`, `ISS-DZPTRAINCONSUMER-9.13.0-001`, `ISS-UITZDATADEP-9.13.0-001`). So is
`ISS-REBUILDCANCELRACE-9.13.0-001` (fixed in `aaccff04`, Megumi `approved` 2026-12-17).

**Resolved since the August checkpoint.**

- `BUG-TESTORDER-9.13.0-001` is **fixed** (commit `c23d2272`, Megumi Tier-3 `@approved`, 2026-08-24). The August
  notes called it a live, unexplained cross-suite failure. The cause was a membership-versus-position `sys.path`
  guard duplicated across seven `.protocol-state` tooling modules, which let a distribution copy of the state
  manager win the import and bind `sys.modules` to a class without `get_train_tracking()`. The whole-tree union now
  collects and runs together.
- `SEC-UIDESIGN-9.13.0-006` is **closed** (2026-08-18). The owner ruled to neutralise character names and keep the
  visuals; the rename landed and Megumi Tier 2 approved it with grep-verified evidence (zero franchise character
  names in shipped frontend identifiers or user-visible strings, hex values byte-identical).
- Every other id named in the August list is now terminal. `approved`: `BUG-ENC-9.13.0-001`, `IMPL-CORTEXUIREAD-9.13.0-001`, `IMPL-CORTEXUISERVE-9.13.0-001`, `IMPL-CORTEXUITABS-9.13.0-001`, `IMPL-NOTICE-9.13.0-001`, `IMPL-SESSIONTIME-9.13.0-001`, `ISS-CORTEXDATA-9.13.0-001`, `ISS-IDGOV-9.13.0-001`, `ISS-LIVEDATADIRDELETE-9.13.0-001`, `SEC-CORTEXUI-9.13.0-001`, `SEC-CORTEXUI-9.13.0-002`, `SEC-CORTEXUI-9.13.0-008`, `SEC-CORTEXUI-9.13.0-012`, `SEC-CORTEXUI-9.13.0-013`, `SEC-CORTEXUI-9.13.0-014`, `SEC-CORTEXUI-9.13.0-015`, `SEC-CORTEXUI-9.13.0-023`, `SEC-CORTEXUI-9.13.0-025`, `SEC-CORTEXUI-9.13.0-028`, `SEC-UIDESIGN-9.13.0-003`, `SEC-UIDESIGN-9.13.0-004`, `SEC-UIDESIGN-9.13.0-005`, `SEC-UIDESIGN-9.13.0-010`, `SEC-UIDESIGN-9.13.0-011`, `SEC-UINOTIF-9.13.0-001`, `SEC-UINOTIF-9.13.0-006`, `SEC-UINOTIF-9.13.0-008`, `SEC-UINOTIF-9.13.0-009`, `SEC-UINOTIF-9.13.0-010`, `SEC-UINOTIF-9.13.0-011`, `SEC-UINOTIF-9.13.0-014`, `SEC-UINOTIF-9.13.0-016`.
  `accepted-p3`: `SEC-CORTEXUI-9.13.0-027`, `SEC-NOTICE-9.13.0-002`, `SEC-NOTICE-9.13.0-003`, `SEC-NOTICE-9.13.0-004`, `SEC-NOTICE-9.13.0-005`, `SEC-SIEM-9.13.0-013`, `SEC-SIEM-9.13.0-016`, `SEC-UIDESIGN-9.13.0-012`, `SEC-UINOTIF-9.13.0-018`. `superseded`: `ISS-SGI-9.13.0-001`, carried to v9.14.0 as `ISS-SGI-9.14.0-001`.

**Not yet terminal (217).** The owner's scope directive of 2026-11-18 (verbatim: "I do order that 9.13.0 ship with
browser and current performance bug fix and everything else will be pushed as 9.13.x") moves unfinished development
outside the browser interface and the indexing resource-pressure fix to v9.13.x. On 2026-12-16 the owner was asked
whether the not-yet-terminal ids ship as disclosed carries to v9.13.x and chose, verbatim: "Accept as carries
(Recommended)". That acceptance covers the 201 ids in the lists below, which are the ids that were not yet terminal on
2026-12-16 and still are (two more from that day, `ISS-RESEARCHSCHEMAV4-9.13.0-001` and `ISS-SCHEMABEHINDUI-9.13.0-001`, are fixed by `upgrade-schema` and are `approved`). On 2026-12-17 the owner accepted the three ids that remain open from the final verification (listed first below) the same way, and on the same day accepted `ISS-REBUILDLATECADENCE-9.13.0-001` (below) under the ruling quoted there. On 2026-12-18 the owner accepted six ids found by Megumi's review of the consumer-install fix (verbatim, "Approve and keep working"), listed first below; `ISS-FASTEMBEDPY313-9.13.0-P3-001` and `ISS-BALLASTCALIBRATION-9.13.0-P3-001` (since fixed), opened the same day, were accepted as carries by the owner on 2026-12-18 (verbatim, "yes", to whether each is accepted as a known issue). It is a disposition of the carry, not a claim that any item is fixed, and the eleven deferrals
recorded under "Deferred to v9.13.x" and the named skip dispositions keep their own recorded owner words.

- **Opened after 2026-12-16, now dispositioned (10 ids, plus one found at `172a1259`).** Ten ids were opened during the final verification. On
  2026-12-17 the owner dispositioned them (verbatim, "Close 3, accept 7 (Recommended)", then "Accept as carries" for the two
  ids Megumi's closure check left open), and one was closed on evidence.
  - **`ISS-SEALPACINGFULLRUN-9.13.0-001` (`open`, UNEXPLAINED, owner-accepted disclosed carry to v9.13.x under "Close 3, accept 7 (Recommended)").** The Seal
    pacing-versus-control gate failed in full Ubuntu WebKit runs at `6817dd38` and `aaccff04` (and once in an isolated
    rerun at `aaccff04`) with the app arm bimodal and the control arm stable; the cause is not root-caused (Maki's
    diagnosis names three readings it cannot separate: an app render cost, a software-GL scheduling mode, or warm-up
    drift from sampling the app arm first). It passed in one full run and three isolated reruns at `8eb55434`; that is
    not a fix and is not stated as one.
  - **`ISS-REBUILDJOBFAILFIREFOX-9.13.0-001` (`open`, UNEXPLAINED, owner-accepted disclosed carry to v9.13.x under "Accept as carries").** A
    background rebuild job ended `failed` during the 30 s hidden period of the Firefox end-to-end test on a quiet
    machine; the server-side reason was never captured and the failure has not recurred, so it is not root-caused. The
    shipped log line (`6817dd38`) only makes a recurrence diagnosable; it does not fix or explain the failure.
  - **`ISS-SEALFIREFOXGPUCOST-9.13.0-001` (`open`, UNEXPLAINED, owner-accepted disclosed carry to v9.13.x under "Accept as carries").** The Seal
    WebGL driver frame cost failed once on Windows Firefox at `571b4db1` (p95 23.000 ms against the 16.7 ms budget)
    right after a host-gate wait with load not recorded; it passed at `8eb55434`, and no root cause, fix or
    deliberate-load re-proof exists.
  - **`ISS-REBUILDLATECADENCE-9.13.0-001` (`open`, probable cause identified but not proven, owner-accepted disclosed carry to v9.13.x).** In the Ubuntu
    WebKit full run at `172a1259` (`1 failed`, `1 skipped`, `6 did not run`, `193 passed (18.7m)`), V17 item 4 (`rebuild-job-evidence.spec.ts:1289`, "enough
    late polls to judge the 5 s cadence") recorded 2 late polling gaps in the 63-85 s window where at least 3 are required. The recorded
    attachment holds 35 polls, 28 early gaps with a median of 2.0335 s, late gaps of 5.052 s and 5.047 s and the rebuild still
    running at 85 s, **and one early gap of 0.236 s, far below the 2 s design interval**. An earlier version of this note said
    every measured interval was on design; that was false. The unchanged test failed again at `9df382eb` on an unloaded
    machine (`1 failed`, `193 passed`), with polling gaps of -0.023 s and -0.009 s; a negative gap means the test's own wall
    clock (`Date.now()`) went backwards. A direct measurement then found the Ubuntu WSL wall clock stepping by about 1.7 s in
    both directions while the Windows clock was about 1.5 to 1.6 s off a public NTP server and the Windows time service was
    stopped; that the Windows clock and the Linux NTP client disagreed, and so pulled the same clock to two different times, is
    an inference. After the Windows clock was resynchronized, a clock log kept through the whole run showed 0 steps and the
    unchanged test passed at `9df382eb` (`1 skipped`, `200 passed (24.9m)`), after one attempt had been refused at the
    frame-rate admission check before any test ran. **The probable cause is a stepping wall clock on the test machine. It is not
    proven**: one passing run does not establish it, and a model of two backward steps reproduces the `9df382eb` failure
    exactly but the `172a1259` one only approximately. The id stays open because the test and the app's polling code
    (`rebuildJobController.ts`) still read a wall clock (`Date.now()`) and nothing in the runner checks the clock. The owner
    ruled, verbatim: "My decision: prioritize release and accept carry to next release if not critical". Gojo assessed it as
    not critical (no security, data or availability effect). It is not fixed.
  - **`ISS-REBUILDCANCELRACE-9.13.0-001` is fixed** (`aaccff04`, a test-assumption defect, Megumi `approved` 2026-12-17).
  - **Six `accepted-p3` follow-ups** (owner-accepted as disclosed carries to v9.13.x on 2026-12-17; not listed below):
    `ISS-CORTEXKEYHERMETIC-9.13.0-P3-001` (a health test depends on an ambient `DZP_CORTEX_KEY`),
    `ISS-PYTESTTEMPROOT-9.13.0-P3-001` (the Windows release runner should use a run-unique pytest temporary root),
    `ISS-FRESHCLONEPROOFCFG-9.13.0-P3-001` (a fresh Ubuntu matrix clone keeps no generated Playwright proof config),
    `ISS-WEBKITLOADINWSL-9.13.0-P3-001` (the WebKit deliberate-load evidence was generated host-side only),
    `ISS-COPYTRACETIMING-9.13.0-P3-001` (the copy-click-to-screenshot time was not extracted from the trace) and
    `ISS-FULLPAGEFIXEDCHROME-9.13.0-P3-001` (full-page evidence screenshots paint the fixed header and status bar mid-page).
- **Found by Megumi's review of the consumer-install fix (2026-12-18).** The owner accepted these six as carries to v9.13.x
  (verbatim, "Approve and keep working"); none is fixed.
  - **`ISS-RESETNOPYWIN32-9.13.0-P2-001` (`open`, P2, owner-accepted disclosed carry).** On Windows, without
    `requirements-enc.txt` installed, the terminal owner-password reset is refused with a misleading message. Install
    `requirements-enc.txt` first.
  - Five `accepted-p3` follow-ups (not listed below): `ISS-UIENCROUTEHINT-9.13.0-P3-001`, `ISS-ENCPYCPARSER39-9.13.0-P3-001`
    (`requirements-enc.txt` pins `pycparser` 3.0, which needs Python 3.10 or later, so that file cannot be installed on
    Python 3.9), `ISS-DISTROIGNORESTATE-9.13.0-P3-001`, `ISS-BRAINREQHASH-9.13.0-P3-001` and `ISS-REQCOVERAGEBLIND-9.13.0-P3-001`.
  - **`ISS-FASTEMBEDPY313-9.13.0-P3-001` (`open`, P3, owner-accepted disclosed carry to v9.13.x).** `requirements-brain.txt` pins
    `fastembed` 0.3.6, whose PyPI metadata says `requires_python` is "<3.13,>=3.8.0", so the documented Cortex install
    (`requirements-brain.txt`, which the Cortex UI install also uses) does not install on Python 3.13 or later. The same pin
    shipped in v9.12.1. This release corrects the documented range for Cortex and the Cortex UI to Python 3.9 to 3.12 and does
    not change the pin; the range for the protocol tooling that does not need `fastembed` is not narrowed. The Ubuntu proof
    runs in this changelog used Python 3.13.15 for the test suite; they do not show that the documented Cortex install works
    there.
  - **`ISS-BALLASTCALIBRATION-9.13.0-P3-001` is fixed** (2026-12-21, `approved`). A maintainer test fixture refused to run on a
    machine faster than its calibration. Its size cap was raised inside the unchanged 1 GiB limit. The test does not ship.
- **From the 2026-12-18 CodeRabbit review (10 ids, all `open`).** The owner ruled, verbatim: "If the code rabbit issues are not
  critical carry forwards and log". None is fixed.
  - Four ids hold the 264 noncritical findings, one per reviewed part: `ISS-CRPARTONECARRY-9.13.0-P3-001`,
    `ISS-CRPARTTWOCARRY-9.13.0-P3-001`, `ISS-CRPARTTHREECARRY-9.13.0-P3-001` and `ISS-CRPARTFOURCARRY-9.13.0-P3-001`.
  - `ISS-RESEARCHSTOREGATE-9.13.0-P2-001`: a Saved investigations change made during a restore can be refused or lost.
  - `ISS-ENCGATEFOURKEY-9.13.0-P2-001`: the UI cannot set a lost key for an encrypted store; use the terminal command.
  - `ISS-RESETMEMEXPORT-9.13.0-P2-001`: a reset in the UI makes a verified database backup but no separate memory export.
  - `ISS-ENCHOLDCURRENCY-9.13.0-P2-001`: the encryption high-water repair does not recheck the backup just before it runs.
  - `ISS-UPGRADEDEADPEER-9.13.0-P3-001`: on a shared store, a deleted project's registration blocks `upgrade-schema`.
  - `ISS-REVIVEFIRSTCALLER-9.13.0-P3-001`: the local revive endpoint gives a pending sign-in grant to the first local caller;
    an enrolled store still requires the owner password.
- **Open P2 (3), owner-moved to v9.13.x** (see "Deferred to v9.13.x"): `ISS-M7STARTTIME-9.13.0-P2-001`, `ISS-MSIXAPPDATAVIRT-9.13.0-P2-001`, `SEC-CORTEXRELOCGUARDGAP-9.13.0-P2-001`.
- **Owner-dispositioned skip carries** (see "Release verification and disclosed carries"):
  `ISS-LEGACYPARITYSKIP-9.13.0-001` and `ISS-SKIPANCHORCONSUMED-9.13.0-001` are `accepted-p3` (not listed below;
  the owner chose, verbatim, "Close to match (Recommended)") and `ISS-POSIXCIPROOF-9.13.0-001` is `deferred`.
- **Maintainer-only frontend dependency advisories** (`ISS-FRONTENDDEVDEPAUDIT-9.13.0-001`, `accepted-p3`, owner choice,
  verbatim, "Accept, fix in v9.13.1 (Recommended)"; release-note sentence as written by Megumi): "Known issue (accepted, P3): `npm audit` on the maintainer-only frontend build tree (frontend/cortex-ui) reports 5 advisories (3 high, 2 moderate) in development-only packages (vite, vitest, jsdom/undici, source-map-js); none are present in the shipped Cortex UI bundle or run on consumer installs (`npm audit --omit=dev` reports 0), and the dependency bump is scheduled for v9.13.1."
- **`deferred` (3)**: `ISS-CORTEXCOSTESTIMATE-9.13.0-P3-001`, `ISS-CORTEXUINAVICONS-9.13.0-001`, `ISS-POSIXCIPROOF-9.13.0-001`.
- **`re-review` (11, fix delivered, review closure pending)**: `ISS-AUTHBOOTSTRAPLOOP-9.13.0-001`, `ISS-CORTEXINDEXBLOCKSUI-9.13.0-001`, `ISS-E2EDYNIMPORTEXT-9.13.0-001`, `ISS-E2EMODALSPEC-9.13.0-002`, `ISS-INSTALLLOCKRACE-9.13.0-001`, `ISS-LEGACYRESTORECONSENT-9.13.0-001`, `ISS-LONGLINESECRETSCAN-9.13.0-001`, `ISS-POSTREADYACLLOOP-9.13.0-P3-001`, `ISS-STRAYLIVEINSTALL-9.13.0-001`, `ISS-TESTCOLLECTIONGAP-9.13.0-001`, `SEC-CORTEXTHROTTLE-9.13.0-P3-001`.
- **`open` P3 (84)**: `CODE-CONFIGGROUPLAYER-9.13.0-P3-002`, `CODE-HARNESSLEASECONSUME-9.13.0-P3-001`, `CODE-LANEINSTALLGUARD-9.13.0-P3-001`, `CODE-LANEINSTALLGUARD-9.13.0-P3-003`, `CODE-LANEINSTALLGUARD-9.13.0-P3-005`, `CODE-LOOPGUARDPINSLACK-9.13.0-P3-001`, `CODE-PRESSUREBASELINEZERO-9.13.0-P3-001`, `CODE-PRESSURECOUNTEDWORKLOAD-9.13.0-P3-001`, `CODE-T76STALESPECS-9.13.0-P3-001`, `CODE-T76STALESPECS-9.13.0-P3-002`, `CODE-T76STALESPECS-9.13.0-P3-003`, `CODE-T76STALESPECS-9.13.0-P3-004`, `CODE-T76STALESPECS-9.13.0-P3-005`, `CODE-TERMINALRESETLENGTH-9.13.0-P3-001`, `CODE-VAULTRESTOREFOCUS-9.13.0-P3-001`, `ISS-BALLASTCALIBRATION-9.13.0-P3-001`, `ISS-CANCELNOTDELIVERED-9.13.0-P3-001`, `ISS-CEILINGREASONDROP-9.13.0-P3-001`, `ISS-CONNCLOSECOVER-9.13.0-P3-001`, `ISS-CRASHLEDGERFOLLOWUPS-9.13.0-P3-001`, `ISS-DRAGGINGREFSTUCK-9.13.0-P3-001`, `ISS-ENDWAITFOLLOWUPS-9.13.0-P3-001`, `ISS-FASTEMBEDPY313-9.13.0-P3-001`, `ISS-FLIGHTRECFOLLOWUPS-9.13.0-P3-001`, `ISS-KEEPWARMRESTART-9.13.0-P3-001`, `ISS-LAZYBOUNDARYCOPY-9.13.0-P3-001`, `ISS-LOGINGAPMARGIN-9.13.0-P3-001`, `ISS-M7STARTUPTAIL-9.13.0-P3-001`, `ISS-MACOSCUTOVERUNLOCK-9.13.0-P3-001`, `ISS-MEDIUMSTATUSWALLM2-9.13.0-P3-001`, `ISS-PAUSEDLIMITCOPY-9.13.0-P3-001`, `ISS-PRESSHARNESSFOLLOWUPS-9.13.0-P3-001`, `ISS-PRESSURECRITLASTLEVEL-9.13.0-P3-001`, `ISS-PRESSUREMARGINOBS-9.13.0-P3-001`, `ISS-PRESSUREMEASFOLLOWUPS-9.13.0-P3-001`, `ISS-PRESSUREVIEWPHASEGATE-9.13.0-P3-001`, `ISS-PREWARMLOCKEDVAULT-9.13.0-P3-001`, `ISS-REAUTHSESSIONORDER-9.13.0-P3-001`, `ISS-SINGLEFLIGHTEXITDOC-9.13.0-P3-001`, `ISS-STATUSLANEHYGIENE-9.13.0-P3-001`, `ISS-STOPCAUSECOUPLING-9.13.0-P3-001`, `ISS-STOREONLYDIMRESID-9.13.0-P3-001`, `ISS-VALSTATETRACKED-9.13.0-P3-001`, `ISS-WRITEINTENTREADS-9.13.0-P3-001`, `SEC-ADMISSIONREFUSALAGE-9.13.0-P3-001`, `SEC-AGENTSMD-9.13.0-P3-003`, `SEC-AGENTSMD-9.13.0-P3-007`, `SEC-ARGONNODEADLINE-9.13.0-P3-001`, `SEC-COPYCLIPBOARDGETTHROW-9.13.0-P3-001`, `SEC-COPYCORRIDREFUSE-9.13.0-P3-001`, `SEC-COPYPATHINVISIBLEOTHER-9.13.0-P3-001`, `SEC-CORTEXLAYERMIGRATE-9.13.0-P3-001`, `SEC-CORTEXLAYERPATHHARD-9.13.0-P3-001`, `SEC-CORTEXLAYERTOCTOU-9.13.0-P3-001`, `SEC-CORTEXRELOCIDENTITY-9.13.0-P3-001`, `SEC-CORTEXUI-9.13.0-P3-022`, `SEC-E2ECOPYEVIDENCE-9.13.0-P3-001`, `SEC-FRESHNESSWALKCOST-9.13.0-P3-001`, `SEC-IDGOVWRITERBINDING-9.13.0-P3-001`, `SEC-INDEXADMISSION-9.13.0-P3-003`, `SEC-INDEXADMISSION-9.13.0-P3-006`, `SEC-INDEXADMISSION-9.13.0-P3-007`, `SEC-INDEXLOCKPIDSHAPE-9.13.0-P3-001`, `SEC-INFLIGHTMARKERPIDCOERCE-9.13.0-P3-001`, `SEC-INPUTBOUNDRESID-9.13.0-P3-001`, `SEC-INSTALLLOCKRELEASE-9.13.0-P3-001`, `SEC-INSTALLLOCKRELEASE-9.13.0-P3-002`, `SEC-KEYRINGGUARDCOVER-9.13.0-P3-001`, `SEC-KEYRINGSHAREDSLOT-9.13.0-P3-002`, `SEC-KEYRINGSHAREDSLOT-9.13.0-P3-003`, `SEC-KILLEDSERVICEINDEXLOCK-9.13.0-P3-001`, `SEC-KILLEDSERVICEINDEXLOCK-9.13.0-P3-004`, `SEC-LEASEGUARDFALLBACK-9.13.0-P3-001`, `SEC-LEASEROOTCHECKS-9.13.0-P3-001`, `SEC-LEASEROOTTAGPOLICY-9.13.0-P3-001`, `SEC-LEASEWATCHDOGRACE-9.13.0-P3-001`, `SEC-MACOSROLLBACKLOCK-9.13.0-P3-001`, `SEC-REALSTORETESTPLATFORM-9.13.0-P3-001`, `SEC-REAPRACEREAL-9.13.0-P3-001`, `SEC-REAPSPYPATH-9.13.0-P3-001`, `SEC-REBUILDJOBUI-9.13.0-P3-001`, `SEC-RECORDROTATION-9.13.0-P3-002`, `SEC-RECORDROTATION-9.13.0-P3-003`, `SEC-SEALPACINGGATE-9.13.0-P3-003`.
- **`open`, no severity tag (102)**: `FEAT-AGENTSMD-9.13.0-001`, `IMPL-CORTEXUICLAIMS-9.13.0-001`, `IMPL-CORTEXUIPUBLISH-9.13.0-001`, `ISS-ADDTOINVESTIGATIONCUE-9.13.0-001`, `ISS-AMBIENTGEN2PAUSE-9.13.0-001`, `ISS-BACKUPBUSYTIMEOUT-9.13.0-001`, `ISS-BELOWNORMALCHILDSTART-9.13.0-001`, `ISS-BRAINLOADONLY-9.13.0-001`, `ISS-CAPACITYLEASE-9.13.0-001`, `ISS-COPYLABELINALERT-9.13.0-001`, `ISS-COPYREANNOUNCETEST-9.13.0-001`, `ISS-CORTEXLAYERDOCS-9.13.0-001`, `ISS-CORTEXMIRROREMPTY-9.13.0-001`, `ISS-CORTEXSTARTUPSTATE-9.13.0-001`, `ISS-CORTEXUIAUDIT-9.13.0-001`, `ISS-CRASHLEDGER-9.13.0-001`, `ISS-DELETEBOUNDARYLIBCALL-9.13.0-001`, `ISS-DOCTORSTRICTCEILING-9.13.0-001`, `ISS-DZPPYUNPROTECTED-9.13.0-001`, `ISS-E2EORPHANPEPPERS-9.13.0-001`, `ISS-E2ESEEDGATE-9.13.0-001`, `ISS-EMBEDDERSHIPMEASURE-9.13.0-001`, `ISS-FASTEMBEDPY313-9.13.0-001`, `ISS-FILEINTEGRITYSTALE-9.13.0-001`, `ISS-FIREFOX1440RESTORE-9.13.0-001`, `ISS-FOLDERMOVE-9.13.0-001`, `ISS-GATE4CEILING-9.13.0-001`, `ISS-GITBASHPATHAUDIT-9.13.0-001`, `ISS-HARNESSSTUBS-9.13.0-001`, `ISS-HEALTHFRESHWALK-9.13.0-001`, `ISS-HEALTHLATENCY-9.13.0-001`, `ISS-HEARTBEATAFTERRELEASE-9.13.0-001`, `ISS-HOOKCOREUTILS-9.13.0-001`, `ISS-INDEXACTIVITYDOC-9.13.0-001`, `ISS-INDEXHOOKGITCONSOLE-9.13.0-001`, `ISS-INSTALLLOCKTWOPROC-9.13.0-001`, `ISS-KEYRINGFLOOD-9.13.0-001`, `ISS-KEYRINGSHAREDWRITERS-9.13.0-001`, `ISS-LAUNCHERMEASURESET-9.13.0-001`, `ISS-LEASECODEUI-9.13.0-001`, `ISS-LEASEINTERRUPTORPHAN-9.13.0-001`, `ISS-LEASETESTISOLATION-9.13.0-001`, `ISS-LEASETICKETNAMEUNIQ-9.13.0-001`, `ISS-LEASETRANSIENTREAD-9.13.0-001`, `ISS-LEASEWAITERUNIONFAIL-9.13.0-001`, `ISS-LEASEWRITEOSERROR-9.13.0-001`, `ISS-LOADDISCSELFMATCH-9.13.0-001`, `ISS-LOADINGANIM-9.13.0-001`, `ISS-LONGCHUNKEMBED-9.13.0-001`, `ISS-LOOPDEBTSWEEP-9.13.0-001`, `ISS-LOOPLAGGUARD-9.13.0-001`, `ISS-MCBANNERCONTRAST-9.13.0-001`, `ISS-OFFLOADCEILINGS-9.13.0-001`, `ISS-PALETTEAXEBACKDROP-9.13.0-001`, `ISS-PENDINGRELEASEDRAIN-9.13.0-001`, `ISS-PERMHEALTHCOST-9.13.0-001`, `ISS-POPOVEREVIDENCE-9.13.0-001`, `ISS-POSIXCLONESTALE-9.13.0-001`, `ISS-POSIXPROOFUNTRACKED-9.13.0-001`, `ISS-POSIXRUNNER-9.13.0-001`, `ISS-POSTURELANE-9.13.0-001`, `ISS-PREFS409STORM-9.13.0-001`, `ISS-PRESSUREBETWEENWINDOWS-9.13.0-001`, `ISS-PRESSUREREALPROBE-9.13.0-001`, `ISS-PRESWAPOUTLIER-9.13.0-001`, `ISS-REBUILDCANCELREFLOW-9.13.0-001`, `ISS-REBUILDCHIPSLOWBAND-9.13.0-001`, `ISS-REBUILDCONFLICTSIGNIN-9.13.0-001`, `ISS-REBUILDITEM11HEALTH-9.13.0-001`, `ISS-REBUILDVISIBILITYCADENCE-9.13.0-001`, `ISS-RECALLRECENCY-9.13.0-001`, `ISS-REFLOWLOADTIMING-9.13.0-001`, `ISS-REMEMBERWRITETIMEOUT-9.13.0-001`, `ISS-RENDERCOSTLONGTASK-9.13.0-001`, `ISS-RESOURCEGATEDOCS-9.13.0-001`, `ISS-SEALFALLBACKCOST-9.13.0-001`, `ISS-SESSIONSTARTPARITY-9.13.0-001`, `ISS-SHARINGTESTOSNAME-9.13.0-001`, `ISS-SHELLCONNECTLATENCY-9.13.0-001`, `ISS-SKIPCOUNT-9.13.0-001`, `ISS-STAGEDREVIEWFILING-9.13.0-001`, `ISS-STALEREFINTERRUPT-9.13.0-001`, `ISS-STEADYSTATEWALK-9.13.0-001`, `ISS-SUITEHEAPGROWTH-9.13.0-001`, `ISS-T76THREEBROWSER-9.13.0-001`, `ISS-TOPNAVWEBKIT768-9.13.0-001`, `ISS-TOURRECURRENCE-9.13.0-001`, `ISS-TRANSFEREXPORTSPAWN-9.13.0-001`, `ISS-UNIONBSOD-9.13.0-001`, `ISS-UNIONSTATEWRITE-9.13.0-001`, `ISS-WEBKITCONTINUECLOCK-9.13.0-001`, `ISS-WEBKITENROLLTIME-9.13.0-001`, `ISS-WEBKITMODALFOCUS-9.13.0-001`, `ISS-WEBKITREBUILDCOMPOSITOR-9.13.0-001`, `ISS-WEBKITREBUILDWAIT-9.13.0-001`, `ISS-WORKTREEINSTALLDIR-9.13.0-001`, `ISS-WORKTREEJUNCTION-9.13.0-001`, `ISS-X5HARNESSRATE-9.13.0-001`, `LL-WORKTREEJUNCTION-9.13.0-001`, `SEC-CORTEXUI-9.13.0-029`, `SEC-PUBLICBRANCH-9.13.0-001`, `SEC-UIDESIGN-9.13.0-015`.

#### Notes

- **Test evidence (August checkpoint, historical)**: frontend (`npx vitest run`) 2,314/2,314 passed at that
  checkpoint (up from 77 files/2,092 tests at Phase 4 close); `npx tsc -b` clean. Backend `tests/cortex_ui/`
  833 passed/83 skipped at the same point. The union-only order-dependence disclosed then,
  `BUG-TESTORDER-9.13.0-001`, was root-caused and fixed on 2026-08-24 (see Known Issues). The final candidate's
  figures are in "Release verification and disclosed carries".
- **Packaged Cortex UI.** The distribution manifest includes the Cortex service,
  launcher, runtime requirements, and compiled frontend assets in `cortex_ui/service/static/`.
  The release workflow verifies the bundle, third-party notices, browser evidence, and staged
  distribution. The earlier backend-only packaging description predates these additions.
- **Sukuna adversarial review**: the August 119-commit branch scope (`179ca76`..`b2b1920`) was ratified at that
  checkpoint. The final candidate delta (`a5dee324`..`771f1d1b`) was reviewed on 2026-12-16 and ratified with
  conditions (no P0 or P1); Sukuna's final read-only review of `9df382eb` ratified the committed text with carries (corrected in this text), and his consumer-benefit audit of that commit was BLOCKED, now addressed (see "Review" above). A review of the release commit is a release gate and is not claimed here.
- Sukuna-implemented cascade (System Update Adversary), Gojo-coordinated, USER-approved.
- **Residual-file checklist for external installations** (Gojo solo recon, 2026-09-04, USER-directed;
  full report `.protocol-state/recon/2026-09-04-gojo-dzp-directory-recon.md`). None of the residue
  found in the canonical dev repo ships — the publish manifest is an allowlist — but every class
  below recurs in any installation that runs the protocol for months. Operators of external DZP
  installations should check each item; **every cleanup requires the installation owner's
  authorization**, and nothing here is deleted automatically by any DZP tool:
  1. `.protocol-state/backups/` grows without a retention policy (the canonical repo measured
     ≥5,700 files / ≥218 MB across ten months). Prune with owner authorization, and only after checking that
     another restore point holds the same content: git and `.protocol-state/snapshots/` do not cover every
     backup (database dumps such as `db-snapshot.sql`, for example, are in neither).
  2. Ad-hoc `*.bak*` / `*.backup.*` / `*.pre-*` copies left beside their originals (including
     hand-made copies of the Cortex engine under `.protocol-state/brain/`). Delete only after
     confirming that git or another copy holds the content of the backup itself. A commit of the original
     path (`git log -1 -- <original>`) does not show that: compare the backup with the committed file first.
  3. Older builds may leave `.protocol-state/cortex-ui-launcher.*.json` behind.
     Locate the active install's launcher directory with
     `python dzp.py cortex-ui --print-launcher-dir` and follow the
     [Cortex Data Safety guide](docs/guides/CORTEX_DATA_SAFETY.md) before handling launcher files.
  4. A stale `.protocol-state/brain/cortex-snapshot.md` (the human-readable Cortex export an
     external auditor reads). Regenerate with `python dzp.py event toji-snapshot` before any audit;
     the transfer chain does not refresh it (`BUG-CORTEXSNAPSHOTRECALL-9.13.0-001`).
  5. A stale build stamp (`cortex_ui/service/BUILD_INFO.json` behind HEAD): rebuild with
     `python scripts/distro/build_cortex_ui_assets.py`; `--check` reports staleness (AMD10-17).
  6. Registered-but-abandoned git worktrees (`git worktree list`): remove any `node_modules`
     junction with `cmd /c rmdir` BEFORE `git worktree remove` (`LL-WORKTREEJUNCTION-9.13.0-001`).
  7. Un-folded `.protocol-state/pending-appends/` records: fold into the protected records; never
     delete (they are the only narrative of the work until folded).
  8. Cortex data belongs OUTSIDE the project (`%LOCALAPPDATA%/dzp-cortex/<install-id>/` or the
     XDG equivalent). Any `*.db`, model, or `index.lock` file inside the repo is a misconfiguration
     (a leaked `DZP_CORTEX_DATA_DIR`), not a residue to keep.
  9. Inside that Cortex data root, four residue classes the Cortex creates itself: (a) migration
     safety copies `brain.db.pre9_*.bak` / `brain.db.bak-PRE-v9.9.4-*` / `*.pre-encrypt.*.bak`
     accumulate per install and are never pruned (the canonical machine held 22 copies, ~970 MB);
     (b) 0-byte `<sha256(repo)[:12]>` install dirs appear for every transient repo path a Cortex
     command ran in (deleted worktrees, candidate trees outside an OS temp root —
     `ISS-WORKTREEINSTALLDIR-9.13.0-001`); (c) `dzp-e2e-*` Playwright install groups can survive
     teardown with only a `control/` folder when the service still held `control.db` open; (d) a
     root-level `dzp-cortex/index.log` full of `index hook failed` lines means the PostToolUse
     auto-index hook has never run on that machine (`ISS-INDEXHOOKNULL-9.13.0-001`) — indexing then
     depends entirely on `/session update`/`/session end`. Delete (a)–(c) only with owner
     authorization; keep `_preserved-*` safety copies until the encrypted DB has survived a release.
- **`SEC-CORTEXUICONFIGCONFLATION-9.13.0-001` closed — the `cortex-ui` launcher now builds the
  REAL Cortex configuration (train row A8.1).** Every real `python dzp.py cortex-ui` invocation
  previously threaded the raw `protocol.config.yaml` dict straight into `create_app()`/every
  `default_*_resource_factory()`, never calling `cortex.config.load()` — the ONLY reader of
  `.protocol-state/brain/brain.config.yaml` (already used by the standalone `brain` CLI). An
  operator's `encryption.enabled: true`, custom `data_dir:`, or `install_group:` was **silently
  ignored** by the Cortex UI service specifically, even though the same file was fully honoured
  by every other Cortex entry point — confirmed live: `/api/v1/health` reported
  `encryption_status: disabled` against a repo config that enabled it. `cortex_ui.launcher.main()`
  now resolves the merged config exactly once (`cortex.config.load(repo_root)` overlaid with ONLY
  the `cortex_ui.*` keys from `protocol.config.yaml`) and threads the identical object to every
  downstream consumer — the launcher's own per-instance state/secret paths (A6.3) AND
  `create_app()`. A malformed `brain.config.yaml` now refuses loudly (`[cortex-ui] REFUSED: ...`)
  rather than silently falling back to defaults. **Disclosed, user-visible, one-time behavior
  change**: an operator who already set a custom `data_dir:`/`install_group:` in
  `brain.config.yaml` — previously honoured by the standalone `brain` CLI but silently ignored by
  `cortex-ui` — will see the Cortex UI service relocate to the correct, CLI-consistent data root
  the first time this fix reaches them. This is the fix working as intended, not a reset: no data
  is deleted, and `brain status`/`brain query` already pointed at that same location. See
  `docs/guides/DZP_CORTEX.md` §7/§10 for the operator-facing note. Megumi Tier-3 `@approved-with-
  conditions`, zero P0/P1/P2 — `SEC-CORTEXUICONFIGCONFLATION-9.13.0-001` (approved) closed via the
  newly minted `SEC-CORTEXUICONFIGMERGE-9.13.0-001` (approved) control.
- **`SEC-STEPUPDEADPID-9.13.0-001` closed (approved) — `--show-stepup` now refuses a stale
  secret-delivery payload from a dead/superseded launcher instance**, checking
  `is_launcher_running()` before ever reading (let alone printing) a pending step-up code or
  bootstrap URL; the stale payload file itself is left untouched on refusal so a later, genuinely-
  running instance's own fresh delivery is never pre-empted. One disclosed, accepted P3 residual:
  `SEC-STEPUPSTALECORRELATE-9.13.0-001` (`accepted-p3`) — the liveness gate proves *some* instance
  is running for the install, not that the *specific* process which wrote the pending delivery
  still is, since neither file cross-references the other's PID; assessed non-exploitable under
  this module's single-owner, loopback-only trust model (a stale delivery's server-side redemption
  state dies with its originating process regardless).

---

### Deferred to v9.13.x

The v9.13.0 release scope is the Cortex browser UI and the Cortex indexing resource-pressure fix
(AMD10-163). The owner's scope directive of 2026-11-18, verbatim: "I do order that 9.13.0 ship with browser and
current performance bug fix and everything else will be pushed as 9.13.x". On 2026-11-30 the owner chose "Move all
to 9.13.x" for the leftover owner-queue items. These eleven recorded deferrals remain open for v9.13.x, and the
not-yet-terminal ids listed under Known Issues are carried with them.

- `ISS-TRANSFEREXPORTSPAWN-9.13.0-001` — session transfer export behavior on encrypted installs.
- `ISS-SESSIONSTARTPARITY-9.13.0-001` — session-start behavior across entry points.
- `ISS-MSIXAPPDATAVIRT-9.13.0-P2-001` — data-path handling under the MSIX desktop app.
- `ISS-POSIXRUNNER-9.13.0-001` — POSIX and Python 3.13 test runner coverage.
- `ISS-FASTEMBEDPY313-9.13.0-001` — FastEmbed dependency compatibility with Python 3.13.
- `ISS-DELETEBOUNDARYLIBCALL-9.13.0-001` — deletion-boundary guidance for library calls.
- `ISS-DZPPYUNPROTECTED-9.13.0-001` — protection guidance for `dzp.py`.
- `ISS-FILEINTEGRITYSTALE-9.13.0-001` — currency of the file-integrity guidance.
- `SEC-CORTEXLAYERTOCTOU-9.13.0-P3-001` — Cortex local configuration file validation.
- `SEC-CORTEXRELOCGUARDGAP-9.13.0-P2-001` — install checks when overriding the Cortex data directory.
- `ISS-CORTEXMIRROREMPTY-9.13.0-001` — empty Cortex backup mirror.
- `ISS-LOOPDEBTSWEEP-9.13.0-001` — audit timeline and gate-audit reads and
  key-status lookups can still delay the Cortex UI event loop. The owner
  moved this work to v9.13.x so SIEM pagination and the diagnostics worker
  changes can be reviewed and measured together.
- `ISS-M7STARTTIME-9.13.0-P2-001` — the last M7 synthetic warm-start run
  exceeded the 4-second startup target, with all three runs above 5 seconds.
  The owner moved startup tuning and remeasurement to v9.13.x to keep this
  cut focused on the browser UI and indexing resource-pressure fix.

## [9.12.1] - 2026-08-08

### PATCH — Release-gate self-enforcement (`IMPL-SUKUNAGATE-9.12.1-001`) + stamp-linter alt-banner currency tightening (`IMPL-STAMPLINT-9.12.1-001`) + secret-scanner distro-context false-alarm fix (`BUG-SCANTOP-9.12.1-001`) + platform-idiom fold-in (`SEC-STATE-9.12.1-001`) + first consumer delivery of `BUG-CORTEXTRIGGER-9.12.0-001`

v9.12.1 closes the disclosed enforcement gap in `protocol/SUKUNA-REPORT.md`'s own accumulation
policy (rule 4, added 2026-08-07 while closing `TOJI-DOCS-9.12.0-012`), tightens the stamp linter's
Type 15 alt-banner check from presence-only to currency-checked, fixes a distro-publish-context false
alarm in the protected-records secret scanner, folds two more sites onto the project's standard
`os.name == "nt"` platform idiom, and ships `BUG-CORTEXTRIGGER-9.12.0-001` (committed to the v9.12.0
branch at `0461031`, after that release's own cascade had already shipped) to consumers for the first
time. Four independent items (Batches A/B/C, `session_20260808_114849`), all Yuuji TDD + Megumi
Tier-2 `@approved`, zero P0/P1/P2.

#### Added

- **`IMPL-SUKUNAGATE-9.12.1-001` — mechanical enforcement of SUKUNA-REPORT.md accumulation-policy
  rule 2**: new standalone gate `scripts/distro/check_sukuna_report_currency.py`. Reads the current
  `protocol_version`, locates that version's `## [X.Y.Z]` section in this file, and — if that section
  carries a `#### Fixed` or `#### Security` sub-heading (a genuine patch, not a pure version-stamp
  cascade) — requires a matching `## vX.Y.Z ...` header in `protocol/SUKUNA-REPORT.md`. Silent pass
  when there is nothing to check (no section yet, or a section with neither sub-heading). Wired as a
  new `required: true` step into BOTH `pre-release` and `pre-publish` in
  `.protocol-state/script_dependencies.yaml`, both of which carry event-level `fail_soft: false` (a
  real hard release gate, not merely logged) — proven wired via 4 dedicated tests
  (`TestReleaseGateWiring`) that read the actual YAML, RED before the wiring edit and GREEN after.
  Closes the exact silent-skip failure that recurred for 8 consecutive releases (v9.9.5 → v9.12.0)
  before the accumulation policy was written down. This release is the first to be governed by the
  gate it introduces — see the matching `## v9.12.1 PATCH MANIFEST` entry in
  `protocol/SUKUNA-REPORT.md`, added in the same cascade step so the gate does not fail-close on its
  own author.
- **Type 15c — `ALT-BANNER-STALE`** (`scripts/distro/check_version_stamps.py`): `_T15_ALT_BANNER_RX`
  now captures the version an alt-banner (`[SKILL]`/bare/offline-reference HTML-comment banners)
  names as a `alt_ver` group; `_scan_type15()` currency-checks it against the current protocol
  version instead of only checking presence. Closes a disclosed limitation (dev-notes.md, 2026-08-07):
  before this, an alt-banner's mere presence silenced Type 15 regardless of the version it carried,
  and no other type's regex matches the alt-banner HTML-comment shape at all.

#### Fixed

- **`BUG-CORTEXTRIGGER-9.12.0-001` — first consumer delivery**: the Windows detached-Cortex-chain
  console-window suppression fix (committed to this branch's parent at `0461031`, after v9.12.0's own
  release cascade had already shipped) reaches consumers for the first time via this patch. Also
  hardened this release: `tests/brain/test_cortex_no_window_creationflags.py`'s AST fail-closed guard
  closed the two non-blocking gaps Megumi's original review flagged — `**kwargs`-unpack identity
  (only a genuine `**_no_window_kwargs()` call now satisfies the exemption, not any bare `**unpack`)
  and spawn-form scope (widened from `subprocess.run`-only to also cover `Popen`/`call`/
  `check_output`/`check_call`/`os.system`, the last always-flagged since it has no kwarg surface to
  carry `creationflags` at all). Test-only — no production code touched. 13→18 tests, all green.
- **`BUG-SCANTOP-9.12.1-001`** — `scripts/scan_protected_records.py`'s `.dzp-domain/domain.record.md`
  out-of-scope premise ("untracked, no git blob") is true in the dev repo but false in the separate
  `distro/` publish worktree, which intentionally tracks it as a clean starter materialized
  byte-identical from `.dzp-domain/domain.record.template.md` at publish time — a real false alarm
  (full `PREMISE BROKEN` escalation) for a deliberate, verified-clean state. Fix: a new
  `premise_broken_clean_starter` classification compares both sides via `staged_blob()` (git-index
  reads, autocrlf-safe) and prints a non-escalating `INFO:` line only when the tracked content is
  byte-identical to its known template; any divergence, missing mapping, or unreadable
  template/blob falls through unchanged to the full escalation (fails toward escalation on any
  doubt — the tripwire is not weakened, only its wording narrows for the one verified-clean case).

#### Security

- **`SEC-STATE-9.12.1-001`** — `.protocol-state/brain/cortex/crypto.py:106`
  (`_harden_windows_acl()`) and its documented twin `.protocol-state/attestation.py:161` folded from
  `sys.platform != "win32"` onto the project's standard `os.name != "nt"` idiom, closing a
  live-spoof-immunity gap for these two sites (Megumi's BUG-CORTEXTRIGGER-9.12.0-001 review,
  recommendation 3); proven via tests that force `os.name="nt"` while simultaneously spoofing
  `sys.platform="linux"` and assert hardening still ran. Companion, same review: `creationflags=
  subprocess.CREATE_NO_WINDOW` added to `scripts/idgov/identity.py:86`'s `icacls` call (not
  reachable from a detached context today; consistency hardening). An 11-site residual
  `sys.platform`/`platform.system()` sweep across `.protocol-state/` and `scripts/` was reviewed and
  **deferred** (Megumi: equivalence holds at all 11, but 7 are deliberately left alone — legitimate
  test-isolation monkeypatches would break — and the remaining 4 sit in the sealed, untested-path
  `PLAN-CORTEX-RECOVERY-001` R1 subsystem); tracked as a future SEC-STATE-class disposition round.

#### Changed

- 11 stale `docs/reference/offline/**` and `protocol/skills/gojo/gojo-tier-validation.md` alt-banner
  version stamps (found by the tightened Type 15c check) brought current to v9.12.0 pre-cascade, then
  v9.12.1 in this cascade step. Content-reviewed before stamping, not blindly bumped: the 9 offline
  topic guides are timeless technical reference material with zero DZP-internal citations (no
  staleness beyond the stamp); `gojo-tier-validation.md` had a real content staleness (a stale "See"
  pointer to a now-superseded guide) fixed alongside the stamp.

#### Notes

- **Test evidence**: independently re-run (Gojo, this cascade) — 1,744 passed / 31 skipped / 0 failed
  across `tests/brain/` + `tests/distro/` + all touched suites; `check_version_stamps.py` OK, 0
  violations, 531 files; `validate-protocol.py --check` OK, 34/34. Per-batch counts from
  implementation: Batch A 18/18; Batch B 26+1 skipped / 44 / 11+1 skipped; Batch C `tests/distro/`
  394 passed, scan/coverage/agreement trio 153 passed, coordinator/manifest collateral 155 passed.
- Megumi Tier-2 review `@approved`, zero P0/P1/P2 across all three batches
  (`.protocol-state/security-review.md`, "v9.12.1 Patch Bundle (Batches A/B/C)").
- Sukuna adversarial ratification: see `.dzp-domain/domain.record.md` for the full trace.
- Sukuna-implemented cascade (System Update Adversary), Gojo-coordinated, USER-approved.

---

## [9.12.0] - 2026-08-06

### MINOR — Clock-authority foundations release: response to `ISS-TIMEAUTH-9.12.0-001` (session work-streak/protection-window model, structured time envelope + alert reason codes, versioned time-schema migration with live execution, read-side schema gating, and a same-day Toji audit remediation wave)

v9.12.0 answers the 2026-08-01 Toji session-time-authority audit
(`audits/2026-08-01-toji-session-time-authority-claude-codex.md`, 9 findings: 0 CRITICAL / 2 HIGH /
5 MEDIUM / 2 LOW, overall risk HIGH) that v9.11.0 deferred in full, per the USER's Phase-0 scope
ruling ("Foundations release": the clock-authority bundle plus a macOS/Linux portability wave;
browser-UI increments deferred to v9.13.0). Built as five sequential ADR-gated increments (A1-A5)
plus an Option-B read-side gating increment and a set of cross-platform riders (B1-B4, C1), executed
across `session_20260803_205237` (Phase 0/A1/B3 kickoff) through `session_20260806_150639` (release
train). A same-day Toji audit of the resulting code (`audits/2026-08-06-toji-v9-12-0-recent-work.md`,
13 findings: 0 CRITICAL / 5 HIGH / 6 MEDIUM / 2 LOW, overall risk HIGH, release guidance "not ready")
was answered in full before this release train, per explicit USER ruling. Sukuna adversarially
ratified the complete branch (`9e3e87f`..`5ddc303`, 21 commits) as part of this cascade — see
`.dzp-domain/domain.record.md` for the full ratification trace.

#### Added

- **A1 — Clock-Authority ADR** (`docs/superpowers/specs/2026-08-04-clock-authority-adr.md`, revision
  6): the design contract for every increment below. Chain: Yuuji draft → Megumi Tier-2 (1 P1 + 4 P2
  + 4 P3) → 2 scoped re-reviews → Megumi `@approved` → Sukuna adversarial ratification RATIFIED WITH
  CONDITIONS (C1 = a P1-equivalent legacy-fallback second door where a `ProjectStateManager` failure
  silently fell back to a legacy `session-state.json` unable to carry `work_streak`; C2-C5 additional
  conditions) → USER sign-off → final revision with all P3s closed, including `envelope_status`
  (D5.6) pulled forward from a deferred future-revision idea into the initial implementation, per
  Sukuna's recommendation that the machine-checkable defense for `AI-001` (HIGH, the actual July 30
  incident this ADR exists to prevent recurrence of) not wait for a later schema revision. 13
  `SEC-CLOCKADR-9.12.0` rows (`-001`..`-013`) minted across the review chain; together with the later
  hardening-package item (`-026`, below), 14 rows total, all closed `@approved` by the end of the
  wave.
- **A2 — TimeProvider + timing-policy primitives** (`.protocol-state/time_provider.py`,
  `.protocol-state/timing_policy.py`, ADR D1-D4/D6): a single clock-authority module (UTC-instant
  authority, monotonic elapsed time, clock-health evaluation, user-zone resolution) and a unified
  timing-policy config loader (duration thresholds, late-night window, session-continuation gap,
  clock-health tolerances). Phase (a) shipped the primitives with characterization tests written
  FIRST against the pre-migration behavior (freezing intended deltas only); phase (b) migrated all
  34 `datetime.now()` call sites in `session_monitor.py` (27) and `project_state_manager.py` (7) onto
  the new authority, eliminating 6 bare-`astimezone` sites in favor of a single `_local_now()` D4
  resolution chain. Megumi `@approved` both phases (3 informational P3s recorded as confirmed
  deferrals, not defects).
- **A3 — Work-streak / protection-window model** (gate 2): replaces the single continuous-duration
  counter with a rolling-streak authority and a genuine two-phase break-resolution model —
  `record_break()` is now break-*initiation* only (no protection decision), with a new
  `_resolve_pending_break()` clearing protection only once the health-gated elapsed gap meets the
  configured minimum. Folds in CRPR115 #13 (a v9.11.0-carried finding).
- **A4 — Alert reason codes + structured time envelope** (ADR D5, gate 4): `check_alert_needed()`
  gains machine-checkable `AlertReason` codes (including a new additive `CLOCK_ANOMALY`), and a
  structured time envelope (`.protocol-state/time_envelope.py`) is built for every session-monitor
  decision surface, relayed (never recomputed) to AI callers.
- **A5 — Versioned time-schema migrator** (`.protocol-state/migrate_time_schema_9_12.py`, gate 5):
  a `--dry-run`/`--execute`/`--rollback` migrator that classifies every historical timestamp in
  project state into `known-local`, `ambiguous`, or `synthetic-benchmark` buckets and upgrades naive
  values to an explicit, versioned time schema (`time_schema` state field), with single-source
  default-timezone resolution shared with the A2 primitives.
- **Option B — ADR D8.5 read-side gating** (`IMPL-TIMESCHEMA-9.12.0-002`): read-side `time_schema` /
  naive-value gating wired onto the existing D3.2 machinery, so callers reading historical duration
  data fail closed (or degrade loudly) against un-migrated naive timestamps rather than silently
  misinterpreting them. Named by Megumi as one of the two remaining code-level preconditions before
  a live `--execute` authorization could be considered.
- **C1 riders**: EOL-normalized deep-verify (payload-verification cross-check hardening carried from
  `ISS-PAYLOAD-9.11.0-001`/CRPR115 #2-#3) and a root-cause fix for fcntl platform-poisoning in test
  isolation (a missing-module simulation could leak state across the suite).
- **Hardening package** (four findings, all Megumi `@approved`): `SEC-CLOCKADR-9.12.0-026` (P2) — the
  second, and stronger-than-recommended, remaining `--execute` precondition: the migrator's
  adjudication-file loader now REFUSES any non-ambiguous-bucket override rather than merely reporting
  one, closing the class of finding where an adjudication file could silently reclassify a
  non-ambiguous row; `SEC-STATE-9.12.0-001`/`-002` (P3) — `posture.py` and
  `attestation.py::_cross_process_lock()` migrated onto the project's standard `os.name == "nt"`
  platform idiom (was `sys.platform`/`import platform`, an inconsistent pattern flagged by
  `BUG-STATE-001`), and a lock-release path now survives a missing `fcntl`/`msvcrt` module instead of
  degrading through an outer catch-all; `SEC-PAYLOAD-9.12.0-001` (P3) — `verify-payload.py`'s
  `--deep-verify` binary-vs-text sniff scoped and documented as a narrow, non-reachable-today residual
  (today's manifest ships no binaries).
- **B1/B2 — POSIX portability**: a shared PEP-394 `python3` probe (`scripts/lib/python-probe.sh`),
  adopted by `verify-protocol.sh`, `secid.sh`, `brain.sh`, `brain-index-hook.sh`, and all three
  `residentid-*.sh` wrappers, replacing ad-hoc per-script Python resolution; `BUG-PORTAB-9.12.0-001`
  (Windows cp1252 `UnicodeDecodeError` on `verify-protocol.sh`'s YAML parse, misreported as a syntax
  error) fixed alongside. Toji's 2026-08-06 audit additionally found the probe accepted any
  `python`/`python3` on PATH without a version floor (`CODE-002`); fixed with a
  `DZP_PYTHON_MIN_MINOR=9` floor check.
- **B3 — CI portability-matrix workflow** (`.github/workflows/portability-matrix.yml`, report-only
  bring-up): four required-green lanes (Windows x64, Linux x64, Linux arm64, macOS Apple Silicon) per
  the USER-ruled v9.12.0 support matrix; hash-locked `requirements-test.txt` (dev/CI-only,
  deliberately outside the publish manifest).
- **B4 — Sanctioned Cortex owner-only storage repair** (`.protocol-state/brain/cortex/repair.py`,
  `brain repair-perms`): a USER-invoked one-shot command applying owner-only hardening to
  pre-existing Cortex storage, closing the live-directory half of `SEC-CORTEXSTOR-9.12.0-001`
  (CWE-732). Shipped with symlink/junction/reparse-point rejection and TOCTOU-safe re-verification
  immediately before hardening (`BUG-CORTEXREPAIR-9.12.0-001`, a regression caught before the live
  repair ran); a real NTFS-junction miss was caught live during verification (junctions carry the
  Windows `MOUNT_POINT` reparse tag, not `SYMLINK` — `Path.is_symlink()` alone does not catch them)
  and locked in with a real, non-mocked regression test. **Live repair executed**: 8 paths repaired,
  idempotent re-run 8/8 already-ok.

#### Fixed — Toji 2026-08-06 audit remediation wave (all 11 P2+P3 findings + 2 riders)

The same-day Toji audit of the A-wave code (13 findings, release guidance "not ready") was answered
in full before proceeding to release, per explicit USER ruling ("fix all 11 P2+P3 findings first"):

- **`SEC-001`/`SEC-002`** (HIGH) — `record_user_choice("continue")` now recomputes the rolling-streak
  authority from the session's own start time instead of trusting a cached duration value (closing a
  block-activation/alert-decision authority mismatch); `record_break()`'s two-phase model (A3, above)
  closes the companion finding that a claimed break duration could immediately authorize protection
  clearance without any measured elapsed time.
- **`DESIGN-001`** (HIGH) — idle-expiry archiving now passes the trusted last-interaction boundary
  instead of a fresh `utc_now()`, so archived duration reflects only measured active time.
- **`DESIGN-002`** (HIGH, CWE-367 TOCTOU) — the migrator's adjudication/report pairing is now
  digest-verified; a stale or hand-edited report can no longer be replayed against live state. This
  structurally prevents `--execute` from running against pre-fix, digest-less artifacts — Toji's
  release guidance is now enforced by code, not policy alone.
- **`CODE-001`** (MEDIUM) — new shared `SessionMonitor._health_gated_minutes()`, wired into every
  duration-consuming call site with a documented fail-closed direction per consumer.
  **`IMPL-001`** (MEDIUM) — a new `streak_contribution_start_time`, advanced only by a verified
  qualifying break, fixes pre-break work reaccumulation into the rolling streak.
- **`AI-001`** (HIGH) — `check-and-record` gained a `--json` branch, closing the structured-envelope
  gap in the MANDATORY auto-invoked safety path; provider docs (`session-check.md`, both
  `session-start.md`/`session-break.md` copies, `protocol/skills/session.md`) now present `--json` as
  default/primary, prose as legacy.
- **`SEC-003`** (MEDIUM, CWE-59) — `brain repair-perms`'s scan/repair pipeline rejects symlinks,
  junctions, and reparse points and verifies resolved-path containment under the Cortex data root,
  re-checked immediately before hardening (closing a scan-to-repair TOCTOU window).
- **`CODE-002`** (MEDIUM, PEP 394) / **`IMPL-002`** (MEDIUM) — python3-probe version floor (above) and
  a unified Python 3.9+ floor across docs, workflow comments, and `requirements-clock.txt`
  (`session_monitor.py`'s unconditional `import zoneinfo` had contradicted an advertised 3.8+ floor).
- **`DESIGN-003`** (MEDIUM, CWE-362) — a documented race-window closure in the migration/adjudication
  path (see `DESIGN-002` digest fix for the mechanism).
- **`SEC-004`** (LOW/P3, new finding, CWE-778) — `brain repair-perms`'s CLI now emits a distinct,
  louder warning for a `FAILED-link-rejected` outcome (a materially stronger signal — possible active
  symlink-planting — than an ordinary hardening failure), instead of folding it into a generic
  failure message.
- **C2 rider** (advisory, no SEC-ID) — `_within_data_root()`'s path operand now resolves with
  `strict=True` and fails closed on any `OSError`, removing a theoretical loose-resolution fallback.

Megumi's combined Tier-3 review closed 10 of the 11 in-scope findings (`AI-001` verified separately
in the implementing commit); a focused `@re-review` closed `SEC-004` + the C2 rider. Toji's delta
re-review (`audits/2026-08-06-toji-v9-12-0-remediation-delta-rereview.md`, 4 findings: 0/0/1/3)
**lifted its release hold** after the one release-gating item (`IMPL-101`, the review-loop gap on
`SEC-004`/C2) closed. Two LOW/P4 items from the delta re-review are dispositioned in writing, not
fixed: `CODE-003` (whitespace inside append-only committed history — fixing retroactively would
itself violate append-only discipline; a `git diff --check` pre-commit addition is queued as
release-train backlog) and `IMPL-003` (an SGI spec §6.3 status-line reconcile, deferred to the
v9.13.0 SGI workstream, out of this release's scope).

#### Migration — live time-schema upgrade executed

**The v9.12.0 time-schema migration was executed against live project state on 2026-08-06**, under
explicit USER authorization gated on `--execute`'s full code-level precondition set going green
(A5 + Option B + `SEC-CLOCKADR-9.12.0-026` all Megumi `@approved`) and run at the top of a session
before any writer was active, per the authorization's own next-session condition:

- **5 known-local rows** (values USER-adjudicated as unambiguous) and **9 adjudicated-ambiguous
  rows** (6× `session_tracking.session_history[0..2]` start/end + 3× `troubleshooting.history.
  sessions[1000]`, all pre-cutover values introduced by the PATCH-STATE-001 consolidation commit,
  USER-ruled naive-local America/New_York) were **converted**.
- **2,000 synthetic benchmark-seed rows were permanently excluded**, per the dry-run report's own
  recommendation and explicit USER ruling.
- `time_schema=1` is now stamped on project state; **D7.6 fail-closed read-side gating is active**.
- **Post-hoc TOCTOU reconciliation found 0 mismatches**: all 9 adjudicated paths' report
  old-values matched the pre-execution live values exactly. **This live run predates the
  `DESIGN-002` digest/identity controls and was NOT gated by them** — it was a pre-fix execution
  validated after the fact by that manual 9-row comparison (recorded in dev-notes.md and
  domain.record.md). The `source_state_digest` + stable-identity controls shipped later the same
  day protect FUTURE dry-run/execute pairs only; a fresh `--execute` against the now-legacy
  digest-less report is structurally refused (`IMPL-001`, Toji release-train audit 2026-08-06).
- A first attempted run (missing the `--adjudication` flag) was rolled back via the migrator's own
  `--rollback` path before the correct re-execution; both the miss and the recovery are part of the
  record, not silently smoothed over.

#### Security

Full remediation ledger this release (all Megumi `@approved`): 14× `SEC-CLOCKADR-9.12.0-*`
(`-001`..`-013`, `-026`), `SEC-CORTEXSTOR-9.12.0-001` (accepted-P3, live-dir half closed by B4),
`SEC-PORTABCI-9.12.0-001`..`-005`, `SEC-STATE-9.12.0-001`/`-002`, `SEC-PAYLOAD-9.12.0-001`,
`BUG-STATE-001`, `BUG-CORTEXREPAIR-9.12.0-001`, `BUG-PORTAB-9.12.0-001`, and the Toji 2026-08-06
audit's 11 P2+P3 findings (`SEC-001`, `SEC-002`, `SEC-003`, `SEC-004`, `DESIGN-001`, `DESIGN-002`,
`DESIGN-003`, `CODE-001`, `CODE-002`, `IMPL-001`, `IMPL-002`, `AI-001`) plus its C2 advisory.

**Accepted residual (LOW/P3, Megumi's B-cluster ruling, combined Toji-remediation review)**: the
content-digest fallback used when a sidecar digest file is unavailable has a narrow false-negative
window — accepted as benign in practice, since the transformation it guards is a pure function of
value-at-path. Not tracked as an open finding; recorded here for visibility.

#### Deferred

Per the USER's Phase-0 scope ruling and subsequent in-session rulings, the following are explicitly
**out of v9.12.0** and carried forward:

- **B3 remainder** — CI-lane bring-up beyond the report-only workflow shipped above (the four lanes
  going from report-only to release-gating).
- **B4 remainder** — the keyring defined-failure path (`crypto.py:157`) and macOS Cortex storage-dir
  + README claims (lane-blocked — no macOS CI lane exists yet to verify against).
- **B5** — script-parity sweep across the remaining POSIX wrappers, plus C2/C3 riders not folded into
  this release's hardening package.
- **C4** — the ~1,190-row Issue-ID Governance historical backfill catch-up (requires a fresh
  Sukuna re-ratification and a refusal-grounds memo first).
- **A6** — the full cross-platform verification matrix beyond B3's report-only lanes.
- **A7** — full-scope close-out audits (the item that would finally close `BUG-SESSION-005`'s family
  tracking, separate from the narrow v9.11.0 timezone-boundary fix that already closed the specific
  bug).
- **Browser control plane** — design-only in this release (spec artifacts already in tree); no
  implementation. Deferred to v9.13.0 alongside the counsel-gated JJK surface, per the standing
  scope split (risk stacking, spec section 21 ordering) reaffirmed when the USER asked about it this
  cycle and did not re-scope.
- **v9.13.0-prep note**: the Standing Governance Instructions (SGI) spec
  (`docs/superpowers/specs/2026-08-05-standing-governance-instructions-sgi.md`, USER-approved,
  Sukuna-ratified) was committed on this branch as a design artifact only, per the same
  spec-docs-precede-their-release precedent used for the A1 ADR — it ships no code and carries no
  v9.12.0 functional scope.

#### Notes

- **Manifest completeness (Sukuna cascade finding, fixed same-day)**: three files newly introduced
  this cycle — `.protocol-state/time_envelope.py`, `.protocol-state/migrate_time_schema_9_12.py`, and
  `scripts/lib/python-probe.sh` — were absent from `scripts/distro/publish-manifest.yaml` and outside
  all 7 scopes `manifest_completeness_offenders()` scans (the same blind-spot class documented at
  `[9.8.1]`). The `time_envelope.py` gap was the most severe: `session_monitor.py` performs an
  unconditional top-level import of it, so the MANDATORY session-monitoring module would have failed
  to import entirely on a shipped install. The `python-probe.sh` gap would have broken `secid.sh`,
  `brain.sh`, `brain-index-hook.sh`, and all three `residentid-*.sh` wrappers on any POSIX consumer
  (no existence guard on the `source` line) — the exact portability class this release's B1/B2 work
  was meant to fix. All three added to the manifest as part of this cascade, before publish.
- **Sukuna adversarial ratification**: complete 21-commit branch scope (`9e3e87f`..`5ddc303`)
  ratified 2026-08-06 — see `.dzp-domain/domain.record.md` for the full trace, including the manifest
  finding above.
- **Test evidence**: post-remediation full-tree sweep **3,553 passed / 139 skipped / 0 failed**
  (21m08s); `tests/brain/` full sweep 1,252 passed / 25 skipped / 0 failed. Per-increment and
  per-cluster counts recorded individually in `.dzp-domain/domain.record.md` and
  `.protocol-state/security-review.md`.
- Sukuna-implemented cascade (System Update Adversary), Gojo-coordinated, USER-approved.

---

## [9.11.0] - 2026-08-03

### MINOR — Session Transfer, Trigger 19-R public-edition sanitization gate, prompt-weight reduction, docs content-currency review, Issue-ID Governance extensions (LL/SF families + mint-collision advisory), and a full backlog-wave closure (8 commits) of the 2026-07-30 Toji recent-work audit

v9.11.0 is a release-train MINOR shipping five planned increments plus a full remediation wave,
executed as ONE release per the master plan's "increments first, one release train at the end"
sequencing. Sukuna adversarial-ratified the complete 45-commit scope (`8241d2e`..`8824394`) before
this cascade; zero P0/P1 found across the whole branch — see `.dzp-domain/domain.record.md`
2026-08-03 21:28:40 UTC entry for the full ratification record, including the one new P2
(`BUG-TESTGOV-001`) it surfaced.

#### Added

- **`FEAT-TRANSFER-9.11.0-001`** — `/session transfer`: a fail-closed handoff lifecycle event
  (`session_monitor.py` `transfer-begin`/`handoff` subcommands; `script_dependencies.yaml`
  9-step state machine, event-level `fail_soft: false`) that updates + ends the current session,
  writes a durable handoff brief, and captures a mandatory post-transfer snapshot — closing the
  prior gap where `/session end` + a restart could silently lose in-flight context. Four
  independent mechanisms guard against a partial transfer misreporting the wrong session as
  closed: event-level fail-closed (M1), a positive session-id identity predicate on `handoff-write`
  (M2), a visible `.protocol-state/session-handoff.INCOMPLETE` marker written before any mutation
  (M3), and marker-keyed idempotent retry paths surfaced in wellbeing alerts and
  `session_monitor.py`'s own warning branches (M4). `transfer-finalize` is the sole marker-clearer,
  requiring both `handoff-write` and the mandatory `end-snapshot` to be recorded first.
  `file_integrity.py`'s baseline-update authorization now verifies caller identity
  (`DZP_AGENT=gojo` required for a GOJO-asserted update; SYSTEM always rejected) rather than
  trusting a caller-asserted string. Megumi Tier-3 remediation loop:
  `SEC-TRANSFER-9.11.0-001`..`-006` all closed (P1 caller-identity spoof, ordering/marker-clearing
  defects, idempotency gaps), verified fixed by direct code read across 3 re-review passes.
  Yuuji TDD (46 new tests + 59 `file_integrity.py` additions). Two live-run closures folded in:
  `ISS-TRANSFER-9.11.0-001` (end-snapshot made mandatory, not optional) and a same-day Toji delta
  audit remediation (marker lifecycle, `non_blocking` tail steps, single-use notes field).
- **`FEAT-TRIGGER19R-9.11.0-001`** — Trigger 19-R: the first Domain Zero public decision-provenance
  edition, `scripts/check_trigger19r_sanitization.py`, a fail-closed 3-detector gate (untracked-id
  refusal, live SEC-001/PII pattern + manifest `forbid_tokens` scan, verbatim-shingle overlap vs
  `domain.record.md` with loud degradation on read failure) wired into the unified pre-commit hook
  and both `dzp-publish` drivers (skip-if-absent, fail-closed). Ships the first public edition,
  `docs/DESIGN-DECISIONS.md`, and the Sukuna-exclusive skill contract
  `protocol/skills/trigger19r.md`. Megumi's Task 10 closure remediated
  `SEC-TRIGGER19R-9.11.0-001`..`-006` (case-insensitive matching, a CI gate mirroring idgov's
  two-tier design, disclosed convention-only exclusivity, a single threaded trust anchor, and
  turning a masqueraded exit-1 `UnicodeDecodeError` into loud, correctly-classified degradation);
  `-001`'s detector-3 corpus-extension scope ruling was USER-ratified 2026-07-29. A whole-branch
  review (`236bf1c`..`4bfbeb3`) verdict CLEAN closed 2 Important doc findings. The backlog wave
  (below) additionally closed a Unicode/punctuation/hyphenation shingling-bypass class
  (`normalize_for_shingling()`, Toji finding AI) and — from Toji's own cross-check re-audit — a
  theoretical NTFS alternate-data-stream containment gap in the unrelated Type-14 linter helper
  (`SEC-STALEDOCS-9.11.0-004`, fixed same-day per a USER zero-backlog directive rather than accepted
  as residual).
- **Prompt-weight reduction (Increment 3 commit-a)** — `protocol/CLAUDE.md` collapsed from a
  73,279-byte content mirror to a 15-line compatibility stub (C1b) pointing to the repository-root
  `CLAUDE.md` as the single source of truth; the ROE 10-step procedure and the full Tier System
  section relocated to `protocol/skills/gojo/roe-and-tiers.md` (loaded on demand); a D2-ratified set
  of enforcement-theatre cuts trimmed root `CLAUDE.md` (~2,000 bytes; kill-switch quick-ref, ASCII
  domain diagram, and the nine-agent bios were explicitly dispositioned KEEP, not cut, per Sukuna's
  `audits/2026-07-29-sukuna-inc3-prompt-reduction-review.md`, APPROVED WITH CONDITIONS). Sukuna's
  gate review found and closed one coupling the master plan's own table missed
  (`scripts/verify_working_directory.py`'s `protocol/CLAUDE.md` existence marker, non-breaking under
  the stub) and required a measured (not aspirational) token-accounting figure for this changelog:
  the repo-side reduction is **~45K → ~24.6K tokens** for the always-on load. Megumi's remediation
  pass fixed 9 stale mirror/redirect strings the stub swap left inconsistent. A ~15.5K-token
  KEEP-as-voice backlog (agent bios, per-agent matrix duplication, AZP/Safety-Hierarchy overlap) is
  explicitly carried to a future v9.12.x candidate, not touched here.
- **Docs content-currency review — standing process (Increment 3 commits b/c)** —
  `ISS-STALEDOCS-9.11.0-001` (`AI_INSTRUCTIONS.md` body frozen at ~v8.12, `IMPLEMENTATION_GUIDE.md`
  at ~v9.3.0 across multiple releases) is closed, and its root cause — *the version cascade updates
  stamps, not claims* — is now institutionalized as a **standing, mandatory two-layer review every
  release** (`docs/guides/DISTRO_RELEASE_WORKFLOW.md` new §4b + a matching `CLAUDE.md` checklist
  row, USER directive 2026-07-30): (1) mechanical — a new stamp-linter **Type 14** content-currency
  guard (`check_version_stamps.py`), expanded across the backlog wave from a ~3-file to a
  manifest-derived ~120+-file scope, with setext-heading recognition, path-aware authorization
  exemptions, and a new **Type 14c** normative-fence parity check (containment-hardened across a
  3-round adversarial sequence: drive-relative paths, then an NTFS ADS colon bypass); (2) judgment —
  a mandatory per-release sweep of the shipping-doc set for staleness a regex cannot see, every
  finding fixed or explicitly dispositioned in writing. This release's own sweep closed
  `ISS-STALEDOCS-9.11.0-002` (`docs/reference/REALITY_CHECK.md` full-body rewrite — was pre-v8-era,
  4 agents, "protection is theater," 14 dead references) and `ISS-STALEDOCS-9.11.0-003`
  (`PROTOCOL_QUICKSTART.md` refresh — dead dual-AI step, file-tree rebuild for the real 10-agent
  layout), plus a ~44-citation gate-driven sweep of stale state-file references across every agent
  file, skill, and command file.
- **`FEAT-IDGOV-003`** — `LL` ("Lessons Learned", Gojo/Mission Control) and `SF` ("Security
  Framework", Megumi) adopted as first-class Issue-ID Governance (`FEAT-IDGOV-001`) families
  (`scripts/idgov/grammar.py` `FAMILIES`, `scripts/idgov/engine.py` `AUTHORITY`: `LL`→gojo,
  `SF`→megumi). USER decision D1, ratified 2026-07-28 22:34 UTC (`.dzp-domain/domain.record.md`
  session `20260728_015655`, "Approved for all"). Both writers already held provisioned per-wrapper
  signing tokens from their existing families (Gojo: `ISS`; Megumi: `SEC`/`CODE`/`MF`/`TEST`) — **no
  new key material was minted**, and the existing `residentid-gojo.{sh,ps1}` / `secid.{sh,ps1}`
  wrappers required **no code changes**. A repo-scoped backfill scan found **zero** pre-existing
  `LL-`/`SF-`-shaped occurrences requiring legacy registry rows in this canonical repo.
  - **Migration / compatibility note (consumer-facing, read before upgrading an install with the
    Issue-ID Governance gate enabled)**: any pre-existing `LL-`/`SF-`-prefixed text in your protected
    records or `audits/**` that merely *looked* incidental is now **id-shaped**. On your next commit
    touching one of those files, the fail-closed gate (`scripts/check_issue_ids.py`) will, for the
    first time, evaluate any such string on an added line: a malformed one is a hard block, a
    well-formed one with no registry row is also a hard block ("mint it first"). If you have real
    historical `LL-`/`SF-` text, run `python scripts/backfill_issue_registry.py --dry-run --corpus
    <path>` to preview, then re-run without `--dry-run` with `DZP_ALLOW_ISSUE_ID_OVERRIDE=1`. For a
    genuine new citation, mint first via `residentid-gojo.{sh,ps1} new LL ...` /
    `secid.{sh,ps1} new SF ...`. See `AI_INSTRUCTIONS.md` § "Issue-ID Governance".
- **`FEAT-IDGOV-002`** — `engine.mint()` gains a bounded corpus-collision advisory (fail-soft,
  advisory-only, loud stderr with `file:line`) so a newly-minted id that happens to collide with an
  unrelated existing corpus mention is surfaced rather than silently shipped.
- **`SEC-BRANCHISO-001`** — the previously-dormant `check_branch_record_isolation.py` detector
  (standalone since v9.9.4) is now wired into `dzp-publish` as a hard publish-time gate (USER-ruled
  release-train wiring): 0 clean, 1 blocking divergence, 2 blocking execution failure, 3 loud
  non-blocking skip when the comparison branch is absent — NO override on rc 1/2.
  `docs/guides/DISTRO_RELEASE_WORKFLOW.md` new §4c.
- **`SEC-SCANTOP-001`** — the SEC-001 compensating protected-records secret scanner's allowlist is
  now file-scoped (literal → allowed basenames only), closing a gap where an allowlisted literal
  appearing in an unexpected file would have silently passed (USER-ruled Option B, defense-in-depth
  over the doc-only alternative).
- Root `CLAUDE.md` brought under `FEAT-REQ-001` Cross-Agent Edit Restrictions protection — WP3
  discovered `file_protection.immutable_paths` had never listed the root protocol file (the
  canonical source of truth since v8.13.0), meaning a local commit editing only that file bypassed
  the protected-path pre-commit stage entirely (same gap class as the earlier
  `BUG-HOOK-SELF-DISARM-001`). Both hooks' fallback path lists updated to match.
- `SEC-CR-003` — `cortex_trigger.py` gains a stale-lock TTL reap (600s) on the index path, mirroring
  the existing compact-path pattern; a crashed indexer can no longer permanently silence
  auto-indexing.
- `SEC-TESTGOV-008` — `tests/test_skip_enumeration.py`, an AST-scan governance guard requiring every
  `pytest.skip`/`importorskip`/`mark.skip` site in the suite to carry a reviewed allowlist entry
  (100 sites enumerated, 65 justified, 4 known-ambient pinned at landing).
- `SEC-AGENTVAL-001` — `validate-agents.ps1` frontmatter extraction now tolerates the leading
  `[CORE FILE]` stamp comment (live-verified across all 10 agent files).
- `SEC-IDGOVLEFT-001` — a left-boundary guard closes a tail-extraction false-positive class in both
  copies of `ID_SHAPED_RE` (`scripts/idgov/grammar.py` and the live-gate copy in
  `scripts/check_issue_ids.py`).
- Repo-wide GitHub Actions supply-chain pinning (all 4 live workflows) — full-length reviewed commit
  SHAs (annotated-tag deref handled for `codeql-action`), least-privilege permissions blocks, and
  `pip install --require-hashes` with locally re-verified digests.

#### Fixed

- **`BUG-SESSION-005`** — timezone-boundary defects in `session_monitor.py`'s late-night detection:
  a false-positive/false-negative pair around DST transitions and a midnight-wrap gap, both closed
  with genuinely timezone-independent tests. **`IMPL-SESSIONMON-001`** (same commit) — `check`/
  `check-and-record` now emit an explicit `[INFO]` line when wellbeing tracking is idle (no active
  session) instead of a bare, misleading `[OK] No alert needed`; active-session output is
  byte-for-byte unchanged (exact-match test-locked). Both Megumi `@approved` (2 P3 accepted each).
  **`BUG-SESSION-005` itself is NOT closed by this release** — see Deferred, below.
- **`BUG-COORD-9.11.0-001`** — `script_coordinator.py`'s terminal-validator step now persists its
  result BEFORE the terminal validator runs (applied to `session-end`/`session-transfer`/
  `ts-complete`), with fail-closed load-time guards; all 3 transfer-contract command files
  (`.claude/commands/`, `slash-commands/`, `protocol/skills/session.md`) resynced to the same
  9-step machine with a 3-way marker-state recovery matrix. Megumi `@approved` (2 P3: one accepted,
  one fixed — a missing `session.md` changelog entry).
- **`SEC-IDGOV-001`** / **`BUG-IDGOVSEQ-001`** — `legacy_id` union correctness and mint-blocking
  sequence-derivation fixes in the idgov engine.
- ps1 mint-wrapper exit-code contract, UTF-8 BOM handling, and `verify-protocol.ps1` placeholder
  fixes.
- Distro publish gate: internal-reference leak closed, scanner walk pruning, manifest completeness
  extended.
- `DECLARED-vs-EFFECTIVE` coverage-honesty pass across every protected-record control (closing the
  gap this release's own `CLAUDE.md` coverage table documents) plus a Cortex index-liveness fix.
- Post-install integrity attestation connected to previously-orphaned security controls.
- Trigger 19-R `rc-2` contract corrected (a missing registry or a failed PII detector are execution
  errors, not content violations) and detector 2 fixed to read `forbid_content` (PII literals)
  rather than `forbid_tokens` (the path denylist it had been misreading).
- **`BUG-TESTGOV-001`** (P2, found by Sukuna's ratification sweep, not previously known; Sukuna
  ratification P2, `@approved`) — `tests/test_skip_enumeration.py`'s own `SEC-TESTGOV-008`
  completeness guard had one unenumerated skip site (`tests/test_session_transfer.py:1555`): dead
  code left over from the since-completed `IMPL-002` `session.md` correction (2026-07-31) —
  verified NOT a functional or security regression; the guarded condition was provably false on
  the pre-fix HEAD and the real test executed and passed rather than skipping. Closed same-day
  (commit `18d07e8`) by removing the dead skip branch, folded into this release's cascade commit
  rather than committed standalone; registry transitioned `open` → `approved` at
  `2026-08-03T21:55:41Z` (`attested_writer: yuuji`; see `.protocol-state/dev-notes.md` "BUG-TESTGOV-001
  — Dead skip-branch removal in test_session_transfer.py" entry). Gates re-verified post-fix: full
  suite **3,148 passed / 90 skipped / 0 failed**.

#### Security

Full remediation ledger (all Megumi `@approved`, zero open P0/P1/P2 across the branch — see
`.dzp-domain/domain.record.md` 2026-08-03 ratification entry for the complete review-chain trace):
`SEC-TRANSFER-9.11.0-001`..`-006`, `SEC-TRIGGER19R-9.11.0-001`..`-006`, `SEC-STALEDOCS-9.11.0-001`..
`-004`, `SEC-BRANCHISO-001`, `SEC-SCANTOP-001`, `SEC-CR-003`, `SEC-TESTGOV-008`, `SEC-AGENTVAL-001`,
`SEC-IDGOVLEFT-001`, `SEC-IDGOV-001`, `SEC-TOJI-9.11.0-001` (workflow supply-chain pinning).

#### Deferred

- **`ISS-TIMEAUTH-9.12.0-001`** — the 2026-08-01 Toji session-time-authority audit
  (`audits/2026-08-01-toji-session-time-authority-claude-codex.md`, 9 findings: 0 CRITICAL / 2 HIGH
  / 5 MEDIUM / 2 LOW, overall risk HIGH) is deferred **in full** to a v9.12.0 clock-authority
  bundle, per the USER's explicit 2026-08-03 ruling and the audit's own recommendation ("not
  suitable for another narrow patch" — a provider-neutral session time contract, explicit
  user-selected timezone, persistent work-streak state, and a centralized clock/policy service all
  belong together). **`BUG-SESSION-005` stays `open`** until the v9.12.0 bundle's gates pass, even
  though this release ships a narrow, independently-approved timezone-boundary code fix (above) —
  the two are deliberately not conflated. Registry: `ISS-TIMEAUTH-9.12.0-001` (open, `version:
  9.12.0`).
- **`ISS-VALIDATION-9.11.0-001`** — cosmetic: `validation-state.json` timestamps carry a doubled UTC
  suffix (`+00:00Z`, a writer appending a literal `Z` to an already-aware isoformat string). Backlog
  polish, non-blocking.
- **`BUG-TESTGOV-001`** — moved to `#### Fixed`, below (closed in this release, HEAD `18d07e8`).

#### Notes

- **Backlog-wave closure (8 commits, one release)**: closes all findings from
  `audits/2026-07-30-toji-main-v9-11-0-recent-work.md` (4 findings) and their same-day cross-check
  re-audit (`audits/2026-07-30-toji-remediation-wave-crosscheck.md`, 1 new LOW), plus the full WP1-
  WP6 registry reconciliation (149 → 0 non-legacy open rows). Every wave commit carries its own
  Megumi Tier-3 `@approved`.
- **Sukuna adversarial ratification**: complete 45-commit branch scope ratified 2026-08-03, zero
  P0/P1 found; full trace in `.dzp-domain/domain.record.md`.
- **Test evidence**: targeted sweeps at ratification time — idgov engine/grammar/gate + coordinator
  registry + session monitor + session transfer + resident/secid wrappers: 505/505 passed. New
  distro/security-gate suites (branch-isolation, stamp-linter, manifest-doc-exclusions,
  skip-enumeration, root-CLAUDE.md protection, trigger19r sanitization, Cortex trigger, protected-
  records scan): 374/375 passed at that intermediate checkpoint (the 1 known failure was
  `BUG-TESTGOV-001`, closed same-day — see `#### Fixed` above). Final gate re-verification at HEAD
  `18d07e8`, after that fix landed: **full suite 3,148 passed / 90 skipped / 0 failed**; stamp
  linter 0 violations / 509 files; validate-protocol 29/29; assert_version 20/20. Per-wave and
  per-increment counts are recorded individually in `.dzp-domain/domain.record.md` and
  `.protocol-state/security-review.md`.
- Sukuna-implemented cascade (System Update Adversary), Gojo-coordinated, USER-approved.

---

## [9.10.2] - 2026-07-20

### PATCH — Toji recent-work audit closure + CLAUDE.md changelog retention policy + item-5 carried notes + release payload subsystem (`FEAT-PAYLOAD-9.10.2-001`)

**Versioning note (Sukuna adversarial ruling)**: this release ships a genuinely new capability
(`FEAT-PAYLOAD-9.10.2-001`, the release payload builder/verifier subsystem) alongside a majority of
remediation/closure work. Under strict SemVer, a net-new feature addition normally warrants a MINOR
bump. The version number was fixed at **v9.10.2 PATCH** before this cascade began — the release plan,
branch name, and every issue identifier minted this session (`ISS-CLAUDEMD-9.10.2-001`,
`SEC-PAYLOAD-9.10.2-001..005`, `FEAT-PAYLOAD-9.10.2-001` itself) already bake `9.10.2` into their IDs,
and USER approval for "the v9.10.2 release plan" is on record. Relabeling to v9.11.0 now would
invalidate those identifiers for no safety benefit and contradicts the standing approval. Ruling:
**PATCH**, with this dissent recorded for the future — when a queue item picks up a net-new
FEAT-classified subsystem mid-cycle, lock the version number (or use version-agnostic issue IDs)
*before* identifiers are minted, so the SemVer classification isn't retroactively constrained.

#### Added

- **`FEAT-PAYLOAD-9.10.2-001`** (release payload subsystem, standing USER directive) — two new tools
  closing the "after every release, downstream installs must verify the kernel before installing" gap:
  - `scripts/distro/dzp_payload.py` (maintainer-only, NOT shipped): packages an already gate-clean
    `distro/` release tree into `dzp-payload-vX.Y.Z.zip` + a SHA-256 per-file `.manifest.json`
    (payload self-hash, canonical repo URL/branch/commit/tree-sha recorded). Re-asserts
    version/exclude/PII/completeness/tracking gates before packaging; refuses an uncommitted
    `distro/` tree (`DZP_ALLOW_DIRTY_PAYLOAD_SOURCE=1` loud, scoped override). Snapshots via
    `git ls-files`, never a filesystem walk. Prints the exact `gh release create`/`gh release upload`
    commands for manual USER-approved execution — never uploads itself.
  - `scripts/verify-payload.py` (ships to consumers, stdlib-only): fail-closed check chain — manifest
    schema → payload self-hash → embedded-vs-external manifest consistency → shipped-verifier
    self-hash → per-file integrity (missing/extra/modified) → canonical-origin cross-check
    (`git ls-remote`, tag authoritative over branch). `--skip-origin-check` (loud, offline-only) and
    `--deep-verify` (opt-in shallow-clone byte-compare) are opt-in, never default. `--extract-to`
    performs zip-slip-hardened extraction (path-traversal/absolute/symlink rejection, zip-bomb
    size/entry caps) in the same invocation as verification, closing the verify-then-install TOCTOU
    gap.
  - New `manifest_tracking`-adjacent `manifest_completeness_offenders()` Scope 7 in
    `dzp_publish_core.py` guarantees `scripts/verify-payload.py` can never silently drop out of the
    manifest; `publish-manifest.yaml` updated in the same change. Documented as post-promotion step 6
    in `dzp-publish.sh`/`.ps1` — never auto-invoked mid-publish (the payload must reflect the final,
    CodeRabbit-reviewed, promoted commit). Docs: `docs/guides/DISTRO_RELEASE_WORKFLOW.md` new §9,
    `README.md` consumer blurb, `docs/installation/IMPLEMENTATION_GUIDE.md` "Obtaining a Release
    (Verified Payload)" subsection.
- **`ISS-IDGOV-9.10.1-001`** — `audits/**` E5 digit-gate exemption for the idgov citation gate
  (closes a false-positive class where historical audit reports were blocked from citing their own
  frozen issue IDs).
- **crbase §5b workflow doc** — folded the `DZP-vX.Y.Z-crbase` filter-bearing PR-base helper pattern
  into `docs/guides/DISTRO_RELEASE_WORKFLOW.md`, documenting how release-only CodeRabbit path-filter
  relief is scoped to the helper branch without leaking onto dev/Main.
- **Stamp-linter Types 9-12** (`scripts/distro/check_version_stamps.py`) — `BOLD-FOOTER-SUFFIX`
  (Type 9), `PROSE-MEMORY-SNIPPET` (Type 10), `TOKEN_EFFICIENCY_RECOMMENDATIONS.md` metadata (Type 11),
  and `MASK_MODE.md` version heading (Type 12); Type 5 (`BODY-HEADING`) widened from `protocol/`-only
  to also cover `docs/`. Closes several CodeRabbit PR#113-class stale-stamp blind spots.

#### Fixed

- **`BUG-TEST-9.10.1-001`** — `scripts/dependency-scanner.py` no longer crawls into
  `.protocol-state/backups/` (and other backup directories), which had caused a false-positive
  dependency-drift signal and a related test hang.
- **Toji `AI-001`** (HIGH) — `.coderabbit.yaml` had unconditionally excluded 4 executable AI
  instruction/control-surface classes (`.claude/commands/**`, `slash-commands/**`,
  `protocol/modules/**`, `protocol/gojo-procedures/**`) from mandatory CodeRabbit review on **every**
  dev-branch PR, not just release PRs — traced to commit `372c73f` back-porting the crbase branch's
  release-only filter superset onto dev verbatim (CodeRabbit reads `path_filters` from the PR **base**
  branch). Fix: removed the 4 executable-surface classes from `.coderabbit.yaml`'s `path_filters`
  (8 of 14 entries), leaving only the 3 confirmed-non-executable classes; corrected
  `DISTRO_RELEASE_WORKFLOW.md` §5b step 2 to frame the crbase list as dev's (now-narrowed) list
  **plus** the 4 executable-surface classes, explicitly release-PR-only.
- **Toji `IMPL-001`** (MEDIUM, NIST SP 800-53 SI-7) — `validation-state.json`'s
  `last_validation_result` could report stale (pre-mutation) state after `session-end`'s own later
  writes (session monitor + snapshot manifest). Fix: new fail-soft `validation-refresh` step added as
  the LAST step of the `session-end` lifecycle event (`python scripts/validate-protocol.py --check
  --ci-mode`, `timeout_seconds: 60`, `required: false`), confirmed structurally incapable of
  retriggering the mutation-then-stale-ledger cycle it closes.
- **Toji `IMPL-002`** (reconciliation) — commit `b090373` had asserted an uncorroborated
  "Megumi Tier-2 @approved" claim with no matching `security-review.md` entry. A dedicated,
  after-the-fact Tier-2 review is now the authoritative record (`@approved`, 0 P0/P1/P2, 2 accepted
  P3 residuals: unscoped Type 9/10 regexes and pre-existing `_collect_files` symlink-recursion
  behavior). Standing rule going forward: commit messages must not assert a Megumi disposition before
  the corresponding `security-review.md` entry exists.
- **`ISS-162`** (`protocol/toji.agent.md`) — EOF-anchor procedure added for Toji's own audit-report
  generation, closing an ambiguity in how audit reports terminate their signed section.
- **v9.10.2 item-5 carried notes** (4 fixes, deferred across the v9.10.0/v9.10.1 audit cycles):
  - **Session-monitor UTC normalization** — `_parse_utc()` (`BUG-SESSION-001`, v9.3.0) was wired into
    only one of 7 timestamp-arithmetic call sites in `.protocol-state/session_monitor.py`; the other 6
    either crashed uncaught on a naive/legacy timestamp or silently produced a wrong fallback
    (including the agent-invocation bypass-detection security check silently no-op'ing). All 7 sites
    migrated onto the shared parser; on-disk storage format unchanged.
  - **`dzp.py` dynamic `--help` epilog** — the event list was hardcoded and had drifted from the live
    12-event registry (missing `post-migration`/`post-rotation`/`cortex-compact`/`cortex-rebuild-full`).
    Now derived dynamically from `script_dependencies.yaml`, with a static fallback so `--help` can
    never crash.
  - **Detached-log rotation** — `.protocol-state/logs/cortex-detached.log` (`BUG-CORTEX-008` R5) grew
    unbounded; added single-backup size-based rotation (default 2 MB), fail-soft.
  - **`load_registry()` structural guard** — a non-mapping top-level `defaults:` or per-step `env:` in
    `script_dependencies.yaml` crashed with a raw `AttributeError`; now raises a clear `RegistryError`
    at load time.

#### Security

- **`SEC-PAYLOAD-9.10.2-001`** (P1, CWE-345/CWE-829) — `verify-payload.py`'s canonical-origin check
  resolved `git ls-remote` against `manifest["canonical_repo_url"]`, a field read from the SAME
  manifest under verification, with no hardcoded/pinned canonical URL anywhere in the file — an
  attacker distributing any self-consistent forged zip+manifest pair could point that field at their
  own repo and every check, including the origin cross-check, would report PASS. Fixed: new hardcoded
  `CANONICAL_REPO_URL` constant (parity-asserted against `dzp_payload.py`'s own constant), validated
  against the manifest's claim BEFORE any network call; mismatch fails closed with a dedicated exit
  code; explicit loud, non-default `--allow-alternate-origin URL` opt-in for legitimate forks/mirrors.
- **`SEC-PAYLOAD-9.10.2-002`** (P2, CWE-409) — zip-bomb caps were computed from attacker-declared
  `ZipInfo.file_size` central-directory metadata rather than bytes actually produced during
  decompression. Fixed via a streaming running-byte-count budget enforced per-chunk in both
  `verify_files()` and `safe_extract()`.
- **`SEC-PAYLOAD-9.10.2-003`** (P2) — `verify_files()`'s "no undeclared extras" check only examined
  entries already under the expected root, silently never flagging genuinely out-of-root zip entries
  despite documentation claiming unconditional coverage. Fixed: full `infolist()` scan.
- **`SEC-PAYLOAD-9.10.2-004`** (P3) — `build_zip()` now pins `ZipInfo.create_system = 3` (POSIX) on
  every entry, making `payload_sha256` reproducible across build hosts.
- **`SEC-PAYLOAD-9.10.2-005`** (P3) — `_root_dir_name()` now derives the trusted root primarily from
  `manifest["release_branch"]` (content-validated), with the physical-first-entry heuristic as
  fallback only.
- All 5 findings from Megumi's Part B adversarial supply-chain review of `FEAT-PAYLOAD-9.10.2-001`,
  closed in the same working tree and Megumi-reverified `@approved`.

#### Notes

- Megumi Tier-2/Tier-3 reviews this release: item-5 carried notes **@approved** (0 findings, 206/206
  passed); Toji `AI-001`/`IMPL-001` remediations **@approved** (0 findings each, 1 accepted P3);
  `b090373` stamp-linter reconciliation **@approved** (0 P0/P1/P2, 2 accepted P3); `FEAT-PAYLOAD-9.10.2-001`
  initial review **@remediation-required** (1 P1 + 2 P2 + 2 P3) → re-review **@approved** (all 5
  verified fixed, 228/228 passed, 1 new accepted residual — raw-vs-normalized URL string reaching the
  `ls-remote` argv, bounded/non-exploitable).
- CLAUDE.md changelog retention policy (`ISS-CLAUDEMD-9.10.2-001`, this release) — the root
  `CLAUDE.md`'s changelog duplication (`Major Enhancements` + `Recent Version History` re-narrating
  every release since v8.x, ~69 KB / 49% of the file, re-duplicated a third time in
  `protocol/CLAUDE.md`) is now bounded: `Major Enhancements` carries ONLY the current release's
  summary; `Recent Version History` carries a hard cap of the 5 most recent releases. Zero information
  destroyed — every trimmed entry exists verbatim in this file and `VERSION.md`. Policy codified as a
  standing Version Update Requirements checklist bullet in both files so the sections do not regrow.
- Full repo-wide version-stamp cascade 9.10.1 → 9.10.2 (this entry's release): `check_version_stamps.py`
  0 violations across 472 scanned files; `assert_version.py` 20/20; `validate-protocol.py --check` PASS.
- Sukuna-implemented (System Update Adversary), Gojo-coordinated, USER-approved. Toji's
  `audits/2026-07-20-toji-recent-work-audit.md` findings (`AI-001`, `IMPL-001`, `IMPL-002`) are all
  closed in this release; `ISS-162` closed the same session.

---

## [9.10.1] - 2026-07-19

### PATCH — Bundled remediation: distro-integrity (orchestration-trio) + idgov polish (retro-mint, resident wrappers, report-contract validator) + registry lock hardening + brain reset UX fix + `SEC-GUARD-007`

#### Added
- **Block A (distro integrity)** — new fail-closed, NO-override `manifest_tracking_offenders()` /
  `manifest_tracking_guard_cli()` gate in `scripts/distro/dzp_publish_core.py`: verifies every
  manifest-shippable file staged on disk under `distro/` is also `git`-tracked after `git add -A`.
  Closes **`BUG-DISTRO-ORCH-TRIO-001`** — a stale v9.2.0 "DEV-ONLY" ignore block in
  `scripts/distro/distro.gitignore` silently caused every published `DZP-vX.Y.Z` branch's
  `git add -A` to skip the orchestration trio (`dzp.py`, `.protocol-state/script_coordinator.py`,
  `.protocol-state/script_dependencies.yaml`) even though `manifest_completeness_offenders()` and
  the on-disk `content_audit` both reported green — neither had ever checked actual git-tracked
  reality. USER ruling: the orchestration trio now SHIPS (supersedes the prior v9.2.x dev-only
  decision; fulfills `ISS-084`/`ISS-085`); the stale ignore block removed; wired into both
  `scripts/dzp-publish.sh` and `.ps1`.
- **Block B (idgov polish)** — closes all 4 findings Toji deferred from the v9.10.0 release-gate
  audit (`audits/2026-07-18-toji-dzp-9-10-0-audit.md`):
  - **`DESIGN-001`** RESOLVED — sanctioned resident-mint tooling for every non-Megumi
    `AUTHORITY`-table family: `scripts/residentid-{sukuna,gojo,yuuji}.{sh,ps1}` (6 wrappers) +
    `protocol/skills/resident-mint.md`, mirroring `scripts/secid.{sh,ps1}`'s design (per-wrapper
    hardcoded identity, fresh nonce per call, unsigned read-only subcommands). Covered across all 4
    protection layers: `immutable_paths`, the publish allowlist, `manifest_completeness_offenders()`,
    and a new 10-test parity suite `tests/test_residentid_wrapper.py`.
  - **`IMPL-001`** (original, i.e. report-contract violation) + **`AI-001`** RESOLVED — new
    `scripts/check_toji_report_contract.py` mechanizes Toji's own report-contract requirements
    (severity vocabulary, one-finding-per-ID, required field sequence with no unrecognized
    interleaved label, direct reference URLs, severity-totals arithmetic, exhaustive Appendix A),
    backed by `tests/test_check_toji_report_contract.py`.
  - Retro-mint audit trail (P2-d, report-only): `audits/2026-07-19-retromint-b1-exclusions.md` —
    non-destructively reconstructs the 75-id Block-B1 retro-mint batch's exclusion set (41
    currently-excluded well-formed ids: 38 seq-gap, 2 illustrative-example literals, 1
    foreign-origin; the 41-vs-recalled-38 discrepancy is disclosed, not forced to match).
- **Block C (idgov registry lock hardening, `scripts/idgov/registry.py`)** — **C1 (P2)** closes a
  two-reaper race window (the stale-lock reap is two separate syscalls, not an atomic
  compare-and-swap, so a second racing reaper's `os.replace()` can land after a first reaper's
  replace+re-read already returned "owned"): a fresh, in-lock re-validation of the event's
  structural invariants immediately before the write (`_validate_fresh_before_write()`), raising a
  new retryable `ConflictError` on mismatch; `engine.mint()` gains a bounded 3-attempt retry loop
  that recomputes `seq`/`new_id` from a fresh read each attempt, classifying the one non-retryable
  case (`DuplicateIdConflictError`, a typed `ConflictError` subclass — see `SEC-GUARD-007`'s sibling
  P2-a below) as fail-fast. **C2 (P3)** — PID-recycle reap-starvation backstop:
  `_STARVATION_TTL_MULTIPLIER` (10x ttl) hard age ceiling overrides even a "confirmed alive"
  liveness claim once a lock has been held far longer than any legitimate registry operation ever
  runs; plus an explicit human break-glass, `Lock.force_break()`, printed directly in the
  `TimeoutError` message alongside who currently holds the lock and since when. A full
  ppid-mismatch cross-check (the alternative PID-recycle fix) is an accepted, documented residual.
- **Block D (`brain.py` reset UX)** — **`BUG-TEST-RESET-HANG-001`** (D1) product-side fix:
  `_reset()`'s preserving-snapshot path now calls `_escrow_passphrase(allow_prompt=False)`
  unconditionally (was `allow_prompt=True`), so `brain reset --yes` can never block on a `getpass`
  prompt even when stdin looks like a live console TTY; with no env passphrase available it now
  fails closed deterministically with an actionable `RuntimeError` instead of hanging indefinitely.
  Complements the v9.10.0 test-harness-only Part 1 fix (pipe-EOF stdin + test escrow passphrase);
  this is the PRODUCT-side Part 2. New regression coverage in `tests/brain/test_reset_split.py`.
- **`SEC-GUARD-007`** (P1, CWE-345, minted via mediated `secid` execution per the Phase D9
  Sukuna-adversarial review) — closes a stub-marker splice bypass in
  `scripts/check_protected_append_only.py`'s Toji-stub tripwire: the newly-added-line detector used
  a byte-offset tail slice, so a `[TOJI AUDIT LOG]` marker split across two no-trailing-newline
  commits could evade both the SEC-TOJI-102 existence check and the AI-001 grammar validation with
  zero warning. Fix: `find_toji_stub_violations()` now scans the FULL staged content every time and
  exempts a line from re-validation only when its exact normalized text already exists, byte-for-byte,
  as a line in HEAD (new `_existing_stub_line_identifiers()`); the old `_added_lines()` is retained
  (now unused) for history/compat. Two-commit splice repro (red→green); both real,
  permanently-malformed historical stubs (`.protocol-state/dev-notes.md:3608`,
  `.protocol-state/security-review.md:2949`) proven to still never re-flag.

#### Fixed
- **P2-a** — `ConflictError` typed subclass (`DuplicateIdConflictError`) replaces the brittle
  `"already assigned" in str(exc)` substring classification in `engine.mint()`; survives any
  rewording of the underlying exception message.
- **P2-b** — `.protocol-state/script_coordinator.py`: a missing `.py` step target under
  `scripts/distro/**` now fails with a clear "maintainer-only tooling not present in this install"
  diagnostic instead of a raw Python traceback; fail-closed semantics unchanged.
- **P2-c** — `dzp.py` docstring's stale "dzp.py is DEV-ONLY, must not ship" claim corrected now that
  the orchestration trio ships (Block A); `pre-publish` documented alongside
  `pre-release`/`pre-protected-edit` as a fail-closed gate.
- **Toji pre-audit `SEC-001`** (MEDIUM) — the bundle's `SEC-GUARD-007` P1 fix now has its own
  dedicated Megumi Tier-3 review recorded directly in `security-review.md` (two rounds:
  @remediation-required → @approved), not merely a secondhand paraphrase in `dev-notes.md`.
- **Toji pre-audit `IMPL-002`** (MEDIUM) — reconciled the conflicting `BUG-TEST-RESET-HANG-001`
  release attribution between `domain.record.md` (had listed it as fully shipped in v9.10.0) and
  `brain.py`'s inline comment (labeled v9.10.1 Block D): documented as a genuine two-part fix — Part
  1 (v9.10.0, test-harness stdin/escrow only) and Part 2 (this release, the product-side
  `allow_prompt=False` fix, Block D above).
- **Toji pre-audit `IMPL-001`/`CODE-001`** (this report's own local finding namespace, distinct from
  the already-resolved `IMPL-001` in Block B above) —
  `scripts/check_toji_report_contract.py`'s documented-but-unimplemented "unrecognized field label"
  check (Check 3) is now implemented: `_LABEL_SHAPE_RE` flags an interleaved unrecognized ALL-CAPS
  label between a finding's 11 required fields, populating the previously-dead
  `_Finding.unrecognized_labels` attribute; 6 new tests in `TestUnrecognizedFieldLabel`.

#### Notes
- Megumi Tier-3 @approved twice this release: the full bundle (Blocks A-D + `SEC-GUARD-007`, 2
  rounds — 1 P1 + 4 P2 → @approved) and a focused standalone verification of the report-contract
  validator's `IMPL-001`/`CODE-001` closure (@approved; 3 accepted P3 residuals — digit/underscore
  label evasion, ASCII-only homoglyph evasion, ALL-CAPS-emphasis-prose false positive — all
  advisory-linter threat-model boundaries, not trust boundaries).
- Toji pre-audit (`audits/2026-07-19-toji-v9-10-1-bundle-preaudit.md`) independently re-verified all
  4 findings deferred from the v9.10.0 release-gate audit (`SEC-001`, `DESIGN-001`, `IMPL-001`,
  `AI-001`) as RESOLVED, and raised 4 new findings against the remediation bundle itself (3 MEDIUM, 1
  LOW: its own-namespace `SEC-001` missing security-review record, `IMPL-001` unimplemented label
  check, `IMPL-002` attribution conflict, `CODE-001` dead code) — all 4 closed in this same working
  tree per the Fixed section above. Overall verdict: bundle READY for the release ceremony.
- Test evidence: `tests/test_protected_append_only.py` 79/79, `tests/test_issue_id_engine.py` +
  `tests/test_issue_id_registry.py` 80/80 combined, `tests/test_bug_hook_self_disarm_001.py` 23/23,
  `tests/test_script_coordinator.py` 16/16 — 198/198 across the targeted remediation suites, zero
  regressions against the pre-session 187/187 baseline; `tests/test_check_toji_report_contract.py`
  28/28. Full repo sweep: **2,376 passed / 4 skipped / 0 failed**.
- Sukuna-implemented (System Update Adversary, Gojo-coordinated, USER-approved). Provenance:
  `.dzp-domain/domain.record.md` 2026-07-19 mission-open + pre-flight-complete records;
  `audits/2026-07-19-toji-v9-10-1-bundle-preaudit.md`; `audits/2026-07-19-retromint-b1-exclusions.md`.

## [9.10.0] - 2026-07-18

### MINOR — FEAT-IDGOV-001 Issue-ID Governance System + IMPL-001 version-cascade closure + BUGREPORT-009 stamp-linter coverage

#### Added
- **`FEAT-IDGOV-001`** (Issue-ID Governance System) — all-families append-only JSONL registry
  (`.protocol-state/issue-registry.jsonl`) + shared minting/validation engine (`scripts/idgov/`) +
  fail-closed full-mediation pre-commit/CI gate (`scripts/check_issue_ids.py`: mint-before-cite,
  malformed-id hard block, documented prose escapes, E5 digit-gate). Megumi `secid` tool
  (`protocol/skills/megumi-secid.md`, mediated signed-wrapper execution per the Phase D9
  Sukuna-adversarial review). Non-destructive 1,229-row historical backfill
  (`scripts/backfill_issue_registry.py`; 266 collision groups; `SEC-001` alone reused 76×). Cortex
  fail-soft registry advisory. Gate ACTIVE with a 6th independent override,
  `DZP_ALLOW_MISSING_ISSUE_ID_GATE`. Yuuji TDD + Megumi Tier-3 @approved every phase (P0
  `SEC-IDGOV-F-001` legacy mint-and-cite bypass caught + structurally closed); Sukuna-led adversarial
  Phase H; Toji full audit 2026-07-18 (13 findings; remediation scheduled, not part of this release).
  Provenance: `audits/2026-07-13-sukuna-secid-governance-review.md`.
- **`BUGREPORT-009`** — `scripts/distro/check_version_stamps.py` Type 8 check for the root `dzp.py`
  module-docstring `Domain Zero Protocol vX.Y.Z` stamp (previously had zero linter coverage; had
  already drifted silently once, corrected in v9.9.5). Yuuji TDD (positive + negative regression).

#### Fixed
- **`IMPL-001`** — closed the un-cascaded v9.9.7 version drift (flagged in the Toji audit trail as
  permanently mis-stamping append-only registry rows). Full repo-wide stamp cascade to v9.10.0 across
  protocol files, docs, agent frontmatter, hooks, `AI_INSTRUCTIONS.md`, `dzp.py`, and state; historical/
  changelog references deliberately preserved. `.protocol-state/create-snapshot.py`'s hardcoded
  `protocol_version: "8.8.0"` snapshot-body literal (frozen since the script's v8.8.0 introduction, never
  updated on any subsequent release) is now read dynamically from `VERSION.md`, mirroring the reviewed
  `scripts/issue_id.py::_protocol_version()` pattern.

#### Notes
- Sukuna-implemented (System Update Adversary), Gojo-coordinated, USER-approved. Full verification
  suite green: `assert_version.py`, `check_version_stamps.py` (1 pre-existing, out-of-scope, report-only
  residual — see the version-cascade-trap lesson below), `validate-protocol.py --check`.
- **Adversarial observation (report-only, not fixed this release)**: `check_version_stamps.py` does not
  exclude `audits/**` the way it excludes the 3 FEAT-GUARD-001 protected records, so
  `audits/2026-07-13-sukuna-secid-governance-review.md`'s live-looking `[CORE FILE]` header will
  re-flag as stale on every future cascade. Recommend adding `audits/` to the linter's exclusion list
  in a follow-up change, since that document is a historical, append-only artifact and must not be
  rewritten to chase the current version.

## [9.9.7] - 2026-07-13

### PATCH — BUG-CORTEX-008 R3 durable session-end fix (supersedes R1) + dirty-source publish guard

#### Fixed
- **`BUG-CORTEX-008` R3** (durable fix) — root-caused the chronic Cortex session-end timeout to the
  SYNCHRONOUS full `--level high` re-embed + `export --snapshot` landing on top of the session's
  largest embedding-delta cost (content-addressed storage cost is delta-bound, not corpus-size-bound,
  correcting R1's assumption). `session-end` now runs `cortex-medium` (`--level medium`, incremental,
  no export, 90s) instead of `cortex-high` — fast and stays fail-soft. New manual/periodic event
  `cortex-rebuild-full` (`python dzp.py event cortex-rebuild-full`) carries the full `--level high` +
  export off the critical path (no daemon — DZP remains no-daemon by design). The other 4 `cortex-high`
  steps (`pre-release`, `pre-publish`, `post-migration`, `post-rotation`) are unchanged and remain real
  gates. `cortex_trigger.py` unaffected (medium+export already supported). Docs updated:
  `protocol/skills/session.md` (incl. a `toji-snapshot` event pointer, closes SEC-CORTEX-R3-001),
  session-end docs, `README.md`, `docs/guides/DZP_CORTEX.md`, `AI_INSTRUCTIONS.md`.
- **`BUG-CORTEX-008` R1** (stopgap, folded in) — raised `timeout_seconds` 180→300 on all 5
  `cortex-high` orchestration steps; the other 4 non-session-end steps keep this 300s under R3.
- **`BUG-DISTRO-DIRTY-SOURCE-001`** (maintainer tooling) — `dzp-publish` staged `distro/` by copying
  the dev source tree from disk, never from git, so a dirty working tree could silently ship
  uncommitted content publicly. Adds a fail-closed `dev_source_dirty_offenders()` guard
  (`git status --porcelain=v1 -z`, scoped to the same manifest-staged paths) that aborts the publish
  on any genuinely dirty manifest-shippable path. `DZP_ALLOW_DIRTY_SOURCE=1` is a loud, non-silent
  override (confirmed-clean-dirt only, rc==1); a git-execution failure (rc==2) hard-fails and is NOT
  overridable. POSIX + PowerShell parity; `docs/guides/DISTRO_RELEASE_WORKFLOW.md` §4a documents it.
  Closes SEC-DISTRO-DIRTY-001 (P2, gitignore-source scope gap), -002 (P3, `-z` path parsing), -003
  (P3, override-vs-execution-failure separation).

#### Notes
- Yuuji TDD throughout (Cortex R3 doc/config regression coverage; 17 dirty-source guard + 125 distro
  suite tests green); Megumi Tier-2/Tier-3 @approved both items; Sukuna-implemented, Gojo-verified.
- **Same-session governance note:** a Sukuna SEC-ID governance self-review was conducted this session
  (`audits/2026-07-13-sukuna-secid-governance-review.md`, report-only); its formal issue-tracker
  remediation is scheduled for **v9.9.8** and is explicitly NOT part of this release's code changes.

## [9.9.6] - 2026-07-11

### PATCH — Sukuna adversarial bug-hunt remediation (5 P1s closed)

#### Fixed
- **`BUG-HOOK-SELF-DISARM-001`** (P1) — the security-gate ENGINE scripts
  (`scan_protected_records.py`, `check_protected_append_only.py`, `validate-protocol.py`,
  `check_branch_record_isolation.py`, `distro/assert_version.py`, `distro/check_version_stamps.py`)
  are now themselves listed in `immutable_paths` (a prior hardening pass protected only the hook
  wrapper scripts, leaving the on-disk scanner engines free for an unprivileged commit to neuter or
  `git rm`). The stage-3 append-only guard now fails CLOSED on a missing guard file, with a new
  break-glass `DZP_ALLOW_MISSING_APPEND_GUARD` override (always printed loud); the `DEFAULT_PATHS`
  fallback brought to parity.
- **`BUG-RESTORE-CHECKSUM-NOOP-001`** (P1) — `restore-snapshot.py` now actually compares the
  snapshot checksum against a recompute of the pre-image (previously computed but never compared,
  with a hardcoded "verified" banner regardless of match). Verify-before-write is fail-closed;
  `--force-unverified` remains as an explicit break-glass.
- **`BUG-CORTEX-ESCROW-HOLLOW-001`** + **`-RAISE-002`** (P1 ×2) — `cortex/memory_export.py`'s
  key-recovery escrow capture re-pointed at the real content-addressed store
  (`content_refs ⋈ content WHERE source_type='memory'`); the phantom `cortex_memories` table and
  `cortex_entities.source` column it previously queried never existed on a real `Store` brain, so
  escrow silently captured 0 memories (or hard-raised) on every genuine installation since v9.9.0.
  Restore uses the production upsert path. The masking test fixtures that fabricated the phantom
  table were de-fabricated onto real `Store` brains.
- **`BUG-DISTRO-PII-LEAK-001`** (P1) — publish `content_audit` now scans every staged file
  regardless of extension, with a known-encoding→`latin-1` fallback (UTF-16 was previously skipped
  entirely) and `IGNORECASE` matching; `_IGNORE_COPY` extended to editor/merge junk (`.orig`, `.rej`,
  `.swp`, `.swo`, `.tmp`, `~`, `.DS_Store`, `Thumbs.db`).

#### Notes
- Provenance: Sukuna 4-front adversarial bug hunt, externally audited by Toji
  (`audits/2026-07-11-toji-sukuna-bughunt-report.md`, Rev 2). Each fix ships with its
  repro converted to a committed regression test. New tests: hook self-disarm 14, restore-checksum
  14 (+4 preview-display regression tests, CodeRabbit PR #110), escrow 3 new + 4 de-fabricated
  suites, distro PII-leak gate 8. Yuuji TDD + Megumi Tier-3 @approved.
- **Accepted P3 residuals:** `.protocol-state/attestation.py` not yet in `immutable_paths` (bounded,
  non-blocking); content-audit substring boundary vs binary/compressed blobs (moot — no binary
  assets ship).
- **Deferred:** 6 P2 + ~12 P3 findings from the same bug-hunt report are not part of this release.

## [9.9.5] - 2026-07-11

### PATCH — Cortex ingest secret-detector false-positive/observability remediation + scanner reconciliation + publish-manifest gap closure + same-day Toji-audit remediation + downstream snapshot P1 port

#### Fixed
- **`BUG-CORTEX-INGEST-SECRET-FP-001`** (Cortex ingest secret-detector, ported byte-identical from
  a Megumi-@approved downstream fix) — **SEC-DZPUP-9.9.4-010** (heuristic drift) CLOSED:
  `cortex/ingest.py::_is_placeholder_value` gains a bounded, closed-vocabulary exact-match
  type-annotation recognizer (19 TS/JSON-schema tokens, fullmatch only) instead of widening the
  substring-matched placeholder-word list, which would have masked any value merely *containing* a
  type word (e.g. `password: correcthorse_string_x9`). **SEC-DZPUP-9.9.4-012** (all-or-nothing drop)
  CLOSED: the secret gate in `chunk_file()` is now per-chunk, not whole-file — a single
  secret-shaped chunk is redacted while sibling chunks in the same document survive (previously a
  confirmed regression silently reverted an earlier fix and discarded entire legitimate documents
  over a handful of false-positive lines). **SEC-DZPUP-9.9.4-011** (silent failure) CLOSED:
  `index()` now returns `files_dropped_secret`/`chunks_dropped_secret` counters and emits an
  unconditional `[cortex:ingest] REDACT ...` stderr line per dropped chunk. **SEC-DZPUP-9.9.4-013**
  CLOSED: restored the SEC-CORTEX-006 injection-detection pattern set from a silently-reverted
  3-pattern list back to the full 6.
- **Scanner `-005`/`-010` reconciliation** — `scripts/scan_protected_records.py` had independently
  "fixed" the identical type-annotation false-positive class via an unsafe substring-word approach
  (SEC-DZPUP-9.9.4-005). Moved onto the same closed-vocabulary exact-match recognizer as
  `cortex/ingest.py`, plus ported the scanner's own `-006`/`-007`/`-008` value-side hardening
  (semver recognizer, length-capped ellipsis recognizer, widened trailing-punctuation strip) that
  had never reached canonical. `SECRET_FORMAT_PATTERNS` and the secret-keyword regex are untouched
  in both files (value-side fixes only).
- **Publish-manifest gap** — `scripts/scan_protected_records.py`,
  `scripts/check_branch_record_isolation.py`, and `.github/secret_scanning.yml` existed in the
  v9.9.4 canonical working tree and were described in the v9.9.4 changelog, but were never added to
  `scripts/distro/publish-manifest.yaml` — every published `DZP-v9.9.4` distro branch shipped
  **without** the SEC-001 protected-records secret scanner. Independently confirmed by two
  downstream reports. All three files added to the manifest.
- **`scripts/git-hooks/pre-commit`** (POSIX) hardened with the missing-scanner `else` warning
  branch that the `.ps1` template already had (a missing scanner previously no-op'd the scan gate
  silently).
- **`dzp.py`** — stale "Domain Zero Protocol v9.4.0" banner (2 stamps) corrected.

#### Added
- **`tests/test_type_annotation_vocab_parity.py`** — structural test guarding the two independent
  secret-detectors' closed-vocabulary token sets against future drift.

#### Notes
- Yuuji TDD (41 new Cortex regression/observability/adversarial-bypass tests + 2 cross-detector
  vocab-parity tests, all green; 20 pre-existing scanner tests + 225 pre-existing brain/cortex tests
  unaffected). Megumi Tier-3 security-review handoff prepared for the base patch above.
- Public re-publish to `DZP-v9.9.5` is a separate, later, USER-authorized step — not part of this
  patch.

### Same-day addendum (2026-07-11) — Toji-audit v9.9.5 remediation + downstream snapshot P1 port

A same-day Toji audit of this v9.9.5 workflow (`audits/2026-07-11-toji-gojo-v9-9-5-workflow.md`; 2
MEDIUM findings, 0 Critical/High) plus a downstream install bug-report port are folded into this same
patch (no version bump).

#### Fixed
- **CODE-001** (MED, Code Quality) — `.protocol-state/brain/cortex/ingest.py::index()` telemetry
  was misleadingly named: `files_dropped_secret` incremented for any file with at least one
  redacted chunk, even when clean sibling chunks remained indexed. Added accurately-scoped
  `files_with_secret_redactions` (≥1 chunk redacted) and `files_fully_omitted_secret` (strict
  subset — zero chunks remain indexed); `files_dropped_secret` retained as a back-compat alias.
- **SEC-001** (MED, CWE-184) — the SemVer placeholder recognizer added to
  `scripts/scan_protected_records.py` in the base patch above admitted disguised secret entropy
  shaped like a version string. Closed across five adversarial review cycles
  (`SEC-DZPUP-9.9.5-SEMVER-MONOCASE-001`/`-CHAIN-001`/`-DIGITCHAIN-001`/`-DUALCOMPONENT-001`/`-CORE-001`,
  all CLOSED) to a single unified whole-value entropy budget (19 characters) across
  core+prerelease+build, with a regex-level 8-digit core cap and a 9-word qualifier allowlist;
  CalVer-safe. Supersedes the prior accepted `SEC-DZPUP-9.9.5-SEMVER-CAP` residual.
- **`BUG-SNAPSHOT-NULLFIELDS-001`** (P1, downstream-report port) — `.protocol-state/create-snapshot.py`
  now emits a `reason` field (retaining legacy `trigger`) and includes `metadata.description` only
  when a real string is supplied; previously null/missing fields failed the fail-CLOSED
  commit-gate schema and silently blocked all commits.
- **MF-1** (P1, Megumi, downstream-report port) — the `reason` enum in
  `protocol/validation-rules.yaml` (both `snapshot` and `snapshot-manifest` schemas) widened to add
  `pre-protected-edit`, `toji-snapshot`, `pre_restore_backup`; `create-snapshot.py` gained a
  `VALID_TRIGGERS` allowlist plus an `argparse choices=` guard. Pre-existing stale live snapshot
  body hand-repaired to match; `scripts/validate-protocol.py --check` now passes 13/13.

#### Added
- **FEAT-REQ-002** — `DZP_ALLOW_PROTOCOL_EDIT=1`, a scoped per-invocation env override for the
  FEAT-REQ-001 Cross-Agent Edit Restrictions protected-path pre-commit stage, mirroring the
  existing `DZP_ALLOW_PROTECTED_REWRITE` (FEAT-GUARD-001). Lets a Gojo/USER-authorized protocol
  change commit without `git commit --no-verify`, bypassing ONLY that stage while the SEC-001
  secret scan, the FEAT-GUARD-001 append-only guard, and `validate-protocol.py --check` all remain
  active. Loud, unconditional, never-silent stderr warning; non-persistent; exact-match `=1`
  trigger; POSIX + PowerShell hook parity; documented `override_env` key in
  `protocol.config.yaml`. Yuuji TDD (6 real-subprocess hook tests); Megumi Tier-3 @approved — a net
  security improvement over the `--no-verify` it replaces for authorized edits, 0 must-fix.

#### Notes
- **Accepted P3 residual:** an irreducible ≤19-char sub-cap entropy channel in the SemVer
  recognizer, pinned by the real committed fixture `1.2.3-1+a1b2c3d.20260315` (exactly 19 chars,
  zero slack). Two non-blocking usability notes: `v`-prefixed versions and >8-digit numeric cores
  now fail safe (flagged; resolvable via the existing allowlist).
- **Flagged follow-up, not fixed:** a dead `pre_restore_backup` call site in `restore-snapshot.py`
  imports `create_snapshot` via a non-existent module path (silently swallowed by a broad
  `except`).
- Yuuji TDD (SemVer hardening: 163 passing on the required suites / 548 broader, zero regressions;
  snapshot gate-validation: 18/18). Megumi Tier-3 (SemVer) / Tier-2 (snapshot) @approved every
  phase.
- Not yet committed at the time of this entry — commit is pending explicit USER authorization.

## [9.9.4] - 2026-07-09

### PATCH — Toji external-auditor capability upgrade + Toji-audit-2026-07-09 remediation + Sukuna downstream-report canonical items

#### Added
- **Toji v1.3.0 (external auditor)** — standing (always) read across all Domain Zero records; a
  scoped `edit` tool that may append exactly one signed Record Log Entry stub per audit to the two
  FEAT-GUARD-001-enforced protected records (`.protocol-state/dev-notes.md`,
  `.protocol-state/security-review.md`); full audit reports now written to a new `audits/` folder
  (naming convention `audits/YYYY-MM-DD-toji-<scope>.md`; 2 existing reports migrated out of
  `.protocol-state/toji-reports/`, which now carries a pointer `README.md`).
  `.dzp-domain/domain.record.md` is gitignored and outside FEAT-GUARD-001's coverage, so Toji never
  writes it directly — Gojo logs the equivalent stub there on Toji's behalf. CONSTRAINT_012 revised
  to reflect the append-only-but-scoped write. Tool-access matrices updated across root + protocol +
  global `CLAUDE.md`, the `~/.claude/agents/toji.md` runtime stub, `AI_INSTRUCTIONS.md`, and
  `.github/copilot-instructions.md`. Megumi Tier-3 @approved (SEC-TOJI-101/102/103 closed).
- **`scripts/scan_protected_records.py`** (SEC-001, MED) — compensating secret scanner for the three
  protected records; allowlists only the one known historical Stripe docs-example literal in
  `dev-notes.md`, fails closed on any other match. Wired into pre-commit + CI.
- **`scripts/check_branch_record_isolation.py`** (part of IMPL-001) — append-only-vs-merge-base and
  conflicting-terminal-records detector for the protected records across branches.
- **`.protocol-state/attestation.py`** (ISS-083, P3) — authorized-writer attestation: a side-channel
  HMAC ledger with a monotonic sequence number; sanctioned state writers are stamped on write;
  `validate-protocol --check` suppresses drift alerts for attested writes and alerts on
  unattested/forged/stale ones. Non-blocking. Windows owner-only ACL on the HMAC key. Local-integrity
  threat model documented (not tamper-proof against a fully compromised local account).

#### Fixed
- **IMPL-001** (MED, Toji audit 2026-07-09) — signed session-record reconciliation for
  `session_20260707_203626`, appended to `dev-notes.md`/`security-review.md` with authoritative
  values sourced from `project-state.json`; the parallel program-L record was ruled non-authoritative
  for this session and a domain-record correction was logged. Program-L reconciliation itself is
  deferred pending a separate USER decision.
- **ISS-084/085** (P2, Sukuna downstream report) — root `dzp.py` added to the publish manifest and the
  orchestration-trio publish-manifest-completeness gate (Scope 5), closing a gap where the root
  entry-point could ship without its coordinator dependencies.

#### Notes
- **ISS-086** (P3, Sukuna downstream report) — no canonical target exists for this item (it concerns the
  install-side `dzp-sync` tooling, which is intentionally out of canonical scope); remains
  REPORT-ONLY.
- Accepted P3 residuals: **SEC-IMPL-001-RESIDUAL** (branch-isolation check's Layer-2 detector is
  fail-soft, not fail-closed) and the attestation subsystem's inherent local-integrity boundary
  (same-user-account threat model; no protection against a fully compromised OS account).
- Yuuji TDD throughout; Megumi Tier-3 @approved every phase.

#### Tests
- New: `tests/` coverage for attestation (55), distro publish-manifest completeness (11), the
  protected-records secret scanner (20), branch-record isolation (21), and the extended
  protected-append-only guard (46).

## [9.8.2] - 2026-06-23

### PATCH — cp1252 coordinator UTF-8 capture fix (Windows `/session update`)

#### Fixed
- **Windows `UnicodeDecodeError`/`UnicodeEncodeError` in `.protocol-state/script_coordinator.py`**:
  `_run_step()` did not force UTF-8 on the subprocess capture path, so any coordinator step that
  emitted non-ASCII output (e.g. `custom_agent_monitor.py --list` printing `✅`) raised an
  encoding error on Windows cp1252 consoles. The step was then reported as `failure` even though
  it completed successfully. Fix: `PYTHONUTF8=1` injected into the child environment and
  `subprocess.run(…, encoding="utf-8", errors="replace")` used for capture. Fail-soft (did not
  block the overall `/session update` sync); low severity for single-user installs. Affects
  Windows consumers only; Linux/macOS unaffected. Consumer-facing via `/session update`.
- Other commits on this branch (session-update churn `804d8b1`, validation-baseline refresh
  `d7adf8f`) are dev-state housekeeping, not consumer content changes.

#### Tests
- No new test file (coordinator test infra is dev-only / distro-excluded); the fix is a
  targeted env+encoding change verified manually on Windows.

## [9.8.1] - 2026-06-23

### PATCH — BUG-CORTEX-ENC-UV-001: Encryption migration user_version preservation

#### Fixed
- **BUG-CORTEX-ENC-UV-001**: The v9.8.0 encryption migration (`migrate_cortex_encrypt_9_8.py`)
  silently shipped broken — SQLCipher `sqlcipher_export()` drops `PRAGMA user_version`, so an
  encrypted brain surfaced `availability: unavailable` (`user_version=0` vs
  `metadata.schema_version=4` → SEC-ACCESS-010 schema-guard fail-closed) despite all data being
  intact. Any public v9.8.0 consumer who enabled encryption would hit this on every startup after
  migration. Fix: `encrypt_brain()` and `decrypt_brain()` now capture the source
  `PRAGMA user_version` and restore it on the destination before verification; the migration
  smoke-verify step ABORTS if the post-migration `user_version` does not match the source.
  Shipped silently broken in public v9.8.0; no data loss, but the encrypted brain was effectively
  unusable until rollback or manual `PRAGMA user_version` repair. Yuuji TDD: 11/11 migration
  tests pass.

#### Tests
- 11/11 `tests/brain/test_migrate_encrypt_9_8.py` assertions pass (user_version round-trip
  verified for both encrypt and decrypt paths).

#### Notes
- Other commits on this branch (`008d73f` distro neutralizer, `2fc143a` recovery-design docs,
  `5139e44` local brain.config.yaml enable) are maintainer-tooling / distro-excluded / not
  consumer-facing content changes.

## [9.8.0] - 2026-06-22

### MINOR — Cortex Encryption-at-Rest (PLAN-CORTEX-ENC-001) + v9.7.2 upstream-upgrade fold-in

#### Added
- **Cortex encryption-at-rest (opt-in, default OFF)** — SQLCipher full-DB AES-256 with an
  Argon2id + OS-keyring hybrid key model (`DZP_CORTEX_KEY` `file:` URI fallback). Reversible,
  backup-first migration `migrate_cortex_encrypt_9_8.py` (vec0/FTS5 smoke-verify, atomic replace,
  ledger refusal on shared brains). `brain key`/`brain encrypt` CLI; `brain status` reports
  `encryption_status` + posture advisory. Plaintext (disabled) path byte-for-byte unchanged.
- **`brain reset --scope orphans`** (BUG-CORTEX-PROLIF) — safe GC of orphaned Cortex install dirs;
  dry-run default, quarantine-to-`.trash-*` on `--execute`, `--hard-delete` for permanent removal.

#### Fixed (v9.7.2 upstream-upgrade bundle — downstream-reported, folded into this MINOR)
- **Group A**: SEC-9720-001 (migration path-traversal guard), SEC-9720-006 (YAML inline-comment
  parse), C-1 (Cortex-engine preflight on migration), SEC-9720-004 (placeholder contact → WARN not
  hard ERROR), STATE-LEGACY (session-state sanitizer for legacy `pause`).
- **Group C**: DRIFT-ENGINE (engine-parity release check), SEC-9720-005 (hook auto-install docs),
  ONEDRIVE-LOCK + GUARD-FRICTION documentation.
- **Orphan-GC P1 remediation**: SEC-9720-008 (execute-path TOCTOU re-validation + symlink/junction/
  reparse/path-escape rejection), SEC-9720-009 (preserve graph rows/memories/recursive/unreadable/
  missing-table), SEC-9720-010 (30-day recency gate + `--older-than-days`), SEC-9720-011
  (quarantine-default; `--hard-delete` opt-in).

#### Security
- SEC-CORTEX-ENC-001..009 CLOSED; SEC-9720-008/009/010/011 CLOSED. Megumi Tier-3 @approved
  (encryption + orphan-GC). 7 accepted P3 residuals deferred to v9.9.x (shared-brain key
  provisioning + rotation, exports encryption, in-memory key zeroization).

#### Tests
- 935 passed, 3 skipped (`tests/brain`); full suite green.

## [9.7.2] - 2026-06-18

### PATCH — SEC-CORTEX-MEM-001 + BUG-CORTEX-MIGRATE-001 (silent data-loss exposure v9.4.0–v9.7.0)

Closes two HIGH-severity defects that shipped silently in the public distribution from v9.4.0
through v9.7.0. All users of shared-brain or multi-install Cortex who relied on `brain remember`
should re-run `brain seed` + `brain index` after upgrading.

### Fixed
- **SEC-CORTEX-MEM-001 (HIGH/P1)**: Memory-keying silent data loss — memories written via
  `brain remember` shared a generic `source_path`, causing live overwrites (each new memory
  silently replaced the previous one), `brain seed` loss, and v1→v2 migration duplicate-key
  constraint failures. Fix: `memory.py` keys on `source_path=f"memory:{mem_id}"`; migration
  script `_effective_storage_key` applied on insert loop; `brain.py:_seed()` unique `line_start`.
  Accepted P3: SEC-CORTEX-MEM-002 (theoretical key-collision edge case, advisory documented).
- **BUG-CORTEX-MIGRATE-001 (HIGH)**: `migrate_cortex_storage_9_4.py` was stub-only — no
  `sqlite_vec` extension load, no vec0 DDL, no vector blob copy, no dim/model resolution. Any
  user attempting v1→v4 migration on a real brain silently got an empty vector table. Fix (MV-1..8):
  `_open_db_vec` loads `sqlite_vec`; real `vec0 content_vectors` DDL with correct dim; direct
  byte-exact blob copy from source `vec0`; dim + model resolved from blob + config fallback.
  Accepted P3: SEC-MIGRATE-RV-001 (dim-mismatch detection advisory).
- Note: Both defects shipped silently from v9.4.0 through v9.7.0. v9.4.0–v9.7.0 silent-data-loss
  exposure documented.

### Verified
- DZ's own brain migrated v1→v4; 21/21 memories preserved; recall confirmed OK.
- Tests: **861 passed / 2 skipped / 0 failed**. Yuuji TDD + Megumi Tier-3 @approved.

---

## [9.7.1] - 2026-06-18

### PATCH — PLAN-CORTEX-ACCESS-001 Cortex Access Hardening (CIA-triad, Phases 1–2)

### Added
- **SEC-CORTEX-ACCESS-008 (P0)**: Anti-destruction guard on shared brain — `cortex_installs`
  role/first_seen ledger; `brain reset --scope self|all` with `--shared-ok` /
  `--all-installs-acknowledged` / `--force-foreign` gate; foreign-install refusal;
  `_store()` proactive ledger stamping; `DZP_CORTEX_INSTALL_ID` validation.
- **SEC-ELAST-002 (P3)**: LIKE-wildcard escape in `_protected_sql_clause`.
- **SEC-CORTEX-ACCESS-009 (P1)**: Pre-op `brain.db` backup to `<data_dir>/backups/` + retention +
  `PRAGMA integrity_check`/`foreign_key_check` + `integrity-fail.flag` + `brain restore --from --verify`.
- **SEC-CORTEX-ACCESS-010 (P1)**: Graceful degradation — `brain status` `availability_status`
  ok/degraded/unavailable + `DZP_CORTEX_SKIP_RELEASE_GATE` release-gate escape +
  SchemaTooNew/Mismatch exit 0.
- **SEC-ACCESS-008-NEW-001 (P3)**: Read-op ledger stamp fail-soft on locked DB.
- New config key: `backup_retention_count` (default 3).

### Deferred
- ACCESS-004/005/006 + 007/011 encryption + 012/013 → v9.8.x. CIA-triad design recorded.

### Verified
- Tests: **1140 passed**. Yuuji TDD + Megumi Tier-3 @approved every phase.

---

## [9.7.0] - 2026-06-18

### MINOR — Stage 3 Storage Elasticity (PLAN-CORTEX-UNIFIED-001)

### Added
- **Schema v4**: `last_recalled_at` nullable column on `content_refs`; v4 dispatch (v1/v2/v3 run
  in-mode); `migrate_cortex_elastic_9_7.py` (v3→v4, backup-first, `cortex_installs` ledger gate).
- **Eviction engine** (`Store._evict_to_budget`): strict priority (archives→untrusted→semi→LRU;
  NEVER evicts protected/trusted/live; SQL-guarded); per-install `storage_budget_mb` config;
  ingest post-run eviction (fail-soft); LRU opt-in privacy (`S3-RISK-004`).
- **Compact + advisory**: `store.compact()` content-addressed orphan-sweep + VACUUM
  (SEC-UNIFIED-004 fail-soft; S3-RISK-003 lock abort); `brain compact` CLI; `brain status --json`
  gains `"storage"` object; `cortex_trigger` RESERVE-D advisory (never fail-closed); `cortex-compact`
  lifecycle event.

### Fixed
- Test isolation: `conftest.py` neutralizes ambient `DZP_CORTEX_DATA_DIR`/`INSTALL_GROUP` env vars
  (root-caused a shared-label live-brain mutation — the `<project>-shared` scenario).

### Security
- SEC-ELAST-001 (`include_protected` SQL guard) + SEC-UNIFIED-004 closed.
- Deferred: SEC-ELAST-002 + PLAN-CORTEX-ACCESS-001 + SEC-CORTEX-ACCESS-007 (encryption-at-rest).

### Verified
- Tests: **1080 passed / 2 skipped / 0 failed**. Yuuji TDD + Megumi Tier-3 @approved each phase.

---

## [9.6.0] - 2026-06-17

### MINOR — Stage 2 Graph Structured Recall (PLAN-CORTEX-GRAPH-001)

### Added
- **Schema v3**: `cortex_entities`/`edges`/`query_cache`/BM25 FTS5 tables; `graph.py` typed
  entity/edge graph (go/no-go pack, query-time dual-filter trust); `brain entity`/`gnogo`/
  `release-check` CLI; `migrate_cortex_graph_9_6.py` (v2→v3, backup-first).
- **Hybrid retrieval** (`cortex/retrieval.py`): BM25+dense, TRUE RRF re-ranking, recency/trust
  re-rank, index_epoch query cache; `Store.hybrid_search`; `brain query --hybrid` / `brain cache`.
- **Proactive surfacing**: `cortex_trigger.py --recall` (DATA-not-instructions boundary; trusted,semi
  floor; [SUSPECT] flag; stdout secret redaction); `cortex/extractor.py` (SEC-ID/WI/Version/Decision
  entity extraction, schema-gated); `brain distill` (propose-only) / `brain seed` / `brain recall`;
  advisory wiring to `pre-protected-edit`, `pre-release`, `session-end`.

### Security
- SEC-GRAPH-001..005 P1 folded; SEC-GRAPH-NEW-001..004 + SEC-HYBRID-001..004 +
  SEC-GRAPH-009 + SEC-UNIFIED-003 closed.

### Verified
- Tests: **1005 passed / 2 skipped / 0 failed**. Yuuji TDD + Megumi Tier-3 @approved every phase.
  Distro manifest + 4 new modules.

---

## [9.5.0] - 2026-06-16

### MINOR — Cortex Interconnectivity (PLAN-CORTEX-UNIFIED-001 Stage 1)

### Added
- **`cortex_trigger.py`** (Phase 2): single shared wrapper for all lifecycle events; eliminates
  per-script Cortex imports.
- **`brain.py` lazy Embedder + `--full`** (Phase 3): embedder initialised on first use; `--full`
  forces complete rebuild.
- **Registry rewire + double-trigger removal** (Phase 4): `script_dependencies.yaml` routes all
  7 pre-existing events through `cortex_trigger.py`; direct `_sync_cortex_index` calls in
  `session_monitor.py` removed.
- **10 lifecycle events total**: 7 rewired + 3 net-new (`pre-publish`, `post-migration`, `post-rotation`).
- **Lifecycle skill → coordinator routing** (Phase 5b): `.claude/commands/` skills invoke
  `dzp.py event <name>` directly (closes S1-RISK-012 orphaned-event regression HIGH).

### Security
- SEC-P4-001..004 + SEC-UNIFIED-001 closed.

### Verified
- Tests: **774 passed / 1 skipped / 0 failed**. Yuuji TDD + Megumi Tier-3 @approved.

---

## [9.4.1] - 2026-06-16

### PATCH — Protected-Document Append-Only Enforcement (FEAT-GUARD-001)

### Added
- **Pre-commit guard** (`scripts/check_protected_append_only.py`): HEAD-blob byte-prefix invariant
  blocks truncation/overwrite of the three protected documents. CRLF-hardened.
  `DZP_ALLOW_PROTECTED_REWRITE=1` for authorized rewrites (rotation, restore).
- **Unified pre-commit hook** (`scripts/git-hooks/pre-commit` + `.ps1`): publish-skip →
  append-only guard → agent guard → validate-protocol in sequence (SEC-GUARD-003).
  Installer: `scripts/install-git-hooks.{sh,ps1}`.
- **Cortex stale `index.lock` self-heal**: mtime TTL guard prevents a stale lock blocking Cortex.
- Distro ships the guard scripts and hook installer.

### Security
- SEC-GUARD-001..006 all CLOSED.

### Verified
- Tests: 36 guard + 11 lock. Yuuji TDD + Megumi Tier-2 @approved.

---

## [9.4.0] - 2026-06-16

### MINOR — Content-Addressed Cortex Storage (PLAN-DESIGN-001)

Replaces per-scope chunk-addressed storage (v1) with a content-addressed model (v2): one vector
per distinct `content_hash`, reference-counted occurrences. Eliminates the ~55% shared-install
vector duplication (BUG-CORTEX-007) and closes the DESIGN-001 cross-scope orphan-cleanup
corruption path. Built across 7 phases (each Yuuji TDD + Megumi Tier-3); Gojo-coordinated
all-hands review. **Megumi final Tier-3 @approved** — all 13 §8 acceptance criteria PASS.
**350 passed / 1 skipped** brain + **21** distro tests; `assert_version` green (20 sources).

### Added
- v2 schema in `cortex/store.py`: `content` / `content_vectors` / `content_refs` with indexes
  on `content_hash`, `storage_key`, `(content_hash,trust)`; deterministic
  `ref_id = sha256(storage_key:line_start:content_hash)[:16]`.
- `init_schema` dispatch: fresh→v2; legacy v1 kept on v1 (never auto-stamped); v2→idempotent;
  >2→`SchemaTooNewError`; mismatch→`SchemaMismatchError`.
- Content-addressed upsert (one vector per hash), ref-count delete (`NOT EXISTS`, cross-scope
  shared vector preserved), v2 search (trust filter in SQL before dedup).
- `.protocol-state/migrate_cortex_storage_9_4.py` — reversible, parity-gated migration
  (`--check/--execute/--rollback`): backup-first, single `BEGIN IMMEDIATE`, pre-flight
  duplicate-key scan, parity gate before drop, idempotent; `cortex_installs` shared-DB version gate.
- v2 `doctor`/`dedup` diagnostics (ref-counts + true dedup ratio); distro ships + smoke-tests the
  migration utility (IMPL-002).

### Security
- SEC-CORTEX-009..024 closed across the feature. Accepted residual: SEC-CORTEX-016 (P3, vec0
  `lastrowid` integration-test gap — production fix in place, real-backend CI test deferred).
- Lock discipline: `busy_timeout` + `BEGIN IMMEDIATE` on all v2 write paths. Trust at reference
  level (no cross-scope trust elevation). Recall + trust-filter parity vs v1 proven by tests.

## [9.3.4] - 2026-06-16

### PATCH — Cortex Preflight + Hardening (PLAN-DESIGN-001 §0)

Gates the v9.4.0 content-addressed storage migration by shipping the schema-version guard to the
v9.3.x engine first. Gojo-coordinated **all-hands Tier-3** review (Megumi/Todo/Maki/Yuuji/Nobara).
**Megumi Tier-3 @approved.** **168 passed / 1 skipped** brain tests; version gate green (20 sources).

### Added
- Schema-version guard in `cortex/store.py`: `PRAGMA user_version` canonical authority +
  `metadata.schema_version` mirror; `SchemaTooNewError`/`SchemaMismatchError` **fail closed on ALL
  operations**; marker never downgraded (fixes the pre-v9.3.4 unconditional `user_version=1`
  corruption vector). New `errors.py` exception classes (exit codes 5/6).
- `cortex_installs` membership ledger (per PLAN-DESIGN-001 §0) to enable the v9.4.0 shared-DB
  version gate.
- Tests: `tests/brain/test_schema_guard.py`, `tests/brain/test_v934_preflight.py`.

### Security
- SEC-CORTEX-009 (dim DDL validation), SEC-CORTEX-010 (export secret re-filter),
  SEC-CORTEX-011 (rglob `recurse_symlinks=False`, Py3.13+), SEC-CORTEX-012 (PS1 hook stderr
  capture), SEC-CORTEX-013 (memory `remember()` injection suspect-flag).

### Performance
- Schema guard memoized per `Store` (eliminates per-call `init_schema` overhead);
  `search()` empty-check collapsed from a `COUNT(*)` to `SELECT 1 LIMIT 1`.

### UX
- Nobara P1: actionable `SchemaTooNewError`/`SchemaMismatchError` messages (which install to
  upgrade, DB path, recovery commands, fail-soft note).

### Changed
- PLAN-DESIGN-001 (v9.4.0) amended: deterministic `ref_id`, `content_refs` indexes,
  `cortex_installs` shared-DB gate, trust-filter parity, `NOT EXISTS` delete.

## [9.3.3] - 2026-06-15

### PATCH — Toji Audit Remediation (BugReport3 / PATCH-CORTEX-DIAG-001)

Sukuna-led remediation of the Toji Sentinel audit (`internal-docs/Patch Report/BugReport3.md`,
7 findings). **Megumi Tier-2 @approved** (3 accepted P3, zero blocking); **123/123 brain tests**
(80 baseline + 40 new); extended version gate green at 20 sources.

### Fixed
- **IMPL-002 — version reconciliation:** all 10 agent frontmatter stamps and the nested
  `project-state.json` straggler were stuck at `9.2.1` while the gate passed at `9.3.2`.
  All agent `[CORE FILE]`/`protocol_version` stamps, the gojo schema example, and every
  `project-state.json` `protocol_version` field reconciled to `9.3.3`. `scripts/distro/assert_version.py`
  **extended** to scan `protocol/*.agent.md` frontmatter and ALL project-state version fields
  (was 7 core files; now catches agent + nested drift — verified by a negative test).
- **SEC-001 — `verify-protocol.ps1`:** YAML validation now reads `protocol.config.yaml` as
  explicit UTF-8, fixing a Windows ANSI-codepage false-fail on the config's 128 non-ASCII bytes.
- **CODE-001 — `_SCOPED_PREFIX_RE`:** the scoped-key pattern was declared twice (ingest + store);
  consolidated to a single canonical definition in `store.py`, imported by `ingest.py`, so the two
  modules can never drift on the scoped-key format.
- **IMPL-001 — downstream report:** withdrew the "low-risk one-shot physical de-dup" framing; interim
  relief is now `brain dedup --report` (read-only) only. Destructive de-dup is gated behind the
  future content-addressed migration (DESIGN-001 / v9.4.0).

### Added
- **SEC-002 — indexable-extension allowlist:** ingest now requires a positive `index_extensions`
  allowlist (config-driven) in addition to the binary denylist (defense in depth), plus an opt-in
  per-file `max_file_chunks` cap (default `0` = unlimited) and largest-file/outlier reporting. The
  default allowlist is **project-agnostic (74 extensions** across docs/scripting/config/web/systems
  languages) so Cortex indexes any user project out-of-the-box, not just protocol files; scope stays
  user-configurable via `include_folders`/`include_code` in `brain.config.yaml`.
- **IMPL-003 — read-only Cortex diagnostics:** `brain dedup --report` (duplicate ratio by
  scope/content-hash) and `brain doctor` (chunks/rowmap/vectors integrity, trust distribution,
  engine-hash drift detector, largest indexed files). Both strictly read-only — no row/vector
  deletion (destructive de-dup formally rejected for this patch).

### Security (post-review hardening — all three P3s resolved)
- **SEC-CORTEX-DIAG-001:** `brain doctor` labels the engine hash as drift-detection-only (not tamper-proof).
- **SEC-CORTEX-DIAG-002:** `config.validate()` rejects non-string `index_extensions` entries.
- **SEC-CORTEX-DIAG-003:** `dedup_report()` redacts any `text_preview` flagged by `contains_secret`
  (dependency-injected redactor) so the report never re-discloses a credential to stdout.
- Regression tests added for each; **123** brain tests pass. v9.3.3 ships with zero open SEC findings.

### Deferred
- **DESIGN-001 — content-addressed / reference-counted Cortex storage:** the real fix for
  shared-brain physical duplication changes the storage model and requires migration handling;
  scheduled for **v9.4.0 MINOR** with migration tests, rollback notes, and Megumi review. Query-time
  dedup (BUG-CORTEX-006) keeps recall correct in the interim.

---

## [9.3.2] - 2026-06-15

### PATCH — Cortex Engine Hardening Upstream (PATCH-CORTEX-SCOPE-001)

Upstreams the Cortex engine hardening from downstream gitignored `.protocol-state/` files into the
**canonical** `cortex/` engine, closing **SEC-CORTEX-003** (next-sync-reverts-every-patch integrity
gap, OWASP A08). **93/93** Cortex tests; **Megumi Tier-2 @approved** (0 findings). v9.3.1 skipped
(combined single carving per USER).

### Fixed
- **SEC-CORTEX-003:** per-file index cap is config-driven (`max_file_bytes`, default 6 MB; was a
  hardcoded 1 MB).
- **SEC-CORTEX-001:** `_trust_for` is default-deny — only `protocol/`, `scripts/`, and core root docs
  are `trusted`; all other content → `semi`.
- **SEC-CORTEX-002:** placeholder-aware secret detection via shared `contains_secret()` (ingest +
  memory); high-confidence token formats always drop, `keyword[:=]value` drops only non-placeholder values.
- **SEC-CORTEX-004:** `config.validate()` rejects non-positive / non-int / bool `max_file_bytes`.
- **BUG-CORTEX-006:** query-time content-hash de-duplication in `store.py` across both search paths
  (trust filter precedes dedup).

---

## [9.3.0] - 2026-06-15

### MINOR — BugReport Remediation Bundle (PATCH-BUGREPORT-001)

A consumer-driven remediation release resolving 14 findings logged during downstream
v8.13.0 → v9.2.1 upgrades, plus one feature request. Sukuna-led; **Megumi Tier-3 @approved
(zero SEC-IDs)**; 63 brain + 36 session-monitor tests green; version-consistency and
PII/path publish gates passing.

### Fixed
- **BUG-SESSION-001 (HIGH, safety):** `session_monitor.py` crashed on timezone-naive legacy
  `last_alert_time` (aware−naive subtraction), silently disabling the 4h/6h/8h wellbeing
  alerts. Fixed with a centralized `_parse_utc()` normalizer across all timestamp parses.
- **BUG-SCHEMA-001:** `validation-rules.yaml` no longer requires the deprecated
  `tier_usage_statistics` block (migrated to `tier_tracking`).
- **BUG-VALIDATE-001:** `validate-protocol.py` no longer reports SUCCESS for an
  unvalidatable/empty run (false-negative hardened; exit codes are CI-sound).
- **BUG-VERIFY-001:** `verify-installation.py` manifest reconciled with
  `publish-manifest.yaml` — a fresh canonical install verifies green.
- **BUG-CORTEX-002/003/004:** actionable data-dir remediation hint for OneDrive/synced
  projects; Windows `huggingface_hub` symlink-warning suppressed by default; `hf_xet`
  noted as an optional faster-download dependency.
- **BUG-DISTRO-001:** removed a stray `.claude/commands/sukuna copy.md` editor duplicate and
  added a `* copy.*` publish-audit guard.

### Added
- **BUG-CORTEX-001/005 — first-class shared brain:** `install_group` (config) /
  `DZP_CORTEX_INSTALL_GROUP` (env) share one Cortex across nested installs without leaking an
  absolute machine path; **install-scoped source keys** make multi-install shared indexing
  non-destructive (no cross-install clobber of protected docs). Default single-install
  behavior is byte-identical — no DB migration required.
- **BUG-MIGRATE-001:** `migrate_state_9x.py` — additive 8.x → 9.x state migration
  (injects `tier_settings` / `validation_state` / `agent_registry`, repairs naive
  timestamps) with `--check` / `--execute` / `--rollback`.
- **BUG-VALIDATE-002:** `requirements-dev.txt` declares `jsonschema` / `PyYAML` for the
  protocol validation tooling.
- **FEAT-REQ-001:** opt-in, config-driven agent-file protection pre-commit hook
  (`scripts/git-hooks/` + `scripts/install-git-hooks.{sh,ps1}`), driven by
  `custom_agent_security.file_protection.immutable_paths`. Ships for consumers; not
  auto-installed.

### Changed
- **BUG-DOC-001:** `docs/installation/IMPLEMENTATION_GUIDE.md` refreshed to 9.x (DZP Cortex
  setup, 8.x → 9.x migration steps, version-agnostic copy examples).

### Notes
- Out of scope: BUG-SYNC-001/002 (project-local `dzp-sync` tooling, not part of canonical).

## [9.2.1] - 2026-06-14

### FEATURE — Central DZP Script Orchestration (PATCH-ORCH-001)

Adds a root-level `dzp.py` entry-point, a `.protocol-state/script_coordinator.py` engine, and a `script_dependencies.yaml` event registry that wire 7 DZP lifecycle events to sequenced, dependency-aware script steps. Builds on v9.1.1 base (v9.2.0 intentionally skipped per USER direction). Megumi Tier-3 @approved; 44 tests passed / 1 skipped; dev-only (distro-excluded).

#### A. New Files (dev-only, not shipped)
- **`dzp.py`** (root) — single CLI entry-point to run any registered DZP lifecycle event by name; dispatches to `script_coordinator.py`
- **`.protocol-state/script_coordinator.py`** — event-driven step sequencer with dependency resolution, per-step timeouts, fail-soft vs fail-CLOSED classification, structured logging
- **`script_dependencies.yaml`** — event registry mapping 7 lifecycle events to ordered step lists with gate policy and dependency declarations (event->step only)

#### B. 7 Registered Lifecycle Events
- `session-update` — orchestrates project-document sync + Cortex re-index (fail-soft)
- `session-end` — full Cortex rebuild + snapshot export (fail-soft)
- `ts-start` — troubleshooting session initialization steps (fail-soft)
- `ts-complete` — troubleshooting session completion + analytics (fail-soft)
- `pre-protected-edit` — pre-flight checks before protected document edits (fail-CLOSED)
- `pre-release` — release gate checks including assert_version + PII scrub (fail-CLOSED)
- `toji-snapshot` — Cortex snapshot export for Toji audit sessions (fail-soft)

#### C. Security (Megumi Tier-3 @approved)
- **SEC-ORCH-001..011** — 11 security controls applied to orchestration surface (input validation, path confinement, privilege separation, timeout enforcement, log sanitization, etc.)
- **SEC-COORD-001..005** — script_coordinator.py remediations (injection prevention, event allowlist, step enumeration guard, output capture sandboxing, error message sanitization)
- **SEC-COORD-005-EXT** — extended coverage for dynamic step resolution edge cases
- **One P3 accepted-risk** — documented in security-review.md; no P0/P1/P2 open

#### D. Test Coverage (Yuuji Tier-3)
- 44 tests passed / 1 skipped across unit + integration + E2E suites
- Coverage: event dispatch, step sequencing, dependency resolution, fail-soft/fail-CLOSED gates, timeout handling, concurrent execution guards

#### E. Distro Gate
- `dzp.py`, `script_coordinator.py`, `script_dependencies.yaml` are excluded from `dzp-publish` allowlist (dev-only tooling; end-user installations do not receive this layer)

#### Version Cascade
- All 7 assert_version-gated files bumped to `9.2.1`: `CLAUDE.md` x2, `VERSION.md`, `protocol.config.yaml`, `AI_INSTRUCTIONS.md`, `README.md`, `project-state.json`
- All 10 agent `protocol_version` stamps updated to `9.2.1`
- `python scripts/distro/assert_version.py --root .` — PASS

---

## [9.1.1] - 2026-06-14

### PATCH — Cortex Stabilization (PATCH-STABILIZE-001)

Stabilizes the published v9.1.0 DZP Cortex engine, hardens the brain-index hooks, reconciles leftover version drift, and aligns documentation with actual fail-soft behavior. Megumi @approved; zero new SEC-IDs. All findings are defects inherited from the v9.1.0 Cortex merge.

#### A. Cortex Core Bug Fixes (PR#92 CodeRabbit)
- **brain.py** (PR#92:73) — propagate `--allow-unsafe-data-dir` flag consistently to `status` and `query` commands; it was previously applied only on initialization, leaving the flag silently ignored for those subcommands.
- **brain.py** (PR#92:95) — derive the embedding vector dimension from the loaded model at runtime instead of hard-coding 384; mismatched dimensions caused silent upsert corruption when a non-default model was configured.
- **cortex/ingest.py** (PR#92:153) — guard against chunk/vector count mismatch before upsert; previously a cardinality mismatch would cause an unhandled exception mid-batch, leaving the index in a partial state.
- **cortex/paths.py** (PR#92:75) — anchor relative `data_dir` override paths to `repo_root`; they were previously resolved against the process CWD, which broke invocations from any directory other than the project root.

#### B. Hook Hardening (same class as orchestration SEC-ORCH-002/006)
- **`.claude/settings.template.json`** (Critical) — add missing `$TimeoutSeconds = 30` definition before the PowerShell hook body; without this the hook threw `TerminatingError: $TimeoutSeconds not recognized` and the session-end index was never run.
- **`scripts/brain-index-hook.ps1` + `.sh`** — replace repo-path interpolation into the `python -c` heredoc with argv-data passing (`python script.py "$repoPath"`); paths containing apostrophes or special characters were breaking the inline source string.
- **`scripts/brain-index-hook.ps1` + `.sh`** — make lock acquisition atomic using a create-exclusive pattern instead of the `Test-Path`→`New-Item` two-step (TOCTOU race); tie lock ownership to the invoking PID so cleanup cannot remove a lock held by a concurrent legitimate process.

#### C. Robustness
- **`scripts/dependency-scanner.py`** (PR#92:742) — confine the `--export` output path to the repository root; previously it accepted any filesystem path, creating a potential write-outside-repo vector.

#### D. Version-Drift Reconciliation
- **`.protocol-state/project-state.json`** — reconcile two nested straggler `protocol_version` fields (`session_tracking.protocol_version` and `tier_tracking.metadata.protocol_version`) to `9.1.1`; these were left at pre-9.1.0 values by the v9.1.0 cascade.

#### E. Documentation Alignment
- **`.claude/commands/session-update.md`** — replace `&&`-chained shell snippet in the Cortex re-index step with a fail-soft `if status { index } else { proceed }` pattern to match the actual `session_monitor._sync_cortex_index()` fail-soft implementation.
- **`protocol/skills/session.md`** — wire the Cortex snapshot export into `/session end` step or remove the promise from docs; the gap between documented behavior and implementation was a source of confusion.
- **`protocol/skills/ts.md`** — use the default trust tier for Cortex query calls in troubleshooting flows; keep Cortex failures visible (not silenced) so agents can report index staleness.
- **`protocol/SUKUNA-REPORT.md`** — correct the fast-path invocation note (was referencing the `sync` subcommand; correct subcommand is `update`).
- **`slash-commands/ts-codered.md`** — make the Cortex footer banner mandatory, not optional; Code Red sessions must always surface Cortex recall state.

#### F. Sukuna Live-Bug Fixes (pre-existing v9.1.0 defects)
- **`.protocol-state/tier-statistics.py`, `gojo-learn.py`, `sukuna-learn.py`** — insert `scripts/` onto `sys.path` before the `from verify_working_directory import …` statement; the import was failing with `ModuleNotFoundError` when scripts were invoked from the project root (the only normal invocation path).
- **`.protocol-state/snapshot_integration.py`** (line 54) — correct the runtime constant from `scripts/create-snapshot.py` to `.protocol-state/create-snapshot.py`; auto-snapshots were silently failing because the path did not exist. Also updated `SNAPSHOT_INTEGRATION.md`, `DEPENDENCY_SCANNER_GUIDE.md`, and `gojo-snapshot-integration-guide.md` to remove the stale path references.

#### G. Session-Monitor Safety Defect (discovered during stabilization)
- **`.protocol-state/session_monitor.py`** — `is_high_risk_operation()` was silently returning `False` for the common short-form production push commands (`git push main`, `git push master`, `git push production`) as well as `deploy to production`, `docker-compose up production`, and `kubectl apply production`. With the 6h+ `high_risk_operations_blocked` flag set, those operations were **NOT being blocked** — a real gap in the Absolute Safety enforcement. Added the missing literals so the safety blocker covers them.
- **`.protocol-state/session_monitor.py`** — `should_block_operation()` now includes the `🛑` marker and reports the authoritative stored duration (not just live wall-clock) in the block reason.
- **`tests/test_session_monitor.py`** — corrected one stale test (`test_handles_very_long_operations`) that assumed regex word-boundary matching. Full suite now 104/104 pass; `verify-auto-invoked.py` reports safety enforcement FUNCTIONAL.

#### Version Cascade
- All 7 assert_version-gated files bumped to `9.1.1`: `CLAUDE.md` ×2, `VERSION.md`, `protocol.config.yaml`, `AI_INSTRUCTIONS.md`, `README.md`, `project-state.json`.
- All 10 agent `protocol_version` stamps updated to `9.1.1`.
- `python scripts/distro/assert_version.py --root .` — PASS.

---

## [9.1.0] - 2026-06-14

### MINOR — DZP Cortex: Local Semantic Memory (PLAN-BRAIN-002)

#### PLAN-BRAIN-002: DZP Cortex Brain Feature
- Local semantic-memory index using sqlite-vec + fastembed (no external API after first model download). The Cortex **engine** lives at `.protocol-state/brain/` (`brain.py` + `cortex/*.py` + `requirements-brain.txt`) and is **tracked + shipped**. Only the runtime **data** (DB, memories, model cache, logs, snapshots) lives in the external dir `%LOCALAPPDATA%/dzp-cortex/<install-id>/` (XDG equivalent on macOS/Linux) and is never committed.
- `/brain` slash command (`.claude/commands/brain.md`) and skill (`protocol/skills/brain.md`) for query, index, remember, status, and export operations.
- `scripts/brain-index-hook.{sh,ps1}` — incremental index hook (fail-soft, lock-guarded, 30s timeout).
- `scripts/brain.{sh,ps1}` — CLI wrappers for direct brain use without invoking the full agent stack.
- `tests/brain/` — unit + integration tests for brain indexing and retrieval (excluded from distro).
- **Phase 10 agent doc blocks**: all 10 `protocol/*.agent.md` files updated with Cortex context sections (when/how to invoke brain retrieval during agent workflows).

#### Cortex Distro Shipping + Workflow Integration
- **Engine now ships in the distro**: `scripts/distro/publish-manifest.yaml` allowlists the `.protocol-state/brain/` engine + `scripts/brain*.{ps1,sh}` wrappers/hooks (security-cleared by Megumi). Previously the docs shipped without the engine — a publish-readiness defect caught by the distro dry-run.
- **SEC-BRAIN-012** (@approved): `tests/brain` added as an explicit `forbid_tokens` tripwire (its `__pycache__` `.pyc` bytecode bakes owner filesystem paths). Scoped to `tests/brain` (not bare `tests`) to avoid collision with vendored `node_modules/.../tests`.
- **Publish-gate hardening**: `scripts/dzp-publish.ps1` now checks `$LASTEXITCODE` after the audit stage and both `assert_version` calls — a failed PII/exclude/version audit can no longer reach `git commit`/`push` (previously the gate did not block on a native non-zero exit).
- **Cortex Integration Contract** added to `protocol/skills/brain.md` — canonical fail-soft / status-gated / trust-level rules referenced by all skills and launchers.
- **Workflow integration**: RECALL/REMEMBER/INDEX hooks added to `protocol/skills/{ts,session,dzp-roe}.md`; a Cortex pointer footer added to all slash-command launchers (28 in `.claude/commands/` + 26 in `slash-commands/` = 54 files); `brain.md`/`dzp-roe.md` added to the `slash-commands/` mirror.
- **DZP↔Cortex gap closures** (red-team): `/session end` now runs `export --snapshot` so Toji's read-only snapshot exists; Cortex onboarding (install deps, first index, model-download note, **and the auto-index hook setup**) added to `README.md`.
- **Sanitized settings template ships**: new `.claude/settings.template.json` (PII-free starter pre-wiring the `SessionEnd` auto-index hook + `brain` command allow-list) is git-tracked (via `.gitignore` negation) and shipped in the distro (manifest `include_files`). Users `cp` it to `.claude/settings.json` to enable auto-indexing. The **real** `.claude/settings.json` stays gitignored (local paths + personal permission allowlist) and never commits/ships. This makes GAP-01 a shipped artifact, not just documentation.

#### Security Remediation (Cortex)
- **SEC-BRAIN-007** (@approved): `.gitignore` backstop entries (model cache, `*.db`, memories, snapshot) confirmed in `.protocol-state/brain/.gitignore` and `scripts/distro/distro.gitignore`.
- **SEC-BRAIN-008** (@approved): AWS secret patterns (`access_key_id` / `secret_access_key`) added to the Cortex ingest scrub in `.protocol-state/brain/cortex/ingest.py` (shared with the memory write path). Residual secret-format coverage (GCP/Azure/bare tokens) logged as a future non-blocking sweep — **not yet implemented**.
- **SEC-BRAIN-011** (P3, accepted): `brain-index-hook.sh` inline-Python shell-metachar hardening — future non-blocking item.

#### Performance Gate (no-daemon CLI)
- Targets formally defined for the no-daemon CLI: `query`/`remember` <3s, full index ≤5min, incremental no-op <5s. Canonical benchmarks pass; STUB p95 (k=5) = 0.270s. Sub-1s warm latency deferred to a future daemon. (Supersedes an earlier "sub-500ms" figure, which was a documentation error.)

#### /session update — Full-Sync Orchestrator + Cortex-in-Sync Integration
- **`/session update` promoted to CORE full-sync orchestrator.** Plain `update` now runs: timestamp → full project-document sync (project-state.json, domain.record.md [Gojo-gated], dev-notes.md, security-review.md, secret-scan-before-write, timestamped backups) → **mandatory Cortex incremental re-index** (fail-soft, status-gated). Git commit/push remains approval-gated. `update --time-only` preserves the original fast timestamp-only path unchanged. `check-and-record` / `continue` / `resume` subcommands unchanged.
- **Cortex re-index is now a mandatory step of the project-document sync.** Incremental (`--incremental`) on every `/session update`; full rebuild on `/session end`. Status-gated before the re-index call; fail-soft if Cortex is unavailable (never blocks the sync). Implemented in `.protocol-state/session_monitor.py` via `_sync_cortex_index`, `_cortex_index_lock_exists`, and `_cli_update` methods.
- **Cortex pointer banners** (top + footer) added to the three protected project documents (`dev-notes.md`, `security-review.md`, `domain.record.md`) and their three distro templates, ensuring fresh installations inherit the Cortex workflow guidance.

#### Security Hardening (P3 path-traversal defense-in-depth + doc fix)
- **Snyk python/PT triage (24 findings, Megumi @approved):** 21 findings classified as false-positive (local single-user CLIs; argv/env inputs are owner-supplied). 3 classified P3 defense-in-depth and remediated; 0 true-positive.
- **SEC-BRAIN-009** (@approved, P3): `brain.py` snapshot `--out` argument now rejects writes targeting `protocol/`, `.claude/`, `scripts/`, or the 5 root core `.md` files. Confinement prevents accidental overwrite of CORE files via the export path.
- **SEC-SCRIPT-001** (@approved, P3): `dependency-scanner.py` `--export` path confined to cwd; rejects paths containing `..` traversal or absolute paths outside the project root.
- **SEC-SCRIPT-002** (@approved, P3): `assert_version.py` `--root` argument now checks for the DZP marker file (`protocol.config.yaml`) before proceeding, preventing silent misfire against unrelated directories.
- **SEC-DOC-001** (@applied): corrected three `/session update` doc files that described the fast path as `session_monitor.py sync --time-only`; the correct invocation is `session_monitor.py update --time-only` (`--time-only` is parsed in the `update` branch, not `sync`).

### Distro Publication Status (updated)
- **Test gate: CLEARED** — Cortex has been functionally tested by the owner; the "GATED on user acceptance testing" gate is cleared.
- **`DZP-v9.1.0` publish branch**: created and committed **locally** via `dzp-publish.ps1 -ForceClean -NoPush`. Branch exists locally; **not yet pushed** to the public canonical. Public push pending explicit owner go-ahead.
- Distro **dry-run passes all gates** (stage/identity/content scrub, PII audit, path audit, version assert at v9.1.0).

---

## [9.0.0] - 2026-06-13

### MAJOR — Distribution Architecture + Version Reconciliation

#### PATCH-DISTRO-001: Distro Publish Architecture
- Clean dev/distribution split. Production files publish to the canonical GitHub repo via an orphan `release` branch checked out as a `distro/` git worktree, driven by an allowlist `dzp-publish.{sh,ps1}` script — the dev workspace never reaches canonical.
- Pipeline: allowlist stage → identity scrub (`protocol.config.yaml`) → **content-level PII scrub** (personal email → GitHub Security Advisories link; real name → `DewyHRite`; local `C:\Users\…` paths → placeholder) → **content-PII audit (fail-loud)** → forbidden-path audit → **version-consistency assertion** across `CLAUDE.md` ×2, `VERSION.md`, `protocol.config.yaml`, `AI_INSTRUCTIONS.md`, and `project-state.json`.
- New: `scripts/distro/{publish-manifest.yaml, assert_version.py, dzp_publish_core.py, distro.gitignore}`, `scripts/dzp-publish.{sh,ps1}`, `tests/distro/test_publish_core.py` (9 tests). Deprecates `scripts/sync-release.ps1`.
- Security: full Megumi Tier-3 pre-publication audit; SEC-001..007 remediated (PII removed; two internal review docs excluded).

#### PATCH-TOJI-001: Toji External Auditor fabrication fix (CRITICAL)
- Closes ISSUE-DZP-001: Toji rebound from the non-binding `vscode/*` toolset to real Claude Code tools (report-only) so it binds and stops fabricating audits. Anti-fabrication constraints (CONSTRAINT_016–018) + a `tool_uses=0` tripwire. Registered Toji in the runtime `agent_registry` (ISSUE-DZP-003). Toji file v1.2.0 → v1.2.1.

#### Version reconciliation
- All version-bearing files + all 10 agent definitions stamped to **v9.0.0**.
- Caught `project-state.json` straggler (lagging at 8.12.0). Folded in the previously under-documented **v8.13.0** (Toji 10th agent, Session Monitoring Enhancement PATCH-SESSION-004/005/006, State Consolidation PATCH-STATE-001).
- Added `project-state.json` `protocol_version` to the version-consistency gate (closes ISSUE-DZP-006/007).

### Deferred
- DZP Cortex (local semantic-memory "separate brain") → **v9.1.0** (built and tested in dev; excluded from distribution until shipped).

---

## [8.12.0] - 2025-12-29

### Added

#### **PATCH-SESSION-004: Session Monitoring Enhancement** - Coverage gap remediation (70-85% → 85-90%)

**Purpose**: Close critical session monitoring coverage gaps identified through adversarial analysis. PATCH-SESSION-003 provided only 70-85% coverage (not 95% as claimed) due to context compaction, agent bypass, and prompt non-compliance.

1. **Component 1: Configurable Debounce Threshold**
   - Added `debounce_threshold_minutes` to `protocol.config.yaml` (configurable 15-60 range, default: 30)
   - Added `allow_runtime_override: true` for CLI `--debounce` flag support
   - Implemented `_load_debounce_config()` method in `session_monitor.py`
   - Modified `check_alert_needed()` to use configurable debounce from YAML or CLI
   - Reduces false negatives during rapid prototyping sessions

2. **Component 2: Compaction-Resistant Markers**
   - Added Critical Sections Index to `protocol/gojo.agent.md` (lines 199-211)
   - Wrapped AUTO-INVOKED section with HTML comment markers (lines 618-639)
   - Markers: `<!-- CRITICAL: DO NOT REMOVE - SAFETY SYSTEM (PATCH-SESSION-004) -->`
   - Protects AUTO-INVOKED section from context compaction removal (closes 5-10% gap)

3. **Component 3: Alert Tracking Dashboard**
   - Created `.protocol-state/session-monitoring-report.py` (~200 lines)
   - Functions: `check_auto_invoked_integrity()`, `calculate_expected_alerts()`, `analyze_alert_effectiveness()`, `generate_report()`
   - Detects alert undercount by comparing actual vs expected alerts
   - JSON output mode support (`--json` flag)
   - Usage: `python .protocol-state/session-monitoring-report.py`

4. **Component 4: AUTO-INVOKED Verification Script**
   - Created `scripts/verify-auto-invoked.py` (~170 lines)
   - 6 validation checks: section existence, HTML markers, required keywords, minimum length
   - CI/CD integration with exit codes (0 = pass, 1 = fail)
   - Verbose mode support (`--verbose` or `-v`)
   - Prevents AUTO-INVOKED section removal in automated workflows

5. **Component 5: Agent Invocation Tracking**
   - Created `.protocol-state/agent-invocation-tracker.json`
   - Schema tracks direct vs routed invocations for all 9 agents
   - Added `record_agent_invocation()` method to `session_monitor.py`
   - Bypass detection: Logs direct agent invocations during long sessions (>= 30 min)
   - CLI command: `python session_monitor.py record-invocation <agent_name> [--routed]`
   - Detects 10-15% coverage gap from agent bypass patterns

#### **PATCH-STATE-001: State File Consolidation** (2025-12-31)
- **Purpose**: Consolidate 4 fragmented state files into unified `project-state.json` with nested namespaces
- **Problem**: State fragmentation across `session-state.json`, `troubleshooting-history.json`, `agent-invocation-tracker.json`, and duplicated tier statistics caused data inconsistency and maintenance overhead
- **Solution**: Created centralized `ProjectStateManager` class with consolidated namespaces and non-destructive migration system
- **Key Changes**:
  1. **Consolidated Namespaces**:
     - `session-state.json` → `project-state.json::session_tracking`
     - `troubleshooting-history.json` → `project-state.json::troubleshooting`
     - `agent-invocation-tracker.json` → `project-state.json::agent_invocation_tracking`
     - Deduplicated `tier_usage_statistics` + `tier_statistics` → `project-state.json::tier_tracking`
  2. **ProjectStateManager** (`.protocol-state/project_state_manager.py`, 558 lines):
     - Centralized state access for all DZP components
     - Automatic fallback to legacy files if consolidated namespaces unavailable
     - Cross-platform file locking (Windows msvcrt, Unix fcntl)
     - Atomic writes using tempfile pattern
  3. **Migration System** (`.protocol-state/migrate_state_consolidation.py`, 368 lines):
     - Automatic backup creation with timestamps
     - Dry-run mode for safety
     - Migration status detection
     - Rollback capability
  4. **Updated Scripts** (8 total):
     - `session_monitor.py`, `troubleshooting_tracker.py`, `tier-statistics.py`, `tier-enforcement.py`
     - `gojo-learn.py`, `sukuna-learn.py`, `restore-snapshot.py`, `create-snapshot.py`
     - All use ProjectStateManager with backward compatibility
  5. **Updated Documentation**:
     - `protocol/skills/session.md` (v1.0.0 → PATCH-STATE-001)
     - `protocol/skills/ts.md` (v1.0.0 → v1.1.0)
     - `protocol/gojo.agent.md` (added Option 6: Migrate State Consolidation)
- **Migration Path**:
  ```bash
  # Check if migration needed
  python .protocol-state/migrate_state_consolidation.py --status

  # Dry run (no changes)
  python .protocol-state/migrate_state_consolidation.py --dry-run

  # Execute migration (with automatic backups)
  python .protocol-state/migrate_state_consolidation.py --execute
  ```
- **Backward Compatibility**: All scripts fallback to legacy files if consolidated namespaces unavailable. No breaking changes.
- **Impact**: Reduced file count from 4 to 1, eliminated tier statistics duplication, improved data consistency, single source of truth for DZP state
- **Files Created**: `project_state_manager.py`, `migrate_state_consolidation.py`
- **Files Modified**: 8 Python scripts + 3 documentation files (session.md, ts.md, gojo.agent.md)

#### **PATCH-TS-001: Unified Troubleshooting Session Tracker** (2025-12-31)
- **Purpose**: Centralized tracking system for all /ts tier commands with permanent historical analytics
- **Problem**: No historical data on troubleshooting patterns, tier effectiveness, or escalation frequencies
- **Solution**: Created `.protocol-state/troubleshooting_tracker.py` (585 lines) with permanent session storage
- **Key Features**:
  1. **Session Management**: start, update, complete, escalate, status commands
  2. **Tier Analysis**: Success rates, average durations, escalation patterns per tier (1-5)
  3. **File Frequency Tracking**: Identifies most commonly problematic files across sessions
  4. **Pattern Recognition**: Statistical analysis of tier effectiveness and escalation triggers
  5. **Permanent Retention**: All sessions kept indefinitely in `troubleshooting-history.json`
- **Commands Added**:
  - `python troubleshooting_tracker.py start <tier> "<description>" "<files>"`
  - `python troubleshooting_tracker.py update <session_id> "<status>"`
  - `python troubleshooting_tracker.py complete <session_id> "<resolution>"`
  - `python troubleshooting_tracker.py escalate <session_id> <new_tier> "<reason>"`
  - `python troubleshooting_tracker.py status [session_id]`
  - `python troubleshooting_tracker.py stats` (NEW - historical analytics)
- **Integration**: Updated `protocol/skills/ts.md` to review stats before tier selection
- **Files Created**: troubleshooting_tracker.py, troubleshooting-history.json
- **Files Modified**: protocol/skills/ts.md (added Step 0 - stats review)
- **Impact**: Data-driven tier selection, pattern learning, troubleshooting effectiveness tracking

### Fixed

#### **Windows Compatibility: Unicode Encoding Error**
- **Issue**: `UnicodeEncodeError` in Windows command prompt when displaying emoji characters
- **Root Cause**: Windows cmd.exe (cp1252 encoding) cannot display Unicode emojis
- **Fix**: Replaced 20+ Unicode emojis with ASCII equivalents in `session_monitor.py`
  - `⚠️` → `[!]`, `✅` → `[OK]`, `📊` → `[STATUS]`, `⏸️` → `[PAUSED]`
  - `🛑` → `[BLOCKED]`, `❌` → `[ERROR]`, `ℹ️` → `[INFO]`, `🗑️` → `[DELETE]`
  - `💡` → `[TIP]`, `🌙` → `[LATE]`
- **Testing**: All commands tested on Windows cmd.exe with no encoding errors

#### **PATCH-SESSION-005-v2: Complete Stale Timestamp Fix + State Management + Permission System** (2025-12-31)
- **Priority**: P0-Critical (User Safety)
- **Discoverer**: Sukuna (System Update Adversary)
- **Issue**: Three critical stale timestamp bugs completely disabled user safety systems
- **Bugs Fixed**:
  1. **Status Display Failure**: `get_session_summary()` always showed "0 minutes" for 15+ hour sessions
  2. **Historical Data Corruption**: `_archive_session()` permanently stored sessions with "0 minutes" duration
  3. **Safety System Complete Failure**: `should_block_operation()` NEVER blocked high-risk operations, even after 47+ hours
- **Root Cause**: Methods read stale `metrics['total_duration_minutes']` from JSON state instead of calculating live duration from timestamps
- **Fix**: Added `_calculate_current_duration()` and `_calculate_current_continuous_work()` helper methods (lines 942-995)
- **Extensions Added**:
  - **Extension 2 - State Management**: 4 new methods to update project-state.json, dev-notes.md, domain.record.md on session events
  - **Extension 3 - Permission System**: Gojo-only access to domain.record.md via `DZP_AGENT=gojo` environment variable
- **Files Modified**: session_monitor.py (+180 lines), session.md (updated with `DZP_AGENT=gojo`)
- **Impact**: User safety systems RESTORED - high-risk blocking now functional, duration display accurate, data integrity preserved

### Changed

- `protocol.config.yaml`: Added `safety.session_tracking.debounce_threshold_minutes` (default: 30)
- `protocol/gojo.agent.md`: Added Critical Sections Index and HTML safety markers
- `.protocol-state/session_monitor.py`: Debounce config loader, invocation tracking, Unicode fixes
- `VERSION.md`: Updated to v8.12.0 with comprehensive release notes
- `project-state.json`: Protocol version 8.11.0 → 8.12.0

### Documentation

- `VERSION.md`: Updated to v8.12.0 with 5-component breakdown
- `CHANGELOG.md`: This entry
- `docs/getting-started.html`: Updated with v8.12.0 features (session monitoring enhancements)
- `protocol/SUKUNA-REPORT.md`: Added PATCH-SESSION-004 comprehensive documentation

### Security

- Megumi security review conducted on all new scripts:
  - `scripts/verify-auto-invoked.py`
  - `.protocol-state/session-monitoring-report.py`
  - Agent invocation tracking logic in `session_monitor.py`
- Review scope: File I/O security, input validation, information disclosure, code injection, state integrity

---

## [8.10.0] - 2025-12-25

### Added

#### **DZP Rules of Engagement (ROE)** - Post-compaction recovery system

**Purpose**: Solve user pain point of repeatedly explaining DZP protocol rules after context compaction. Provides single-command context restoration.

1. **DZP ROE Skill** (`protocol/skills/dzp-roe.md`)
   - 9-step workflow for complete protocol recovery
   - Step 1: Read current project state
   - Step 2: Output DZP protocol summary (9 agents, roles, restrictions)
   - Step 3: Update project-state.json (compaction recovery tracking)
   - Step 4: Log to domain.record.md (Gojo/Sukuna only)
   - Step 5: Update dev-notes.md (continuity note)
   - Step 6: Run protocol validation (scripts/validate-protocol.py)
   - Step 7: Verify agent compliance (all 9 agents)
   - Step 8: Output parallel workflow guidance
   - Step 9: **Prompt agent to continue tasks** with proper DZP workflow

2. **Slash Command** (`.claude/commands/dzp-roe.md`)
   - User-invocable via `/dzp-roe`
   - Optional context argument: `/dzp-roe working on authentication`
   - Invokes dzp-roe skill programmatically

3. **State Schema Update** (`.protocol-state/project-state.json`)
   - Added `compaction_recovery` top-level key
   - Fields: `last_recovery_timestamp`, `recovery_count`, `recovery_history[]`
   - Tracks all ROE invocations with timestamps and context

4. **Skill Registry Updates**
   - `SKILL_REGISTRY.md` v3.0.0 - Added dzp-roe to Custom Skills Registry and Meta Skills category
   - `AGENT_SKILLS_MAP.yaml` v4 - Mapped dzp-roe to ALL 9 agents (gojo, yuuji, megumi, nobara, todo, maki, panda, inumaki, sukuna)

5. **Task Continuation Feature**
   - Step 9 extracts last 10 dev-notes.md entries to provide context
   - Prompts agent to resume previous work
   - Provides implementation routing guidance (5 agents → Yuuji)
   - Reinforces parallel vs sequential workflow patterns

### Changed

- `project-state.json`: Protocol version 8.9.0 → 8.10.0
- All skill-related files updated to reference v8.10.0

### Documentation

- `VERSION.md`: Updated to v8.10.0 with release summary
- `CHANGELOG.md`: This entry
- `README.md`: Added `/dzp-roe` to key features
- `SLASH_COMMANDS_INSTALLATION.md`: Added `/dzp-roe` installation instructions
- `AI_INSTRUCTIONS.md`: Added post-compaction recovery workflow
- `SUKUNA-REPORT.md`: Documented UPDATE-2025-12-25-002

---

## [8.9.0] - 2025-12-22

### Added

#### **Claude Skills Integration** - 16 Anthropic skills mapped to all 9 agents

**Purpose**: Integrate official Claude Skills from Anthropic repository for enhanced document creation, testing, and design capabilities.

1. **Anthropic Skills (16 total)**
   - Document Skills: `pdf`, `docx`, `xlsx`, `pptx`
   - Design Skills: `frontend-design`, `canvas-design`, `brand-guidelines`, `theme-factory`
   - Development Skills: `web-artifacts-builder`, `webapp-testing`, `mcp-builder`
   - Meta Skills: `skill-creator`, `doc-coauthoring`
   - Communication: `internal-comms`, `slack-gif-creator`, `algorithmic-art`

2. **Skill Mapping** (`protocol/skills/AGENT_SKILLS_MAP.yaml` v3)
   - Gojo: skill-creator, pptx, internal-comms, doc-coauthoring
   - Yuuji: web-artifacts-builder, webapp-testing, mcp-builder, skill-creator
   - Megumi: pdf, webapp-testing, doc-coauthoring
   - Nobara: pdf, docx, pptx, frontend-design, web-artifacts-builder, brand-guidelines, canvas-design, theme-factory, algorithmic-art, slack-gif-creator
   - Todo: xlsx, doc-coauthoring
   - Maki: xlsx, theme-factory, doc-coauthoring
   - Panda: xlsx, mcp-builder, doc-coauthoring
   - Inumaki: pdf, docx, internal-comms, doc-coauthoring
   - Sukuna: skill-creator, doc-coauthoring

3. **Skill Registry Update** (`protocol/skills/SKILL_REGISTRY.md` v2.0.0)
   - Added Anthropic Skills table with all 16 skills
   - Added Sukuna skills section
   - Risk levels documented per skill

---

#### **Implementation Restrictions** - 5 agents now route code changes through Yuuji

**Purpose**: Ensure code implementation is centralized through Yuuji for quality control.

1. **Restricted Agents** (Cannot use Edit/Bash for code)
   - Nobara: Removed `edit` tool (already no bash)
   - Todo: Removed `edit`, `bash` tools
   - Maki: Removed `edit`, `bash` tools
   - Panda: Removed `edit`, `bash` tools
   - Inumaki: Removed `edit`, `bash` tools

2. **Allowed Actions for Restricted Agents**
   - Create documentation and reports (Write tool)
   - Design specifications and schemas
   - Analyze code and provide recommendations
   - Invoke Yuuji for implementation via `@implementation` handoff

3. **Preserved Capabilities**
   - Megumi: Original restrictions maintained (no edit, no bash)
   - Yuuji: Full implementation access (edit, bash)
   - Gojo: Full access for protocol management
   - Sukuna: Full access for system updates

---

#### **File Rotation System** - Generalized rotation for dev-notes.md and security-review.md

**Purpose**: Prevent agent state files from exceeding size limits.

1. **New Script** (`scripts/file-rotate.py`)
   - Supports dev-notes.md and security-review.md
   - 25k character threshold (configurable)
   - Archives to `.protocol-state/archive/{filename}/`
   - Keeps last 10 archives
   - Preserves header section after rotation

2. **Usage**
   - Check: `python scripts/file-rotate.py --file dev-notes --check`
   - Rotate: `python scripts/file-rotate.py --file dev-notes --rotate`
   - List supported files: `python scripts/file-rotate.py --list`

---

#### **OWASP Cheatsheet Integration** - Megumi enhanced with comprehensive security references

**Purpose**: Equip Megumi with OWASP Cheatsheet Series for security reviews.

1. **Tier 1 - Critical** (Always Reference)
   - Authentication, Session Management, Password Storage
   - SQL Injection, Input Validation, Query Parameterization
   - XSS Prevention, DOM XSS Prevention, CSRF Prevention

2. **Tier 2 - High Priority**
   - Cryptographic Storage, Key Management, Secrets Management
   - Content Security Policy, Clickjacking Defense
   - REST Security, GraphQL Security

3. **Tier 3 - Context-Specific**
   - Docker Security, Kubernetes Security
   - NodeJS, Java, Django, DotNet Security

4. **Security Review Format**
   - Findings now include OWASP cheatsheet references
   - Direct links to relevant cheatsheets per vulnerability type

---

### Changed

- **All 9 Agent Files**: Updated to v8.9.0, added `skill` tool
- **Nobara, Todo, Maki, Panda, Inumaki**: Removed edit/bash tools, added implementation restriction comments
- **AGENT_SKILLS_MAP.yaml**: Updated to v3 with complete Anthropic skill mapping
- **SKILL_REGISTRY.md**: Updated to v2.0.0 with Anthropic skills table
- **Megumi**: Added OWASP Cheatsheet Quick Reference section

### Security

- Implementation restrictions prevent unauthorized code modifications by design-focused agents
- File rotation preserves audit trail in timestamped archives
- OWASP cheatsheet integration provides standardized security reference

---

## [8.8.0] - 2025-12-06

### Added

#### **Domain Record System** - Shared notes repository for Gojo and Sukuna

**Purpose**: Prevent agent files from exceeding 25k token limit while enabling crash recovery

1. **File Structure** (`.dzp-domain/`)
   - `domain.record.md` - Shared notes repository (Gojo + Sukuna ONLY access)
   - `archive/` - Rotated archives (auto-rotation at 5,000 lines)
   - `.rotation-metadata.json` - Rotation history tracking

2. **Content Types**
   - Session notes and observations
   - Strategic decisions with rationale
   - Protocol update tracking
   - Learning patterns across sessions
   - Crash recovery checkpoints

3. **Access Control** (9 agent files updated)
   - Gojo: Full READ/WRITE access with operational documentation
   - Sukuna: Full READ/WRITE access with update-focused documentation
   - All other agents: DENIED (yuuji, megumi, nobara, todo, maki, panda, inumaki)
   - File access restrictions added to all 7 non-Gojo/Sukuna agent files

4. **Auto-Rotation Script** (`scripts/domain-record-rotate.py`)
   - Check size: `python scripts/domain-record-rotate.py --check`
   - Force rotation: `python scripts/domain-record-rotate.py --rotate`
   - Archives at 5,000 line threshold
   - Keeps last 10 rotations (configurable)
   - Windows-compatible output (no emoji encoding errors)

5. **Configuration** (`protocol.config.yaml`)
   - Added `domain_record` section with rotation, access, and git tracking settings
   - Conditional git tracking (gitignored by default, user-configurable)
   - Integrity monitoring enabled

6. **File Protection** (`.protocol-state/system-update-framework/file-classifications.json`)
   - Domain record added to `project_state_protected` (NEVER_OVERWRITE during updates)
   - Archives protected from system updates

7. **Validation Integration** (`scripts/validate-protocol.py`)
   - Added `validate_domain_record()` function
   - Checks line count against threshold
   - Integrated into `--check` workflow
   - Windows-compatible output

8. **File Integrity** (`.protocol-state/security/file-integrity.json`)
   - SHA-256 hash tracking for domain.record.md
   - Integrity monitoring enabled

**Documentation Updated**:
- README.md - Added domain record to v8.8.0 key features and file structure
- docs/FAQ.md - Added 3 Q&A entries (what is domain.record.md, why access restricted, how to rotate)
- PROTOCOL_QUICKSTART.md - Added to file structure and key concepts
- docs/installation/IMPLEMENTATION_GUIDE.md - Added configuration section with usage examples

---

#### **Phase 4: Tier Validation System + Dual Learning Systems** - Intelligent tier workflow completion

This release completes the tier system evolution with active validation, automatic statistics tracking, and opt-in learning capabilities for continuous protocol improvement.

**Component 1: Tier Validation System**
1. **Working Directory Verification** (`scripts/verify_working_directory.py`)
   - Validates pwd before operations (prevents accidental cross-project modifications)
   - Integrated into all Phase 4 scripts (tier-statistics.py, sukuna-learn.py, gojo-learn.py)
   - Safety-first approach: fail fast if not in correct project

2. **Tier Configuration** (`protocol/tier-defaults.yaml`)
   - 18KB comprehensive tier profile configuration
   - Tier 1 (Rapid): No tests, no security review, minimal docs
   - Tier 2 (Standard): TDD + security review, 80% coverage [DEFAULT]
   - Tier 3 (Critical): Enhanced tests + dual review, 95% coverage
   - Snapshot frequency, validation rules, typical use cases per tier

3. **Agent Tier Validation** (All 9 .agent.md files updated)
   - Added `## ✅ TIER VALIDATION (v8.8.0+)` sections to all agents
   - Step-by-step tier determination process (user flag → session state → default)
   - Tier requirements verification before task execution
   - Sukuna: Special tier-exempt status (system updates inherently Tier 3)

4. **Backward Compatibility** (`protocol.config.yaml`)
   - 30-day migration grace period (migration_start_date: 2025-12-06)
   - Legacy mode support for gradual adoption
   - allow_tier_bypass configuration option

**Component 2: Tier Statistics**
1. **Statistics Tracking** (`scripts/tier-statistics.py`)
   - 426-line utility for automatic tier usage tracking
   - Records 5 event types: tier_selected, tier_completed, tier_bypassed, tier_violated, tier_transitioned
   - Tracks compliance rates, average duration per tier, bypass/violation counts
   - Rolling event log (last 100 events)

2. **Reporting Capabilities**
   - Text, Markdown, and JSON output formats
   - Markdown format integrated with Trigger 19 intelligence reports
   - Last 30 days usage statistics
   - Tier distribution analysis

3. **Input Sanitization** (Added during adversarial testing)
   - Filters non-alphanumeric characters from agent/feature names
   - Prevents SQL injection and path traversal data pollution
   - 100-character limit enforcement
   - Warnings on sanitized input

**Component 3: Dual Learning Systems** - USER + PROJECT Protected
1. **Sukuna Learning System** (`scripts/sukuna-learn.py`)
   - Learns from protocol update patterns (file dependencies, duration, rollback triggers)
   - 590-line implementation with comprehensive safety checks
   - Project isolation via 8-char hash in filename (sukuna-patterns-{hash}.json)
   - Confidence threshold: 80%+ with 3+ sample minimum
   - Sensitive data pattern detection (passwords, API keys, emails, etc.)
   - Security-weakening pattern rejection (bypass validation, disable auth, etc.)
   - Opt-in by default (learning.enabled: false)

2. **Gojo Learning System** (`scripts/gojo-learn.py`)
   - Learns from tier selection patterns (feature keywords → tier recommendations)
   - 680-line implementation with USER protection guarantees
   - Feedback mechanism: "Was this helpful?" with auto-dismiss after 3x "not helpful"
   - Exploitative pattern rejection (user fatigue, stress exploitation, etc.)
   - Suggestions only (never automatic actions)
   - Fixed CLI messaging to accurately report when learning is disabled

3. **USER Protection Guarantees**
   - Suggestions only, never automatic actions
   - Instant disable capability (no confirmation required)
   - No pressure tactics or manipulation
   - Easy dismiss mechanism
   - Remember dismissals (don't re-suggest)
   - Kill Switch integration (learning pauses during emergencies)
   - No exploitation of user vulnerabilities

4. **PROJECT Protection Guarantees**
   - Project isolation (separate learning DB per project)
   - Sensitive data sanitization
   - No security-weakening patterns accepted
   - No quality-reduction patterns accepted
   - Confidence threshold enforcement (80%+)
   - Minimum sample size enforcement (3+)
   - No automatic code execution
   - Privacy-first (local-only, gitignored, instantly clearable)

**Documentation**
- `MIGRATION_v8.7_to_v8.8.md`: 500+ line comprehensive migration guide
- `.protocol-state/system-update-framework/learning-systems-verification-checklist.md`: 35 test cases for dual learning systems
- Updated `protocol.config.yaml` with 60+ lines of learning system configuration

**Safety & Testing**
- Sukuna adversarial testing completed (all 3 components tested)
- No critical issues found (minor polish items addressed)
- Comprehensive USER + PROJECT protection verified
- Kill Switch integration tested

### Changed

- **protocol.config.yaml**: Version 8.7.0 → 8.8.0
  - Added `backward_compatibility` section for tier validation migration
  - Added `learning` section (60+ lines) with Sukuna + Gojo learning configs
  - Updated `versioning.protocol_version: "8.8.0"`

- **All 9 Agent Files**: Added tier validation sections
  - `protocol/yuuji.agent.md`: Tier validation workflow
  - `protocol/megumi.agent.md`: Tier validation workflow
  - `protocol/nobara.agent.md`: Tier validation workflow
  - `protocol/gojo.agent.md`: Tier coordination workflow
  - `protocol/todo.agent.md`: Tier validation workflow
  - `protocol/maki.agent.md`: Tier validation workflow
  - `protocol/panda.agent.md`: Tier validation workflow
  - `protocol/inumaki.agent.md`: Tier validation workflow
  - `protocol/sukuna.agent.md`: Tier-exempt status documentation

- **.gitignore**: Added learning patterns exclusions
  - `.protocol-state/learning/` directory
  - `*-patterns-*.json` files
  - `sukuna-patterns-*.json` and `gojo-patterns-*.json` specifically
  - `metadata.json` for learning systems

### Fixed

- **gojo-learn.py**: Fixed misleading CLI success messages
  - `record_tier_selection()` now returns boolean (True/False)
  - CLI checks return value before displaying success message
  - Accurate "[INFO] Learning disabled" message when not recording
  - Helpful enable instructions provided

- **tier-statistics.py**: Added input sanitization
  - New `_sanitize_input()` method filters malicious input
  - Blocks SQL injection attempts (e.g., `'; DROP TABLE`)
  - Blocks path traversal attempts (e.g., `../../../etc/passwd`)
  - 100-character length limit
  - Warnings displayed when input is sanitized

- **sukuna.agent.md**: Added missing tier validation section
  - Documented tier-exempt status (system updates are inherently Tier 3)
  - Explained why Sukuna doesn't follow standard tier workflow
  - Clarified Sukuna's role in validating tier requirements in user code

## [8.7.0] - 2025-12-03

> **📌 Release Note**: This release bundles two milestones:
> Nine-Agent System Formalization (completed 2025-12-02) and the Custom Agent Security Framework (completed 2025-12-03).
> Both are published together here for streamlined deployment.

### Added

#### **Custom Agent Security Framework** - Comprehensive security for user-created agents

Sukuna's red team assessment identified critical vulnerabilities in the custom agent system (CUST-CRIT-001 through CUST-CRIT-008). This release implements comprehensive security enforcement to protect against malicious custom agents.

**New Security Components**:
1. **Pre-Invocation Validation** (`scripts/validate-custom-agents.py`)
   - Namespace protection (prevents core agent impersonation)
   - YAML sanitization (blocks code injection patterns)
   - Tool permission validation
   - File integrity checks

2. **Runtime Monitoring System** (`.protocol-state/custom_agent_monitor.py`)
   - Tracks all custom agent invocations
   - Enforces tool permission filtering
   - Detects file modifications via SHA-256 hashing
   - Identifies anomalous behavior patterns
   - Automatic quarantine for policy violations

3. **Audit Logging** (`.protocol-state/authorization/custom-agent-audit.log`)
   - Tamper-evident activity logs
   - Tool usage tracking
   - Validation failures
   - Quarantine events

4. **Registry System** (`.protocol-state/custom-agent-registry.json`)
   - Centralized custom agent database
   - Invocation history (last 10 per agent)
   - File modification tracking
   - Quarantine status

**Security Policies Enforced**:
- **Namespace Protection** (CUST-CRIT-002): Custom agents must use `custom-` prefix
- **Tool Permissions** (CUST-CRIT-003): Three-tier permission system (default/approval/forbidden)
- **YAML Sanitization** (CUST-CRIT-004): Blocks `__proto__`, `eval:`, `exec:`, template injection
- **File Immutability** (CUST-CRIT-008): Prevents self-modification and protocol file tampering
- **Rate Limiting** (CUST-HIGH-001): Max 10 invocations/minute per agent
- **Gojo Oversight** (CUST-CRIT-006): Complete visibility into custom agent activity

**Documentation**:
- `docs/security/CUSTOM_AGENT_SECURITY_POLICY.md` - User-facing security policy
- `.protocol-state/gojo-custom-agent-security-guide.md` - Gojo integration guide
- Updated `docs/guides/CREATING_CLAUDE_AGENTS.md` with security warnings

**Configuration**:
- Added `custom_agent_security` section to `protocol.config.yaml`
  - Configurable tool permissions
  - Namespace rules
  - Rate limiting settings
  - Monitoring options

### Changed

- **protocol.config.yaml**: Version 8.7.0 → 8.7.0, config_version 2.6 → 2.7
- **CREATING_CLAUDE_AGENTS.md**: Added comprehensive security warning section
- **.gitignore**: Added custom agent registry and audit log exclusions

### Fixed

#### **CodeRabbit + GitHub Copilot Review Fixes** (PR #59)

Addressed all code review feedback from automated PR review:

1. **session_monitor.py**: Fixed type inconsistency in `should_block_operation()`
   - Changed return type from `Tuple[bool, Optional[str]]` → `Tuple[bool, str]`
   - Changed all `return False, None` → `return False, ""`
   - Ensures consistent string semantics (tests expected empty string, not None)

2. **session_monitor.py**: Fixed infinite loop bug in `update_interaction()`
   - Added retry counter with max retries (default: 1)
   - Added proper error handling with `RuntimeError` exceptions
   - Prevents infinite recursion via circuit breaker pattern
   - Protects against session state corruption

3. **session_monitor.py**: Added regex pattern validation (ReDoS prevention)
   - Added `_load_high_risk_patterns()` method with validation
   - Added `_is_safe_regex()` validator checking for catastrophic backtracking
   - Pre-compiles and caches validated patterns at initialization
   - Falls back to safe defaults if config unavailable
   - **Security**: Prevents ReDoS attacks via malicious config patterns

4. **validate-custom-agents.py**: Added path traversal validation
   - Added path resolution and validation before file access
   - Checks that resolved path is within `.claude/agents/` directory
   - Returns error if path traversal detected
   - **Security**: Prevents malicious agents from accessing arbitrary files

5. **custom_agent_monitor.py**: Persisted rate limit timestamps
   - Added `rate_limit_timestamps` field to `AgentRegistryEntry` dataclass
   - Modified `validate_rate_limit()` to load/save timestamps from registry JSON
   - Removed in-memory `_invocation_timestamps` dict
   - **Security**: Enforces rate limiting across process restarts

6. **tests/test_session_monitor.py**: Fixed spelling error in docstring
   - Changed "stop emoji" → "🛑 emoji (stop sign)" for clarity

7. **session_monitor.py**: Fixed None handling crash in `is_high_risk_operation()`
   - Changed parameter type from `str` to `Optional[str]`
   - Added type guard to handle None, non-string, and empty inputs

8. **IMPLEMENTATION_GUIDE.md**: Updated all v8.5.1 → v8.7.0 version references
   - Fixed in-place upgrade paths
   - Updated Claude Code/GitHub Copilot setup instructions
   - Changed "eight agents" → "nine agents" + added Sukuna
   - Updated system prompt with complete 9-agent list
   - Fixed safety config (`work_session_monitoring` → `session_tracking`)

9. **tests/test_session_monitor.py**: Updated test comment to reflect actual guard behavior

#### **New Test Coverage**

- **tests/test_custom_agent_monitor.py** (60+ test cases)
  - Registry operations
  - Rate limiting with persistence
  - Tool permissions validation
  - Agent registration and invocation tracking
  - File integrity monitoring
  - Quarantine functionality
  - Anomaly detection
  - Invocation history
  - Audit logging

- **tests/test_validate_custom_agents.py** (50+ test cases)
  - Configuration loading
  - File size validation
  - Agent name validation
  - YAML structure validation
  - YAML content security validation
  - Tool permissions validation
  - Path traversal protection
  - File extension validation
  - Validation result reporting

#### **Nine-Agent System Formalization** - Sukuna recognized as 9th agent

**Full Documentation Update:**
- All external-facing documentation updated from "eight-agent" to "nine-agent" system
- Sukuna (System Update Adversary) formalized in version history
- Complete architecture diagram updated to reflect 9 agents

**Key Changes**:
- **VERSION.md** - Updated to reflect Nine-Agent System (Core Three + Gojo + Extended Four + Sukuna)
- **README.md** - All agent count references updated to "nine-agent"
- **PROTOCOL_QUICKSTART.md** - Quick start guide updated to 9-agent system
- **protocol/CLAUDE.md** - Main protocol file updated to reflect 9-agent architecture
- **protocol/gojo.agent.md** - Domain diagram updated to show all 9 agents
- **docs/FAQ.md** - FAQ updated with 9-agent references
- **AI_INSTRUCTIONS.md** - System overview updated

**Sukuna's Role Clarified**:
- System Update Adversary (Gojo-Invoked Only)
- Adversarial-but-aligned reviews for protocol updates
- Only Gojo or User may invoke Sukuna
- Relationship to Gojo: Enemies by design, allies by purpose

### Changed

- **protocol.config.yaml**: Version 8.7.0 → 8.7.0, config_version 2.6 → 2.7
- **CREATING_CLAUDE_AGENTS.md**: Added comprehensive security warning section
- **.gitignore**: Added custom agent registry and audit log exclusions
- All references to "eight-agent system" replaced with "nine-agent system"
- Architecture documentation updated to explicitly include Sukuna as 9th agent
- Version consistency enforced across all CORE files

### Security

- **11 Critical/High Vulnerabilities Fixed** (CVSS 8.5-9.8):

**Custom Agent Security (Initial Implementation)**:
  - CUST-CRIT-002: Agent name collision (CVSS 9.1) ✅ FIXED
  - CUST-CRIT-003: Self-declared tool permissions (CVSS 8.7) ✅ FIXED
  - CUST-CRIT-004: YAML injection (CVSS 9.0) ✅ FIXED
  - CUST-CRIT-008: Agent self-modification (CVSS 9.2) ✅ FIXED
  - CUST-CRIT-006: Zero Gojo oversight (CVSS 8.9) ✅ FIXED

**Code Review Security Fixes**:
  - Path Traversal Vulnerability: Agent file path validation (CRITICAL) ✅ FIXED
  - Regex Injection (ReDoS): High-risk pattern validation (CRITICAL) ✅ FIXED
  - Rate Limit Bypass: Timestamp persistence across restarts (HIGH) ✅ FIXED
  - Infinite Loop Bug: Circuit breaker in update_interaction (HIGH) ✅ FIXED
  - Type Safety: Consistent return types in should_block_operation (MEDIUM) ✅ FIXED
  - None Handling: Type guard in is_high_risk_operation (MEDIUM) ✅ FIXED

**Threat Model**: Protects against malicious custom agents, compromised agent files, privilege escalation, supply chain attacks, path traversal, ReDoS attacks, and rate limit bypass.

**Attack Scenarios Mitigated**:
1. ❌ Core agent impersonation (Gojo hijack)
2. ❌ Arbitrary code execution via bash tool
3. ❌ Self-modification for privilege escalation
4. ❌ YAML code injection
5. ❌ Protocol file tampering
6. ❌ Unmonitored agent activity
7. ❌ Tool permission bypass
8. ❌ Path traversal to arbitrary files
9. ❌ ReDoS attacks via malicious regex patterns
10. ❌ Rate limit bypass via process restart

**Enforcement**: Pre-Invocation Validation + Runtime Monitoring + Path Validation + Regex Sanitization + Automatic Quarantine

---

## [8.5.1] - 2025-11-26

### Added

#### **Modular Protocol Architecture** - Token optimization through shared modules

**New Directory:** `protocol/modules/`

Contains 7 reusable module files that define shared protocol behaviors:
- `EMERGENCY_STOP_PROTOCOL.md` - Kill switch behavior for all agents
- `USER_LEVEL_ADAPTATION.md` - Beginner/Intermediate/Expert adaptation
- `MASK_MODE_BEHAVIOR.md` - JJK theme toggle behavior
- `MISSION_CONTROL_ISOLATION.md` - Identity boundaries for non-Gojo agents
- `ESCAPE_PATH_PROTOCOL.md` - Stuck workflow guidance
- `BINDING_OATH.md` - Agent commitment to protocol
- `SAFETY_FIRST.md` - Safety-first principles

**Token Reduction:**
- Replaced ~1,755 lines of duplicated content across 8 agents with module references
- Each agent now includes condensed ~60-line domain-specific addendums
- Estimated 40-60% reduction in agent file token counts

**Module Reference Pattern:**
```markdown
## ⛔ EMERGENCY STOP PROTOCOL (v8.5.1+)

**Full Protocol**: See `protocol/modules/EMERGENCY_STOP_PROTOCOL.md`

**My Domain-Specific Behavior** (Agent Name):
| Aspect | My Specifics |
|--------|--------------|
| **Domain Work** | [Agent-specific work] |
| **What I Halt** | [Agent-specific halt behavior] |
```

### Changed

- **All 8 protocol agent files** - Updated to v8.5.1, replaced verbose sections with module references
- **All 8 JJK Edition agent files** - Updated to v8.5.1
- **CLAUDE.md** - Updated to v8.5.1
- **README.md** - Updated version references and key features
- **VERSION.md** - Updated with v8.5.1 release information

### Technical Details

**Why Modular Architecture:**
- gojo.agent.md was at 89% token limit, megumi.agent.md at 84%
- Further feature additions were blocked by token constraints
- Shared sections were duplicated 8 times across agents

**Module Benefits:**
- Single source of truth for shared behaviors
- Easier maintenance (update one file, all agents benefit)
- Reduced token consumption per agent invocation
- Cleaner agent files focused on domain expertise

---

## [8.5.0] - 2025-11-26

### Added

#### **Kill Switch Protocol** - Emergency stop with project protection

**New Emergency Stop Mechanism:**
- Instant halt on keywords: STOP, ABORT, CANCEL, EMERGENCY STOP, KILL SWITCH, HALT, SHUTDOWN
- Automatic checkpoint creation to `.dzp-killswitch/checkpoint.json`
- Project protection mode: blocks all deletions during emergency
- Gojo coordinates kill switch activation and recovery
- New Mission Control Option 4: "Resume from Emergency Stop"

**Configuration:**
- `protocol.config.yaml` - New `kill_switch:` section with keyword setup, stop behavior, project protection
- `.dzp-killswitch/` directory - State storage (gitignored, agent-hidden)
- All 8 agent files updated with Emergency Stop Protocol section

#### **User Technical Level System** - Adaptive agent behavior

**Three User Levels:**
- **Beginner**: Detailed explanations, simplified terminology, guided autonomy
- **Intermediate** (default): Balanced explanations, standard terminology
- **Expert**: Minimal explanations, full jargon, maximum autonomy

**Agent Adaptation:**
- All 8 agents adapt communication style based on `user.technical_level.current`
- Gojo prompts for level selection at first invocation if not set
- Users can change level anytime: "Change my level to [beginner/intermediate/expert]"

**Configuration:**
- `protocol.config.yaml` - New `user.technical_level:` and `technical_level_presets:` sections

#### **Token Optimization** - Gojo modularization

**Modular Procedures:**
- Created `protocol/gojo-procedures/OPERATIONAL_PROCEDURES.md`
- Extracted detailed procedures from gojo.agent.md
- Reduced gojo.agent.md from ~27K to ~24.5K tokens (under 25K limit)

### Changed

- **protocol.config.yaml** - Added kill_switch, user.technical_level, technical_level_presets sections
- **All 8 agent files** - Added Emergency Stop Protocol and User Level Adaptation sections
- **gojo.agent.md** - Added Kill Switch Coordination, Option 4, User Level prompting, modular procedures reference
- **CLAUDE.md** - Added Kill Switch Protocol and User Technical Level System documentation sections

---

## [8.4.1] - 2025-11-25

### Changed

#### **Agent File Cleanup** - Cleaner separation of concerns

**Removed from Non-Gojo Agents:**
- Removed verbose "Gojo Awareness" sections from Yuuji, Megumi, Nobara, Todo, Maki, Panda, and Inumaki agent files
- Replaced with concise `**Mission Control**: Gojo (Protocol Guardian & Domain Supervisor)` reference
- Each agent now focuses purely on its own domain expertise while maintaining awareness of hierarchy

**Rationale:**
- Reduces cognitive overhead in agent files
- Cleaner separation of concerns - agents focus on their specialization
- Mission Control (Gojo) handles coordination; individual agents handle execution
- Maintains team structure awareness without verbose deference patterns

#### **JJK Character Reference Added** - Enhanced character context

**Added to All 8 Protocol Agent Files:**
- New `## 📍 JJK CHARACTER REFERENCE` section with Canon Series, Character Wiki, Cursed Technique, Domain Expansion, and Agent Adaptation mapping

**Added to Core Four DZA Files:**
- YUUJI.md, MEGUMI.md, NOBARA.md, GOJO.md now have JJK Character Reference sections matching Extended Four format

#### **Research Mode Updated** - Full 8-agent support

**RESEARCH_MODE.md expanded to include:**
- Todo, Maki, Panda, Inumaki added to allowed_agents
- Cadence settings for Extended Four agents
- Directory structure and JSON schema for Extended Four research folders
- Role-specific focus table entries for all 8 agents

**Files Updated:**
- All 8 `protocol/*.agent.md` files
- All 8 `Domain Zero Agents - Full JJK Edition/*.md` files
- `protocol/RESEARCH_MODE.md`

---

## [8.4.0] - 2025-11-25

### Added

#### **Full 8-Agent Integration** - Expand from four-agent to eight-agent system

**New Agent Files Created:**
- `protocol/todo.agent.md` - Database & Backend Specialist (Boogie Woogie)
- `protocol/maki.agent.md` - Performance Optimization Specialist (Heavenly Restriction)
- `protocol/panda.agent.md` - Build & Integration Specialist (Multi-Core System)
- `protocol/inumaki.agent.md` - API & Communication Specialist (Cursed Speech)

**Agent Capabilities:**
- **Todo**: Schema design, data migrations, query optimization, ORM configuration
- **Maki**: Lighthouse audits, bundle analysis, profiling, zero-overhead optimization
- **Panda**: CI/CD pipelines, GitHub Actions, Docker, multi-core build modes (Panda/Gorilla/Triceratops)
- **Inumaki**: REST API design, GraphQL schemas, WebSocket protocols, OpenAPI specs

**Each Agent Includes:**
- YAML frontmatter with 7 required fields (target, name, description, argument-hint, model, tools, handoffs)
- Tool Access Matrix with full/conditional/prohibited permissions
- Declarative handoff definitions for agent-to-agent transitions
- Role-specific escape path patterns (soft requirements, progressive fallback, graceful degradation)
- JJK-themed domain banners and terminology

#### **Extended Agent Skills** - New skills in AGENT_SKILLS_MAP.yaml

**Todo Skills:**
- `schema-design` - Database schema design
- `migration-planning` - Data migration strategies
- `query-optimization` - SQL/ORM query optimization

**Maki Skills:**
- `lighthouse-audit` - Web performance audits
- `bundle-analysis` - JavaScript bundle optimization
- `profiling-tools` - Runtime profiling

**Panda Skills:**
- `github-actions` - CI/CD workflow creation
- `docker-compose` - Container orchestration
- `build-optimization` - Build pipeline optimization

**Inumaki Skills:**
- `openapi-design` - OpenAPI/Swagger specification
- `graphql-schema` - GraphQL schema design
- `websocket-protocol` - Real-time communication

### Changed

#### **protocol/CLAUDE.md** - Updated to 8-agent system

**System Overview:**
- Changed "four-agent" to "eight-agent" throughout
- Added "The Eight Agents" section with Core Four + Extended Four
- Added invocation patterns for Todo, Maki, Panda, Inumaki
- Updated token efficiency table to include all 8 agents (~29,500 tokens, ~14.8%)

#### **protocol/gojo.agent.md** - Domain supervision for all 8 agents

**New Handoff Triggers:**
- `@brief-database` → Todo
- `@brief-performance` → Maki
- `@brief-build` → Panda
- `@brief-api` → Inumaki

**Updated Domain Diagram:**
- Visual hierarchy showing all 8 agents under Gojo's supervision
- Core four (Yuuji, Megumi, Nobara) with extended four underneath

#### **protocol.config.yaml** - Extended configuration

**New Entries:**
- `roles.enabled` - Now includes all 8 agents
- `output_style` - Styling for new agents
- `unmasked_names` - Professional mode names for new agents
- `self_identification.agents` - Emoji/domain/subtitle for new agents
- `paths` - File paths for new agent files

#### **All Core Agent Files** - Version sync

**Updated:**
- `protocol/yuuji.agent.md` - protocol_version: 8.4.0, agent_file_version: 1.1.0
- `protocol/megumi.agent.md` - protocol_version: 8.4.0, agent_file_version: 1.1.0
- `protocol/nobara.agent.md` - protocol_version: 8.4.0, agent_file_version: 1.1.0
- `protocol/gojo.agent.md` - protocol_version: 8.4.0

### Documentation

**Files Created:**
- `protocol/todo.agent.md` (~310 lines)
- `protocol/maki.agent.md` (~320 lines)
- `protocol/panda.agent.md` (~315 lines)
- `protocol/inumaki.agent.md` (~330 lines)

**Files Modified:**
- `protocol/CLAUDE.md` - 8-agent system documentation (~160 lines added)
- `protocol/gojo.agent.md` - Domain supervision (~100 lines added)
- `protocol/skills/AGENT_SKILLS_MAP.yaml` - New agent skills (~50 lines added)
- `protocol.config.yaml` - Agent configurations (~40 lines added)

### No Breaking Changes

- All changes are backward compatible
- Existing four-agent workflows unchanged
- New agents are optional extensions
- Invocation patterns follow existing conventions

### Upgrade Notes

**No action required** - This is a backward-compatible minor release.

**Optional: Use Extended Agents**
```bash
# Database design
"Read protocol/todo.agent.md and design schema for user management"

# Performance optimization
"Read protocol/maki.agent.md and run Lighthouse audit"

# CI/CD setup
"Read protocol/panda.agent.md and create GitHub Actions workflow"

# API design
"Read protocol/inumaki.agent.md and design REST API for orders"
```

---

## [8.3.1] - 2025-11-24

### Added

#### **Agent-Specific Escape Path Protocol** - Tailored guidance per agent

**Files Updated:**
- `protocol/yuuji.agent.md` - New "🚨 ESCAPE PATH PROTOCOL (v8.3.1)" section
- `protocol/megumi.agent.md` - New "🚨 ESCAPE PATH PROTOCOL (v8.3.1)" section
- `protocol/nobara.agent.md` - New "🚨 ESCAPE PATH PROTOCOL (v8.3.1)" section
- `protocol/gojo.agent.md` - New "🚨 ESCAPE PATH PROTOCOL (v8.3.1)" section

**Each Section Includes:**
- Role-specific explanation of why escape paths matter
- Four escape path patterns tailored to agent function
- Scenario-specific fallback guidance
- Commitment statements (what agents will NEVER and ALWAYS do)

### Verified

#### **Instruction Confirmation Protocol** - Confirmed implementation

All four agents now have the "🔁 INSTRUCTION CONFIRMATION LOOP" section properly implemented, referencing `docs/INSTRUCTION_CONFIRMATION_PROTOCOL.md`.

### Changed

- Updated all agent file headers to v8.3.1
- Updated CLAUDE.md version to v8.3.1
- Updated VERSION.md with v8.3.1 release information
- **Version Consistency** - Updated all public-facing documents to v8.3.1

---

## [8.3.0] - 2025-11-22

### Added

#### **Subagent Escape Paths** - Critical subagent resilience system

**Problem Addressed:**
- Subagents (spawned via Task tool) could hang, fail silently, or output "Done" without results
- Hard requirements with no fallback caused infinite loops or silent failures
- Missing information with no recovery path led to unhelpful outputs

**Escape Path Patterns:**
- **Pattern 1: Soft Requirements** - Preferred over hard MUST requirements
  - Example: Check if file exists (PREFERRED) with fallback if missing
- **Pattern 2: Progressive Fallback** - Try A, if not B, if not C, if not use defaults
- **Pattern 3: Graceful Degradation** - Provide partial results when full completion impossible
- **Pattern 4: Clear "I'm Blocked" Output** - Structured template for when truly stuck

**Agent-Specific Escape Paths:**
- **Yuuji**: Test framework unknown → ask user; backup fails → warn and confirm
- **Megumi**: Code inaccessible → ask for paths; no findings → explicitly state scope
- **Gojo**: No state file → create new; corrupted state → ask user to reset

**Implementation in Task Tool:**
- All Task tool prompts should include escape instructions
- Never hang silently or output "Done" without results
- BLOCKED template provided for clear communication

#### **Skill-Builder Skill** - Rapid skill creation tool

**New File:** `protocol/skills/skill-builder.md`

**Purpose:** Create properly formatted skills quickly with consistent structure

**Features:**
- Template for consistent skill format
- Mandatory escape path requirements for all skills
- AskUserQuestion integration patterns
- Quality checklist (8 items) for new skills
- Meta escape paths (handles own uncertainty)

**Skill Creation Workflow:**
1. Gather requirements via AskUserQuestion
2. Generate skill template with proper structure
3. Add escape paths for all requirements
4. Register in AGENT_SKILLS_MAP.yaml

#### **Skills Token Efficiency Guide** - Best practices for skill usage

**Documentation Added to IMPLEMENTATION_GUIDE.md:**
- Why skills matter (token savings, consistency, reduced context)
- Skill types (Example, Document, Custom)
- Recommended skills by agent (Yuuji, Megumi, Nobara, Gojo)
- Skill invocation pattern: `skill: "skill-name"`

**Skill Recommendations:**
- **Yuuji**: webapp-testing, tdd-checklist, async-patterns, testing-fixtures
- **Megumi**: owasp-checklist, threat-modeling, jwt-audit, secrets-review
- **Nobara**: a11y-review, ux-writing, onboarding-flows
- **Gojo**: skill-builder, protocol-verify, release-briefing, version-audit

#### **AskUserQuestion Integration Guide** - Enhanced user interaction

**Why AskUserQuestion is Essential:**
- Nice UI: Multiple-choice options instead of free-form text
- Reduced Ambiguity: Users select from defined choices
- Better UX: Clear decision points in workflow
- Token Efficiency: Shorter, more focused responses

**When to Use (ALWAYS):**
- Tier selection (rapid/standard/critical)
- Approach decisions (multiple valid paths)
- Missing information (what framework? what database?)
- User preferences (strict mode? verbose output?)
- Confirmation before destructive actions
- Clarifying ambiguous requirements

**AskUserQuestion Patterns:**
- Pattern 1: Tier Selection (3 options with descriptions)
- Pattern 2: Approach Decision (e.g., JWT vs Session vs OAuth)
- Pattern 3: Missing Information (e.g., test framework)
- Pattern 4: Multi-Select (e.g., security checks to include)

**Agent-Specific Guidance:**
- **Yuuji**: Test framework, tier, database/ORM, API design, error handling
- **Megumi**: Review scope, risk tolerance, compliance requirements, external tools
- **Nobara**: User persona, WCAG level, design system, brand guidelines
- **Gojo**: Project initialization, tier preferences, team config, monitoring

**Best Practices:**
- Max 4 options per question
- Clear, concise labels (1-5 words)
- Helpful descriptions explaining consequences
- Multi-select only when choices aren't mutually exclusive
- Ask early (don't wait until stuck)

#### **Updated Add-to-Memory Prompts** - Copy-paste ready

**Claude.ai/API Prompt** (enhanced):
```
Add to memory: Domain Zero Protocol
[...includes key features: skills, AskUserQuestion, escape paths...]
```

**ChatGPT Custom Instructions** (enhanced):
```
Key features:
- Use skills for common operations (saves tokens)
- Ask clarifying questions frequently (better than guessing)
- All instructions should have escape paths (what to do if blocked)
```

**Claude Code Instructions** (enhanced):
- Same structure with protocol file locations

### Changed

#### **IMPLEMENTATION_GUIDE.md** - Major expansion

**New Sections Added (400+ lines):**
- Subagent Escape Paths (CRITICAL) - Complete escape path system
- Using Skills for Token Efficiency - Skill usage best practices
- AskUserQuestion Integration (CRITICAL) - Enhanced user interaction
- Add-to-Memory Prompts (Copy-Paste Ready) - Updated prompts
- Quick Reference Card - Agent invocation, tier flags, key principles

#### **README.md** - Updated add-to-memory prompts

**Claude Prompt Updates:**
- Added key features section (skills, AskUserQuestion, escape paths)
- Fixed file extension reference (.agent.md)

**ChatGPT Instructions Updates:**
- Added key features section with practical tips

#### **protocol/skills/AGENT_SKILLS_MAP.yaml** - Added skill-builder

**Gojo Custom Skills:**
- Added `skill-builder` - Create new skills rapidly with proper structure

### Documentation

**Files Modified:**
- `IMPLEMENTATION_GUIDE.md` - 400+ new lines with 4 major sections
- `README.md` - Updated add-to-memory prompts (2 sections)
- `protocol/skills/AGENT_SKILLS_MAP.yaml` - Added skill-builder skill

**Files Created:**
- `protocol/skills/skill-builder.md` - Complete skill creation tool (250+ lines)

### No Breaking Changes

- ✅ All changes are backward compatible
- ✅ Existing workflows unchanged
- ✅ Optional enhancements (escape paths improve but don't require changes)
- ✅ Skills system extends but doesn't replace existing patterns

### Key Principles Documented

1. **Always ask rather than guess** - Use AskUserQuestion
2. **Always have an escape path** - Never hang or fail silently
3. **Use skills for common operations** - Save tokens
4. **Test-first for Tier 2/3** - TDD is non-negotiable
5. **User safety first** - Above all other objectives

---

## [8.2.0] - 2025-11-18

### Added

#### **Research Mode Enhancement** - Active agent research implementation

**Agent Research Capabilities:**
- All 4 agents (Yuuji, Megumi, Nobara, Gojo) can now conduct domain-specific research
- Invocation pattern: `"Read [agent].agent.md --research and investigate [topic]"`
- Research Mode specification (v7.2.0) now fully implemented with active invocation

**Research Focus Areas by Agent:**
- **Yuuji (Weekly):** Implementation patterns, TDD tooling, test isolation, async patterns, build performance
- **Megumi (Weekly):** OWASP updates, emerging vulnerabilities, cryptographic standards, CVE trends, compliance standards
- **Nobara (Biweekly):** WCAG guidelines, usability heuristics, onboarding flows, accessibility tooling, inclusive design
- **Gojo (Monthly):** Meta trends, coordination tooling, risk landscape, protocol governance, process optimization

**Research Output Structure:**
- Directory: `.protocol-state/research/` with agent subdirectories
- Structured summaries: `[agent]/[timestamp].summary.md`
- Raw notes: `[agent]/[timestamp].raw.log` (gitignored for privacy)
- Global index: `research-index.json` tracking last session timestamps

**Summary Template Features:**
- Focus questions (3-5 specific research questions)
- Key findings table with sources and confidence indicators (High/Medium/Low)
- Actionable recommendations (experiments, not mandates)
- Source citations with OWASP/WCAG/RFC/CVE mappings
- Privacy protection (raw notes never committed)

**Quality Gates:**
- Minimum 3 primary sources required (OWASP, NIST, W3C, RFC, peer-reviewed)
- High confidence findings require 2+ source corroboration
- Security items mapped to OWASP/CVE/NIST (Megumi only)
- WCAG criterion mapping with A/AA/AAA levels (Nobara only)

**Staleness Monitoring (Gojo enforces):**
- Standard warning: 14+ days without research
- Critical escalation: 7+ days for security/auth/crypto topics (Megumi)
- Research currency status shown in Mission Control interface
- Reminders issued during context restoration

**Research → Implementation Integration:**
- Research findings documented in structured summaries
- User reviews recommendations and approves approach
- Standard tier workflows apply (Tier 1/2/3) for implementation
- Implementation uses current best practices from research

**Example Invocations:**
```bash
"Read yuuji.agent.md --research and investigate pytest fixture best practices"
"Read megumi.agent.md --research and investigate OWASP Top 10 2025 changes"
"Read nobara.agent.md --research and investigate WCAG 2.2 success criteria"
"Read gojo.agent.md --research and investigate multi-agent orchestration patterns"
```

### Changed

#### **protocol/CLAUDE.md** - Mode 4: Research Mode added

**Operational Modes Section:**
- Added comprehensive Research Mode overview (Mode 4)
- Documented research focus by agent with cadence schedules
- Included quality gates and staleness monitoring details
- Added "When to Use" guidance (before critical implementations, periodic updates, standard updates)

**Agent Invocation Patterns:**
- Added research mode examples for all 4 agents (Yuuji, Megumi, Nobara, Gojo)
- Included research flag usage patterns
- Added Nobara invocation section (was missing)

#### **All 4 Agent Files** - Research mode sections added

**yuuji.agent.md (lines 1318-1462):**
- Purpose: Stay current on implementation patterns and TDD tooling
- Research focus: Implementation patterns, TDD tooling, test isolation, async patterns
- Invocation examples: pytest fixtures, async test isolation, FastAPI testing
- Output template and integration with implementation workflows

**megumi.agent.md (lines 2043-2229):**
- Purpose: Maintain OWASP knowledge and track emerging vulnerabilities
- Research focus: OWASP updates, emerging vulnerabilities, cryptography, CVE trends
- Security-specific source prioritization (NIST, CVE database, RFC security specs)
- CVE/NIST cross-reference requirements and risk assessment

**nobara.agent.md (lines 561-739):**
- Purpose: Stay current on WCAG and usability best practices
- Research focus: WCAG guidelines, usability heuristics, onboarding flows, accessibility
- User-centered research prioritization (W3C/WAI, Nielsen Norman Group)
- WCAG criterion mapping with A/AA/AAA compliance levels

**gojo.agent.md (lines 1952-2148):**
- Purpose: Strategic awareness of meta trends and coordination patterns
- Research focus: Meta trends, coordination tooling, risk landscape, protocol governance
- Strategic synthesis with cross-domain insights
- Agent research monitoring responsibilities (staleness detection for all agents)

### Updated

**Core Protocol:**
- `protocol.config.yaml` - Version 8.2.0, config_version 2.2
- `protocol/CLAUDE.md` - Version 8.2.0, Mode 4: Research Mode operational mode
- `.protocol-state/project-state.json` - protocol_version 8.2.0

**Agent Files:**
- `protocol/yuuji.agent.md` - Research mode section (145 lines)
- `protocol/megumi.agent.md` - Research mode section (187 lines)
- `protocol/nobara.agent.md` - Research mode section (179 lines)
- `protocol/gojo.agent.md` - Research mode section (197 lines)

**State Management:**
- `.protocol-state/research/` - Directory structure created with agent subdirectories
- `.protocol-state/research/research-index.json` - Initial index with agent metadata
- `.gitignore` - Already configured for raw.log exclusions (v7.2.0)

### Configuration

Research mode controlled via `protocol.config.yaml`:

```yaml
research:
  enabled: true
  allowed_agents: ["yuuji", "megumi", "nobara", "gojo"]
  cadence:
    yuuji: "weekly"
    megumi: "weekly"
    nobara: "biweekly"
    gojo: "monthly"
  max_session_minutes: 25
  source_policy:
    max_sources: 12
    min_primary_sources: 3
  escalation:
    stale_days_warning: 14
    critical_domain_stale_days: 7
```

### No Breaking Changes

- ✅ Research mode is optional (enabled by default but not required)
- ✅ Existing workflows unchanged (agents function normally without research)
- ✅ All changes are backward compatible
- ✅ Tier system unchanged (1/2/3 workflows still work as before)
- ✅ Invocation patterns extended (research flag added as option)

### Upgrade Notes

**No action required** - This is a backward-compatible minor release.

**Optional: Use Research Mode**
```bash
# Research before critical implementations
"Read megumi.agent.md --research and investigate OWASP Top 10 2025 changes"

# Then implement with current knowledge
"Read yuuji.agent.md --tier critical and implement JWT authentication"
```

**Research Benefits:**
- Stay current with evolving standards (OWASP, WCAG, TDD best practices)
- Evidence-based recommendations with citations
- Reduced risk of implementing outdated patterns
- Structured knowledge updates with confidence indicators

---

## [8.1.0] - 2025-11-18

### Added

#### **Playwright E2E Testing Infrastructure** - Complete end-to-end testing setup

**New Directory Structure:**
- `tests/e2e/` - Complete Playwright test infrastructure
  - `package.json` - Playwright dependencies and test scripts
  - `playwright.config.ts` - Multi-browser configuration (Chromium, Firefox, WebKit)
  - `specs/counter.spec.ts` - Visual demo test with interactive counter
  - `specs/web_smoke.spec.ts` - External site smoke test examples
  - `.gitignore` - Excludes test artifacts (reports, traces, videos)

**NPM Scripts:**
- `npm test` - Run all tests in headless mode
- `npm run test:headed` - Run tests in visible browser window
- `npm run test:ui` - Interactive UI mode for debugging
- `npm run test:debug` - Debug mode with breakpoints
- `npm run report` - Show HTML test report
- `npm run install:browsers` - Install Playwright browsers

**Tier System Integration:**
- **Tier 1 (Rapid):** Optional - Use E2E tests locally for demos only, no security review
- **Tier 2 (Standard):** Recommended - Add E2E smoke tests for critical user flows, Megumi reviews results
- **Tier 3 (Critical):** Required - Comprehensive E2E coverage with traces/videos, run in CI, Megumi examines security flows

**Agent Role Extensions:**
- **Yuuji (Implementation):** Creates/updates E2E tests, ensures repeatability, documents in dev-notes.md
- **Megumi (Security):** Reviews test coverage for OWASP risks, validates traces for auth/payment flows
- **Gojo (Mission Control):** Wires CI to run Playwright on PRs, gates merges, tracks skipped reviews

**VS Code Integration:**
- Tasks configured in `.vscode/tasks.json`:
  - `E2E: Install Playwright Browsers`
  - `E2E: Run (headed)`
  - `E2E: UI Mode`
  - `E2E: Show Report`

**Test Specifications:**
- `counter.spec.ts` - Visual demo with interactive counter (renders HTML, clicks buttons, verifies increments)
- `web_smoke.spec.ts` - External site smoke tests (Playwright docs, GitHub) with app-specific template

**Multi-Browser Support:**
- Chromium (Desktop Chrome)
- Firefox (Desktop Firefox)
- WebKit (Desktop Safari)
- Optional: Mobile viewport testing (commented out, ready to enable)

**Test Artifacts:**
- HTML reports in `playwright-report/`
- Traces captured on first retry
- Screenshots on failure
- Videos retained on failure

### Changed

#### **Documentation**
- ✅ `docs/playwright.md` - Complete Playwright integration guide added
- ✅ Protocol mapping for Tier 1/2/3 documented
- ✅ Agent role documentation updated with E2E responsibilities
- ✅ Setup instructions for Windows PowerShell
- ✅ Visual testing guidance (headed mode, UI mode, reports)

### No Breaking Changes

- ✅ Existing workflows unchanged
- ✅ Agent files unchanged (yuuji.agent.md, megumi.agent.md, gojo.agent.md)
- ✅ Tier system unchanged (1/2/3 workflows still work as before)
- ✅ Invocation patterns unchanged
- ✅ Optional enhancement (not required for existing users)

### Upgrade Notes

**No action required** - This is a backward-compatible release.

**Optional: Enable Playwright E2E Testing**
```powershell
cd "tests/e2e"
npm install
npm run install:browsers
npm run test:headed  # Watch tests in real browser
```

**Integration:**
- Tier 2: Yuuji creates E2E smoke tests → Megumi reviews coverage
- Tier 3: Yuuji creates comprehensive E2E → Megumi examines traces → Run in CI

**CI Integration (Optional):**
Add GitHub Action to run Playwright tests and upload reports as PR artifacts.

---

## [8.0.0] - 2025-11-18

### Breaking Changes

#### 🔴 Agent File Format Migration
- **Old Format**: `protocol/YUUJI.md`, `protocol/MEGUMI.md`, `protocol/NOBARA.md`, `protocol/GOJO.md`
- **New Format**: `protocol/yuuji.agent.md`, `protocol/megumi.agent.md`, `protocol/nobara.agent.md`, `protocol/gojo.agent.md`
- **Impact**: All agent file references must be updated across documentation, scripts, and invocation patterns

#### 🔴 Invocation Pattern Changes
- **Old**: `"Read YUUJI.md and implement feature"`
- **New**: `"Read yuuji.agent.md and implement feature"`
- **Impact**: User invocation commands must use new lowercase .agent.md file names
- **Migration**: Update all scripts, documentation, and workflow references

#### 🔴 YAML Frontmatter Required
- **Requirement**: All .agent.md files MUST include YAML frontmatter with 7 required fields
- **Fields**: `target`, `name`, `description`, `argument-hint`, `model`, `tools`, `handoffs`
- **Impact**: Custom agents must be migrated to include structured metadata
- **Validation**: Use `scripts/validate-agents.ps1` to verify format compliance

### Added

#### 1. **.agent.md File Format** - Structured agent metadata system
- **YAML Frontmatter**: Structured configuration header for all agent files
  - `target` field: Environment targeting (`vscode` | `github`)
  - `name` field: Agent full name with role
  - `description` field: Brief agent description
  - `argument-hint` field: Usage instruction/example
  - `model` field: AI model ID (e.g., `claude-3-5-sonnet-20241022`)
  - `tools` array: List of available tools
  - `handoffs` array: Agent transition definitions

#### 2. **Tool Access Matrix** - Formalized permissions table
- **Structure**: Markdown table in every agent file showing tool permissions
- **Access Levels**:
  - ✅ Full Access (unrestricted use)
  - ⚠️ Conditional Access (restricted/requires authorization)
  - ❌ Prohibited (tool not available)
- **Columns**: Tool name, Access Level, Usage description
- **Purpose**: Clear, auditable tool permissions for security and transparency

#### 3. **Declarative Handoff Mechanism** - Agent-to-agent transitions
- **YAML Configuration**: Handoffs defined in frontmatter
- **Trigger Keywords**: `@security-review`, `@remediation-required`, `@approved`, etc.
- **Context Transfer**: Automatic payload passing between agents
  - `files_modified` - Modified file list
  - `tier_level` - Tier 1/2/3 specification
  - `implementation_scope` - Feature scope description
  - `test_coverage` - Test coverage metrics
  - `security_findings` - SEC-IDs from reviews
- **Orchestration**: Mission Control (Gojo) coordinates all handoffs
- **Documentation**: `protocol/HANDOFF_SPECIFICATION.md` (15KB comprehensive spec)

#### 4. **Environment Targeting** - VS Code vs GitHub Copilot compatibility
- **`target` Field**: Specifies agent environment in YAML frontmatter
- **VS Code Target** (`target: vscode`):
  - ✅ Full MCP integration
  - ✅ All tools available
  - ✅ Automated handoffs
  - ✅ Persistent state management
- **GitHub Copilot Target** (`target: github`):
  - ❌ No MCP integration
  - ⚠️ Limited tool set
  - ⚠️ Manual handoffs
  - ❌ No persistent state
- **Documentation**: `protocol/ENVIRONMENT_TARGETING.md` (detailed environment guide)

#### 5. **MCP Integration Support** - Model Context Protocol server connections
- **Purpose**: Enable agents to connect to external data sources and services
- **Examples**:
  - Yuuji → Database MCP server → Query project schema
  - Megumi → CVE database MCP → Check vulnerability databases
  - Gojo → Jira MCP server → Sync project status
- **Configuration**: MCP servers defined in `~/.config/claude-code/mcp.json`
- **Benefits**:
  - Real-time data access during agent execution
  - Extend agent capabilities beyond built-in tools
  - Standardized connection management
- **Documentation**: `protocol/MCP_INTEGRATION.md` (comprehensive MCP guide)

#### 6. **Agent Validation Script** - Automated .agent.md format validation
- **File**: `scripts/validate-agents.ps1` (271 lines, 17 validation checks)
- **Phase 1**: Agent file existence (new .agent.md files present)
- **Phase 2**: Old agent file cleanup (old .md files removed)
- **Phase 3**: YAML frontmatter validation (parsing and required fields)
- **Phase 4**: Tool Access Matrix presence check
- **Phase 5**: Content integrity validation (minimum length requirements)
- **Phase 6**: Documentation reference scanning (no old .md references)
- **Features**:
  - Quick mode for fast verification
  - Comprehensive error reporting
  - Documentation reference validation
  - Exit codes for CI/CD integration

#### 7. **Comprehensive Specification Documents** - Complete guides
- **protocol/HANDOFF_SPECIFICATION.md** (15KB):
  - Complete handoff mechanism guide
  - Context transfer protocols
  - Agent-specific handoff patterns
  - Security considerations
  - Testing handoffs
  - Complete example: Tier 2 JWT Authentication workflow
- **protocol/MCP_INTEGRATION.md** (comprehensive):
  - What is MCP and how it works
  - MCP server configuration examples
  - Agent MCP capabilities
  - Example integrations (database, GitHub, Jira)
  - Security best practices
  - Troubleshooting guide
  - Creating custom MCP servers
- **protocol/ENVIRONMENT_TARGETING.md** (detailed):
  - VS Code vs GitHub Copilot targeting
  - Feature comparison matrix
  - Migration guides (Copilot → VS Code, VS Code → Copilot)
  - Multi-target support
  - Best practices

### Changed

#### 1. **protocol/CLAUDE.md** - Main protocol file updates
- ✅ Added comprehensive ".AGENT.MD FORMAT (v8.0.0+)" section
- ✅ Updated all agent file references (YUUJI.md → yuuji.agent.md)
- ✅ Updated all invocation pattern examples
- ✅ Added YAML frontmatter field documentation
- ✅ Added Tool Access Matrix explanation
- ✅ Added handoff mechanism documentation
- ✅ Added MCP integration overview
- ✅ Added environment targeting overview
- ✅ Added links to new specification documents
- ✅ Updated version to v8.0.0
- ✅ Updated major enhancements to highlight .agent.md format

#### 2. **README.md** - User-facing documentation
- ✅ Updated all agent file references (protocol/*.md → protocol/*.agent.md)
- ✅ Updated invocation pattern examples throughout
- ✅ Added links to .agent.md format documentation
- ✅ Updated quick start instructions
- ✅ Updated troubleshooting section with new file names

#### 3. **protocol.config.yaml** - Configuration file
- ✅ Updated agent file paths:
  - `yuuji_md: "protocol/yuuji.agent.md"`
  - `megumi_md: "protocol/megumi.agent.md"`
  - `nobara_md: "protocol/nobara.agent.md"`
  - `gojo_md: "protocol/gojo.agent.md"`
- ✅ Updated `protocol_version` to `8.0.0`
- ✅ Updated `config_version` to `2.0`
- ✅ Updated `last_updated` to `2025-11-18`

#### 4. **All Agent Files** - Migrated to .agent.md format
- **protocol/yuuji.agent.md**:
  - ✅ YAML frontmatter with all required fields
  - ✅ Tool Access Matrix section
  - ✅ Handoff definitions (to Megumi and Gojo)
  - ✅ Complete agent documentation preserved
  - ✅ Target: vscode (full MCP support)

- **protocol/megumi.agent.md**:
  - ✅ YAML frontmatter with security-specific configuration
  - ✅ Tool Access Matrix with security tools
  - ✅ Handoff definitions (to Yuuji and Gojo)
  - ✅ OWASP Top 10 review process documented
  - ✅ Target: vscode (CVE database MCP integration)

- **protocol/nobara.agent.md**:
  - ✅ YAML frontmatter with UX/creative configuration
  - ✅ Tool Access Matrix with design tools
  - ✅ Handoff definitions (to Yuuji and Megumi)
  - ✅ Design thinking methodology documented
  - ✅ Target: vscode (design tool MCP integration)

- **protocol/gojo.agent.md** (2060 lines):
  - ✅ YAML frontmatter with mission control configuration
  - ✅ Tool Access Matrix with special CLAUDE.md permissions
  - ✅ Handoff definitions (briefing all agents)
  - ✅ Passive observation system documented
  - ✅ Protocol guardian role formalized
  - ✅ Target: vscode (Jira/project management MCP integration)

### Removed

#### 1. **Old Agent Files** - Deleted and replaced
- ❌ `protocol/YUUJI.md` (replaced by `protocol/yuuji.agent.md`)
- ❌ `protocol/MEGUMI.md` (replaced by `protocol/megumi.agent.md`)
- ❌ `protocol/NOBARA.md` (replaced by `protocol/nobara.agent.md`)
- ❌ `protocol/GOJO.md` (replaced by `protocol/gojo.agent.md`)
- **Deletion Method**: `git rm` to ensure clean git history

### Migration Guide

#### Step 1: Update Agent File References
```bash
# Find and replace old references in your codebase
# Old: protocol/YUUJI.md → New: protocol/yuuji.agent.md
# Old: protocol/MEGUMI.md → New: protocol/megumi.agent.md
# Old: protocol/NOBARA.md → New: protocol/nobara.agent.md
# Old: protocol/GOJO.md → New: protocol/gojo.agent.md
```

#### Step 2: Update Invocation Patterns
**Old pattern**:
```bash
"Read YUUJI.md and implement feature"
```

**New pattern**:
```bash
"Read yuuji.agent.md and implement feature"
```

#### Step 3: Verify Agent Files Exist
```bash
# Check that new agent files are present
ls protocol/*.agent.md

# Should see:
# protocol/yuuji.agent.md
# protocol/megumi.agent.md
# protocol/nobara.agent.md
# protocol/gojo.agent.md
```

#### Step 4: Run Validation
```powershell
# Validate all agent files
./scripts/validate-agents.ps1

# Expected: All 17 checks pass
```

#### Step 5: Update Custom Agents (if any)
If you created custom agents, update them to .agent.md format:
1. Add YAML frontmatter (see examples in protocol/*.agent.md)
2. Add Tool Access Matrix section
3. Define handoffs in YAML
4. Rename file to *.agent.md

#### Step 6: Test Invocation
```bash
# Test each agent
"Read yuuji.agent.md and implement test feature"
"Read megumi.agent.md and review test feature"
"Read nobara.agent.md and design test UX"
"Read gojo.agent.md" → Select Option 1 (Resume)

# Verify:
# ✅ Agent responds correctly
# ✅ Tools work as expected
# ✅ Handoffs function properly
```

#### Step 7: Optional - Enable MCP Integration
Add this entry to the `mcpServers` section of `~/.config/claude-code/mcp.json`, and keep the servers already there.
Create the file only if it does not exist. See `protocol/MCP_INTEGRATION.md` for more examples.
```json
{
  "mcpServers": {
    "database": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-postgres"],
      "env": {
        "POSTGRES_CONNECTION_STRING": "postgresql://localhost:5432/mydb"
      }
    }
  }
}
```

### Breaking Change Impact Assessment

**High Impact**:
- ✅ Agent file names changed (all references must update)
- ✅ Invocation patterns changed (scripts/docs must update)
- ✅ File path references in automation scripts

**Medium Impact**:
- ✅ Custom agents need .agent.md migration
- ✅ YAML frontmatter structure learning curve
- ✅ Tool Access Matrix formalization

**Low Impact**:
- ✅ MCP integration (optional feature, can enable later)
- ✅ Environment targeting (defaults to vscode, works transparently)
- ✅ Handoff mechanism (enhances existing workflow patterns)

### No Action Required (Backward Compatible Behavior)

- ✅ Core agent behavior unchanged (Yuuji still implements, Megumi still reviews)
- ✅ Tier system unchanged (Rapid/Standard/Critical still work)
- ✅ Dual workflow unchanged (implementation → security review)
- ✅ Protocol philosophy unchanged (Zero defects, Perfect collaboration)
- ✅ Safety principles unchanged (User safety first)
- ✅ Backup requirements unchanged (Always required)

### Upgrade Support Resources

**Having trouble upgrading?**

1. **Read specification docs**:
   - `protocol/HANDOFF_SPECIFICATION.md`
   - `protocol/MCP_INTEGRATION.md`
   - `protocol/ENVIRONMENT_TARGETING.md`

2. **Run validation script**:
   ```powershell
   ./scripts/validate-agents.ps1 -Verbose
   ```

3. **Check for old references**:
   ```powershell
   # Search for old agent file references
   grep -r "YUUJI\.md\|MEGUMI\.md\|NOBARA\.md\|GOJO\.md" .
   ```

4. **Review example agent files**:
   - `protocol/yuuji.agent.md` - See complete .agent.md example
   - Compare old vs new format

### Version Compatibility

- **Requires**: Claude Code or VS Code with Claude extension for full MCP support
- **Compatible with**: GitHub Copilot (limited feature set, see ENVIRONMENT_TARGETING.md)
- **Minimum Protocol Version**: v8.0.0 (breaking changes from v7.x.x)
- **Recommended Migration Path**: v7.2.0 → v8.0.0 (follow all 7 migration steps)

### Performance & Quality

- ✅ Validation script runs 17 checks in <5 seconds
- ✅ YAML parsing overhead: <100ms per agent file
- ✅ Tool Access Matrix lookup: O(1) constant time
- ✅ Handoff context transfer: <200ms per handoff
- ✅ MCP integration latency: Depends on MCP server response time

### Security Enhancements

- ✅ Formalized tool permissions in Tool Access Matrix
- ✅ Declarative handoff security boundaries
- ✅ MCP server authorization layer
- ✅ Environment targeting prevents feature leakage
- ✅ Validation script prevents malformed agent files

---

## [7.2.0] - 2025-11-09

### Added
- **Research Mode** - Structured agent knowledge updates on evolving best practices:
  - **protocol/RESEARCH_MODE.md** - Complete 265-line specification for agent research workflows
  - **Research Configuration** (protocol.config.yaml):
    - `research.enabled` - Master toggle for Research Mode
    - `research.cadence` - Per-agent research schedules (weekly/biweekly/monthly)
    - `research.source_policy` - Quality gates (min primary sources, freshness requirements)
    - `research.privacy` - Privacy protection settings (gitignore raw notes, redact PII)
    - `research.verification` - Dual-source corroboration, security cross-referencing
    - `research.escalation` - Staleness detection and notification thresholds
    - `research.role_focus` - Agent-specific research focus areas
  - **Research State Directory** (.protocol-state/research/):
    - `research-index.json` - Global research session tracking
    - `yuuji/`, `megumi/`, `nobara/`, `gojo/` - Per-agent research outputs
    - `README.md` - Research directory documentation
  - **.gitignore Updates** - Raw research logs (.raw.log) gitignored for privacy

**Agent-Specific Research Focus:**
  - **Yuuji** (Implementation Specialist): Implementation patterns, TDD tooling, test isolation (weekly cadence)
  - **Megumi** (Security Analyst): OWASP updates, emerging vulnerabilities, cryptography papers (weekly cadence)
  - **Nobara** (Creative Strategy/UX): WCAG guidelines, usability heuristics, accessibility tooling (biweekly cadence)
  - **Gojo** (Mission Control): Meta trends, coordination tooling, risk landscape (monthly cadence)

**Research Session Workflow:**
  1. **Initiation** (`@research-start`): Validate enabled, load last session for continuity
  2. **Scoping**: Form 3-5 focused research questions
  3. **Source Selection**: Build candidate list, filter via source policy (min 3 primary sources)
  4. **Collection**: Retrieve summaries/excerpts with timestamps
  5. **Triangulation**: Cross-check 2+ sources for each key claim, mark confidence (High/Medium/Low)
  6. **Synthesis** (`@research-update`): Produce structured summary with citations
  7. **Validation**: Agent-specific verification (security mapping, UX criteria, etc.)
  8. **Completion** (`@research-complete`): Persist curated summary, update index

**Privacy Features:**
  - Raw research notes gitignored (never committed)
  - Automatic PII redaction
  - URL-only storage (summaries, not full dumps)
  - GDPR-compliant data handling

### Changed
- **protocol.config.yaml**:
  - Updated version to v7.2.0
  - Updated config_version to 1.3
  - Updated last_updated to 2025-11-09
  - Added comprehensive `research` configuration section (85 lines)

- **VERSION.md**:
  - Updated to v7.2.0
  - Added "What's New in v7.2.0" section
  - Updated cumulative improvements
  - Updated assessment score

- **protocol/RESEARCH_MODE.md**:
  - Updated version reference to v7.2.0

### Security
- Research Mode includes security verification gates for Megumi
- Research outputs mapped to OWASP Top 10, CVE feeds, and NIST standards
- Privacy-first design with gitignored raw notes and PII redaction

### Performance
- Research sessions capped at 25 minutes to prevent fatigue
- Staleness detection ensures agents stay current (14-day warning, 7-day for critical domains)

---

## [7.1.1] - 2025-11-09

### Added
- **Comprehensive Agent Documentation System** - Complete agent building and usage guides:
  - `Domain Zero Agents/` - Generic agent building framework with templates
    - `AGENT_TEMPLATE.md` - Universal template for creating custom agents
    - `README.md` - Guide for building custom agents
    - `examples/KIRA_DOCUMENTATION_SPECIALIST.md` - Example custom agent
  - `Domain Zero Agents - Full JJK Edition/` - 8 complete character agents
    - Core Four: GOJO.md, YUUJI.md, MEGUMI.md, NOBARA.md
    - Extended: PANDA.md, MAKI.md, INUMAKI.md, TODO.md
    - JJK_AGENT_TEMPLATE.md - JJK-themed agent template
- **Core Documentation (3 comprehensive guides)**:
  - `AGENT_INVOCATION_GUIDE.md` - System prompts for all 8 agents (16 KB)
  - `AGENT_TOOLS_REFERENCE.md` - Tool permissions + advanced capabilities (32 KB)
  - `AGENT_MODEL_RECOMMENDATIONS.md` - Opus/Sonnet/Haiku selection guide (18 KB)
- **SYSTEM_UPDATE_COMPLETE_V7.1.0.md** - Complete v7.1.0 release documentation

### Changed
- **README.md** - Added Agent Documentation section (lines 154-160, 912-936)
  - Links to generic and JJK agent documentation
  - Integration examples and usage guidance
- **Protocol files** - Updated version references from v7.1.0 to v7.1.1
- **project-state.json** - Updated protocol_version to 7.1.1

### Fixed
- Version consistency across all protocol and documentation files

### Documentation
- Total: 16 new files, ~313 KB of agent documentation
- Coverage: System prompts, tool permissions, model recommendations, advanced capabilities
- Integration: Parallel execution, background processes, Jupyter notebooks

---


---

## [7.1.0] - 2025-11-08

### Breaking Changes
- **Dual Workflow Enforcement** (Tier 2/3 only):
  - Yuuji and Megumi CANNOT be invoked separately for Tier 2 (Standard) or Tier 3 (Critical) features
  - **Old pattern** (deprecated): User invokes Yuuji → user manually tags @security-review → user invokes Megumi separately
  - **New pattern** (v7.1.0): User invokes Yuuji once → Yuuji prompts for Megumi invocation after implementation complete
  - **Rationale**: Eliminate possibility of skipped security reviews for production code (Tier 2/3)
  - **Migration**: See DUAL_WORKFLOW_ENFORCEMENT_GUIDE.md for step-by-step migration instructions
  - **Tier 1 exception**: Rapid prototyping (Tier 1) unchanged - Yuuji-only invocation still valid

### Added
- **Dual Workflow Enforcement Guide** (DUAL_WORKFLOW_ENFORCEMENT_GUIDE.md):
  - Complete migration guide for new Yuuji-Megumi collaboration pattern
  - Old vs new invocation pattern comparison
  - Tier-specific examples (Tier 1/2/3)
  - Success criteria and validation checklist
  - Integration guidance for existing projects

- **Mask Mode Configuration** (protocol.config.yaml):
  - Master toggle: `mask_mode.enabled` (true = JJK theme, false = professional mode)
  - Granular settings: control banners, personality, terminology, emoji, and narrative framing independently
  - Unmasked names: professional agent titles when mask is OFF (Implementation Specialist, Security Analyst, etc.)
  - Unmasked terminology: standard translations for JJK terms (Domain Zero → Protocol Environment, etc.)

- **MASK_MODE.md** - Complete specification document:
  - What Mask Mode is and why it exists (presentation choice without functionality loss)
  - Truth about "agents" (same AI, different prompts - per REALITY_CHECK.md)
  - Behavior comparison tables (MASK ON vs MASK OFF)
  - Configuration reference with validation rules
  - Migration guide from v7.0.0
  - Use case guidance (personal vs professional contexts)
  - Examples demonstrating both modes

- **REALITY_CHECK.md** - Honest documentation:
  - What "agents" really are (prompt engineering, not true multi-agent)
  - What Domain Zero actually does (structured prompts for TDD, security, documentation)
  - When to use/not use Domain Zero (realistic assessment)
  - Customization advice (how to make it yours)
  - Success metrics to track (measure your own results)
  - Cost-benefit analysis and honest value proposition
  - Comparison with alternatives (Cursor rules, custom instructions, etc.)

### Changed
- **CLAUDE.md**:
  - Added Mask Mode section (v7.1.0+) explaining JJK theme vs professional mode
  - Added REALITY_CHECK.md to Additional Resources
  - Added MASK_MODE.md to Additional Resources
  - Updated version to v7.1.0
  - Updated major enhancements to highlight Mask Mode Toggle
  - Updated version history with v7.1.0 entry

- **protocol.config.yaml**:
  - Added complete `mask_mode` configuration section (40+ lines)
  - Updated protocol_version to 7.1.0
  - Updated config_version to 1.2
  - Updated last_updated to 2025-11-08

- **VERSION.md**:
  - Updated to v7.1.0 with complete release summary
  - Added "What's New in v7.1.0" section
  - Updated upgrade notes for mask mode
  - Added mask mode to cumulative improvements

- **Documentation Philosophy**:
  - REALITY_CHECK.md provides honest, no-marketing-fluff assessment
  - MASK_MODE.md separates presentation layer from core functionality
  - Clear acknowledgment that agents are prompt engineering, not magic
  - User empowerment through informed choice (mask ON/OFF)

### Implementation Approach
- **Presentation vs Functionality**: Mask Mode affects HOW agents communicate, not WHAT they enforce
- **No breaking changes to core functionality from Mask Mode**: Default behavior (MASK ON) preserves the JJK-themed experience. Note: Dual Workflow Enforcement is a breaking workflow change for Tier 2/3 (see Breaking Changes above).
- **User choice**: Toggle between engaging personality-driven responses and professional direct responses
- **Hybrid modes**: Granular settings allow custom combinations (e.g., keep emoji but use standard terminology)
- **Transparency**: REALITY_CHECK.md honestly explains what users are actually using

### Philosophy
- **Mask as choice, not requirement**: Users choose presentation style without sacrificing protocol structure
- **Security reviews are NOT optional**: Dual workflow ensures Tier 2/3 features receive mandatory security review
- **Honest documentation**: REALITY_CHECK.md acknowledges the truth about prompt engineering
- **User empowerment**: Informed users make better decisions about tool adoption and customization
- **Functionality preserved**: All TDD, tier, backup functionality unchanged regardless of mask setting
- **Tier 1 flexibility maintained**: Fast prototyping still skips security review (by design)

---

## [7.0.0] - 2025-11-07

### Added
- **AGENT_BINDING_OATH.md** - Formal commitment framework:
  - 10 binding principles: User Authority, Transparency, Safety Over Autonomy, Active Protection, Bounded Authority, Honest Communication, Non-Circumvention, Self-Awareness, Collective Responsibility, Continuous Improvement
  - Oath acknowledgment process for all agents
  - Violation consequences (learning-focused, not punitive)

- **DECISION_REASONING_TEMPLATE.md** - Transparency framework:
  - 9-section structured template: Decision, Objective, Reasoning, Alternatives Considered, Risk Assessment, Confidence Level, Dependencies, Implementation Complexity, Final Recommendation
  - Complete worked example included
  - Required for all non-trivial recommendations

- **Absolute Zero Protocol Core Principles** (CLAUDE.md):
  - Principle 1: Absolute User Authority
  - Principle 2: Transparency First
  - Principle 3: Safety Over Autonomy
  - Principle 4: Active Protection
  - Principle 5: Binding Commitment

### Changed
- **All Agent Files** (YUUJI, MEGUMI, NOBARA, GOJO):
  - Added Binding Oath acknowledgment sections
  - Updated to v7.0.0
  - Enhanced major enhancements with AZP commitment

- **protocol.config.yaml**:
  - Added `absolute_zero_protocol` enforcement section
  - Enabled decision reasoning requirements
  - Updated to v7.0.0

- **CLAUDE.md**:
  - Integrated AZP Core Principles section
  - Updated version history to track v7.0.0 as major release
  - Cross-referenced new AZP documents

### Implementation Approach
- **Augmentation, not replacement**: AZP formalizes existing DZP safety principles
- **No breaking changes**: Enhanced structure without changing agent behavior
- **Phase 1 Foundation**: Agent oaths, decision templates, core principles

---

## [6.2.8] - 2025-11-07

### Added
- **Copilot PR review fixes** - Addressed 20 comprehensive review comments

### Changed
- **Protocol files** - Removed inline HTML/CSS for better cross-platform Markdown rendering
- **GOJO.md ASCII art** - Fixed version alignment
- **VERSION.md and CHANGELOG.md** - Improved consistency

### Fixed
- **CODEOWNERS** - Removed gitignored path references
- **Script comments** - Improved accuracy and clarity in verify-protocol scripts
- **Version consistency** - Synchronized all version references across documentation

---

## [6.2.7] - 2025-11-07

### Added
- **Pre-push version verification requirements** - Mandatory comprehensive codebase review checklist:
  - Added CRITICAL PRE-PUSH REQUIREMENT section to system-update.py
  - Added Pre-Push Version Verification (MANDATORY) to protocol/CLAUDE.md
  - Extended VERSION_MANAGEMENT_GUIDE.md with complete verification checklist
  - Automated + manual verification workflow before any GitHub push
- **Enhanced verification script error handling**:
  - PyYAML error handling with graceful degradation
  - Yamllint fallback when PyYAML module missing
  - PowerShell Core (pwsh) detection for cross-platform support
  - Improved error messages with actionable guidance

### Changed
- **GitHub Actions workflows**:
  - Fixed CodeQL workflow manual build step (removed exit 1)
  - Added workflow_dispatch trigger to security-scan-example.yml
  - Corrected IaC scan condition to exclude workflow files
- **CODEOWNERS governance**:
  - Removed duplicate root CODEOWNERS file
  - Cleaned up gitignored file references
  - Added VERSION.md, SECURITY.md, FAQ.md to tracked files
  - Ensured CODEOWNERS not in .gitignore
- **Documentation cleanup**:
  - Removed all ANSI escape codes from protocol files
  - Filled protocol.config.yaml placeholder values
  - Updated version references across 14+ documentation files

### Fixed
- **Version consistency issues** - Synchronized all version references to v6.2.7:
  - FAQ.md, SECURITY.md, CHANGELOG.md version metadata
  - Protocol files (CLAUDE.md, GOJO.md, YUUJI.md, MEGUMI.md, NOBARA.md)
  - CANONICAL_SOURCE_ADOPTION.md, tier-system-specification.md
  - GOJO.md project-state.json initialization template
- **PowerShell script control flow** - Added return statements after successful checks
- **Workflow failures** - Fixed GitHub Actions workflow configurations
- **Markdown linting** - SECURITY.md link formatting and code block language identifiers

### Security
- **Enhanced OWASP Top 10 alignment** - MEGUMI security review process improvements
- **Credential management** - Updated .gitignore to protect sensitive state files
- **Script execution safety** - Improved error handling prevents silent failures

---


---

## [6.2.6] - 2025-11-07

### Added
- **Verification Script v2.0** - Major enhancements to both Bash and PowerShell scripts:
  - Dependency checking with new exit code 3 for missing tools
  - YAML syntax validation using Python or yamllint
  - Selective check execution (`--quick`, `--skip`, `--only`, `--list`)
  - Enhanced error messages with impact/action/documentation links
  - Graceful degradation on critical errors
- **Documentation for script options** - Updated README.md, FAQ.md, and PROTOCOL_QUICKSTART.md with new verification script features

### Changed
- **scripts/verify-protocol.sh** - Upgraded from v1.0 to v2.0 with all Phase 1 & 2 enhancements
- **scripts/verify-protocol.ps1** - Upgraded from v1.0 to v2.0 with feature parity to Bash version
- **Quick mode** - 60% faster verification by running only critical checks
- **Modular check system** - 8 checks organized by criticality (4 critical, 4 warning)

### Performance
- **60% faster** verification with `--quick` mode
- **75-85% faster** targeted debugging with `--only` flag
- **0% performance impact** in default mode (new checks are lightweight)

---

## [6.2.5] - 2025-11-07

### Added
- **FAQ.md** - Comprehensive FAQ covering getting started, tier system, agent behavior, configuration, security & privacy, integration, troubleshooting, and advanced topics (50+ questions)
- **TIER_TRANSITION_GUIDE.md** - Detailed guide for upgrading and downgrading tiers during workflows, including Gojo's role, validation workflows, and common scenarios
- **MIGRATION_GUIDE_TEMPLATE.md** - Template for creating migration guides between major versions, providing step-by-step processes for future upgrades
- **Troubleshooting section in README.md** - Comprehensive 300+ line troubleshooting guide covering configuration issues, agent behavior, tier system problems, verification scripts, git/GitHub integration, performance optimization, and common errors

### Changed
- **Documentation structure enhanced** - Added four major documentation resources to improve user experience and reduce support burden

---

## [6.2.4] - 2025-11-07

### Added
- **SECURITY.md** - Comprehensive vulnerability disclosure policy with coordinated disclosure timeline, CVSS-based severity levels, and safe harbor protections for security researchers

### Changed
- **Enhanced placeholder validation** - Verification scripts now fail (not warn) when configuration placeholders are detected
- **Improved error messages** - Added helpful "HOW TO FIX" guidance with examples when placeholders found
- **Updated PROTOCOL_QUICKSTART.md** - Added warning about placeholder validation requirement

### Fixed
- **Configuration placeholder detection** - Now treats placeholders as errors instead of warnings
- **PowerShell Unicode encoding** - Fixed Unicode symbol issues in verify-protocol.ps1

---

## [6.2.3] - 2025-11-07

### Changed
- **VERSION.md replaces VERSION file** - Now includes detailed release summary and change information instead of simple version string
- **Documentation structure improved** - Better version information visibility for users

### Fixed
- **Removed VERSION_UPDATE_CHECKLIST.md from releases** - Internal developer checklist no longer exposed in public releases

---

## [6.2.2] - 2025-11-07

### Added
- **CODEOWNERS file** for protocol protection - Enforces required approvals for changes to core protocol files (CLAUDE.md, agent files, configuration)
- **.gitignore file** for privacy protection - Prevents accidental commits of sensitive data (trigger-19.md, backups, internal docs)

### Fixed
- **GitHub Actions workflow conditional syntax** - Corrected `hashFiles()` condition format in security-scan-example.yml

### Security
- Privacy protection enhanced with .gitignore to prevent exposure of local intelligence data

---

## [6.2.1] - 2025-11-06

### Added
- **Interactive Work Session Alerts**: Gojo now presents users with explicit "Save Progress" or "Continue Working" options when extended work sessions are detected
- **Enhanced Enforcement Logic**: Gojo responds differently based on user choice:
  - Helps save and commit work if user chooses to take a break
  - Increases monitoring frequency (30-45 min intervals) if user continues
  - Blocks high-risk operations during extended sessions (configurable)
- **New Configuration Settings** in `protocol.config.yaml`:
  - `safety.enforcement.interactive_session_alerts` - Enable user choice in alerts
  - `safety.enforcement.block_until_response` - Block workflow until user responds
  - `safety.enforcement.escalate_on_continue` - Escalate monitoring if user continues
  - `safety.enforcement.block_high_risk_when_fatigued` - Block critical ops when fatigued
  - `safety.boundaries.alert_interval_minutes` - Initial alert interval (240 min)
  - `safety.boundaries.escalated_alert_interval_minutes` - Alert interval after continue (45 min)
  - `safety.boundaries.critical_session_hours` - Critical session threshold (6 hours)

### Changed
- **Work Session Alert Template** (`.protocol-state/work-session-alert.template.md`):
  - Restructured with clear "Decision Point" section
  - Added comprehensive guidance for each option
  - Included safety requirements and Gojo's response behavior
- **GOJO.md - Work Session Monitoring Section**:
  - Added "Work Session Alert Protocol (v6.2.7 Enhanced)"
  - Added "Enforcement Levels & User Choice" section
  - Added "How I Respond to User Choices" section with detailed workflows

### Fixed
- Version consistency across all protocol files (completed v6.2 update before v6.2.7)

---

## [6.2.0] - 2025-11-06

### Added
- **Absolute Safety Principles**: User safety and wellbeing established as highest priority
- **Version Control Enforcement**: Stricter version tracking and consistency checks
- **Work Session Monitoring**: Initial implementation of session duration tracking and alerts
- **Canonical Source Integration**: Protocol references canonical repository for updates

### Changed
- Safety hierarchy explicitly defined (Physical Safety > Wellbeing > Project Safety > Code Quality)
- All agents must respect safety boundaries and escalate concerns
- Enhanced `protocol.config.yaml` with comprehensive safety settings

---

## [6.1.0] - 2025-11-06

### Added
- **Canonical Source Adoption**: Protocol can reference and sync with canonical repository
- **Agent Self-Identification Standard**: All agents announce themselves with emoji and domain name
- **Session Continuity**: Agents re-identify after long sessions or absences
- `CANONICAL_SOURCE_ADOPTION.md` - Adoption and integration guide
- `AGENT_SELF_IDENTIFICATION_STANDARD.md` - Self-identification specification
- Version control scripts (`update-instructions.sh`, `verify-protocol.sh`)

### Changed
- Updated all agent files (YUUJI, MEGUMI, NOBARA, GOJO) with self-identification protocols
- Enhanced `protocol.config.yaml` with canonical repository configuration

---

## [6.0.0] - 2025-11-05

### Added
- **Adaptive Workflow Complexity (Tier System)**: Three-tier system (Rapid/Standard/Critical)
- **NOBARA Agent**: Creative Strategy & UX Specialist (four-agent system)
- **Tier Selection Guide**: Comprehensive guide for choosing appropriate tier
- Desktop application wrapper support (Electron-based)

### Changed
- Major workflow overhaul with tier-based requirements
- Security reviews now tier-adaptive (Tier 2+)
- Testing requirements vary by tier

### Breaking Changes
- Workflow structure changed from fixed to adaptive
- All agents must now operate within tier-specific constraints

---

## [5.1.0] - 2025-11-01

### Added
- **CLAUDE.md Protection System**: Tier 2 protection with authorized editors only
- **Backup & Rollback Requirements**: Mandatory backups before destructive operations
- Enhanced safety enforcement mechanisms

### Changed
- Only USER and GOJO (with authorization) can modify CLAUDE.md
- All destructive operations require backup confirmation

---

## [5.0.0] - 2025-10-28

### Added
- **Mission Control (GOJO)**: Fourth agent for project lifecycle management
- **Passive Observation**: Background monitoring and intelligence gathering
- **Three-Tier Enforcement**: Isolation, backups, quality gates
- **Trigger 19**: Full intelligence report system

### Changed
- Expanded from three-agent to four-agent architecture
- Protocol guardian role established with special privileges

---

## [4.0.0] - 2025-10-20

### Added
- **Custom Trigger System**: User-defined triggers for protocol actions
- Configurable trigger keywords and responses

---

## [3.0.0] - 2025-10-15

### Added
- **Dual Workflow Implementation**: Support for parallel workflows
- Enhanced agent coordination mechanisms

---

## [2.0.0] - 2025-10-10

### Added
- **Three-Agent Architecture**: YUUJI (Implementation), MEGUMI (Security), and basic coordination

### Changed
- Expanded from single-agent to three-agent system

---

## [1.0.0] - 2025-10-01

### Added
- Initial single-agent system
- Basic protocol structure
- Core implementation workflows

---

## Version Numbering Scheme

**Format**: vMAJOR.MINOR.PATCH

- **MAJOR** (Breaking changes, system overhauls)
- **MINOR** (New features, backward-compatible enhancements)
- **PATCH** (Bug fixes, documentation updates, minor corrections)

---

**Canonical Source**: <https://github.com/DewyHRite/Domain-Zero-Protocol>
**Maintainer**: Protocol Guardians
**Last Updated**: 2025-12-25
