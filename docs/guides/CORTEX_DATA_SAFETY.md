<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->
# DZP Cortex Data-Directory Safety — Guide

**Version**: 1.5.6 (AMD10-83 round 3, 2026-09-25, Sukuna, `CODE-DATADIRGUARDDOC-9.13.0-P2-003`: §1's
and §4's G6 commit citations were incomplete — round 3 corrects §1's "completed at commit
`35cb2802` (2026-09-24, after `d828014b` and `d3f41996`" sentence, which omitted `af9c263a` (the
commit that actually shipped the `--print-launcher-dir` label, per that commit's own `launcher.py`
diff comment "AMD10-55 batch 1 (G6 remainder...)"), and adds the same four-commit citation to §4,
which previously named only `d828014b` for the pairing refusal and cited no commit at all for the
label/banner. §4 also now states, where it describes the AMD10-84 banner, that AMD10-84's own
commit message ("only the flag had shipped (`d828014b`)") is inaccurate — `d828014b` never touched
`launcher.py`; `af9c263a` shipped the flag. No other content changed.) 1.5.5's own content was:
"AMD10-83 re-cut, `CODE-DATADIRGUARDDOC-9.13.0-P1-001`: §1's
closing paragraph no longer calls G6/G8 a "still-open remainder" — both are fully shipped as of
commit `35cb2802` and `0de3441d` respectively — and now states, next to that fact, the two items
the USER explicitly deferred to v9.14.0 on 2026-09-24T14:20:31Z (the `--live` deletion ceremony,
and wiring G3's mirror into every remaining internal `backup_db()` call site) plus a fresh,
dated measurement that this project's own live install's G3 mirror is currently EMPTY. §4 gains a
one-line pointer to §1/§7 so a reader of G6's own "fully closed" status does not read it as the
whole issue's closure. No other content changed." — is otherwise unchanged. 1.5.4's own content
(AMD10-86 remediation round
1, `CODE-INSTALLLABEL-9.13.0-P3-004`, Megumi Finding
4: §4's best-effort paragraph now states the bounded worst-case label latency against a genuinely
locked `control.db`, derived from `_CONTROL_DB_READONLY_TIMEOUT_SECONDS` and the measured behavior
of that timeout, rather than an unsourced round number. No other content in §4 changed.) 1.5.3's
own content (AMD10-86, `ISS-INSTALLLABELADVISORY-9.13.0-001`, USER ruling "Fix before
release": the LIVE/THROWAWAY/UNMARKED label described in §4 no longer reads the G1 marker alone —
`cortex.recover.resolve_install_liveness_label()` now layers the SAME read-only SPEC-1 signals
`safe_remove_data_dir()` (§3) already enforced before any delete, so a directory the purge guard
would refuse to remove as live can no longer be mislabeled `THROWAWAY`; closes the previously
disclosed advisory-only gap) is otherwise unchanged. 1.5.2's own content (AMD10-84, `ISS-LIVEDATADIRDELETE-9.13.0-001` G6
remainder: the interactive foreground launcher's own human-facing startup sequence — not only
`--print-launcher-dir` — now prints the resolved install's label too, via a shared
`_resolve_install_kind_label()` computation both surfaces call so they can never independently
drift; G6 moves from "partially shipped" to "fully shipped" — see §4 and the Status line below) is
otherwise unchanged. 1.5.1's own content (AMD10-55b4R, Megumi Tier-3 P3 remediation,
`SEC-KEYESCROW-9.13.0-P3-001`: §12
now discloses that `escrow-verification.json` is unauthenticated advisory data — not a security
control — and documents the new `install_id` cross-check `escrow_status()` performs. 1.5.0's own
content (AMD10-55b4: G8's key-escrow-status *reporting* half — parts (a)/(b) — closing the disclosed
gap round 2 recorded in §11; `SEC-KEYESCROW-9.13.0-P2-001` moved from "disclosed gap" to "closed";
round 2's other entries, `CODE-DATASAFETYDOC-9.13.0-P3-002` and `CODE-DATASAFETYDOC-9.13.0-P3-001`,
are unchanged and remain correct) is otherwise unchanged.) is otherwise unchanged.) is otherwise
unchanged.)
**Last Updated**: 2026-09-25
**Status**: G1, G2, G3, G4, G5, G6, and G7 shipped. G8 is now
**fully** shipped: the harness delete-guard's keyring-delete block (part (c)) plus the
key-escrow-status *reporting* half (parts (a)/(b) — see §12).
`brain purge-data-dir --attest-throwaway-enrolled` (§10) is shipped.
**Audience**: DZP operators, resident agents, and anyone writing a script that touches a Cortex
data directory
**Feature ID**: `ISS-LIVEDATADIRDELETE-9.13.0-001` (train row AMD10-55)

DZP Cortex stores its data — encrypted `brain.db`, backups, `control.db` (owner identity + SIEM
telemetry), memories, and the model cache — outside the repository, under a per-user OS data
root (`%LOCALAPPDATA%\dzp-cortex\<install>` on Windows, `~/.local/share/dzp-cortex/<install>` on
macOS/Linux — see root `CLAUDE.md`'s "DZP CORTEX" section). This guide covers the guards that
protect that data from accidental deletion.

> **One-line mental model:** a Cortex data directory is either LIVE (permanent, protected) or
> THROWAWAY (disposable, explicitly declared at creation). Nothing may delete a data directory
> except `brain purge-data-dir`, and it refuses anything it cannot prove is throwaway.

---

## 1. The incident this answers

On 2026-09-18, an implementation agent's manual cleanup ran `rm -rf` directly on this project's
LIVE Cortex data directory, mistaking it for a throwaway one after an unpaired
`DZP_CORTEX_UI_REPO_ROOT` invocation printed that path. Lost in place: the encrypted `brain.db`,
its salt, on-disk backups, `control.db` (owner identity, SIEM telemetry), memories, and the model
cache. Recovery was possible only because an earlier session happened to leave a full copy
elsewhere on disk. Full incident record: registry id `ISS-LIVEDATADIRDELETE-9.13.0-001`.

Five gaps allowed it. This guide documents the guards that close them, as they ship — the
governing spec (`docs/superpowers/specs/2026-09-18-cortex-data-dir-delete-guards.md`) tracks all
eight guards (G1–G8, G8 added in the spec's Revision 2). **All eight guards have now shipped**: G6
shipped across four commits — the `--print-launcher-dir` label itself in `af9c263a` (alongside
G1/G2), the override-pairing refusal in `d828014b`, the launcher-banner remainder in `d3f41996`,
and the fail-toward-LIVE hardening in `35cb2802`, which is when G6 is complete (2026-09-24 — see
§4) — and G8 completed at commit `0de3441d` (see §12). This section no longer carries a
"still-open remainder" of guard code — that phrase described a state this guide left behind as of
AMD10-86.

Shipping all eight guards is not the whole picture, and this guide does not claim otherwise. Two
items remain **explicitly deferred to v9.14.0** by USER ruling (2026-09-24T14:20:31Z), stated here
as disclosed limits rather than silent gaps — full detail in §7: the `--live` deletion ceremony
(part of G3's scope) is not implemented, so `purge-data-dir --live` stays refused unconditionally
regardless of any backup state; and G3's off-directory mirror is wired only into `brain reset` and
`brain restore`, not into every remaining internal `backup_db()` call site. As measured on this
project's own live install (2026-09-25T00:35Z UTC, `brain status --json`, read-only), its G3
mirror is currently **EMPTY** — `mirror_health: missing`, 3 primary backups (most recent
`2026-09-18T13:37:48`), 0 mirrored. Shipping all eight guards closes the guard-*code* gap this
issue tracks; it does not mean this install's backups are mirrored off-directory today — that is
this install's own current operational state, not a code defect, and restoring it is a v9.14.0
follow-up like the two deferrals above.

## 2. G1 — The install marker

Every Cortex data directory carries a small JSON file, `.dzp-cortex-install.json`, recording
whether that specific directory is `"live"` or `"throwaway"`:

```json
{
  "schema": 1,
  "install_id": "a1b2c3d4e5f6",
  "install_segment": "a1b2c3d4e5f6",
  "repo_root_hash": "<sha256 of the repo root path>",
  "created_utc": "2026-09-23T00:00:00Z",
  "kind": "live"
}
```

**How `kind` is decided (this is the whole safety model — read carefully):**

- A **brand-new** data directory is marked `"live"` **unless** the environment variable
  `DZP_CORTEX_THROWAWAY` is set to the *exact* string `"1"` at the moment the directory is
  created — in which case it is marked `"throwaway"`.
- A **pre-existing** data directory that has no marker yet (e.g. one created before this feature
  shipped) is always **backfilled `"live"`** the first time anything opens it — regardless of
  whether `DZP_CORTEX_THROWAWAY` happens to be set at that moment. An old directory's history is
  unknown, and the safe default is to never treat unknown history as disposable.
- Once written, a marker is **never overwritten**. There is no way to "promote" a live directory
  to throwaway after the fact, and no way to re-mark a throwaway directory live.
- A label alone — an install-group name that merely *starts with* `dzp-e2e-`, for example — is
  **never**, on its own, sufficient to mark a directory throwaway. Only the explicit
  `DZP_CORTEX_THROWAWAY=1` declaration at creation time does that.

The marker is written automatically by `cortex.paths.data_dir()` (the single function every
Cortex code path uses to resolve its data directory) — you do not write it yourself.

**The marker is advisory evidence, never sole authority.** `brain purge-data-dir` (G2, below)
treats a `kind: "throwaway"` claim as *necessary but not sufficient* and layers additional checks
on top of it — see the next section.

## 3. G2 — The sanctioned delete: `brain purge-data-dir`

`brain purge-data-dir <path>` is the **only** supported way to remove a Cortex data directory.
Never use `rm -rf` / `Remove-Item -Recurse` / `shutil.rmtree()` directly against anything under
the Cortex data root.

```powershell
python .protocol-state\brain\brain.py purge-data-dir "C:\Users\you\AppData\Local\dzp-cortex\<install>"
```
```bash
python .protocol-state/brain/brain.py purge-data-dir ~/.local/share/dzp-cortex/<install>
```

It refuses — printing the reason, exit code 2 — when **any** of the following holds:

| Refusal code | Meaning |
|---|---|
| `target-not-found` | The path does not exist or is not a directory. |
| `outside-root` | The path does not resolve strictly inside the per-user Cortex root (no symlink/junction escape, and never the root itself). |
| `own-default` | The path is *this repository's own* default (bare, `install_group`-independent) Cortex data directory. |
| `marker-missing` | The directory has no readable G1 install marker. |
| `not-throwaway` | The marker says `kind != "throwaway"`, **or** one of the spoofing checks below overrides a throwaway claim. |
| `control-db-unreadable` | `control/control.db` exists but could not be read (locked, corrupt, permission error, unexpected schema). **Fails closed**: refused the same as a confirmed live install — a database that cannot be read is not evidence it is safe to delete, it is evidence a heuristic could not check it (often because something has it open). |
| `ledger-unreadable` | EITHER install ledger — the primary one or the off-directory backup-mirror one (§6, §7) — exists but cannot be read: corrupt, malformed, or an install record that has lost its boolean `has_data`; or the mirror's location cannot be resolved at all. **Fails closed** (`SEC-ENROLLLEDGER-9.13.0-P1-001`, `SEC-ENROLLLEDGER-9.13.0-P3-018`): with a ledger unreadable, this install's sustained-use history cannot be established, so it is treated as live. A ledger that is *missing* is still an established "no history" (absent everywhere = no history). No ledger is ever modified. For a corrupt ledger, repair or remove the named file (§6 explains what removing it does) and retry. When the cause is an unresolvable mirror *location* there is no file to repair: correct `backup.mirror_dir` in the Cortex config or the `DZP_CORTEX_MIRROR_DIR` environment variable (it must resolve outside the per-user Cortex root and the install's own data directory) and retry (`SEC-ENROLLLEDGER-9.13.0-P3-023`). The purge consults the primary ledger and the mirror that **this invocation** resolves; a target install that wrote its mirror ledger to a different custom `mirror_dir` than the one in use when you run the purge is not covered by that read (`SEC-ENROLLLEDGER-9.13.0-P3-024`). |
| `ledger-undatable` | A ledger record for this install (in either ledger) has a missing or unparseable `first_seen_utc` / `last_open_utc`, so sustained use cannot be established. **Fails closed** (`SEC-ENROLLLEDGER-9.13.0-P3-019`): damage is not evidence of short use. The ledger writers always record both timestamps, so only a damaged record triggers this; repair the record. |
| `live-unavailable` | `--live` was passed. **Not available yet** — see §5. |

**Spoofing checks that override a `"throwaway"` marker claim** (a directory is treated as LIVE
regardless of what its marker says when):

- its `brain.db` exceeds 64 MB (the default throwaway size ceiling), or
- its `control/control.db` has an **enrolled** owner (a real Argon2id password verifier is
  present), or
- its **install ledger** record (G4, §6) — in the primary ledger OR the backup-mirror ledger that
  this invocation resolves (an install that used a different custom `mirror_dir` is not covered,
  `SEC-ENROLLLEDGER-9.13.0-P3-024`) —
  shows sustained use spanning at least 24 hours
  (`first_seen_utc`..`last_open_utc`) — closing `SEC-DATADIRGUARD-9.13.0-P1-002` (see the operator
  warning box in §5: an ambient `DZP_CORTEX_THROWAWAY=1` can still mismark a brand-new permanent
  install at CREATION time, but this heuristic now catches it once that install has actually been
  used across time, regardless of what its marker still claims). If either ledger cannot be
  read, the purge refuses as `ledger-unreadable` instead of reading that as "no sustained use"; if a
  record cannot be dated it refuses as `ledger-undatable`; and the LIVE/THROWAWAY label reports LIVE
  in each case (`SEC-ENROLLLEDGER-9.13.0-P1-001`, `-P3-018`, `-P3-019`).

These exist because a marker file is just a file — an attacker or a mistake could edit it. The
same-run heuristics above are a floor an editable marker cannot lower on its own.

Only when **every** check passes does `purge-data-dir` actually delete the directory
(`shutil.rmtree`). Nothing is deleted on any refusal.

## 4. G6 (fully closed) — Override pairing + LIVE/THROWAWAY labeling

**Status: fully closed.** The spec names two surfaces for this label — the `--print-launcher-dir`
diagnostic flag and the interactive launcher's own startup sequence. Both now print it, from the
same shared computation (`cortex_ui.launcher._resolve_install_kind_label()`), so the two can never
independently drift.

G6 being fully closed is not the same claim as `ISS-LIVEDATADIRDELETE-9.13.0-001` being closed
with no disclosed limits — it carries two items unrelated to G6 that the USER explicitly deferred
to v9.14.0 (the `--live` deletion ceremony and full G3 mirror wiring); see §1 and §7.

`DZP_CORTEX_UI_REPO_ROOT` (the Cortex UI content-repo-root override) has been refused, unpaired,
since `d828014b` (2026-09-18) — setting it without a paired `DZP_CORTEX_INSTALL_GROUP` (env) or
`install_group` (config) is an exit-2 error, because the unpaired form is exactly what caused the
2026-09-18 incident. See `dzp.py`'s own module docstring for the full pairing rule.

This flag shipped in commit `af9c263a` (alongside G1/G2) — its own `launcher.py` diff comment reads
"AMD10-55 batch 1 (G6 remainder...)", correctly marking it as part of G6 even though it landed
inside the G1/G2 commit rather than a G6-only one.

`python dzp.py cortex-ui --print-launcher-dir` prints a **stderr-only** label naming the resolved
install's marker `kind`:

```
[cortex-ui] install: LIVE
```

This is deliberately **stderr-only** — the command's stdout contract (the bare resolved directory
path, one line, nothing else) is unchanged, because
`tests/e2e/specs/cortex-ui/_lane.ts::resolveLauncherDir()` parses raw trimmed stdout as that path
with zero tolerance for any additional line.

As of AMD10-84 (commit `d3f41996`), the ordinary interactive foreground launch (`python dzp.py
cortex-ui`, with no special flag) prints the identical label, once per launch, also on stderr, as
part of its own human-facing startup sequence — alongside the "Cortex UI is running at ..." /
"Terminal step-up code ..." lines that sequence already prints. (`d3f41996`'s own commit message
says "only the flag had shipped (`d828014b`)" — that is inaccurate on both counts: `d828014b`
never touched `launcher.py` at all, and the flag actually shipped in `af9c263a`. Corrected here,
`CODE-DATADIRGUARDDOC-9.13.0-P2-003`, rather than repeated.)

```
[cortex-ui] install: LIVE
[cortex-ui] Cortex UI is running at 127.0.0.1:65234 -- a browser tab should now be open.
[cortex-ui] Terminal step-up code (needed later for a destructive/break-glass action): ABCD1234
```

The label is best-effort: a hard marker-read failure is diagnostic only and is never allowed to block
or crash startup — on that one specific failure, this line is simply omitted rather than printing a
guessed or fabricated value.

**Bounded worst-case latency** (AMD10-86 remediation round 1, `CODE-INSTALLLABEL-9.13.0-P3-004`):
of the four SPEC-1 signals this label checks, only one opens a database connection at all — the
`control.db` enrolled-owner check — and it is opened exactly once, read-only, with a `0.5`s nominal
busy timeout (`_CONTROL_DB_READONLY_TIMEOUT_SECONDS`). Against a genuinely locked `control.db`,
SQLite's own busy-retry loop can run slightly past that nominal value (~1.1s measured during
AMD10-86 round 0's own verification, for the 0.5s nominal setting), so the label's own worst-case
latency is on that order — small and bounded, not the unbounded ~5s default read-write busy timeout
this fix replaced. The other three signals are pure filesystem reads (a path-equality comparison, a
ledger JSON file read, and a `brain.db` size stat) with no comparable wait.

**Fixed (AMD10-86, `ISS-INSTALLLABELADVISORY-9.13.0-001`, USER ruling "Fix before release"):** both
surfaces now compute this label via `cortex.recover.resolve_install_liveness_label()` — the SAME
read-only SPEC-1 predicates `safe_remove_data_dir()` (§3) layers over the G1 marker before ever
deleting a directory, never a hand copy of that logic. A directory whose marker claims `kind:
"throwaway"` but that `safe_remove_data_dir()` would refuse to remove (because it is this repo's own
default data directory, its install-ledger record shows sustained use, its `brain.db` exceeds the
throwaway size ceiling, or its `control.db` has an enrolled owner — or that owner check could not be
read at all, which the purge guard also fails closed on) is now labeled `LIVE`, never `THROWAWAY`.
Only once every one of those checks cleanly evaluates "no evidence of live" does the label fall back
to the marker itself — `THROWAWAY`/`LIVE` for a present marker, `UNMARKED` for a missing or
unparseable one.

This label now **fails toward LIVE, never toward THROWAWAY**: an exception evaluating any one of
those checks is treated as "cannot rule out live", not as if the check had simply found nothing. The
label is still read-only and cheap — no install-guard lock, no directory creation, and no
marker/ledger/database write of any kind; the `brain.db` size check is a bare file-size comparison,
never an open, and the `control.db` enrolled-owner check only ever runs a `SELECT` against that
database (which is never encrypted, unlike `brain.db`). Read this label as an accurate, purge-guard-
consistent diagnostic — it is not, and was never intended to be, an interactive delete confirmation:
`brain purge-data-dir` (§3) is still the only sanctioned way to remove a Cortex data directory, and it
re-runs its own full check rather than trusting this printed label.

**The marker-hash rule for `DZP_CORTEX_UI_REPO_ROOT` (`SEC-CORTEXUIAMBIENTGROUP-9.13.0-P2-001`, AMD10-144).** Pairing proves the override resolves to *some* install label; it does not prove the install that label names was created for the override. An ambient `DZP_CORTEX_INSTALL_GROUP` set for a legitimate shared brain, plus an override pointing at an unrelated scratch directory, is "paired" and would run the UI against that live install's own data. `python dzp.py cortex-ui` therefore also resolves, without creating anything (`cortex.paths.resolve_data_dir`, from the same merged configuration the launcher uses), the data directory it is about to use, and **refuses** (exit 2, the launcher is never called, nothing is changed) when that directory already exists and its install marker (§2) is missing, unreadable, or records a repo root other than the override's. A directory that does not exist yet is allowed (a first-time disposable install). The rule reads the marker's `repo_root_hash`, not the `LIVE`/`THROWAWAY` label, because a throwaway lane that has enrolled an owner is labelled `LIVE` and must still be relaunchable. Disclosed behaviour change: a deliberate shared-brain user who points the override at a different checkout of the same install group is refused; clear the ambient `DZP_CORTEX_INSTALL_GROUP` or use a fresh group. There is no break-glass override for this refusal (USER ruling B7-2). When the real repo's `protocol.config.yaml` itself sets `data_dir` or `install_group`, the launcher lays it over the override target's own `brain.config.yaml`; the pairing decision now reads that same merged configuration, a `data_dir` chosen there is announced by a loud `OVERRIDE:` line (USER ruling B7-3), and the marker rule applies to the directory whatever chose it. That announcement is printed only after the marker rule has passed, so a refused launch prints no `OVERRIDE:` line (`SEC-CORTEXUIOVERRIDERESID-9.13.0-P3-001`).

## 5. Writing a script that creates a throwaway install

If your script or test needs its own disposable Cortex data directory (an isolated test fixture,
a scratch install for a smoke test), you must set **both**:

1. An isolation lever so the directory is separate from the real install — `DZP_CORTEX_INSTALL_GROUP`
   (or `config['install_group']`, or an explicit `config['data_dir']` override), and
2. `DZP_CORTEX_THROWAWAY=1`, so G1 actually marks the directory `"throwaway"` at creation time.

Setting only the first gives you an isolated directory that is still marked `"live"` — and
`purge-data-dir` will correctly refuse to delete it. `tests/e2e/specs/cortex-ui/_lane.ts`'s
`resolveThrowawayEnv()` helper does this automatically for its own `dzp-e2e-*` isolated install
groups; use it as the reference pattern.

**Never call `cortex.paths.data_dir()` (or `db_path()`, `memories_dir()`, `model_cache()`, `index_log()`)
from an ad hoc script to find out where an install lives.** Outside pytest nothing isolates it: in its
default branch it CREATES the install directory, its marker and both live ledger records (the 2026-10-20
incident, `ISS-STRAYLIVEINSTALL-9.13.0-001`). Use the non-creating `cortex.paths.resolve_data_dir()` for
inspection. Since that incident `data_dir()` refuses to CREATE a new install for a repo root that is not an
existing directory: `DataDirRepoRootMissingError` (an `UnsafePathError`), exit code 62, raised before any
directory, marker or ledger write. An install that already exists is never affected. The refusal also
fires when the repo directory exists but cannot be read (a permission error or an unavailable volume), so
check access before suspecting a typo.

> **⚠️ Operator warning — never leave `DZP_CORTEX_THROWAWAY=1` set in your shell.** G1 marks
> **whatever data directory is created next** — in **whatever terminal that env var is still
> set in** — as `"throwaway"`, permanently, the instant it is first created. If you set it for one
> test run and then forget to unset it, the **next unrelated, genuinely permanent** Cortex install
> you create in that same shell (a new repo, a new project, a fresh clone) is born mismarked and
> silently becomes deletable by `purge-data-dir` later if it happens to stay under the 64 MB
> throwaway ceiling with no enrolled `control.db` owner — reproducing the same class of incident
> this whole guide exists to close. **Never export `DZP_CORTEX_THROWAWAY=1` in a shell profile,
> `.env` file, or any persistent config.** Set it only inline, for a single command, and check for
> a lingering copy (`echo $DZP_CORTEX_THROWAWAY` / `$env:DZP_CORTEX_THROWAWAY`) before starting any
> real work in a terminal you have previously used for throwaway/e2e installs.
>
> **Partially closed as of G4 (`SEC-DATADIRGUARD-9.13.0-P1-002`):** the marker itself is still
> mismarked at the instant of creation exactly as described above — that has not changed. What has
> changed is that `purge-data-dir` (G2) now ALSO consults the install ledger (§6): once a
> mismarked-throwaway install has genuinely been used across **24 hours or more**
> (`first_seen_utc`..`last_open_utc`), the ledger's own sustained-use evidence overrides the
> marker's stale claim and the install is refused as `ledger-sustained-use`, regardless of what its
> marker still says. **This does not protect a mismarked install used only briefly** (created,
> used for under 24 hours, then left alone) — checking for a lingering `DZP_CORTEX_THROWAWAY=1`
> before starting real work remains the actual fix, not a fallback.

## 6. G4 — The install ledger + vanished-install tripwire

A shared, plain-JSON ledger (`installs.json`) records, per install (keyed by its resolved data
directory's basename): `first_seen_utc`, `last_open_utc`, `declared_kind` (the marker's `kind` the
FIRST time this install was ever seen — never rewritten afterward), `has_data` (a true/false value:
sticky `true` once a plausible `brain.db` has been seen for this install, never reset), and
(best-effort) `last_chunk_count`. It lives **outside every data directory**, at the top of the per-user Cortex
root (`<per-user root>/dzp-cortex/installs.json`) — a sibling of every install's own directory, not
inside any of them.

**Written in TWO locations** (Revision 3 R3-1), every time `cortex.paths.data_dir()` successfully
resolves a directory in the DEFAULT (non-override) resolution branch:

1. The primary location above.
2. An off-directory mirror at `<mirror root>/installs.json` (see §7 below) — a SIBLING of the
   per-user root, so a wide `rm -rf` of the per-user root itself does not take the ledger with it.

**The tripwire** (`cortex.paths._assert_not_vanished()`, called from `data_dir()` strictly BEFORE
any directory creation): if `data_dir()` is about to resolve a directory that is missing, or
present without a `brain.db`, it checks BOTH ledger locations. If EITHER records this install as
previously holding data, `data_dir()` refuses with `CortexDataDirVanishedError` and creates
**nothing** — rather than silently starting a brand-new, empty install where a real one may have
just been lost. Genuine first run (both ledgers absent) behaves exactly as before.

**The tripwire fails closed on an unreadable ledger** (`SEC-ENROLLLEDGER-9.13.0-P3-007`, USER ruling
2026-09-30). If the data directory is missing (or has no `brain.db`) and EITHER ledger file exists
but cannot be read — not valid JSON (including deeply nested or oversized input and a byte-order
mark), not an object, a directory or a dangling link in the file's place, a read error, an install
record that is not an object, or an install record whose `has_data` is missing or not a true/false
value (`SEC-ENROLLLEDGER-9.13.0-P3-013`/`-P3-014`) — `data_dir()` refuses with the same `CortexDataDirVanishedError` and creates **nothing**, exactly as the
owner-enrollment check does, because it cannot prove this install never held data. Neither ledger
overrides the other: positive evidence in any readable ledger refuses as "previously held data";
otherwise an unreadable ledger in either location refuses, because a readable sibling that has no
record cannot vouch for the unreadable one. The unreadable `installs.json` is **never modified**
(it is the evidence). **Repair or remove that `installs.json`** (the error names which one: the
per-user ledger, the backup-mirror ledger, or both), then retry. A healthy install (its `brain.db`
present) is unaffected by an unreadable ledger, and a genuinely fresh machine with no ledger file at
all still starts normally. A genuinely fresh install is blocked only while an unreadable ledger file
exists, until it is repaired or removed. **Removing the file re-arms the silent-fresh-install
outcome the refusal exists to prevent** — Cortex then sees "no record" and quietly creates an empty
install — so if this install held data, restore it first (`brain recover --from-mirror`, below); the
error message itself says so (`SEC-ENROLLLEDGER-9.13.0-P3-015`).

**A per-user ledger root that cannot be resolved at all** (`SEC-ENROLLLEDGER-9.13.0-P3-031`). Separately from the ledger-evidence triggers above, `_assert_not_vanished()` also refuses, raising the same `CortexDataDirVanishedError`, when a per-user ledger root cannot be resolved at all (on Windows no `LOCALAPPDATA`; elsewhere no `XDG_DATA_HOME` and no resolvable home directory) and the data directory is missing or has no plausible `brain.db`. `DZP_ALLOW_CORTEX_REINIT=1` does NOT bypass that refusal, because there is no ledger evidence to bypass; the fix is to make the location resolvable (set `LOCALAPPDATA` / `XDG_DATA_HOME`).

**What counts as "has a `brain.db`"** (`SEC-ENROLLLEDGER-9.13.0-P3-016`). The tripwire's "a database
is present, so nothing vanished" shortcut, and the ledger's `has_data` recording, require `brain.db`
to *look like* a database, not merely to exist: a plaintext SQLite file (it starts with the 16-byte
`SQLite format 3` magic and is at least its 100-byte header long) or an encrypted one (a non-empty
file whose size is a multiple of 512 bytes — SQLCipher files carry no readable header). A zero-byte
or garbage file named `brain.db` does not count, so truncating or overwriting the database no longer
switches the tripwire off. A **zero-byte** file is deliberately not treated as data either:
`sqlite3.connect()` leaves one until the first write, so an install opened in that window records
no data and losing its empty directory stays an ordinary first run. This is a cheap header/size
check — it never opens the database, which for an encrypted store would need its key — so a file of
junk whose size happens to be a multiple of 512 bytes still passes; that residual is accepted.
A `brain.db` that exists but **cannot be read** (an antivirus or backup filter, a sharing violation,
a permission error) is treated as *present*, not missing: it is evidence the install exists, and
refusing a healthy install because of a transient lock would be the wrong direction
(`SEC-ENROLLLEDGER-9.13.0-P3-020`). The refusal text for a missing, empty or non-database file says
"no usable brain.db (absent, empty or not a database)" so you look at the file as well as for a
deleted directory (`SEC-ENROLLLEDGER-9.13.0-P3-021`). The tripwire fires only when the data
directory is missing or has no plausible `brain.db` — a healthy install is never refused for its
ledger.

**A ledger record must carry a true/false `has_data`.** Every writer emits one, so a record without
it (valid JSON, but damaged) is treated
as damage and makes the file unreadable by the rules above; it is never silently "healed" into
"never held data". Repair it by adding `"has_data": false` to the record only if you know that
install never held data, or remove the record.

**Recovery from a genuine vanished-install refusal:**

- `brain recover --from-mirror` (§7) restores the directory from its backup mirror, if one exists.
- For an **unreadable-ledger** refusal, repair or remove the named `installs.json` first. Removing it
  turns the ledger back into "no record", so only do that when you know this install holds no data
  you need.
- The single-invocation, always-printed break-glass `DZP_ALLOW_CORTEX_REINIT=1` deliberately
  re-initializes an empty install in place of the missing one — use this only when you are certain
  the loss is expected (e.g. a genuinely fresh clone reusing an old install's identity). When the
  refusal was caused by an unreadable ledger, it lets that one run proceed, prints an `OVERRIDE:`
  line on stderr, and leaves the unreadable file untouched; it does not repair the file. **The
  override covers only the invocation it is set on:** the ledger still records that this install
  held data (or is still unreadable), so a later run without the override, while the directory
  still has no plausible `brain.db`, refuses again until a real database is restored
  (`SEC-ENROLLLEDGER-9.13.0-P3-028`).

**Scope note:** the ledger and tripwire apply only to the DEFAULT resolution branch (no explicit
`config['data_dir']` override) — an explicit override is a caller-controlled, arbitrary location,
and this scoping avoids the ledger touching the real per-user root for the many tests and scripts
that use an explicit override for isolation. This mirrors how `resolve_install_segment()`'s own
pytest-isolation guard is already scoped.

**Owner-enrollment record (AMD10-105, `ISS-ENROLLAFTERDELETE-9.13.0-001`).** The same two ledgers also
carry a separate, sticky `owner_enrolled` flag for the Cortex UI owner login. It exists because
`control.db` — which holds the owner's password verifier — can be deleted while `brain.db` survives, so
the `has_data` flag above cannot tell "never enrolled" from "enrolled, then `control.db` was lost".
Without it, deleting that one file made the next launch a "first run" that anyone could enroll into.

- **Written:** on a successful first-run enrollment or password reset. For an install enrolled before
  this shipped it is back-filled **when the service starts** (as soon as an owner is found in
  `control.db`) and again after every successful sign-in; each ledger is healed on its own, so a flag
  lost from one ledger is restored from the fact that an owner exists. Never cleared. Every ledger
  update runs under a per-ledger lock file (`installs.json.lock`, next to `installs.json`) and a unique
  temp file, so concurrent opens from the service, the launcher and the `brain` CLI cannot erase it.
- **Checked:** `owner_identity.enroll()` refuses (`OwnerPreviouslyEnrolledError`) when a readable
  ledger says an owner was enrolled but `control.db` has no owner row, and also when a ledger file
  exists but cannot be read (it cannot be proven that no owner was ever enrolled). A genuinely fresh
  install — no ledger evidence in either location — still enrolls normally. A corrupt `installs.json`
  is never overwritten; inspect or remove it. **This check fails closed:** an unreadable ledger blocks
  first-run enrollment for every install that shares that file until it is repaired or removed
  (same-account only; a transient read error is retried briefly first, so a healthy file is not
  misjudged).
- **What you see — three places, and the browser is not one of them:**
  1. The browser's enroll form only receives the generic `operation_conflict`; the API never says why.
  2. The refusal is written to the service's stderr. A service you started in a terminal prints it
     there; an auto-launched (session-start) service has no terminal, so it goes to the launcher log,
     `.protocol-state/logs/cortex-ui-launcher.log`.
  3. It is recorded as a durable, hash-chained SIEM event, `crypto.owner_enroll_refused` (severity
     `error`, outcome `denied`), at most one row per install per five minutes so an unauthenticated
     poller cannot flood `control.db`. Because the owner cannot sign in to a dashboard once the owner
     record is gone, the recovery ceremony below reads these events and tells you how many refused
     attempts were recorded since `control.db` was lost, and when the latest was.
- **Recovery (USER-run, terminal only):** `python dzp.py cortex-ui --reset-owner-password`. On an
  install whose ledger records a previous owner, the ceremony now proceeds even though `control.db`
  has no owner row — same gates as an ordinary reset (real TTY, service stopped, typed phrase, hidden
  password prompts, verified `control.db` backup) — and its SIEM event
  (`crypto.owner_password_reset`) records that it recovered a missing owner record. Anything that lived
  only in `control.db` (UI preferences, telemetry history) is not restored by it. `brain recover
  --from-mirror` applies only when the **whole** data directory was lost: it restores an empty or
  missing directory from its mirror and refuses a non-empty one (section 7), so if only `control.db`
  was deleted it will refuse. In that case look for the surviving `control.db.pre-reset-*.bak` backups
  in the control directory instead. Unlike an
  ordinary reset, a recovery **never prunes older `control.db.pre-reset-*.bak` backups** — the backup it
  just wrote is an empty scaffold, and an older one may be the only surviving copy. An unreadable
  ledger does **not** authorize the ceremony; the ceremony says so and tells you to repair or remove
  `installs.json` instead.
- **Honest limits:** this is a hurdle and a detector, not a seal. Someone with full write access to your
  OS account who deletes `control.db` **and** both ledger files looks like a fresh install. One readable
  ledger with the flag is enough to refuse, so an attacker must clear it from both, and a repository
  moved to a different path is legitimately a different install. The check also applies only to the
  default resolution branch, like the tripwire above: an install that resolves its data directory
  through an explicit `config['data_dir']` override is **not tracked** by this ledger at all, so the
  protection does not exist for it. It also applies only to connections opened through
  `cortex.control.store.connect()`. Keep the backup mirror on same-owner storage: anyone who can write
  there can add a flag (denying enrollment, recoverable by the ceremony) or delete the mirror's copy
  (the primary still refuses). Finally, the `crypto.owner_enroll_refused` row lives in `control.db`, so
  a later deletion of `control.db` erases it.

## 7. G3 — The off-directory backup mirror + `brain recover --from-mirror`

A backup, and the encryption salt it depends on, previously lived only *inside* the directory they
protect — deleting that directory took the backup (and, for an encrypted install, the
un-recoverable salt) with it. G3 mirrors the recoverable parts of a data directory to a SIBLING
location that a delete of the data directory can never touch:

- Default location: `<os-data-root>/dzp-cortex-backups/` (a sibling of `<os-data-root>/dzp-cortex/`).
  Override with `DZP_CORTEX_MIRROR_DIR` (env, checked first) or `backup.mirror_dir` in
  `brain.config.yaml`.
- **Containment (Revision 3 R3-3)**: a configured mirror that resolves inside the per-user Cortex
  root, or inside the current invocation's own resolved data directory — directly, or via a
  symlink/junction — is **refused at config load** (loud error), never silently relocated.
- Mirrored content, best-effort and fail-soft (a mirror failure never blocks the primary backup it
  always accompanies): the newest `backups/brain-*.db` + its manifest, `brain.db.salt`,
  `control/control.db`, and every `memories/*.jsonl` file.
- `brain recover --from-mirror [--mirror-dir PATH]` restores an **empty or missing** data directory
  from its mirror (refuses to touch a non-empty one). It does not restore the G1 marker — the next
  ordinary open correctly backfills a fresh `"live"` marker for the recovered directory.
- `brain status` reports mirror health as an advisory field (`mirror_info`/`mirror_health`, never
  affecting the exit code) and prints `Backup mirror: WARNING — ...` when the mirror is unresolvable,
  has no backups while the primary directory has some (`missing`), or its newest backup does not
  match the primary's newest (`stale`) — added in remediation round 3
  (`SEC-DATADIRGUARD-9.13.0-P3-006`), matching the pre-existing index-hook warning's own
  print-only-on-warning convention.

**Disclosed scope limit (batch 2):** mirroring is wired as a best-effort trailing step of
`Store.backup_db()`/`cortex.recover.backup_live_db()` (optional `mirror_dir=` parameter, `None` by
default — zero behavior change for a caller that omits it) and of the two `brain.py` CLI backup
call sites (`reset`, `restore`). It is **not yet** wired into every other internal `backup_db()`
call site in the codebase. The `--live` deletion ceremony that depends on G3 (a verified,
fresh, off-directory backup before deleting a directory the marker itself claims is live) is **not
implemented yet** — `purge-data-dir --live` remains refused unconditionally (`live-unavailable`).

## 8. G5 — The harness delete guard (`scripts/hooks/dzp_delete_guard.py`)

A `PreToolUse` hook for the `Bash` and `PowerShell` tools, wired into `.claude/settings.template.json`
(copy that file to `.claude/settings.json`, which is gitignored, to activate it — it is opt-in, not
auto-installed). Before a recursive-delete command runs, the hook parses it, resolves any target
paths it can, and **blocks** (exit 2, reason on stderr) when a target resolves inside:

- the per-user Cortex root itself, an ancestor of it, or a child install that is **not** marked
  `"throwaway"` (§2) — including a subdirectory nested inside a live install, not only the install's
  top-level directory;
- the G3 off-directory backup mirror (§7) — the whole root, or anything inside it;
- this project's `.protocol-state/`, `.dzp-domain/`, `.dzp-killswitch/`, or `.git/` — the directory
  itself, an ancestor of it, or anything inside it;
- the Cortex OS-keyring entry (`cortex.crypto.KEYRING_SERVICE`, `"dzp-cortex"`) via `cmdkey /delete`
  or `keyring del`/`delete` (G8).

**Verbs recognized**: `rm -r`/`-rf`, `rmdir /s`, `rd /s`, PowerShell `Remove-Item -Recurse` (and its
common aliases), `del /s`, `robocopy /MIR`/`/PURGE` (checks the DEST argument), `git clean -x`,
`find -delete`, Python `shutil.rmtree(...)`, and Node `fs.rmSync`/`rimraf`-shaped calls — including
through `cmd /c`, `powershell -Command`/`-c`, `powershell -EncodedCommand` (and its abbreviations,
`-e`/`-en`/`-enc`/…, base64+UTF-16LE decoded; a malformed argument fails CLOSED unconditionally,
`SEC-DELETEGUARD-9.13.0-P2-002`), `bash -c`, `sh -c`, `python -c`, `node -e`, and `wsl.exe`/`wsl`
(with or without a literal `--`) wrapping, and through quoted, single-quoted, relative, and
`..`-relative path forms.

**Variable indirection coverage (corrected, `SEC-DELETEGUARD-9.13.0-P2-001`):** `%VAR%`/`$VAR`/
`${VAR}`/`$env:VAR` are resolved and checked ONLY when `VAR` is present in the guard's own INHERITED
process environment — the ordinary case of an operator's real `LOCALAPPDATA`/etc. This guide previously
claimed blanket "`%VAR%`/`$VAR`/`$env:VAR`-indirected... path forms" coverage without that scope; a
SHELL-LOCAL variable assigned earlier in the SAME command text (e.g. `TARGET=$LOCALAPPDATA/dzp-cortex;
rm -rf $TARGET`, or the PowerShell/cmd.exe equivalents) can never be resolved this way, because the
guard never executes the command — that shape is instead treated as UNRESOLVABLE and reaches the
existing fail-closed fallback whenever the surrounding text also names a protected root by substring
(the ordinary case for this shape, since the assignment line itself typically does).

**THIS IS A TRIPWIRE, NOT A SANDBOX** (spec's own words, repeated here deliberately — never cite
this guard alone as sufficient in any review or release claim, per the governing spec's SPEC-8). It
is a best-effort text scanner, not a real shell parser and not a sandboxed execution environment:

- It cannot understand every possible quoting, escaping, or encoding an adversarial (or merely
  unusually creative) command could use.
- A recognized delete verb whose target names a protected root **by substring** but cannot be
  resolved to a concrete path (e.g. a `shutil.rmtree(some_variable)` call where `some_variable` is
  not a literal) **fails CLOSED** — blocked, not silently allowed — but a command that avoids both
  a recognized verb signature and any protected-root substring mention entirely is invisible to it
  by design (it is a targeted tripwire, not a blanket command blocker).
- **No agent-readable environment-variable bypass exists.** The USER disables this hook by editing
  `.claude/settings.json` directly (removing or commenting out the `PreToolUse` block) — never via
  an env var an agent invocation could set.
- **Fail-open on a missing Python interpreter** (disclosed, not silent): if the `.ps1`/`.sh`
  dispatcher cannot find a Python 3.9+ interpreter at all, it prints a warning to stderr and exits 0
  (ALLOW) rather than blocking every single Bash/PowerShell command for the rest of the session. G1
  through G4's own in-process guards do not depend on this hook and remain fully active regardless.
- **Other providers**: the guard is a plain script (`scripts/hooks/dzp_delete_guard.py`), callable
  directly by any harness that can pipe a `{"tool_name", "tool_input": {"command": ...}, "cwd": ...}`
  JSON payload to its stdin and act on its exit code — it is not Claude-Code-specific in
  implementation, only in how `.claude/settings.template.json` wires it.

**Table-driven test corpus**: `tests/hooks/test_dzp_delete_guard.py` — every named verb x live
install / throwaway install / unrelated path, each protected root, the quoting/indirection/nesting
forms above, and the keyring/cmdkey cases.

## 9. Disclosed residuals from batch 3 (`SEC-DATADIRGUARD-9.13.0-P3-002/-P3-003/-P3-007/-P3-008/-P3-009`)

- **P3-002 / P3-003 (races) — narrowed, NOT closed; the limits are listed below.** `cortex.install_lock.
  acquire_install_guard_lock()` serializes `data_dir()`'s existence check, directory creation and
  marker read-decide-write sequence against itself (P3-002) and against `safe_remove_data_dir()`'s
  decide-then-delete span (P3-003), using the SAME advisory lock for both. This is a best-effort,
  `timeout_seconds`-bounded lock, not a mutual-exclusion guarantee; see that module's own docstring
  for why this is the deliberate design (an ordinary `data_dir()` caller must never be made to block
  indefinitely for a hardening measure over an already-narrow window; a purge does not proceed
  without the lock, see the fail-closed bullet below).
  The lock file is a SIBLING of the install directory, `<per-user root>/<segment>.dzp-guard.lock`
  (`ISS-INSTALLLOCKRACE-9.13.0-001`), not a file inside it, so the delete that `purge-data-dir`
  performs while holding the lock cannot remove it; it is deleted when the holder finishes.
  **What this does and does not guarantee** (stated so the word "closed" is not read as more than
  it is):
  - **An opener waits 5 seconds, then proceeds unlocked.** A caller that cannot acquire the lock
    within that window continues WITHOUT it (one stderr line says so), which is the original race
    again for that one call. **A purge is the exception and fails closed**
    (`ISS-PURGEUNLOCKED-9.13.0-001`): when the purge cannot take the lock it refuses with
    `install-lock-unavailable`, exits non-zero (2) from `brain purge-data-dir`, and deletes nothing.
    **Recovering from that refusal:** the purge itself waits only the same 5 seconds. The lock file
    is `<per-user root>/<segment>.dzp-guard.lock`. If a Cortex process (an opener, another purge, the
    Cortex UI) is still running, let it finish and retry. If none is running, a leftover lock is
    reaped on its own after 30 seconds (holder not verifiable) or at most 300 seconds (holder
    verified live but hung), so the worst-case wait before a retry succeeds is about 5 minutes.
    Manual break-glass, only after confirming no Cortex process is running: delete that one sibling
    `.dzp-guard.lock` file (never the install directory) and retry. The same refusal is returned
    when the lock file cannot be created (an unwritable or missing parent directory); fix the
    permission instead of deleting anything.
  - **A holder that cannot be verified as running is reaped after 30 seconds.** The holder never
    refreshes the lock file's modification time, so a waiter that cannot confirm the recorded
    holder is alive treats a lock older than 30 seconds as stale and removes it, even if that
    holder is still working. A holder verified as running (its process id answers and its recorded
    creation time matches) is protected from that age rule, but even its lock is removed after 300
    seconds as hung.
  - **A purge longer than the opener's 5-second wait is not protected.** The throwaway size ceiling
    covers `brain.db` only (64 MB); the model cache, backups and memories are unbounded, so a purge
    that runs longer than 5 seconds (a large model cache, antivirus scanning the tree) lets a waiting
    opener continue unlocked into the half-deleted directory. The purge then reports a typed
    `remove-failed` result instead of raising; what remains may need manual removal.
  - **Six operations take the sibling lock:** `data_dir()`, the purge core, `recover_from_mirror`
    (held from the emptiness check through the last copy and released before the restore epoch is
    regenerated; a lock that cannot be taken proceeds unlocked, so override installs stay
    recoverable), `orphans.reset_orphans` (one lock per candidate, with the revalidation and
    the delete or move inside it; a candidate whose lock cannot be taken is skipped, never deleted
    unlocked), the late creators and the macOS legacy cutover. The last two are described below.
  - **The late creators** are the code that makes a directory again after `data_dir()` has returned:
    the index lock, `Store` open, the `memories` and model-cache directory helpers and the control
    store. They all go through `paths.ensure_install_child_dir` (`ISS-INSTALLLOCKLATE-9.13.0-001`).
    A path that already exists, or that lies outside every install root, is made as before, with no
    lock. A path that must be created under an install root takes that root's sibling lock and checks
    again, under the lock, that the root still exists. If the root is gone the call raises
    `FileNotFoundError` and creates nothing. It never creates an install root, because only
    `data_dir()` writes the marker. If the lock cannot be taken, the call proceeds after the same
    existence check. The window that remains is a purge landing between that check and the directory
    creation. In that window a late creator can still leave a bare directory with no marker, which the
    next `data_dir()` backfills as a live install: un-purgeable debris, not data loss.
  - **The macOS legacy cutover** (`execute_cutover` and `run_cutover`) runs under the target's
    sibling lock (`ISS-MACOSMIGRATELOCK-9.13.0-001`). In `run_cutover` the lock also covers the
    marker write, so a migrated install is never visible to a `data_dir()` opener without its marker.
    The audit event is emitted after the lock is released. If the lock cannot be taken, the cutover
    proceeds unlocked (`ISS-MACOSCUTOVERUNLOCK-9.13.0-P3-001`, open). The proof is host-simulated
    only; proof on a real macOS host is owned by `ISS-POSIXRUNNER-9.13.0-001`.
    `ISS-INSTALLLOCKCOVERAGE-9.13.0-001` closes on the two wrappers.
  - **An unwritable parent directory** (for example a configured `data_dir` override under a
    read-only directory) cannot hold a sibling lock file. The call then uses the older lock file
    inside the install directory if the directory exists, and proceeds unlocked only if that also
    fails; either way one stderr line is printed per lock path per process. Such an override
    install is outside the per-user root and cannot be purged by `purge-data-dir`. The same
    fallback is also reachable on a default-root install, after a persistent or memoised failure to
    create the sibling lock file; there the in-directory lock serializes two openers but not an
    opener against a purge, because the purge deletes that lock file together with the directory.
  - **A lock file left by a killed process.** Each holder writes its process id, process creation
    time and host into the lock. A waiter that finds a lock whose holder is provably dead on this
    host (the process is not running, or the id now belongs to a process created at a different
    time) removes it at once, so relaunching a killed service does not wait on its lock; the
    install ledger's own lock (`installs.json.lock`) is judged the same way. A lock whose holder
    cannot be verified (a legacy empty file, another host, an unreadable creation time) is still
    removed only by age, after 30 seconds. Even a verified-live holder's lock is removed once it
    is older than a 300-second ceiling (the holder is treated as hung). Each acquire writes a fresh
    random token into its lock and releases the lock only while the file still carries that token,
    so a holder whose lock was reaped that way (or by the 30-second rule while it was still working)
    leaves its successor's lock in place when it releases and says so on stderr
    (`ISS-INSTALLLOCKRELEASE-9.13.0-001`). The check and the removal are two steps, so a reap plus a
    new holder's create landing in the microseconds between them could still lose a lock; this lock
    is advisory hardening, not mutual exclusion. A holder whose own token write failed has no token
    and is outside this protection: it treats an empty lock as its own, so it can remove a
    successor's lock in the instant between that successor creating the file and writing its token.
  - **A delete-pending directory or lock file (Windows).** A directory a purge has just removed,
    or a lock file another process is deleting, can briefly answer with "access denied" while an
    indexer or antivirus handle keeps it alive. The holder of the sibling lock waits up to one
    second for the directory to settle before it decides about it; the install ledger's lock waits
    up to one second only when its lock file is actually present (a directory that simply denies
    file creation still degrades at once), and a lock path whose wait has run out once in this
    process does not wait again.
- **P3-007 (duplicated mirror-path join) — closed.** `cortex.paths.resolve_mirror_install_dir()` is
  now the ONE shared computation `brain.py` (two call sites) and `cortex.health.build_status()` all
  use — see that function's own docstring for why three independent copies of the same join
  previously produced `SEC-DATADIRGUARD-9.13.0-P1-006`.
- **P3-008 (mirror identity) — closed as a real check, with a stated limit.**
  `cortex.recover.recover_from_mirror()` now refuses (by default) to restore from a `--mirror-dir`
  whose basename does not match the target install's segment, unless the caller explicitly opts in
  (`--allow-cross-install`). The default (no `--mirror-dir`) flow never triggers this check at all,
  since its segment names always match by construction. **Stated limit**: identity is checked by
  DIRECTORY NAME only — there is no cryptographic binding between a mirror's content and the
  install it claims to belong to. A deliberately renamed mirror directory (or a genuine, rare
  segment-name collision across two different repos) can still defeat this check; `--allow-cross-install`
  exists precisely because a legitimate manual recovery into a renamed/relocated install needs an
  escape hatch, and this check cannot distinguish that legitimate case from a mistaken one by name
  alone.
- **P3-009 (import-order caching) — a tested contract, with a disclosed, irreducible residual.**
  `cortex.paths._TRUE_OS_DATA_ROOT_AT_IMPORT` (the frozen baseline `_guard_pytest_unisolated_default_root()`
  compares against) is only trustworthy if `cortex.paths` is imported before anything in the process
  redirects `LOCALAPPDATA`/`XDG_DATA_HOME`. `tests/conftest.py` now imports `cortex.paths` at MODULE
  level (not inside a fixture), guaranteeing this ordering for every pytest run in this repo — see
  `tests/brain/test_paths_import_order_contract.py` for the subprocess-level proof of both halves of
  this contract. **The residual this cannot close**: an `LOCALAPPDATA`/`XDG_DATA_HOME` value that is
  ALREADY redirected in the OS environment BEFORE the Python process itself starts (i.e. before
  `tests/conftest.py`, or any other code, gets a chance to run at all) is indistinguishable from a
  genuine machine value to any code running inside that same process — `test_paths_import_order_contract.py`'s
  second test reproduces and pins this exact scenario rather than merely asserting it in prose.
  **NEWID-E (`CODE-IMPORTORDER-9.13.0-P3-001`, batch 3 round 1) disclosure:** the pre-existing WI-9
  stale-module eviction guard (`tests/brain/_module_purge.py::purge_stale_brain_modules()`, used by
  `tests/brain/test_brain_cli.py`'s `_add_brain_to_path()` and its sibling call sites) can EVICT and
  RE-IMPORT `cortex.paths` mid-session when it finds a cached copy loaded from a non-canonical location
  earlier in the same pytest process; `tests/brain/test_import_order_eviction_contract.py` proves that a
  fresh re-import triggered this way correctly re-anchors `_TRUE_OS_DATA_ROOT_AT_IMPORT` to whatever
  environment is live AT THAT (later) re-import moment, and that the guard still self-consistently fires
  immediately afterward — but this re-anchoring is itself a real, if benign, departure from "imported once,
  at the very first possible moment" for any test that runs between the eviction and a subsequent,
  unrelated env mutation; that broader, compound scenario is not itself covered by any existing test.

## 10. `ISS-DATADIRGUARD-9.13.0-P2-001` — the Typed human-only ceremony

`brain purge-data-dir --attest-throwaway-enrolled` (AMD10-55 batch 3 round 1, USER ruling recorded
verbatim in the domain record) is the ONE sanctioned way to remove a throwaway-declared install whose
`control/control.db` has an ENROLLED owner — the one case §3's `purge-data-dir` (without this flag)
always refuses, by design, and always still refuses without it: this ceremony adds a new, separate,
explicitly-named option; it never weakens the ordinary path.

**Requirements, ALL of them, checked in order (nothing is deleted on any refusal):**

1. **An interactive terminal on BOTH stdin and stdout.** No environment variable, CLI flag, or config
   key bypasses this — this is what makes "agents cannot run it" true. **Stated limit**: `isatty()`
   proves a terminal is attached, not that a human is physically present (a pseudo-TTY can still satisfy
   it) — safety here rests on this check PLUS the two distinct typed confirmations below, never on this
   check alone.
2. **The install ledger (G4, §6) must record `declared_kind: "throwaway"` for this exact segment**,
   set once, at that install's first-ever open, never rewritten afterward. A missing or unreadable ledger
   record is refused (`ledger-missing`) — never treated as evidence of throwaway status. A
   `declared_kind: "live"` record is refused (`ledger-not-throwaway`) and this ceremony is **never**
   available for it, regardless of what the G1 marker claims.
3. **The operator types the exact install segment name** (character-for-character; only a single
   trailing newline is tolerated, nothing else — leading/trailing spaces are significant).
4. **The operator types a second, separate, fixed confirmation phrase** acknowledging that any enrolled
   owner's credential material will be permanently destroyed.

**What this lifts, and what it does not.** The ceremony lifts ONLY the enrolled-control.db-owner branch
of §3's spoofing guard. Every other `purge-data-dir` check still applies, unconditionally, even after
every ceremony-specific requirement above has passed: containment inside the per-user root, the
own-default refusal, the G1 throwaway marker, the ledger sustained-use heuristic (§5's operator warning
box), the 64 MB size ceiling, `control-db-unreadable`'s own fail-closed behavior, and the install lock
held across the check-through-delete span (§9). A perfect ceremony against an install whose brain.db
exceeds the size ceiling, or whose G1 marker is missing, is still refused.

**Disclosed, not fixed this batch**: whether the default 64 MB throwaway size ceiling would in practice
block cleanup of this project's own known real-enrollment e2e debris directories was not measured — this
batch never touches the live per-user Cortex root (see its own implementation record's live-root proof)
and does not raise the ceiling speculatively. If the ceiling turns out to block a genuine cleanup, that
is a separate, disclosed follow-up, not something this ceremony's own design should compensate for by
softening a size check unrelated to the guard it exists to lift.

## 11. What this guide does not cover yet

This is a living document. The governing spec's remaining guards are **not yet fully built** as of
this guide's current version. (`G7` — the written delete-boundary rule in `CLAUDE.md` and every
`protocol/*.agent.md` with shell access — **shipped at commit `4fc71ad4`** and is intentionally no
longer listed here; see the version header and Status line above. `CODE-DATASAFETYDOC-9.13.0-P3-001`
closed the earlier version of this section, which incorrectly still called G7 "not yet built" after
it had already landed.)

- **The `--live` deletion ceremony** (part of G3's full scope) — see §7's disclosed scope limit. Note
  this is a DIFFERENT ceremony from §10's `--attest-throwaway-enrolled` above: `--live` would delete a
  data directory whose G1 marker genuinely says `"live"`; §10's ceremony only ever operates on a
  throwaway-declared install.
- **G6's interactive launcher startup banner — CLOSED (AMD10-84). See §4.** Left here for history:
  this bullet previously read "only `--print-launcher-dir`'s stderr-only label is shipped; the
  human-facing banner does not yet carry the LIVE/THROWAWAY label." The foreground launcher's own
  startup sequence now prints the identical label, from the same shared computation
  `--print-launcher-dir` uses; §4 is the authoritative description.
- **`SEC-KEYESCROW-9.13.0-P2-001` — CLOSED (AMD10-55b4). See §12.** Left here for history: this bullet
  previously read "G8's key-escrow-status *reporting* half is not built", flagged as an escalation by
  Megumi's 2026-09-23 Tier-3 re-review after it was found implemented nowhere and, until that
  correction, also undisclosed here. Parts (a) and (b) — `brain key escrow-status`, the `brain
  status`/session-start WARNING, and the `key set`/`encrypt --execute` acknowledgement gate — now ship;
  §12 is the authoritative description.

Read neither this guide nor any single guard above as a complete, tamper-proof solution on its
own — defense in depth, not a single point of protection, is the model. See the governing spec for
the full picture and delivery order.

## 12. G8 (fully closed) — Key-escrow-status reporting + the `key set`/`encrypt --execute` acknowledgement gate

AMD10-55b4 closes `SEC-KEYESCROW-9.13.0-P2-001` by shipping G8's reporting half (parts (a) and (b));
part (c) — the harness delete-guard's keyring-delete block — already shipped (§8).

**`brain key escrow-status [--json]`** (`cortex.crypto.escrow_status`) reports one of:

- `not_applicable` — encryption disabled; never a warning.
- `verified` — the LAST `brain key export` (wrapped, non-`--raw`) round-trip-decrypted its own
  just-written artifact with the same passphrase and confirmed the recovered key matched exactly,
  AND that export's `key_generation` still matches the install's current one.
- `unverified` — no escrow has ever been verified, or the verified one is stale (its
  `key_generation` no longer matches the current one).

The verification record (`escrow-verification.json`, alongside `brain.db` in the data directory) is
**non-secret**: only the artifact's sha256 digest, the install/key-generation identifiers, and a
measured UTC timestamp — never the key, the passphrase, or the artifact's own bytes. It is written
ONLY by `cortex.crypto.key_export_verify_and_record()`, called automatically at the end of every
wrapped `brain key export`, right after the pre-existing artifact + manifest write.

**Disclosed limitation** (the same class of limitation `cortex.recover.
verify_escrow_self_containment` already discloses for the closely related `--finalize`
self-containment check, not a new or weaker one): `key_generation` is allocated only by `brain key
export`/`brain key recover`, never by `brain key set` alone. A `brain key set` passphrase ROTATION
that is never followed by a fresh `brain key export` does not change `key_generation`, so a
previously-verified escrow for an OLDER passphrase can still report `verified` after such a
rotation, even though it would recover the superseded key rather than the current one. Re-export
after every `brain key set` to keep the escrow's freshness meaningful.

**Disclosed limitation 2 — the record is unauthenticated advisory data, not a security control**
(`SEC-KEYESCROW-9.13.0-P3-001`, Megumi Tier-3 remediation): `escrow-verification.json` is a plain,
unauthenticated JSON file — no signature, no HMAC, no cryptographic binding to the key material it
describes. It is trusted at the SAME level as every other plaintext metadata sidecar already living
in the data directory (`key-generation.json`, recovery manifests) — not a stronger one. Any process
with filesystem write access to the Cortex data directory can hand-write a record that
`escrow_status()` will read; that write access already implies far greater capability over the
install (corrupting `brain.db` directly, reading the keyring, etc.), so this is **not a
privilege-escalation risk** — it is a plain statement of what "verified" does and does not prove.
`escrow_status()` DOES cross-check the record's `install_id` against the current install and
reports `unverified` on a mismatch (closing the one concrete free forgery this function could
otherwise be fooled by: a record copied verbatim from a different install whose `key_generation`
string happens to coincide), but this is a correctness check, not tamper-proofing — a forger with
write access to THIS install's own data directory can write the correct `install_id` too. If you
need this record to prove more than "the data directory has not been tampered with by an untrusted
party," that assurance does not exist today; treat `escrow_status()` as the same class of advisory
signal as `brain status`'s mirror-health line, not as an integrity guarantee.

**Surfacing** (part (a)): `brain status` (`cortex.health.build_status`) carries an `escrow_status`
field always, and prints `Key escrow: WARNING — <reason>` ONLY when unverified — the same
"print only on a warning" discipline as §9's mirror-health and the index-hook advisory (a line on
every healthy run is noise). The session-start coordinator event
(`.protocol-state/script_dependencies.yaml`) runs a new `escrow-status-check` step
(`brain key escrow-status`, **`required: false`, fail-soft**) — it changes nothing about the
pre-existing `required: true` Cortex-recall step; an unverified escrow is a WARNING, never a new
blocking condition at session start.

**Acknowledgement gate** (part (b)): `brain key set` and `brain encrypt --execute` (the first-run
moment an install's key material is established — the migration that transitions a plaintext
install to encrypted for the first time) both require an explicit acknowledgement of the escrow/
recovery procedure before proceeding — before any passphrase prompt or key derivation, matching this
guide's own containment-check-before-any-prompt precedent elsewhere. On an interactive terminal
(both stdin and stdout), the procedure is printed and a typed confirmation phrase is required.
Non-interactively, `--acknowledge-escrow-procedure` is required; without it the command REFUSES
(non-zero exit) rather than hanging on a closed/piped stdin. `brain key export`/`brain key recover`
are unaffected — the gate applies only to the two operations that establish or change key material,
never to reading or restoring from an escrow.

**Deliberately NOT gated**: `cortex.crypto.resolve_key()` — the shared key-resolution path every
read-only command (`status`, `query`, `remember`, `index`, and the Cortex-mandatory,
non-interactive session-start recall step) goes through. Wiring the acknowledgement gate into that
shared path would risk newly blocking mandatory, non-interactive session-lifecycle automation on a
fresh encrypted install; the two narrow CLI entry points above (`key set`, `encrypt --execute`) are
the only places key material is ever established or changed, and gating exactly those two closes the
HIGH-rated finding without touching the shared read path at all.

**Tests**: `tests/brain/test_key_escrow_status.py` (escrow_status()/key_export_verify_and_record()
unit coverage, the CLI subcommand, `brain status` field/WARNING behavior, both acknowledgement gates
interactive and non-interactive, and the session-start coordinator step); `tests/brain/
test_brain_encrypt_cli.py` and `tests/brain/test_siem_direct_write_crypto.py` were updated to pass
`--acknowledge-escrow-procedure` in their pre-existing non-interactive `key set`/`encrypt --execute`
fixtures, deliberately, since those fixtures establish key material as test setup and are not
themselves testing the gate.


---

## 13. One service per install: the Cortex UI service lock (AMD10-102a1) and what is NOT proven on POSIX

**What changed for you.** The Cortex UI service now takes ONE exclusive operating-system lock per install
(`<data directory>/service.lock`) before it binds a port, and keeps it for as long as it runs. A second
`cortex-ui` start for the same install therefore **exits with an error that names the last recorded holder
(pid and port)** instead of silently starting on another port. `brain restore`, `brain reset` and
`brain compact` (and `brain purge-data-dir`, and a `brain recover --from-mirror` into a served directory)
**refuse while a service holds that lock**: stop the service first. There is deliberately no override flag.
The lock is released by the operating system if the service dies, including a forced kill.

**What is proven and what is not.** The lock is exercised for real on Windows (`msvcrt` byte-range lock:
exactly one winner among simultaneous starts, release on a forced kill, not inherited by a child process).
On macOS and Linux it uses `fcntl.flock` with a close-on-exec descriptor, and that branch is covered only by
a test with a stand-in `fcntl` module, which proves the branch logic and **not** the operating-system
behaviour. This project has no POSIX test runner yet (tracked as `ISS-POSIXRUNNER-9.13.0-001`), so the
following are **UNPROVEN on POSIX** and should be treated as such:

- release of the lock when the service is killed with `kill -9`;
- that a child created with a bare `fork()` (no `exec`) does not keep the lock alive after the service dies
  (close-on-exec protects only across `exec`; the service does not fork today);
- behaviour of `flock` on network file systems;
- the owner-only file mode of backup files (checked through the arguments passed to the OS, not on a POSIX
  file system).

If you run the service on macOS or Linux, do not rely on the lock alone: check that no other service
process is running before you restore, reset or compact.

**If the service says the store is "quarantined".** A restore that was interrupted (a crash or power loss
between the swap and its cleanup) leaves `restore-pending.json` in the data directory. When the service
starts it resolves the cases it can prove. If it cannot, it keeps every file as it is, serves only health and
sign-in, and refuses ordinary reads, writes, backups, resets and rebuilds until you resolve the marker by hand
and restart. Nothing is deleted or rolled back automatically in that state.

**How long a restore can hold the store when a file handle is leaked** (`SEC-RESTORESWAPSLEEP-9.13.0-P3-001`,
informational). The restore swaps the staged copy in with one `os.replace`. On Windows that replace is refused
while anything still has the live file open (a sync client, an antivirus scanner, or a database connection some
earlier operation left unclosed). The restore then retries up to five times. Before each retry it frees
unreferenced connections (a young-generation collection first, a full collection only on a later retry) and
sleeps 0.2 seconds. That happens while the restore holds the store's exclusive hold, so in this case the store
can stay unavailable for up to about one extra second (five retries, 0.2 seconds each) on top of the swap
itself. With no leaked handle the first replace succeeds and there is no sleep at all. This is deliberate: the
sleep is what gives a scanner or sync client time to let go of the file, and the retry count is bounded. A sixth
refusal is raised to the owner as a failed restore with the live store unchanged. No behaviour change is
planned; this note records the cost.

## 14. The git-ignored local config layer (a repository that moved)

Cortex names its data folder after a hash of the repository's absolute path. When a repository is moved to a new
path, the new path hashes to a different folder name, so the existing data is no longer found and the next Cortex
command would create an empty install under the new name.

To point a moved repository at its existing data folder without relying on an environment variable that only some
processes inherit, `cortex.config.load()` reads an optional file next to the tracked config:

```
.protocol-state/brain/brain.config.local.yaml
```

It contains one key:

```yaml
data_dir: "<literal absolute path of the existing data folder>"
```

Rules, all enforced when the config loads:

- **Order.** `brain.config.yaml`, then this file, then the `DZP_CORTEX_DATA_DIR` environment variable. The
  environment variable still wins; with the file absent nothing changes.
- **An install group wins over this file.** When `DZP_CORTEX_INSTALL_GROUP` is set in the environment to a
  value that is usable as a group name, the file is still read and validated (a bad file still stops the load),
  but its `data_dir` is not applied. A group names the install, and a configured `data_dir` would otherwise
  override the group and send a group-addressed run to the folder this file names. One line goes to stderr (once
  per process, naming the file, never its value) saying so. Unset the group to apply the file. A group counts only
  if it survives the same cleaning Cortex applies to group names (lower-cased, anything outside letters, digits,
  `.`, `_`, `-` turned into `-`, then trimmed; a value that cleans to nothing, such as `!!!` or `..`, is not a
  group, and the file applies as if none were set). What this does not cover, in plain words:
  - A `data_dir` in the tracked `brain.config.yaml` or in `protocol.config.yaml` still overrides a group.
  - A group declared only through the `install_group` key in a config file (no environment variable) does not
    trigger the ignore, so the file still wins there.
  - Only processes that carry the environment variable are covered. A child process started without it applies
    the file again.
  - The group's install may be empty if it was never used. Someone who relied on this file together with a group
    will now open the group's install, not the folder the file names.
- **Only `data_dir`.** Any other key is refused, so this file cannot turn encryption off or change
  `install_group` / `shared_index` (the index scope stays as the tracked config and environment set it).
- **Literal and existing.** The value must be an absolute path with no `%VAR%`, `$VAR`, leading `~`, relative or
  `..` parts, and it must already be an existing directory. A mistyped path is refused instead of silently
  creating a new store. The normal data-folder safety checks (not inside the repository, not in a synced folder,
  not a network share) still apply.
- **Fails closed.** A file that is unreadable, not valid YAML, not a mapping, larger than 4096 bytes, empty, a
  symlink or other link, or not a regular file stops the load with an error. It is never ignored, because
  ignoring it would silently create an empty install.
- **Never committed, never shipped.** The path is listed in `.gitignore` and in
  `.protocol-state/brain/.gitignore`, and the distribution manifest forbids it. It holds an absolute path that
  includes a user name, so do not copy it into another repository: a second checkout with the same file would
  share one store.

What this layer does not change: because it sets `data_dir`, the install is treated as an explicit override, so the
vanished-install tripwire, the install-ledger update and the enrolment-history check do not apply to it (the same
as for `DZP_CORTEX_DATA_DIR` or a `data_dir` in the tracked config). The install identity used for per-project
preferences and the control-mirror key is still derived from the repository path.

Status: the loader and its tests exist. Applying it to the owner's live install is a separate, owner-gated step and
has not been done or proven here.
