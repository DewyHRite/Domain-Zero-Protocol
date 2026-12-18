"""Cortex Portability-domain compute helpers.

UI-01e (v9.13.0): relocated `_export`'s (``brain export --snapshot``)
compute half from brain.py's CLI layer per the UI-01 domain extraction audit
(.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/task-UI-01-report.md
Sec3/Sec7 item 5: "Portability/Encryption"). No cortex/portability.py module
existed prior to this task. cortex/memory_export.py was considered as the
destination first (per the task brief's own hint) but rejected: it implements
a DIFFERENT artifact format entirely -- an escrow-wrapped ``.dzpc`` binary
under the ESCROW passphrase (``_do_memory_export``/``_scheduled_memory_export``
in brain.py, PLAN-CORTEX-RECOVERY-001 R1b Sec18.3) -- while ``_export`` writes
a PLAINTEXT Markdown snapshot for Toji audits and shares zero code with
memory_export.py. Folding these together would conflate two distinct
Portability sub-features; a new module is the correct home, matching how
UI-01d created cortex/release.py rather than folding Release-domain logic
into an unrelated existing module. Added to
scripts/distro/publish-manifest.yaml in the same commit-set per the Scope-1
manifest-completeness gate.

``_validate_snapshot_out`` (SEC-BRAIN-009 path confinement) is relocated
alongside ``_export``'s own compute. It is not one of the controller's 3
named handlers, but it is not a "handler" either -- a private, already
print-free path-safety helper used EXCLUSIVELY by ``_export`` (confirmed via
grep across brain.py: no other call site exists). Splitting genuinely
coupled logic across two files for no benefit would be worse than the
minor scope note this earns in dev-notes.md; UI-01d set the same precedent
when it relocated helpers used solely by its target functions
(``run_entity_*`` for ``_entity``).

Every function below performs zero print/getpass/sys.exit/argparse/
sys.argv in its own source. brain.py's `_export()` wrapper stays thin: it
resolves the output path, calls these functions in the SAME order the
original inline code did, prints the enc_enabled+plaintext_ok WARNING and
the final confirmation path -- unchanged from before this relocation.
"""
from __future__ import annotations

import json
from pathlib import Path

from .errors import PlaintextExportRefusedError, UnsafePathError


def validate_snapshot_out(repo: Path, out: Path) -> None:
    """SEC-BRAIN-009: defense-in-depth path confinement for snapshot --out.

    Relocated verbatim from brain.py's `_validate_snapshot_out` (already
    CLI-free in its own source -- direct relocation, no compute/render
    split needed). Rejects if the resolved `out` is:
      (a) outside `repo`,
      (b) one of the 3 protected project documents, or
      (c) inside a source directory (protocol/, .claude/, scripts/) or one
          of the root core *.md files.
    Raises UnsafePathError with the exact original message text; never
    prints.
    """
    repo = repo.resolve()
    out = out.resolve()

    # (a) Must stay inside repo
    try:
        out.relative_to(repo)
    except ValueError as exc:
        raise UnsafePathError(f"Snapshot export path must stay inside repo: {out}") from exc

    # (b) Protected project documents (existing guard, extended)
    protected_docs = {
        (repo / ".protocol-state" / "dev-notes.md").resolve(),
        (repo / ".protocol-state" / "security-review.md").resolve(),
        (repo / ".dzp-domain" / "domain.record.md").resolve(),
    }
    if out in protected_docs:
        raise UnsafePathError(f"Refusing to export snapshot over protected document: {out}")

    # (c) SEC-BRAIN-009: refuse to overwrite any existing file under source dirs
    # or the root core *.md files. New files in these dirs are also blocked because
    # even an accidental new name like protocol/cortex.md would pollute source tree.
    _SOURCE_PREFIXES = (
        repo / "protocol",
        repo / ".claude",
        repo / "scripts",
    )
    _ROOT_CORE_FILES = {
        (repo / name).resolve()
        for name in ("CLAUDE.md", "README.md", "VERSION.md", "CHANGELOG.md", "AI_INSTRUCTIONS.md")
    }

    for prefix in _SOURCE_PREFIXES:
        try:
            out.relative_to(prefix.resolve())
            raise UnsafePathError(
                f"Refusing to export snapshot into source directory '{prefix.name}/': {out}"
            )
        except ValueError:
            pass  # not under this prefix — fine

    if out in _ROOT_CORE_FILES:
        raise UnsafePathError(f"Refusing to export snapshot over core repo file: {out}")


def check_plaintext_export_allowed(enc_enabled: bool, plaintext_ok: bool, out: Path) -> None:
    """C2-4 (v9.9.1, RISK-ENC-006 remainder) consent-gate compute (relocated
    UI-01e): raises PlaintextExportRefusedError when `enc_enabled` is True
    and `plaintext_ok` is False -- otherwise a no-op. Pure decision, zero
    print. The enc_enabled+plaintext_ok "proceeding anyway" WARNING print
    (the *other* half of the original interleaved if/elif) stays a render
    concern in brain.py's `_export()` wrapper.
    """
    if enc_enabled and not plaintext_ok:
        raise PlaintextExportRefusedError(
            f"Refusing to write a plaintext snapshot from an encryption-enabled brain: {out}\n"
            "Pass --plaintext-ok to export anyway, or use 'brain memory-export' for an "
            "escrow-encrypted alternative that never writes plaintext memory content to disk."
        )


def build_snapshot(memories_dir: Path, out: Path) -> Path:
    """`brain export --snapshot` Markdown-generation compute (relocated
    UI-01e). Assumes the output path and the plaintext-export consent gate
    were already validated by the caller (`validate_snapshot_out` /
    `check_plaintext_export_allowed`, called first by brain.py's wrapper in
    the original order).

    Reads every `memories_dir/*.jsonl` file, re-redacts each memory's text
    via `cortex.ingest.contains_secret` (SEC-CORTEX-010: re-filter through
    the secret detector at the export boundary -- never trust the
    write-path guard alone), and writes the Markdown snapshot. Returns the
    written Path.

    Zero CLI output, interactive-prompt, process-exit, or CLI-argument-
    parsing calls in this function's own source. The caller (brain.py's
    `_export()` wrapper) renders the final confirmation output.
    """
    from .ingest import contains_secret

    lines = ["# DZP Cortex Memory Snapshot", "", "_Read-only snapshot for Toji audits._", ""]
    for file in sorted(Path(memories_dir).glob("*.jsonl")):
        for raw in file.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            record = json.loads(raw)
            mem_text = record.get("text", "")
            if contains_secret(mem_text):
                mem_text = "[REDACTED — possible secret]"
            lines.append(f"- **{record.get('type')}** `{record.get('id')}` {mem_text}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
