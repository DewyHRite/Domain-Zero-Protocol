#!/usr/bin/env python3
"""/dzp-rotate CLI -- FEAT-RECORDROTATION-9.13.0-001 (spec s6).

check | rotate <record>|--all | verify | status | genesis
Stages rotation files; NEVER commits or pushes (REQ-12). Intended to be
Gojo/USER-invoked (REQ-15, convention banner).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_STATE = Path(__file__).resolve().parent.parent / ".protocol-state"
if str(_STATE) not in sys.path:
    sys.path.insert(0, str(_STATE))
try:
    import rotation as rot  # noqa: E402
except ModuleNotFoundError as exc:
    if exc.name != "rotation":
        raise
    rot = None  # main() says what to do

BANNER = "[dzp-rotate] convention: this command is intended to be Gojo/USER-invoked; agents never rotate on their own initiative."


def _cmd_check(root: Path, args) -> int:
    cfg = rot.load_rotation_config(root)
    statuses = rot.advisory(root, cfg)
    if args.json:
        print(json.dumps(rot.advisory_json(statuses, cfg.warnings), indent=2))
    else:
        for line in rot.advisory_lines(statuses):
            print(line)
        for w in cfg.warnings:
            print(f"[warn] {w}", file=sys.stderr)
    return 1 if any(s.due for s in statuses) else 0


def _cmd_rotate(root: Path, args) -> int:
    keys = list(rot.load_rotation_config(root).records) if args.all else [args.record]
    rc = 0
    for key in keys:
        try:
            res = rot.rotate(root, key, reason=args.reason, force=args.force,
                             confirm_irreversible=args.confirm_irreversible,
                             fire_post_rotation=not args.no_post_rotation)
        except rot.RotationRefused as exc:
            print(f"[dzp-rotate] REFUSED {key}: {exc}", file=sys.stderr)
            # Station-3 F-8: under --all this is a routine per-record skip (not
            # every configured record is due at once) and must not fail the
            # batch; for a single explicitly-named record the refusal IS the
            # answer to what the user asked for, so it is surfaced as rc=1.
            # Any other refusal is not a routine skip: the batch goes on, but
            # must not report success.
            if not args.all:
                rc = max(rc, 1)
            elif not isinstance(exc, rot.RotationNotDue):
                rc = 2
            continue
        except rot.RotationFailed as exc:
            print("=" * 66, file=sys.stderr)
            print(f"[dzp-rotate] FAILED {key}: {exc}", file=sys.stderr)
            if exc.archive_path is not None:
                print(f"  archive on disk: {exc.archive_path}\n  sha256: {exc.archive_sha256}", file=sys.stderr)
            print("=" * 66, file=sys.stderr)
            return 2
        print(f"ROTATED {res.key}: chain link {res.seq}\n  archive: {res.archive_rel}\n  sha256:  {res.archive_sha256}")
        print(f"  staged: {', '.join(res.staged) if res.staged else '(untracked record -- nothing to stage)'}")
        print(f"  post-rotation event rc: {res.post_rotation_rc if res.post_rotation_rc is not None else 'not fired'}")
        print("  next: review `git diff --cached --stat`, then commit (USER-gated) -- the guard prints ROTATION ACCEPTED.")
    return rc


def _cmd_verify(root: Path, args) -> int:
    problems = rot.verify_on_disk(root)
    if args.json:
        print(json.dumps([p.__dict__ for p in problems], indent=2))
    else:
        for p in problems:
            print(f"[chain] {p.key}: {p.kind}: {p.detail}{rot.chain_advice(p, problems)}")
        domain_note = rot.domain_chain_note(root)
        print(f"[chain] OK -- all three chains verified on disk ({domain_note})" if not problems
              else f"[chain] {len(problems)} problem(s)")
    return 1 if problems else 0


def _cmd_status(root: Path, args) -> int:
    for key in rot.load_rotation_config(root).records:
        try:
            _, links = rot.read_chain(root, key)
            tail = links[-1] if links else None
            print(f"{key}: {len(links)} link(s); last rotation: {tail.rotated_at_utc if tail else 'never'}")
        except (rot.ChainError, rot.RotationRefused) as exc:
            print(f"{key}: chain unreadable: {exc}")
    for line in rot.advisory_lines(rot.advisory(root)):
        print("  " + line)
    return 0


def _cmd_genesis(root: Path, args) -> int:
    for key in rot.load_rotation_config(root).records:
        try:
            written = rot.genesis(root, key, accept_disk_hash=args.accept_disk_hash)
        except rot.RotationRefused as exc:
            print(f"[dzp-rotate] genesis REFUSED for {key}: {exc}", file=sys.stderr)
            print("  Links listed above for other records were written.", file=sys.stderr)
            return 2
        except rot.RotationFailed as exc:
            print(f"[dzp-rotate] genesis FAILED for {key}: {exc}", file=sys.stderr)
            print("  Links listed above for other records were written.", file=sys.stderr)
            return 2
        print(f"{key}: {len(written)} genesis link(s) written" if written else f"{key}: no-op")
    return 0


def main(argv=None) -> int:
    if not hasattr(rot, "domain_chain_note") or not hasattr(rot, "chain_advice"):
        print("[dzp-rotate] .protocol-state/rotation.py is missing or from another release than scripts/. Nothing was changed. "
              "Copy the release's files in .protocol-state/ again (docs/installation/IMPLEMENTATION_GUIDE.md, upgrade Step 2)",
              file=sys.stderr)
        return 2
    p = argparse.ArgumentParser(prog="dzp-rotate", description=__doc__)
    p.add_argument("--repo", default=".", help="repo root (default: cwd)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("--json", action="store_true")
    r = sub.add_parser("rotate")
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("record", nargs="?", choices=list(rot.ARCHIVE_DIRS))
    g.add_argument("--all", action="store_true")
    r.add_argument("--reason", default="threshold")
    r.add_argument("--force", action="store_true", help="rotate even if not due (irreversible; needs --confirm-irreversible)")
    r.add_argument("--confirm-irreversible", action="store_true")
    r.add_argument("--no-post-rotation", action="store_true", help="do not fire the Cortex post-rotation event")
    v = sub.add_parser("verify"); v.add_argument("--json", action="store_true")
    sub.add_parser("status")
    ge = sub.add_parser("genesis"); ge.add_argument("--accept-disk-hash", action="store_true")
    args = p.parse_args(argv)
    # Defensive, this-file-only: advisory_lines() (rotation.py, A9.3) emits an
    # em dash ("—") in human-readable output. On a console/pipe whose
    # encoding is not UTF-8 (observed: Windows cp1252, where the em dash is
    # byte 0x97), that can either mis-encode on write or fail to decode for a
    # downstream reader capturing with `encoding="utf-8"` -- surfaced during
    # this task's own GREEN run as background-thread UnicodeDecodeError
    # warnings from `status`/`verify` output. Reconfiguring only this
    # process's own stdout/stderr streams (no change to rotation.py) removes
    # the platform dependency; `errors="replace"` keeps output non-fatal if a
    # future string carries something even UTF-8 cannot see leaving here.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    print(BANNER, file=sys.stderr)
    root = Path(args.repo).resolve()
    return {"check": _cmd_check, "rotate": _cmd_rotate, "verify": _cmd_verify,
            "status": _cmd_status, "genesis": _cmd_genesis}[args.cmd](root, args)


if __name__ == "__main__":
    sys.exit(main())
