<!-- [CORE FILE] - Domain Zero Protocol v9.13.1 -->
# DZP Protected-Record Rotation — Complete Guide

**Version**: 1.0.0
**Last Updated**: 2026-09-01
**Status**: Production-Ready
**Audience**: DZP operators and resident agents
**Feature ID**: `FEAT-RECORDROTATION-9.13.0-001` (train Amendment 9)

DZP's three protected records (`dev-notes.md`, `security-review.md`, `domain.record.md`) grow
without bound under the append-only rule (`CLAUDE.md` § Protected-Document Append-Only
Enforcement). **Rotation** archives the current content, verifies the archive's integrity,
resets the live file to a fresh header, and extends a per-record hash chain proving the archive
history has not been tampered with — all without ever committing or pushing on its own.

> **One-line mental model:** rotation is a hardened, chain-verified "cut here" for a record that
> has grown too large — never a deletion, and never a silent one.

---

## 1. Core principles (non-negotiable)

1. **Never commits or pushes.** `scripts/dzp-rotate.py rotate` stages its changes and stops (REQ-12); `genesis`
   writes its outputs but does not stage them (see "Genesis staging" below). The actual `git commit` is
   a separate, USER-gated step.
2. **`check`/`status`/`verify` are provably read-only** (REQ-13) — they never touch mtimes or file
   contents, only read.
3. **Output never contains record body text** (REQ-14) — safe to paste anywhere.
4. **Archive integrity is verified, not assumed.** Every rotation computes and checks a SHA-256 of
   the archived copy against the live file before proceeding.
5. **Every rotation extends a hash chain.** Each record has its own chain (dev-notes,
   security-review, domain-record); a chain link records the previous link's hash, the archive's
   SHA-256, and the rotation timestamp — tamper-evident, not merely logged.
6. **`domain.record.md` can be private or in Git. Your project decides.** Nothing ignores it for you. If it is not in
   Git, its chain is proven only by the files on disk. If it is in Git, its chain, archives and text are checked at
   commit like the other two records (v9.13.1). `verify` says which of the two applies. See
   [Private or in Git](#private-or-in-git).
7. **Convention, not a hard block: Gojo/USER-invoked.** `scripts/dzp-rotate.py` prints a reminder
   to stderr on every invocation that agents should not rotate on their own initiative.

### Private or in Git

The domain record holds planning notes. The release contains a starter copy and does **not** ignore it, so the first
`git add -A` puts it in Git. Decide before you write anything private in it.

Check what Git does with it now:

```bash
git ls-files -- .dzp-domain                                             # prints the files that are already in Git
git check-ignore -v .dzp-domain/domain.record.md .dzp-domain/archive/x  # prints the ignore rule for each path, if any
```

**Keep it private.** This works only while the record and its archives have never been committed. Add these two lines to
`.gitignore`, and leave `tracked: false` for `domain-record` under `record_rotation.records` in `protocol.config.yaml`
(the default):

```gitignore
.dzp-domain/domain.record.md
.dzp-domain/archive/
```

If you already ran `git add` but have not committed, take the record out again with
`git rm --cached -f .dzp-domain/domain.record.md`. The file stays on your disk: `--cached` changes only what Git will commit,
and `-f` is needed if you edited the record after adding it.

If the record is **already committed**, don't remove it. The commit guard refuses that, because the history is
append-only, and older commits would still show the text. Keep it in Git, and ask the project owner before you try
anything else.

A private record has one more limit. Rotating it, or running `genesis` for it, commits a hash of its history. Every other
checkout of the project then needs the same `.dzp-domain/` files, or its commits are refused with `anchor_regression`.
So before you rotate a private record, check that you use one checkout only, or that you have a secure way to copy
`.dzp-domain/` to the others. If you have neither, don't rotate it yet. Keep a backup: Git has no copy.

**Keep it in Git.** Commit the record and set `tracked: true` for `domain-record`. The archives and
`.dzp-domain/archive/chain.jsonl` must be in Git too, and no ignore rule may cover them.

Rotation compares the setting with what Git really does and refuses if they differ. It also refuses if the record is
private but its archives are in Git.

---

## 2. Architecture

Three layers, one file (`.protocol-state/rotation.py`):

| Layer | Responsibility |
|---|---|
| **Verifier** (`# --- verifier`) | Pure, bytes-in → verdict-out chain/marker validation. No I/O. |
| **Advisory** (`# --- advisory`) | Byte-count vs. threshold (threshold derived from Cortex's `max_file_bytes`, `protocol.config.yaml::record_rotation`). |
| **Engine** (`# --- engine`) | Atomic rotate / genesis / on-disk verify. `rotate` stages; `genesis` does not; neither commits. |

`scripts/dzp-rotate.py` is the CLI over this module — the same shared verifier used by
`scripts/check_protected_append_only.py` (the pre-commit append-only guard) for rotation-marker
awareness. This is a deliberate single-source-of-truth design (spec REQ-1): the guard, the
validator, the CLI, and the engine's own self-check all import the same module — nothing
reimplements the chain logic.

**Governing spec**: `docs/superpowers/specs/2026-08-26-protected-record-rotation-chain-design.md`

---

## 3. Commands

```powershell
python scripts/dzp-rotate.py check [--json]
python scripts/dzp-rotate.py status
python scripts/dzp-rotate.py verify [--json]
python scripts/dzp-rotate.py rotate <dev-notes|security-review|domain-record> [--reason "<text>"]
python scripts/dzp-rotate.py rotate --all
python scripts/dzp-rotate.py rotate <record> --force --confirm-irreversible
python scripts/dzp-rotate.py genesis [--accept-disk-hash]
```

`--repo <path>` (default: cwd) is an option of the command itself, so it goes BEFORE the subcommand, for example `python scripts/dzp-rotate.py --repo /path/to/repo status`. After the subcommand it is rejected as an argument error. See `protocol/skills/dzp-rotate.md` for
the full subcommand reference table and exit-code contract.

### Typical flow

```powershell
# 1. Check what's due (advisory only, exit 1 if anything is due)
python scripts/dzp-rotate.py check --json

# 2. Rotate the due record(s)
python scripts/dzp-rotate.py rotate dev-notes --reason "threshold"

# 3. Review what was staged
git diff --cached --stat

# 4. Commit (USER-gated — dzp-rotate never does this for you)
git commit -m "chore: rotate dev-notes.md (dzp-rotate)"
```

### Genesis staging

`genesis` back-fills chain links for existing archives and updates `.protocol-state/rotation-anchors.json`,
but it does not stage anything. Stage the outputs yourself before reviewing and committing:

```bash
python scripts/dzp-rotate.py genesis
git status --short -uall -- .protocol-state .dzp-domain/archive
```

`no-op` only means that this run added no links. An earlier run may have left changes you haven't staged, so check the list
even then. If it shows none of these, there is nothing to stage. Otherwise stage each path from that list that belongs to a
record with new links:

- `.protocol-state/rotation-anchors.json`, always, even when only a private domain record changed. It holds a hash, not the
  text.
- the record's `chain.jsonl`.
- its archives. `genesis` renames some older ones, so the list then shows the old name as deleted (` D`) and the new name as
  untracked (`??`). Stage **both** names, or other checkouts keep the old file and fail the check.
- `.rotation-metadata.json`, if it is listed as changed.

```bash
git add -- .protocol-state/rotation-anchors.json <each path from the list>
git status --short -uall -- .protocol-state .dzp-domain/archive     # nothing of that record may be left unstaged
```

Leave out `.lock` files and anything you don't recognise. A private domain record's archives are ignored and don't appear.

`genesis` handles one record at a time: if it refuses a later record, the links it already listed for earlier records were
written. It does not fire the `post-rotation` event; run `python dzp.py event post-rotation` yourself if you want Cortex to
re-index.

---

## 4. Migration from the legacy scripts (A9.14)

`scripts/file-rotate.py` and `scripts/domain-record-rotate.py` are now **non-executing shims**.
Called with any arguments (including none), each prints a pointer to `scripts/dzp-rotate.py` to
stderr and exits `2`. Neither script can perform a rotation or write `.rotation-metadata.json`
under any circumstance any more.

**Why this matters — closing `SEC-RECORDROTATION-9.13.0-020`**: both legacy scripts independently
wrote their own `.rotation-metadata.json` sidecar file directly, entirely outside the hardened
rotation engine. `.protocol-state/rotation.py`'s engine hardens that same class of sidecar file
against CWE-59 symlink redirection; while the legacy scripts remained executable, they were an
unhardened path to a file the engine now guards. Converting them to shims closes that path
entirely — not merely superseding them with a preferred alternative.

| Old invocation | New invocation |
|---|---|
| `python scripts/file-rotate.py --file dev-notes --check` | `python scripts/dzp-rotate.py check` |
| `python scripts/file-rotate.py --file dev-notes --rotate` | `python scripts/dzp-rotate.py rotate dev-notes` |
| `python scripts/file-rotate.py --file security-review --rotate` | `python scripts/dzp-rotate.py rotate security-review` |
| `python scripts/domain-record-rotate.py --check` | `python scripts/dzp-rotate.py check` |
| `python scripts/domain-record-rotate.py --rotate` | `python scripts/dzp-rotate.py rotate domain-record` |

---

## 5. Recovery

`verify` reports any chain problem it finds (missing archive, hash mismatch, marker/chain
disagreement) without attempting to fix it — recovery is always a deliberate, reviewed action,
never an automatic one.

| Symptom | Cause / Fix |
|---|---|
| `verify` reports `archive_missing` | The archive file referenced by a chain link no longer exists on disk. Restore it from a backup (`.protocol-state/backups/`) or from git history if the archive directory is git-tracked, then re-run `verify`. |
| `verify` reports a hash mismatch | The archive file's content no longer matches the SHA-256 recorded in the chain link — investigate before trusting the archive; do not silently re-hash and move on. |
| `rotate` exits `2` mid-operation | The failure message includes the on-disk archive path and its SHA-256 — the archive itself is still intact. If it says the live file was not replaced, for example because a sync tool held it, run the same command again: it finishes that rotation. |
| `rotate` says the chain has changes that are not committed | One commit can hold only one new link. Nothing was changed. Commit the archive folder and `.protocol-state/rotation-anchors.json`, then rotate. |
| `rotate` or `genesis` says git will not stage a file | An ignore rule covers the archive, the chain or `.protocol-state/rotation-anchors.json`, or the project is not a git repository. Nothing was changed for that record. Add an exception in `.gitignore` (un-ignore the parent folder first), or run `git init` and commit, then run the command again. A private `domain.record.md` and its archive stay ignored on purpose; only the anchor file must not be. |
| `rotate` says config declares `tracked=…` but git says otherwise | The `tracked` setting and Git disagree. Nothing was changed. See [Private or in Git](#private-or-in-git). |
| `rotate` says a record is not in git, but its archive history is | Part of the history is in Git and part is not. Nothing was changed. Add the record to Git and set `tracked: true`, then run it again. |
| `verify` or the commit check reports `orphan_archive` | A rotation stopped before it recorded its archive, or the archive is older than the chain. Nothing is lost. If it is that record's only problem, run `python scripts/dzp-rotate.py genesis`, commit what it changed, then rotate. If the record has other problems too, such as `anchor_regression`, its `chain.jsonl` may have lost lines: restore that file from your last commit or backup first, and don't run `genesis`. |
| `verify` or the commit check reports `unfinished_rotation` | Usually a rotation stopped before it replaced the live file. Commit any new entries, then run `rotate` again. If that rotation had finished, a sync tool or backup put an older copy back: look for the newer entries before you rotate. |
| `rotate` says to run `genesis` first | There are archives from before the chain existed. Nothing was changed. Run `python scripts/dzp-rotate.py genesis`, commit its outputs, then rotate. |
| A lock file, an old archive or `chain.jsonl` "is a hard link to another file" | Two names point at one file, so writing the lock would write into the other file. Nothing was changed. Delete a linked lock file; replace a linked archive or `chain.jsonl` with a separate copy of itself. |
| `genesis` says an archive is a link | It accepts only the archive file itself. Replace the link with the file it points to. |
| A record has no chain yet | Run `genesis` once (see §3) to initialize its chain from the record's current on-disk state. |

---

## 6. Related

- CLI/skill contract: `protocol/skills/dzp-rotate.md`
- Slash command: `.claude/commands/dzp-rotate.md`
- Governing spec: `docs/superpowers/specs/2026-08-26-protected-record-rotation-chain-design.md`
- Protected-document rules: root `CLAUDE.md` § Protected-Document Append-Only Enforcement
  (`FEAT-GUARD-001`)
- Cortex `post-rotation` lifecycle event: `docs/guides/DZP_CORTEX.md` § 9 Session integration
