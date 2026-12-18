#!/usr/bin/env python3
"""FEAT-IDGOV-001 default-on bootstrap (ISS-IDGOVDEFAULT-9.13.0-001, AMD10-48).

USER directive (verbatim, 2026-09-15): "ensure FEAT-IDGOV-001 is enable by
default and user can disable if this already have their own system." USER
rulings D153 (ship in v9.13.0), D154 (enabled by default for NEW installs AND
UPGRADES of existing consumer installs, explicit opt-out preserved), D155 (a
bare `issue_governance.enabled: false` with NO `opt_out` key is treated as the
old shipped-scrub default and auto-enabled after a non-destructive backfill;
runs automatically, no confirm gate -- the trade-off that a manually-set
`enabled: false` without the new marker is indistinguishable from that old
default, and gets auto-flipped too, is accepted).

This module is the ONE shared, tested, shipped consumer-side mutator for
`protocol.config.yaml`'s `issue_governance.enabled` flag -- called from BOTH
`scripts/install-git-hooks.{sh,ps1}` (re-run home) and the fail-soft
`session-start` coordinator step (`.protocol-state/script_dependencies.yaml`),
per Panda's design §2.2 and Megumi's plan review (binding conditions 1-4).

Binding conditions (Megumi plan review,
.protocol-state/pending-appends/2026-09-15-megumi-AMD10-48-plan-review.md):

  Condition 1 (SEC-IDGOVBOOTSTRAP-9.13.0-001, P1) -- ATOMIC + BACKUP-FIRST.
  `protocol.config.yaml` is read by kill_switch, protected_documents,
  safety.boundaries, research, self_identification, and every other subsystem
  this protocol defines. An interrupted or buggy in-place write here is a
  strictly worse outcome than the gate simply staying off. `atomic_write_text`
  below writes to a temp file in the SAME directory, then `os.replace()`s it
  over the target in one syscall -- the live file is NEVER opened for writing
  directly. `backup_config` takes a timestamped, byte-verified copy BEFORE the
  first write of any bootstrap run that will actually mutate the file.

  Condition 2 (SEC-IDGOVBOOTSTRAP-9.13.0-002, P1) -- ORDERING / SAFE RETRY.
  `enabled` may flip to true ONLY after `backfill_issue_registry.run_backfill`
  returns successfully. This is a CHECKED PRECONDITION in code (the config
  write only happens in the success branch below), not merely a comment or a
  doc-ordering convention. `run_bootstrap` is idempotent: every call re-derives
  the current on-disk state from scratch (never caches a prior run's verdict),
  so an interrupted run followed by a retry converges to the SAME final state
  as an uninterrupted run, and a failure never leaves the gate live ahead of a
  successful backfill, and never leaves it disabled once a backfill genuinely
  DID succeed on the very same call (the flip happens unconditionally in the
  success branch, not behind a separate retryable flag).

  Condition 3 (session-start step, enforced at the CALL SITE in
  script_dependencies.yaml, not in this module) -- any coordinator step
  invoking this module's CLI entry point must be `required: false` (fail-soft).
  This module itself never assumes it is running fail-soft; it simply never
  raises for an ordinary "nothing to do" or "cannot safely proceed" outcome --
  see BootstrapResult.action.

  Condition 4 -- a repository with no `.git` directory yet (e.g. a payload
  extracted from a zip before `git init`) must no-op cleanly and loudly, never
  crash a session-start.

SEC-IDGOVBOOTSTRAP-9.13.0-003 (accepted residual, P3, named here per the plan
review's condition 7): automating the legacy-id backfill at bootstrap does not
CREATE a new capability -- a consumer's protected records could already
contain fabricated id-shaped literals planted by anyone with local write
access, which is already most of the way to a compromised install -- but it
DOES narrow the window during which a human would review the corpus (today's
documented manual flow interposes a `--dry-run` preview before the real,
override-gated run; this automated path does not). Disclosed, not silently
accepted: any future hardening of this residual (e.g. surfacing the backfill
summary for review before a SECOND, confirming bootstrap run) is a separate,
later decision.

D155's opt_out resolution mirrors scripts/check_issue_ids.py's own fail-safe
posture exactly (see that module's `load_issue_governance_settings` and this
module's `determine_action` docstring below) but is INTENTIONALLY duplicated
in miniature here rather than imported: this module decides whether to WRITE
a config change, while check_issue_ids.py decides whether to ENFORCE a
commit gate -- two different decisions that must independently agree on the
same three-way `enabled` / `opt_out` reading, not share a fragile constructor
call across an unrelated module boundary.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import sys
import time
from dataclasses import dataclass
from typing import Optional

_HERE = pathlib.Path(__file__).resolve().parent  # scripts/idgov/
_SCRIPTS = _HERE.parent  # scripts/
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

OVERRIDE_ENV = "DZP_ALLOW_ISSUE_ID_OVERRIDE"
DEFAULT_REGISTRY_TEMPLATE_REL = ".protocol-state/issue-registry.jsonl.template"
_MAX_CONFIG_BYTES = 1_000_000  # mirrors check_issue_ids.py's own config size guard


class BootstrapError(Exception):
    """Raised for a genuinely unexpected internal failure. Ordinary "nothing
    to do" / "cannot safely proceed" outcomes are NEVER raised -- they are
    reported via BootstrapResult.action so a fail-soft caller (session-start)
    never needs a try/except around an expected outcome."""


@dataclass(frozen=True)
class BootstrapResult:
    action: str
    registry_materialized: bool
    backfill_summary: Optional[dict]
    backup_path: Optional[pathlib.Path]
    message: str


# ---------------------------------------------------------------------------
# Condition 1: atomic write + backup
# ---------------------------------------------------------------------------


def atomic_write_text(path, text: str, encoding: str = "utf-8") -> None:
    """Write `text` to `path` via temp-file-in-the-same-directory + one
    `os.replace()` syscall. The live target is NEVER opened for direct
    writing -- a failure at any point before `os.replace()` succeeds leaves
    the original file byte-for-byte untouched."""
    path = pathlib.Path(path)
    tmp = path.with_name(f".{path.name}.bootstrap-tmp{os.getpid()}.{time.time_ns()}")
    try:
        with open(tmp, "w", encoding=encoding, newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    except Exception:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def backup_config(path, backup_root) -> pathlib.Path:
    """Timestamped, byte-verified backup of `path` under `backup_root`
    (convention: `<repo_root>/.protocol-state/backups/idgov-bootstrap-<UTC>/`,
    matching CLAUDE.md's own Backup and Rollback Requirements). Raises
    BootstrapError if the copy does not verify byte-identical -- a backup
    that cannot be trusted is worse than no backup, because it manufactures
    false confidence for the write that follows."""
    path = pathlib.Path(path)
    backup_root = pathlib.Path(backup_root)
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest_dir = backup_root / f"idgov-bootstrap-{ts}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    shutil.copy2(str(path), str(dest))
    if dest.read_bytes() != path.read_bytes():
        raise BootstrapError(
            f"backup verification failed: {dest} does not match {path} "
            "byte-for-byte -- refusing to proceed with an unverified backup"
        )
    return dest


# ---------------------------------------------------------------------------
# D155 opt_out / enabled resolution (write-decision layer)
# ---------------------------------------------------------------------------


def determine_action(block: dict) -> str:
    """Decide what a bootstrap run should DO for an already-parsed
    `issue_governance:` block (a plain dict, e.g. from `yaml.safe_load`).

    Fail-safe throughout, mirroring check_issue_ids.py's own posture:
      - `opt_out` is resolved with a STRICT identity check
        (`block.get("opt_out", False) is True`), never `bool()` coercion.
        This is the OPPOSITE fail-safe direction from `enabled` (whose
        `bool()` coercion keeps a malformed truthy value ENABLED) -- a
        malformed/non-bool `opt_out` value (a string, a number, a list) must
        never be treated as an opt-out, or a config typo would silently keep
        a consumer's install unprotected forever. Only the literal Python
        `True` (i.e. YAML `true`) counts.
      - `opt_out: true` ALWAYS wins, regardless of `enabled`'s value --
        the ONLY supported way to keep the gate off (D154).
      - Otherwise, `enabled: true` (or a missing/malformed `enabled` key,
        `bool(block.get("enabled", True))`, same coercion check_issue_ids.py
        itself uses) is a no-op -- nothing to bootstrap.
      - Otherwise (`enabled` resolves False, no active opt-out): this is
        either the old shipped-scrub default (no `opt_out` key at all) or a
        `opt_out: false` explicitly paired with `enabled: false` -- D155
        treats BOTH the same way: auto-enable after backfill. `opt_out: true`
        is the only marker that prevents this.

    Returns one of: "enable", "noop_opt_out", "noop_already_enabled".
    """
    opt_out = block.get("opt_out", False) is True
    if opt_out:
        return "noop_opt_out"
    enabled = bool(block.get("enabled", True))
    if enabled:
        return "noop_already_enabled"
    return "enable"


# ---------------------------------------------------------------------------
# Config block-scoped rewrite (reuses the same state-machine SHAPE as
# scripts/distro/dzp_publish_core.py's assert_issue_governance_enabled --
# intentionally NOT the same function: that one operates on an unshipped,
# dev-only staged distro tree; this one operates on a live consumer install
# and must carry its own atomic-write + backup guarantees, which the
# dev-only tool does not need).
# ---------------------------------------------------------------------------


def _rewrite_enabled_line(text: str, new_value: bool) -> tuple[str, bool, bool]:
    """Rewrite ONLY the `enabled:` line inside the top-level
    `issue_governance:` block. Returns (new_text, found_block, found_enabled).
    Every other line -- including `opt_out:`, comments, and every OTHER
    top-level block's own `enabled:` key -- is emitted verbatim."""
    import re as _re

    lines = text.splitlines(keepends=True)
    out = []
    in_block = False
    found_block = False
    found_enabled = False
    value_str = "true" if new_value else "false"

    for line in lines:
        stripped = line.rstrip("\n\r")
        if stripped and not stripped[0].isspace() and not stripped.lstrip().startswith("#"):
            if _re.match(r"^issue_governance\s*:", stripped):
                in_block = True
                found_block = True
            else:
                in_block = False
            out.append(line)
            continue

        if in_block and stripped.strip() and not stripped.strip().startswith("#"):
            m_enabled = _re.match(r"^(\s+enabled\s*:)\s*.*$", stripped)
            if m_enabled:
                found_enabled = True
                new_line = m_enabled.group(1) + " " + value_str + line[len(stripped):]
                out.append(new_line)
                continue

        out.append(line)

    return "".join(out), found_block, found_enabled


# ---------------------------------------------------------------------------
# Registry materialization (parity step, harmless no-op if already present)
# ---------------------------------------------------------------------------


def _materialize_registry(repo_root: pathlib.Path, registry_path: pathlib.Path,
                           template_path: Optional[pathlib.Path]) -> bool:
    if registry_path.exists():
        return False
    template_path = template_path or (repo_root / DEFAULT_REGISTRY_TEMPLATE_REL)
    if not template_path.exists():
        return False
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(template_path), str(registry_path))
    return True


# ---------------------------------------------------------------------------
# Backfill indirection -- a bare module-level name so tests can monkeypatch
# a single call site (Condition 2's interruption/retry proof) instead of
# reaching into backfill_issue_registry's internals.
# ---------------------------------------------------------------------------


def _run_backfill(registry_path, corpus_paths, **kwargs) -> dict:
    import backfill_issue_registry as _bf  # local import: scripts/ already on sys.path
    return _bf.run_backfill(registry_path, corpus_paths, **kwargs)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def run_bootstrap(repo_root, *, config_path=None, registry_template=None,
                   dry_run: bool = False) -> BootstrapResult:
    """Run the full bootstrap sequence against `repo_root`. Never raises for
    an ordinary "nothing to do" outcome -- see BootstrapResult.action. Only a
    genuinely unexpected internal error (e.g. an OS error unrelated to any of
    the anticipated failure modes) propagates as an exception."""
    repo_root = pathlib.Path(repo_root)

    # Condition 4: no-git no-op.
    if not (repo_root / ".git").exists():
        return BootstrapResult(
            "skipped_no_git", False, None, None,
            f"[idgov-bootstrap] no .git found under {repo_root} -- skipping "
            "(not a git repository yet; nothing to gate).",
        )

    cfg_path = pathlib.Path(config_path) if config_path else (repo_root / "protocol.config.yaml")
    if not cfg_path.is_file():
        return BootstrapResult(
            "skipped_unparseable", False, None, None,
            f"[idgov-bootstrap] {cfg_path} not found -- skipping.",
        )

    try:
        if cfg_path.stat().st_size > _MAX_CONFIG_BYTES:
            return BootstrapResult(
                "skipped_unparseable", False, None, None,
                f"[idgov-bootstrap] {cfg_path} exceeds the size guard -- skipping "
                "(runtime gate still defaults fail-safe to enabled).",
            )
        text = cfg_path.read_text(encoding="utf-8")
    except OSError as e:
        return BootstrapResult(
            "skipped_unparseable", False, None, None,
            f"[idgov-bootstrap] could not read {cfg_path}: {e} -- skipping.",
        )

    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return BootstrapResult(
            "skipped_unparseable", False, None, None,
            "[idgov-bootstrap] PyYAML unavailable -- skipping (runtime gate "
            "still defaults fail-safe to enabled).",
        )

    try:
        raw = yaml.safe_load(text) or {}
    except Exception as e:  # noqa: BLE001 -- any YAML error -> loud skip, never a crash
        return BootstrapResult(
            "skipped_unparseable", False, None, None,
            f"[idgov-bootstrap] could not parse {cfg_path}: {e} -- skipping "
            "(runtime gate still defaults fail-safe to enabled). Config unchanged.",
        )

    block = raw.get("issue_governance")
    if not isinstance(block, dict):
        return BootstrapResult(
            "skipped_unparseable", False, None, None,
            f"[idgov-bootstrap] no readable issue_governance block in {cfg_path} "
            "-- skipping. Config unchanged.",
        )

    action = determine_action(block)

    registry_rel = str(block.get("registry_path") or ".protocol-state/issue-registry.jsonl")
    registry_path = repo_root / registry_rel
    template_path = pathlib.Path(registry_template) if registry_template else None
    registry_materialized = _materialize_registry(repo_root, registry_path, template_path)

    if action == "noop_opt_out":
        return BootstrapResult(
            action, registry_materialized, None, None,
            "[idgov-bootstrap] issue_governance.opt_out=true -- gate stays "
            "disabled by explicit request. Config unchanged.",
        )
    if action == "noop_already_enabled":
        return BootstrapResult(
            action, registry_materialized, None, None,
            "[idgov-bootstrap] issue_governance.enabled already true -- "
            "nothing to do. Config unchanged.",
        )

    # action == "enable" from here on.
    corpus_paths = [
        str(repo_root / p) for p in (block.get("corpus_paths") or [])
        if isinstance(p, str) and p.strip()
    ]

    if dry_run:
        return BootstrapResult(
            "dry_run", registry_materialized, None, None,
            "[idgov-bootstrap] --dry-run: would backfill then enable; no writes performed.",
        )

    # Condition 1: backup BEFORE the first write this run performs.
    backup_root = repo_root / ".protocol-state" / "backups"
    try:
        backup_path = backup_config(cfg_path, backup_root)
    except BootstrapError as e:
        return BootstrapResult(
            "skipped_backup_failed", registry_materialized, None, None,
            f"[idgov-bootstrap] {e} -- refusing to proceed without a verified "
            "backup. Config unchanged.",
        )

    # Condition 2: backfill MUST succeed before enabled ever flips. Sanctioned
    # scripted use of the override (this IS the documented bootstrap/
    # migration purpose the override exists for) -- scoped to this call only,
    # restored immediately after, never left set for the rest of the process.
    prior_override = os.environ.get(OVERRIDE_ENV)
    os.environ[OVERRIDE_ENV] = "1"
    try:
        # SEC-IDGOVBOOTSTRAP-9.13.0-004 (P2, CWE-778, Megumi Tier-3
        # implementation review, 2026-09-16): allow_partial=False (matching
        # run_backfill()'s own library default) is DELIBERATE, not an
        # oversight -- an earlier revision of this call passed
        # allow_partial=True, which made scan() silently DISCARD any
        # unreadable/undecodable corpus path (its offenders list is
        # computed but never returned when allow_partial=True) with zero
        # trace anywhere: not in the returned summary dict (which has no
        # offenders/errors key in either code branch), not in
        # BootstrapResult.message, nowhere a human or Gojo's own briefing
        # pattern would ever see it. `enabled` could flip to true over a
        # backfill this code KNEW was incomplete. With allow_partial=False,
        # an unreadable/undecodable file raises CorpusScanError -- whose own
        # str() NAMES the offending path and reason -- and that exception
        # falls into the SAME `except Exception` branch immediately below
        # that already handles any other backfill problem (Condition 2's
        # existing fail-closed posture: enabled never flips ahead of a
        # backfill this code cannot vouch for as complete). The whole batch
        # fails closed; nothing is partially written (scan() raises BEFORE
        # any registry row is appended), and a retry after the offending
        # file is fixed or removed converges to "enabled" exactly like any
        # other transient bootstrap failure. See
        # tests/test_idgov_bootstrap.py::TestUnreadableCorpusFileFailsClosed.
        summary = _run_backfill(
            str(registry_path), corpus_paths,
            origin="bootstrap", allow_partial=False,
        )
    except Exception as e:  # noqa: BLE001 -- ANY backfill failure blocks the flip
        return BootstrapResult(
            "skipped_backfill_failed", registry_materialized, None, backup_path,
            f"[idgov-bootstrap] legacy-id backfill failed ({e}) -- "
            "issue_governance.enabled was NOT flipped, config is unchanged, "
            "safe to retry.",
        )
    finally:
        if prior_override is None:
            os.environ.pop(OVERRIDE_ENV, None)
        else:
            os.environ[OVERRIDE_ENV] = prior_override

    new_text, found_block, found_enabled = _rewrite_enabled_line(text, True)
    if not (found_block and found_enabled):
        return BootstrapResult(
            "skipped_unparseable", registry_materialized, summary, backup_path,
            "[idgov-bootstrap] backfill succeeded but the issue_governance."
            "enabled line could not be located to rewrite -- config NOT "
            "modified, safe to retry.",
        )

    atomic_write_text(cfg_path, new_text)
    return BootstrapResult(
        "enabled", registry_materialized, summary, backup_path,
        f"[idgov-bootstrap] issue_governance.enabled -> true after backfilling "
        f"{summary.get('new_rows', 0)} legacy id(s) across "
        f"{summary.get('occurrences', 0)} occurrence(s). Backup: {backup_path}.",
    )


# SEC-IDGOVMSGSWALLOW-9.13.0-001 (P2, CWE-778, Megumi Tier-3 re-review,
# 2026-09-16, AMD10-48): `main()` used to unconditionally `return 0`
# regardless of `BootstrapResult.action`. On the documented
# `python dzp.py event session-start` invocation, this module runs as a
# `.protocol-state/script_coordinator.py` step via
# `subprocess.run(capture_output=True)` -- the child's stdout/stderr
# (including this module's own loud `print(result.message, file=sys.stderr)`
# below) are captured into Python objects and NEVER reach the coordinator's
# own default (non-JSON) printed output, nor `project-state.json`'s
# `script_orchestration` (`_event_summary()` keeps only
# `name`/`status`/`exit_code`/`duration_seconds`). The ONLY thing this
# process controls that DOES survive both of those is its own exit code --
# `_run_step()` derives `status = "success" if proc.returncode == 0 else
# "failure"` from it directly, and that `status` word is exactly what
# `_print_result()`'s non-JSON path prints
# (`f"  {step['name']}: {step['status']} ({step['exit_code']})"`). Returning
# 0 unconditionally meant a genuine "enabled", an inert "nothing to do", and
# a fail-closed refusal (SEC-IDGOVBOOTSTRAP-9.13.0-004's own target) all
# printed the IDENTICAL `idgov-bootstrap-check: success (0)` line -- a direct
# instance of CLAUDE.md's own standing rule ("silent success and verified
# success must never look identical").
#
# Fix: return a distinct nonzero code for a genuine PROBLEM outcome --
# `_PROBLEM_ACTIONS` below -- and 0 for every outcome where nothing needed
# fixing or the user explicitly chose the state. This is a ONE-FILE change:
# `.protocol-state/script_dependencies.yaml`'s `idgov-bootstrap-check` step
# stays `required: false` (Condition 3) on `session-start`'s `fail_soft: true`
# event, and `run_event()`'s own step loop decides
# `step_fail_closed`/`step_required` from the STEP's YAML flags and the
# EVENT's fail_soft/strict setting -- NEVER from the step's exit code (traced
# in `.protocol-state/script_coordinator.py` before choosing this fix, per
# the coordinator's own binding direction not to touch that shared file). A
# nonzero exit here therefore changes only THIS step's own recorded
# status/exit_code (plus the coordinator's existing "optional step failed
# under fail-soft event" warning) -- it can never block or fail an ordinary
# `/session start`. The `install-git-hooks.{sh,ps1}` re-run path already
# checks this process's real exit status (`||` / `$LASTEXITCODE -ne 0`); its
# warning branches were dead only because this always returned 0 -- they
# become live automatically, with no script changes needed.
#
# Judgment call (disclosed, not silently decided): `skipped_no_git` is
# excluded from the problem set even though it is not an `enabled`/`noop_*`
# action. Condition 4 explicitly frames it as an expected, self-resolving,
# benign state (a payload extracted before `git init`), not a bootstrap that
# tried and could not proceed -- fitting that spirit was judged more
# important than the literal "anything other than enabled/noop_*" phrasing.
# `dry_run` stays 0 too (an explicit, informational preview; the coordinator
# itself never passes `--dry-run`).
_PROBLEM_ACTIONS = frozenset({
    "skipped_backfill_failed",   # SEC-IDGOVBOOTSTRAP-9.13.0-004's own target
    "skipped_backup_failed",     # Condition 1 backup could not be verified
    "skipped_unparseable",       # config missing/oversized/unreadable/malformed
})
_PROBLEM_EXIT_CODE = 2


def main(argv=None) -> int:
    import argparse

    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        description="FEAT-IDGOV-001 default-on bootstrap: backfill then enable "
        "issue_governance.enabled for THIS repo, unless opted out.",
    )
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    result = run_bootstrap(pathlib.Path(args.repo_root), dry_run=args.dry_run)
    print(result.message, file=sys.stderr)
    # See _PROBLEM_ACTIONS above: distinguishable, still non-fail-closed exit
    # code -- the calling coordinator step stays required: false regardless
    # of what this returns.
    if result.action in _PROBLEM_ACTIONS:
        return _PROBLEM_EXIT_CODE
    return 0


if __name__ == "__main__":
    sys.exit(main())
