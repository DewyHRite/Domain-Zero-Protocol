<!-- [CORE FILE] - Domain Zero Protocol v9.13.0 -->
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
6. **`domain.record.md` is untracked/gitignored.** Its chain is disk-only proof (no git backing) —
   `verify` reports this explicitly rather than silently treating it the same as the two
   git-tracked records.
7. **Convention, not a hard block: Gojo/USER-invoked.** `scripts/dzp-rotate.py` prints a reminder
   to stderr on every invocation that agents should not rotate on their own initiative.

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

```powershell
python scripts/dzp-rotate.py genesis
git add .protocol-state/archive .protocol-state/rotation-anchors.json
git diff --cached --stat
```

`domain-record` is gitignored, so its genesis output has nothing to stage. `genesis` does not fire the
`post-rotation` event; run `python dzp.py event post-rotation` yourself if you want Cortex to re-index.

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
| `rotate` exits `2` mid-operation | The failure message includes the on-disk archive path and its SHA-256 — the archive itself is still intact even though the rotation did not complete; use that information to recover manually. |
| A record has no chain yet | Run `genesis` once (see §3) to initialize its chain from the record's current on-disk state. |

---

## 6. Related

- CLI/skill contract: `protocol/skills/dzp-rotate.md`
- Slash command: `.claude/commands/dzp-rotate.md`
- Governing spec: `docs/superpowers/specs/2026-08-26-protected-record-rotation-chain-design.md`
- Protected-document rules: root `CLAUDE.md` § Protected-Document Append-Only Enforcement
  (`FEAT-GUARD-001`)
- Cortex `post-rotation` lifecycle event: `docs/guides/DZP_CORTEX.md` § 9 Session integration
