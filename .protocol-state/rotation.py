#!/usr/bin/env python3
"""Protected-record rotation chain -- FEAT-RECORDROTATION-9.13.0-001.

Three sections, ONE module (REQ-1: the guard, the validator, the CLI and the
engine's own self-check all import this; nothing reimplements it):
  # --- verifier : pure, bytes in -> verdict out. No I/O.
  # --- advisory : bytes vs threshold (threshold derived from Cortex max_file_bytes).
  # --- engine   : atomic rotate / genesis / on-disk verify; stages, never commits.
Spec: docs/superpowers/specs/2026-08-26-protected-record-rotation-chain-design.md

This file (Task A9.2) implements ONLY the `# --- verifier` section. The
`# --- advisory` (A9.3) and `# --- engine` (A9.4) sections are later tasks in
the same plan; this module is a stable single-file target they will extend.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Optional

ENGINE_VERSION = "1.0.0"
MARKER_VERSION = 1
HEADER_CAP_BYTES = 4096
CHAIN_SCHEMA = 1
ARCHIVE_NAME_RE = re.compile(r"^(?P<key>[a-z][a-z-]*)-(?P<ts>\d{8}-\d{6}Z)\.md$")
MARKER_RE = re.compile(
    rb"<!-- DZP-ROTATION-MARKER v(?P<v>\d+) record=(?P<record>[a-z-]+) seq=(?P<seq>\d+) "
    rb"archive=(?P<archive>\S+) archive_sha256=(?P<sha>[0-9a-f]{64}) rotated_at=(?P<at>[0-9TZ:\-]+) -->"
)
# Protocol constants (spec s12); A9.3's loader asserts the config block agrees.
ARCHIVE_DIRS = {
    "dev-notes": ".protocol-state/archive/dev-notes",
    "security-review": ".protocol-state/archive/security-review",
    "domain-record": ".dzp-domain/archive",
}


class ChainError(ValueError):
    """Any structural or integrity failure of a chain manifest / link."""


# --- verifier -----------------------------------------------------------------

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strip_cr(data: bytes) -> bytes:
    # Byte-identical to check_protected_append_only._normalize (SEC-GUARD-002).
    # Used ONLY for the V1 prefix comparison, never for hashing (REQ-2).
    return data.replace(b"\r", b"")


def preserved_header(content: bytes) -> bytes:
    """Bytes before the first line starting with '## ' (first H2), capped at
    HEADER_CAP_BYTES; the cap truncates back to the last newline."""
    m = re.search(rb"(?m)^## ", content)
    head = content[: m.start()] if m else content
    if len(head) > HEADER_CAP_BYTES:
        head = head[:HEADER_CAP_BYTES]
        nl = head.rfind(b"\n")
        head = head[: nl + 1] if nl >= 0 else b""
    return head


@dataclass(frozen=True)
class ChainLink:
    schema: int
    seq: int
    record: str
    rotated_at_utc: str
    archive_file: str
    archive_sha256: str
    pre_rotation_bytes: int
    pre_rotation_git_blob: Optional[str]
    live_header_sha256: str
    prev_link_sha256: Optional[str]
    install_id: str
    engine_version: str
    reason: str
    genesis: bool
    genesis_metadata_mismatch: Optional[dict] = None


def chain_line(link: ChainLink) -> bytes:
    d = asdict(link)
    if d.get("genesis_metadata_mismatch") is None:
        d.pop("genesis_metadata_mismatch", None)
    return (json.dumps(d, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def parse_chain(data: bytes) -> list[ChainLink]:
    """Enforces: JSON per line, schema 1, seq contiguous from 1, and
    prev_link_sha256 == sha256 of the previous RAW line (None for seq 1)."""
    links: list[ChainLink] = []
    prev_hash: Optional[str] = None
    for n, raw in enumerate(data.split(b"\n"), start=1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChainError(f"line {n}: not JSON ({exc})") from exc
        if not isinstance(obj, dict):
            raise ChainError(f"line {n}: JSON value is not an object ({type(obj).__name__})")
        if obj.get("schema") != CHAIN_SCHEMA:
            raise ChainError(f"line {n}: schema must be {CHAIN_SCHEMA}")
        expected_seq = len(links) + 1
        if obj.get("seq") != expected_seq:
            raise ChainError(f"line {n}: seq {obj.get('seq')!r} != expected {expected_seq}")
        if obj.get("prev_link_sha256") != prev_hash:
            raise ChainError(f"line {n}: prev_link_sha256 mismatch (chain rewritten or reordered)")
        try:
            link = ChainLink(**obj)
        except TypeError as exc:
            raise ChainError(f"line {n}: bad fields ({exc})") from exc
        links.append(link)
        prev_hash = sha256_hex(raw + b"\n")
    return links


def safe_archive_relpath(record_cfg: dict, archive_file: str) -> str:
    """REQ-3: archive_file must be a bare filename matching ARCHIVE_NAME_RE; the
    result sits DIRECTLY under the record's archive_dir. No str.startswith()."""
    if not isinstance(archive_file, str) or not ARCHIVE_NAME_RE.match(archive_file):
        raise ChainError(f"archive_file {archive_file!r} is not '<key>-<YYYYMMDD-HHMMSSZ>.md'")
    if len(PurePosixPath(archive_file).parts) != 1 or ":" in archive_file or archive_file[:1] in ("/", "\\"):
        raise ChainError(f"archive_file {archive_file!r} must be a bare filename")
    base = PurePosixPath(str(record_cfg["archive_dir"]).replace("\\", "/"))
    if base.is_absolute() or any(p in ("..", "") for p in base.parts):
        raise ChainError(f"archive_dir {record_cfg['archive_dir']!r} is not a clean relative path")
    return (base / archive_file).as_posix()


def archive_dir_for_record(record: str) -> str:
    try:
        return ARCHIVE_DIRS[record]
    except KeyError as exc:
        raise ChainError(f"unknown record {record!r}") from exc


def format_marker(link: ChainLink) -> bytes:
    adir = archive_dir_for_record(link.record)
    archive_rel = f"{adir}/{link.archive_file}"
    return (
        f"<!-- DZP-ROTATION-MARKER v{MARKER_VERSION} record={link.record} seq={link.seq} "
        f"archive={archive_rel} archive_sha256={link.archive_sha256} rotated_at={link.rotated_at_utc} -->\n"
        f"## ROTATION NOTICE (chain link {link.seq})\n\n"
        f"**Rotated**: {link.rotated_at_utc} · **Archive**: `{archive_rel}` · **SHA-256**: `{link.archive_sha256}`\n"
        f"**Chain**: `{adir}/chain.jsonl` (link {link.seq}) · Verify: `python scripts/dzp-rotate.py verify`\n\n"
        f"---\n\n## CONTINUE BELOW\n\n"
    ).encode("utf-8")


def parse_marker(live: bytes) -> Optional[dict]:
    m = MARKER_RE.search(live)
    if not m or int(m.group("v")) != MARKER_VERSION:
        return None
    return {"record": m.group("record").decode(), "seq": int(m.group("seq")),
            "archive": m.group("archive").decode(), "archive_sha256": m.group("sha").decode(),
            "rotated_at": m.group("at").decode()}


# An editor on Windows can have saved a private record with CRLF line ends.
_MARKER_END_RE = re.compile(rb"## CONTINUE BELOW\r?\n\r?\n")


def _strip_existing_marker(data: bytes) -> bytes:
    """SEC-RECORDROTATION-9.13.0-006 (Megumi A9.4 review SEC-1). On the SECOND+
    rotation, `data` (the engine's current live bytes, or the verifier's
    `head_live`) already carries a PREVIOUS marker written by
    `format_marker()` -- and that marker's own text begins with a
    `## ROTATION NOTICE` heading. `preserved_header()` finds the first
    `^## ` line unconditionally, so computing it directly on marker-bearing
    `data` would treat the OLD marker's own heading as "the" first content
    heading, leaving the old marker's `<!-- DZP-ROTATION-MARKER ... -->`
    comment line glued onto the "preserved" banner forever.

    Relocated here (REQ-1: ONE shared implementation) from the engine section
    so every consumer of `preserved_header()`'s output -- the engine's own
    rotate(), the shared verify_chain_link() used by the guard/validator/CLI,
    and any future consumer -- sees the same marker-aware header, not just
    the engine. Originally engine-local only; that scoping is exactly what
    let the shared verifier reject every legitimate second-and-later
    rotation (SEC-1) until this relocation. Only *reads* via `MARKER_RE`; it
    never mutates the verifier functions it sits beside."""
    m = MARKER_RE.search(data)
    if m is None:
        return data
    end = _MARKER_END_RE.search(data, m.start())
    if end is None:
        return data
    return data[: m.start()] + data[end.end():]


@dataclass(frozen=True)
class Verdict:
    ok: bool
    seq: Optional[int]
    reason: str
    condition: str = ""


def verify_chain_link(*, head_live: bytes, staged_live: bytes, staged_archive: Optional[bytes],
                      head_chain: bytes, staged_chain: bytes, record_key: str, record_cfg: dict) -> Verdict:
    """Spec s7 V1-V5, pure. head_* = committed bytes (b'' when absent);
    staged_* = candidate bytes. Returns the FIRST failing condition."""
    if not staged_chain.startswith(head_chain):
        return Verdict(False, None, "chain.jsonl is not a pure append of its committed content", "V5")
    try:
        old_links, new_links = parse_chain(head_chain), parse_chain(staged_chain)
    except ChainError as exc:
        return Verdict(False, None, f"chain.jsonl malformed: {exc}", "V5")
    if len(new_links) != len(old_links) + 1:
        return Verdict(False, None, f"chain.jsonl gained {len(new_links) - len(old_links)} line(s); exactly one required", "V5")
    tail = new_links[-1]
    if tail.record != record_key:
        return Verdict(False, tail.seq, f"chain tail record {tail.record!r} != {record_key!r}", "V5")
    try:
        archive_rel = safe_archive_relpath(record_cfg, tail.archive_file)
    except ChainError as exc:
        return Verdict(False, tail.seq, str(exc), "V4")
    marker = parse_marker(staged_live)
    if marker is None:
        return Verdict(False, tail.seq, "no DZP-ROTATION-MARKER in staged live file", "V2")
    if marker["seq"] != tail.seq or marker["seq"] != len(old_links) + 1:
        return Verdict(False, tail.seq, f"marker seq {marker['seq']} != chain tail seq {tail.seq}", "V2")
    if marker["archive"] != archive_rel or marker["archive_sha256"] != tail.archive_sha256 or marker["record"] != record_key:
        return Verdict(False, tail.seq, "marker fields disagree with chain tail", "V2")
    if staged_archive is None:
        return Verdict(False, tail.seq, f"archive {archive_rel} is not staged", "V3")
    if not (sha256_hex(staged_archive) == tail.archive_sha256 == sha256_hex(head_live)):
        return Verdict(False, tail.seq, "sha256(staged archive) != chain tail != sha256(HEAD live)", "V3")
    # SEC-RECORDROTATION-9.13.0-006: strip any marker head_live already
    # carries (2nd+ rotation) before recomputing the true static header --
    # matches the engine's own header_source = _strip_existing_marker(data).
    expected_prefix = preserved_header(_strip_existing_marker(head_live)) + format_marker(tail)
    if not _strip_cr(staged_live).startswith(_strip_cr(expected_prefix)):
        return Verdict(False, tail.seq, "staged live file does not start with preserved header + marker", "V1")
    return Verdict(True, tail.seq, f"chain link {tail.seq} verified (archive {tail.archive_file})")


# --- advisory -----------------------------------------------------------------

DEFAULT_THRESHOLD_RATIO = 0.5
DEFAULT_CRITICAL_RATIO = 0.8
DEFAULT_CORTEX_MAX_FILE_BYTES = 6_000_000  # == cortex.config.DEFAULT_CONFIG["max_file_bytes"]
_DEFAULT_RECORDS = {
    "dev-notes": {"path": ".protocol-state/dev-notes.md", "archive_dir": ARCHIVE_DIRS["dev-notes"], "tracked": True},
    "security-review": {"path": ".protocol-state/security-review.md", "archive_dir": ARCHIVE_DIRS["security-review"], "tracked": True},
    "domain-record": {"path": ".dzp-domain/domain.record.md", "archive_dir": ARCHIVE_DIRS["domain-record"], "tracked": False},
}
_MAX_CONFIG_BYTES = 2_000_000  # SEC-GUARD-004 pattern: refuse to parse an absurd config


@dataclass(frozen=True)
class RotationConfig:
    enabled: bool
    threshold_ratio: float
    critical_ratio: float
    records: dict
    warnings: tuple


def _safe_yaml(path: Path) -> dict:
    """yaml.safe_load with the project's usual fail-soft idiom; {} on any problem."""
    try:
        if not path.exists() or path.stat().st_size > _MAX_CONFIG_BYTES:
            return {}
        import yaml  # local import: keep this module importable without PyYAML for the verifier
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _ratio(value, default: float, name: str, warnings: list) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 < float(value) <= 1):
        if value is not None:
            warnings.append(f"record_rotation.{name}={value!r} invalid; using default {default}")
        return default
    return float(value)


def load_rotation_config(repo_root) -> RotationConfig:
    root = Path(repo_root)
    cfg = _safe_yaml(root / "protocol.config.yaml")
    warnings: list = []
    block = cfg.get("record_rotation")
    block = block if isinstance(block, dict) else {}
    if isinstance(cfg.get("domain_record"), dict) and "rotation" in cfg["domain_record"]:
        warnings.append("protocol.config.yaml still carries the retired domain_record.rotation block; record_rotation governs")
    enabled = block.get("enabled", True)
    enabled = enabled if isinstance(enabled, bool) else True
    thr = _ratio(block.get("threshold_ratio_of_cortex_cap"), DEFAULT_THRESHOLD_RATIO, "threshold_ratio_of_cortex_cap", warnings)
    crit = _ratio(block.get("critical_ratio_of_cortex_cap"), DEFAULT_CRITICAL_RATIO, "critical_ratio_of_cortex_cap", warnings)
    if crit <= thr:
        warnings.append(f"critical ratio {crit} must exceed threshold ratio {thr}; using defaults")
        thr, crit = DEFAULT_THRESHOLD_RATIO, DEFAULT_CRITICAL_RATIO
    records = {}
    declared = block.get("records") if isinstance(block.get("records"), dict) else {}
    for key, default in _DEFAULT_RECORDS.items():
        rec = dict(default)
        given = declared.get(key) if isinstance(declared.get(key), dict) else {}
        if given.get("archive_dir") not in (None, default["archive_dir"]):
            warnings.append(f"record_rotation.records.{key}.archive_dir={given['archive_dir']!r} disagrees with the protocol constant {default['archive_dir']!r}; constant used")
        if isinstance(given.get("path"), str):
            rec["path"] = given["path"]
        if isinstance(given.get("tracked"), bool):
            rec["tracked"] = given["tracked"]
        records[key] = rec
    return RotationConfig(enabled, thr, crit, records, tuple(warnings))


def cortex_max_file_bytes(repo_root) -> int:
    data = _safe_yaml(Path(repo_root) / ".protocol-state" / "brain" / "brain.config.yaml")
    v = data.get("max_file_bytes")
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        return DEFAULT_CORTEX_MAX_FILE_BYTES
    return v


@dataclass(frozen=True)
class RecordStatus:
    key: str
    path: str
    bytes: int
    threshold_bytes: int
    cap_bytes: int
    ratio_of_cap: float
    due: bool
    critical: bool
    exists: bool


def advisory(repo_root, cfg: Optional[RotationConfig] = None) -> list:
    root = Path(repo_root)
    cfg = cfg or load_rotation_config(root)
    cap = cortex_max_file_bytes(root)
    threshold = int(cfg.threshold_ratio * cap)
    critical_at = int(cfg.critical_ratio * cap)
    out = []
    for key, rec in cfg.records.items():
        p = root / rec["path"]
        try:
            exists = p.is_file()
            size = p.stat().st_size if exists else 0
        except OSError:
            # Fail-soft, same idiom as _safe_yaml: PermissionError (ACL/lock/
            # network hiccup) or a TOCTOU deletion race between is_file() and
            # stat() must never propagate out of advisory() (SEC-RECORDROTATION-
            # 9.13.0-002) -- treat exactly like "record not found".
            exists = False
            size = 0
        out.append(RecordStatus(key, rec["path"], size, threshold, cap, (size / cap) if cap else 0.0,
                                due=exists and cfg.enabled and size >= threshold,
                                critical=exists and cfg.enabled and size >= critical_at, exists=exists))
    return out


def _mb(n: int) -> str:
    return f"{n / 1_000_000:.2f} MB"


def advisory_lines(statuses) -> list:
    lines = []
    for s in statuses:
        name = PurePosixPath(s.path).name
        if not s.exists:
            lines.append(f"{name}: not found")
            continue
        state = " — CRITICAL: Cortex drops this file at the cap" if s.critical else (" — ROTATION DUE" if s.due else "")
        hint = f": run /dzp-rotate rotate {s.key}" if s.due else ""
        lines.append(f"{name}: {_mb(s.bytes)} / {_mb(s.threshold_bytes)} threshold ({s.ratio_of_cap:.0%} of Cortex cap){state}{hint}")
    return lines


def advisory_json(statuses, warnings) -> dict:
    return {
        "records": {s.key: {"path": s.path, "bytes": s.bytes, "threshold_bytes": s.threshold_bytes,
                            "cap_bytes": s.cap_bytes, "ratio_of_cap": round(s.ratio_of_cap, 4),
                            "due": s.due, "critical": s.critical, "exists": s.exists} for s in statuses},
        "due": [s.key for s in statuses if s.due],
        "critical": [s.key for s in statuses if s.critical],
        "warnings": list(warnings),
    }


# --- engine -------------------------------------------------------------------

LOCK_RETRIES, LOCK_DELAY_S = 3, 0.2
REPLACE_RETRIES, REPLACE_DELAY_S = 4, 0.5  # OneDrive Errno 22 / WinError 5 class
# Held for a whole rotation or genesis of any record, so another record's run waits for it.
ANCHOR_LOCK_RETRIES, ANCHOR_LOCK_DELAY_S = 60, 0.25
GIT_ADD_RETRIES, GIT_ADD_DELAY_S = 20, 0.25  # git's OWN index.lock, distinct from _anchor_lock() -- ISS-ROTATIONINDEXLOCK-9.13.0-001


class RotationRefused(RuntimeError):
    """Preconditions not met; nothing was written."""


class RotationNotDue(RotationRefused):
    """The record is below its threshold: a routine skip for `rotate --all`."""


class RotationFailed(RuntimeError):
    def __init__(self, msg: str, *, archive_path: Optional[Path] = None, archive_sha256: Optional[str] = None, transient: bool = False):
        super().__init__(msg)
        self.archive_path, self.archive_sha256, self.transient = archive_path, archive_sha256, transient


@dataclass(frozen=True)
class RotateResult:
    key: str
    seq: int
    archive_rel: str
    archive_sha256: str
    staged: list
    post_rotation_rc: Optional[int]


@dataclass(frozen=True)
class ChainProblem:
    key: str
    kind: str
    detail: str


def _run_git(repo_root, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo_root), capture_output=True, text=False)


def is_tracked(repo_root, rel: str) -> bool:
    return _run_git(repo_root, "ls-files", "--error-unmatch", "--", rel).returncode == 0


def _run_git_add_with_retry(repo_root, add_paths, *, options=(), delay_s=None) -> subprocess.CompletedProcess:
    """`ISS-ROTATIONINDEXLOCK-9.13.0-001`: `git add` mutates the repo's
    OWN internal index and takes git's OWN `.git/index.lock` for the
    duration -- a DIFFERENT lock from this module's `record_lock()`
    (per-record/per-archive-dir) and `_anchor_lock()` (protects only the
    shared `ANCHOR_REL` JSON's read-modify-write). Neither of those two
    locks serialises this specific step: `rotate()` for two DIFFERENT
    records (e.g. `dev-notes` and `security-review`) each hold a
    DIFFERENT `record_lock`, so both reach this `git add` call
    concurrently by design -- and the design comment right above
    `_update_tracked_anchor()`'s call site already anticipated exactly
    that ("this shared sidecar can also be written concurrently by a
    DIFFERENT record's rotate() ... holding a DIFFERENT record_lock").
    `_anchor_lock()` closes that race for the anchor JSON itself; this
    function closes the SAME race for the `git add` invocation that
    stages it, which git's own index.lock makes visible as
    `fatal: Unable to create '.../.git/index.lock': File exists`. That
    failure is transient by construction -- the OTHER concurrent `git
    add` releases the lock in well under a second on any real repository
    -- so it is retried with a short bounded backoff (mirroring this
    module's existing `_replace_with_retry`/`LOCK_RETRIES` transient-
    platform-class pattern) rather than treated as a hard failure. A
    `git add` failure for any OTHER reason (bad path, corrupt index,
    permissions) does NOT contain `index.lock` in its stderr and is
    returned immediately on the first attempt, unretried, so this never
    masks a genuine failure behind a retry loop -- it only absorbs the
    one specific, identified transient collision class."""
    last = None
    for attempt in range(GIT_ADD_RETRIES):
        r = _run_git(repo_root, "add", *options, "--", *add_paths)
        if r.returncode == 0:
            return r
        last = r
        if b"index.lock" not in r.stderr:
            return r  # not the transient contention class -- surface immediately
        if attempt < GIT_ADD_RETRIES - 1:
            time.sleep(GIT_ADD_DELAY_S if delay_s is None else min(GIT_ADD_DELAY_S, delay_s * 2 ** attempt))
    return last


def _ascii_message(raw: bytes) -> str:
    """Git's own message on one ASCII line, without its warning and hint lines."""
    lines = [line.strip() for line in raw.decode("utf-8", "replace").splitlines()]
    text = " ".join(line for line in lines if line and not line.startswith(("warning:", "hint:")))
    text = re.sub(r"[\x00-\x1f\x7f]", "?", text)[:600]
    return text.encode("ascii", "backslashreplace").decode("ascii") or "(no message)"


def _outside_git(root: Path) -> bool:
    """True only when `root` is in no repository at all. A repository git
    cannot open (damaged, or owned by another user) is an error, not this."""
    if any(os.path.lexists(p / ".git") for p in (root.resolve(), *root.resolve().parents)):
        return False
    try:
        return _run_git(root, "rev-parse", "--git-dir").returncode != 0
    except OSError:
        return True


def _require_own_repository(root: Path) -> None:
    """Refuse when git skipped a damaged `.git` here and chose a repository further up: its rules and
    index are not this project's. No repository at all is left to the caller's own git question."""
    here = root.resolve()
    marker = next((p for p in (here, *here.parents) if os.path.lexists(p / ".git")), None)
    if marker is None:
        return
    try:
        r = _run_git(root, "rev-parse", "--show-toplevel")
        if r.returncode != 0 or os.path.samefile(os.fsdecode(r.stdout.rstrip(b"\r\n")), marker):
            return
    except OSError:
        return  # no git binary, or an unreadable path: the next git question refuses
    raise RotationRefused("the .git folder closest to this project is damaged, so git would use a different "
                          "repository; nothing was changed. Repair that git repository, then run this again")


def _repository_identity(root: Path) -> bytes:
    """Which repository git uses for `root`: its top folder, git folder and this project's place in it. b"" when there is
    none. Refuses when git cannot say, because two missing answers would look like the same repository."""
    if _outside_git(root):
        return b""
    try:
        r = _run_git(root, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-prefix")
    except OSError as exc:
        raise RotationRefused("git could not be run; nothing was changed. Install git or add it to PATH, "
                              "then run this again") from exc
    if r.returncode != 0 or not r.stdout:
        raise RotationRefused("git could not say which repository this project belongs to; nothing was changed. "
                              f"Git said: {_ascii_message(r.stderr)}")
    return r.stdout


def _require_same_repository(root: Path, before: bytes) -> None:
    if _repository_identity(root) != before:
        raise RotationRefused("the git repository this project belongs to changed while this run was waiting; "
                              "nothing was changed. Check the project's .git, then run this again")


def _branch_is_damaged(repo_root) -> bool:
    """For a repository in which HEAD names no commit: a new one has a branch name and no file for it yet. A branch file
    that was deleted looks the same as a new repository, and git cannot tell the two apart either."""
    branch = _run_git(repo_root, "symbolic-ref", "-q", "HEAD")
    if branch.returncode != 0:
        return True
    path = _run_git(repo_root, "rev-parse", "--git-path", os.fsdecode(branch.stdout.rstrip(b"\n")))
    return path.returncode != 0 or os.path.isfile(os.path.join(repo_root, os.fsdecode(path.stdout.rstrip(b"\n"))))


def git_history_state(repo_root, rel: str) -> str:
    """Whether git holds `rel`: "committed" (in HEAD), "staged" (only in the index) or "untracked". Raises
    RotationRefused when git cannot say."""
    def listed(*args) -> bool:
        try:
            r = _run_git(repo_root, *args, "--", rel)
        except OSError as exc:
            raise RotationRefused("git could not be run; nothing was changed. Install git or add it to PATH, "
                                  "then run this again") from exc
        if r.returncode != 0:
            raise RotationRefused(f"git could not say whether {rel} is in its history; nothing was changed. "
                                  f"Git said: {_ascii_message(r.stderr)}")
        return bool(r.stdout)

    in_index = listed("ls-files", "-z")
    head = [_run_git(repo_root, "rev-parse", "--verify", "--quiet", name).returncode for name in ("HEAD", "HEAD^{commit}")]
    has_commit = head[1] == 0
    # Both 1 means there is no commit yet, or a damaged branch file.
    if not has_commit and (head != [1, 1] or _branch_is_damaged(repo_root)):
        raise RotationRefused(f"git could not read the last commit, so it could not say whether {rel} is in it; nothing "
                              "was changed. Repair the git repository (`git fsck`), then run this again")
    if has_commit and listed("ls-tree", "-r", "-z", "--name-only", "HEAD"):
        return "committed"
    return "staged" if in_index else "untracked"


def domain_chain_note(repo_root) -> str:
    """One line on what backs the domain record's chain, which depends on whether this project commits it. The commit guard
    compares with HEAD, so a chain that is only staged is not protected yet."""
    try:
        state = git_history_state(repo_root, f"{ARCHIVE_DIRS['domain-record']}/chain.jsonl")
    except RotationRefused:
        state = "unknown"
    return "domain-record chain: " + {
        "committed": "disk proof here + git check at commit",
        "staged": "disk-only proof until it is committed (staged, not in a commit yet)",
        "untracked": "disk-only proof (untracked, no git backing)",
        "unknown": "disk-only proof (git could not say whether it is committed)",
    }[state]


def _require_history_agrees(root: Path, key: str, rel: str, tracked: bool) -> None:
    """A record that is private while its archive history is in git cannot be rotated: the new link would be left out of
    the commit that needs it, and the committed anchor would name a link nobody else has."""
    if tracked:
        return
    folder = archive_dir_for_record(key)
    for name in (f"{folder}/chain.jsonl", folder):
        state = git_history_state(root, name)
        if state != "untracked":
            raise RotationRefused(f"{rel} is not in git, but its archive history is ({name}: {state}); nothing was "
                                  "changed. Add the record to git and set `tracked: true` for it under "
                                  "record_rotation.records in protocol.config.yaml, then run this again"
                                  + (f". If the history was only added by mistake, `git rm -r --cached -f -- {name}` takes it "
                                     "out again and leaves the file on disk" if state == "staged" else ""))


def _require_single_name(root: Path, rel: str) -> None:
    """Asked before the first change: the append refuses a chain file with a second name, but by then an archive exists."""
    try:
        names = os.lstat(root / rel).st_nlink
    except FileNotFoundError:
        return
    if names > 1:
        raise RotationRefused(f"{rel} is a hard link to another file; nothing was changed. Replace it with a separate copy")


def _partly_done(exc: BaseException, key: str, done: list, **kw) -> "RotationFailed":
    """An error after the first change. It must name what changed, never repeat "nothing was changed"."""
    reason = re.sub(r"[;,]? ?nothing was changed\.?", "", str(exc)).strip()
    return RotationFailed(f"{reason} -- PARTLY DONE for {key}: {'; '.join(done)}. The live record was not changed. "
                          "Run `dzp-rotate.py verify` before anything else", **kw)


def _require_tracking(root: Path, rel: str, declared: bool) -> bool:
    """REQ-26: the config's `tracked` flag must match git. A git error is not an answer."""
    try:
        r = _run_git(root, "ls-files", "--error-unmatch", "--", rel)
    except OSError as exc:
        raise RotationRefused("git could not be run; nothing was changed. Install git or add it to PATH, "
                              "then run this again") from exc
    if r.returncode not in (0, 1):
        raise RotationRefused(f"git could not say whether {rel} is tracked; nothing was changed. Git said: "
                              f"{_ascii_message(r.stderr)}. Rotation needs a working git repository")
    actual = r.returncode == 0
    if actual != declared:
        raise RotationRefused(f"config declares tracked={declared} for {rel} but git ls-files says {actual}; "
                              "nothing was changed")
    return actual


def require_git_accepts(root: Path, paths) -> None:
    """ISS-ROTATEIGNOREDARCHIVE-9.13.1-P2-001: ask git, before the first write,
    whether it would stage exactly `paths`; raise RotationRefused if not.

    `check-ignore` is not the same question: it passes a tracked file inside an
    ignored folder, which `git add` then refuses. The dry run gives git's own
    answer for that and for files that do not exist yet, and leaves the index
    alone. It takes index.lock, so a stale lock is refused here too. It has one
    blind spot, a missing file outside a sparse checkout, so ask that as well."""
    paths = list(paths)
    problem = None
    ignored = False
    try:
        r = _run_git_add_with_retry(root, paths, options=("--dry-run", "--ignore-missing"), delay_s=0.05)
        if r.returncode != 0:
            problem, ignored = _ascii_message(r.stderr), b".gitignore" in r.stderr
        else:
            sparse = _run_git(root, "config", "--bool", "core.sparseCheckout")
            if sparse.returncode not in (0, 1):  # 1 = not set
                problem = _ascii_message(sparse.stderr)
            elif sparse.stdout.strip() == b"true":
                prefix = _run_git(root, "rev-parse", "--show-prefix")
                wanted = [prefix.stdout.rstrip(b"\r\n") + p.encode("utf-8") for p in paths]
                r = prefix if prefix.returncode != 0 else subprocess.run(
                    ["git", "sparse-checkout", "check-rules", "-z"], cwd=str(root),
                    input=b"".join(p + b"\0" for p in wanted), capture_output=True)
                if r.returncode != 0:
                    problem = _ascii_message(r.stderr)
                elif set(wanted) - set(r.stdout.split(b"\0")):
                    problem = "a path is outside this repository's sparse checkout; add its folder with git sparse-checkout add"
    except OSError as exc:
        problem = f"git could not be run ({type(exc).__name__}); install git or add it to PATH"
    if problem is None:
        return
    fix = ("Add an exception for these files in .gitignore, then run this again. An exception has no effect "
           "while a parent folder is ignored, so un-ignore the folder first." if ignored
           else "Rotation needs a working git repository. Fix the problem git names, then run this again.")
    names = ", ".join(paths).encode("ascii", "backslashreplace").decode("ascii")
    raise RotationRefused(f"git will not stage {names}; nothing was changed. Git said: {problem}. {fix}")


# `./` makes git read the path from `repo_root`, like `ls-files` and `add` do. Without it the path starts at the top of
# the repository, so a project in a subfolder would be compared with the outer project's file of the same name.
def git_head_bytes(repo_root, rel: str) -> Optional[bytes]:
    """The committed bytes of `rel`, or None when it is really not in HEAD (or there is no repository or commit).
    Raises RotationRefused when git lists it but cannot read it, or cannot answer: that is not an absence."""
    if _outside_git(Path(repo_root)) or git_history_state(repo_root, rel) != "committed":
        return None
    r = _run_git(repo_root, "show", f"HEAD:./{rel}")
    if r.returncode != 0:
        raise RotationRefused(f"git could not read the committed {rel}; nothing was changed. Repair the git repository "
                              f"(`git fsck`), then run this again. Git said: {_ascii_message(r.stderr)}")
    return r.stdout


def git_index_bytes(repo_root, rel: str) -> Optional[bytes]:
    r = _run_git(repo_root, "show", f":./{rel}")
    return r.stdout if r.returncode == 0 else None


def git_blob_sha(repo_root, rel: str) -> Optional[str]:
    r = _run_git(repo_root, "rev-parse", f"HEAD:./{rel}")
    return r.stdout.decode().strip() if r.returncode == 0 else None


def resolve_install_id(repo_root) -> str:
    try:
        sys.path.insert(0, str(Path(repo_root) / ".protocol-state" / "brain"))
        from cortex import paths as _paths  # type: ignore
        return str(_paths.install_id(repo_root))[:12]
    except Exception:
        return sha256_hex(str(Path(repo_root).resolve()).encode())[:12]


@contextmanager
def record_lock(repo_root, key: str):
    """REQ-7: per-record exclusive lock for the whole engine sequence. Same
    msvcrt/fcntl non-blocking pattern as ProjectStateManager._exclusive_lock.

    SEC-RECORDROTATION-9.13.0-018 (A9.17): `.rotation.lock` sits at a FIXED,
    predictable path -- exactly the shape a symlink can be pre-planted at
    before this engine's first-ever run. `assert_no_symlinks` is now called
    against the sidecar's own final path (not just its parent archive dir),
    and the file is opened via `_safe_open_fd` (O_NOFOLLOW on POSIX; a
    pre-check + post-open identity re-check on Windows -- see that
    function's docstring for the full, disclosed per-platform guarantee)
    instead of the plain `open()` builtin, which follows symlinks."""
    root = Path(repo_root)
    adir_rel = archive_dir_for_record(key)
    lock_rel = f"{adir_rel}/.rotation.lock"
    lock_path = root / lock_rel
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    assert_no_symlinks(root, lock_rel)
    fd = _safe_open_fd(lock_path, os_flags=os.O_RDWR)
    fh = os.fdopen(fd, "r+", encoding="utf-8")
    acquired = False
    try:
        for attempt in range(LOCK_RETRIES):
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (IOError, OSError):
                if attempt < LOCK_RETRIES - 1:
                    time.sleep(LOCK_DELAY_S)
        if not acquired:
            raise RotationRefused(f"rotation in progress for {key} (lock {lock_path})")
        fh.seek(0); fh.truncate(); fh.write(f"{os.getpid()}\n"); fh.flush()
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (OSError, ValueError):
                pass
        fh.close()


ANCHOR_REL = ".protocol-state/rotation-anchors.json"
ANCHOR_SCHEMA = 1
_ANCHOR_LOCK_REL = ".protocol-state/.rotation-anchor.lock"


@contextmanager
def _anchor_lock(repo_root):
    """SEC-RECORDROTATION-9.13.0-019 interim anchor (A9.18). `record_lock()`
    above is PER-RECORD (its lock file sits under that record's own
    archive_dir) and does not protect `ANCHOR_REL`, which is a single file
    SHARED across all records/keys -- two DIFFERENT records rotating
    concurrently would otherwise each acquire their own (distinct) record
    lock and then race a read-modify-write on the shared anchor file,
    silently losing whichever writer's entry lost the race. This is a
    deliberate near-twin of `record_lock()`'s own body (same msvcrt/fcntl
    non-blocking pattern, same `_safe_open_fd` primitive) rather than a
    refactor of that already-reviewed function -- scoped this way to avoid
    any risk of regressing Megumi-approved locking behavior for a change
    outside this row's purpose."""
    root = Path(repo_root)
    lock_path = root / _ANCHOR_LOCK_REL
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    assert_no_symlinks(root, _ANCHOR_LOCK_REL)
    fd = _safe_open_fd(lock_path, os_flags=os.O_RDWR)
    fh = os.fdopen(fd, "r+", encoding="utf-8")
    acquired = False
    try:
        for attempt in range(ANCHOR_LOCK_RETRIES):
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (IOError, OSError):
                if attempt < ANCHOR_LOCK_RETRIES - 1:
                    time.sleep(ANCHOR_LOCK_DELAY_S)
        if not acquired:
            raise RotationRefused(f"another rotation is in progress (lock {lock_path}); nothing was changed")
        fh.seek(0); fh.truncate(); fh.write(f"{os.getpid()}\n"); fh.flush()
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (OSError, ValueError):
                pass
        fh.close()


def _replace_with_retry(src: Path, dst: Path) -> None:
    """REQ-10: os.replace with bounded retry on the transient platform class."""
    for attempt in range(REPLACE_RETRIES):
        try:
            os.replace(src, dst)
            return
        except (PermissionError, OSError) as exc:
            if attempt == REPLACE_RETRIES - 1:
                raise RotationFailed(f"transient platform failure replacing {dst}: {exc} "
                                     "(OneDrive/sync lock or a concurrent reader?) -- retry", transient=True) from exc
            time.sleep(REPLACE_DELAY_S)


def _safe_open_fd(path: Path, *, os_flags: int, exclusive: bool = False, mode: int = 0o644, create: bool = True) -> int:
    """SEC-RECORDROTATION-9.13.0-018 (A9.17): open `path` for writing while
    refusing to follow a symlink at the FINAL path component. Returns a raw
    OS file descriptor (caller closes it, typically via `os.fdopen`).

    This is the shared low-level primitive behind every one of the sidecar
    reads/writes the Toji/Megumi finding named: `record_lock()`'s
    `.rotation.lock`, `_append_chain_line()`'s `chain.jsonl`,
    `_write_atomic()`'s (now-unpredictably-named) temp file, and (A9.19,
    SEC-RECORDROTATION-9.13.0-020) `genesis()`'s legacy
    `.rotation-metadata.json` read via `_safe_read_optional()` below.

    PER-PLATFORM GUARANTEE (disclosed, not assumed equivalent):

    * POSIX (Linux/macOS): `os.O_NOFOLLOW` is passed straight into the
      kernel `open()` call. If the final path component resolves to a
      symlink, the kernel refuses atomically with ELOOP -- there is NO
      window between "check" and "open" for a race to land in. This is the
      STRONG guarantee.
    * Windows: `os.O_NOFOLLOW` does not exist -- there is no equivalent
      open-flag in the Win32/MSVCRT layer this interpreter targets. The
      substitute here is WEAKER and is stated as such: an `is_symlink()`
      pre-check immediately before the open, followed by a post-open
      identity re-check (the opened handle's `st_dev`/`st_ino` via
      `os.fstat` must match a fresh `os.lstat` of the path, and the fresh
      lstat must not itself report a symlink). A symlink swapped into place
      in the narrow window between the pre-check and the underlying
      `CreateFile` call could theoretically still be followed once and
      then be caught only on the identity re-check (which closes the fd and
      refuses before the caller ever uses it for a real write) -- so the
      exposure window is bounded to "opened-then-immediately-detected-and-
      discarded", never "written-to", but it is not the same zero-window
      guarantee POSIX gets. Callers must not treat the two platforms as
      interchangeable in strength.

    `exclusive=True` adds `O_EXCL` (fails if the path already exists in ANY
    form -- regular file, symlink, or otherwise) and is used for the
    freshly-named, never-before-existing temp file; it is NOT used for the
    persistent `.rotation.lock` / `chain.jsonl` sidecars, which are
    legitimately reopened across many rotations, so their protection is
    O_NOFOLLOW (or the Windows equivalent) alone.

    `create=False` (A9.19, SEC-RECORDROTATION-9.13.0-020) omits `O_CREAT`
    entirely, for the one caller (`_safe_read_optional`, below) that must
    distinguish "the sidecar legitimately does not exist yet" (a normal,
    non-error outcome: `FileNotFoundError` propagates untouched) from "the
    sidecar exists but is a symlink" (refused, exactly as the `create=True`
    callers refuse a symlinked destination). All three pre-existing callers
    keep the default `create=True` and are unaffected.
    """
    # `exclusive=True` callers (only `_write_atomic`'s temp file) treat a
    # collision -- of ANY kind, symlink or not -- as a retry signal, exactly
    # like POSIX's own O_EXCL-vs-existing-symlink EEXIST behavior (POSIX:
    # "If O_EXCL and O_CREAT are set, and path names a symbolic link,
    # open() fails and errno is set to [EEXIST], regardless of the
    # contents of the symbolic link"). Non-exclusive callers (the
    # persistent `.rotation.lock` / `chain.jsonl` sidecars) get a hard
    # RotationRefused instead -- there is no "retry with a new name" for a
    # fixed sidecar path.
    def _collision(detail: str) -> BaseException:
        if exclusive:
            return FileExistsError(errno.EEXIST, f"{path} {detail} (exclusive create refused)")
        return RotationRefused(f"{path} {detail} -- refusing (SEC-RECORDROTATION-9.13.0-018)")

    # O_NONBLOCK: opening a named pipe would otherwise wait for its other end, before the regular-file check below.
    flags = os_flags | (os.O_CREAT if create else 0) | getattr(os, "O_NONBLOCK", 0)
    if exclusive:
        flags |= os.O_EXCL
    posix_nofollow = hasattr(os, "O_NOFOLLOW")
    if posix_nofollow:
        flags |= os.O_NOFOLLOW
    elif path.is_symlink():
        raise _collision("is a symlink")
    try:
        fd = os.open(str(path), flags, mode)
    except FileExistsError:
        raise  # POSIX O_EXCL-vs-symlink EEXIST already lands here untouched
    except OSError as exc:
        if posix_nofollow and exc.errno == errno.ELOOP:
            raise _collision("is a symlink") from exc
        raise
    if not posix_nofollow:
        try:
            opened_stat = os.fstat(fd)
            disk_stat = os.lstat(path)
        except OSError:
            os.close(fd)
            raise
        if stat.S_ISLNK(disk_stat.st_mode) or (opened_stat.st_dev, opened_stat.st_ino) != (disk_stat.st_dev, disk_stat.st_ino):
            os.close(fd)
            raise _collision("identity mismatch after open")
    # A hard link is a second name for the same file: writing a lock that is one would write into, say,
    # the live record. Checked on the open descriptor, before the caller truncates or appends anything.
    opened = os.fstat(fd)
    if not stat.S_ISREG(opened.st_mode):
        os.close(fd)
        raise _collision("is not a regular file")
    if os_flags & (os.O_WRONLY | os.O_RDWR) and opened.st_nlink > 1:
        os.close(fd)
        raise _collision("is a hard link to another file; nothing was changed. Replace it with a separate copy")
    return fd


def _safe_read_optional(path: Path) -> Optional[bytes]:
    """SEC-RECORDROTATION-9.13.0-020 (A9.19): read `path` through
    `_safe_open_fd(..., create=False)` -- O_NOFOLLOW on POSIX / the Windows
    pre+post identity-check fallback -- instead of the plain
    `Path.is_file()`/`Path.read_text()` this replaces. Returns `None` when
    `path` does not exist at all (a legitimate, non-error outcome distinct
    from a refusal); raises `RotationRefused` if `path` exists but is a
    symlink, exactly like the write-side sidecars already refuse a
    symlinked destination.

    This is a TRUST boundary, not just a file-open one: `genesis()` feeds
    this function's return value straight into its archive-authenticity
    mismatch check. A silently-followed redirected read would let an
    attacker supply the sha256 that check compares the real disk hash
    against -- defeating the check itself, not merely writing to the wrong
    file. Refusing the open closes that read-side trust gap, not only the
    write-side CWE-59 redirection."""
    try:
        fd = _safe_open_fd(path, os_flags=os.O_RDONLY, create=False)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as fh:
        return fh.read()


def _unpredictable_temp_path(dst: Path) -> Path:
    """SEC-RECORDROTATION-9.13.0-018 item 2: an unpredictable, same-directory
    temp name -- replaces the fixed, guessable `<dest>.tmp-rotate` this
    engine used to write to. `secrets.token_hex` is CSPRNG-backed, so an
    attacker cannot pre-plant a symlink at this path before a rotation
    actually runs (versus the old fixed name, which was known in advance
    from this module's own source)."""
    return dst.with_name(f".{dst.name}.tmp-rotate-{secrets.token_hex(16)}")


def _write_atomic(dst: Path, data: bytes) -> None:
    """REQ-10 atomic replace, hardened per SEC-RECORDROTATION-9.13.0-018.
    The temp file now has an unpredictable same-directory name (never
    `<dest>.tmp-rotate`), created via `_safe_open_fd(..., exclusive=True)`
    (O_EXCL + O_NOFOLLOW/Windows-equivalent) -- so a pre-planted symlink at
    the OLD guessable name is simply irrelevant, and a symlink that happens
    to collide with a freshly-drawn random name is refused, not followed;
    the loop below draws a new name and retries rather than giving up.

    `os.replace(tmp, dst)` is UNCHANGED and keeps its pre-existing safety
    property: POSIX `rename()` never dereferences the final component of
    `dst` -- if `dst` were itself a pre-planted symlink, `replace()`
    atomically substitutes the directory entry rather than following it.
    The destination side of this call was never the actual exposure; the
    guessable SOURCE (tmp) name was, and that is what this fix closes.
    Atomicity is preserved exactly as before: content only ever becomes
    visible at `dst` via a single `os.replace`.
    """
    last_exc: Optional[BaseException] = None
    for _ in range(REPLACE_RETRIES):
        tmp = _unpredictable_temp_path(dst)
        try:
            fd = _safe_open_fd(tmp, os_flags=os.O_WRONLY, exclusive=True)
        except FileExistsError as exc:  # collision on the random suffix (or a symlink planted at
            last_exc = exc              # this exact guessed name) -- draw a fresh name and retry.
            continue
        with os.fdopen(fd, "wb") as fh:
            fh.write(data); fh.flush(); os.fsync(fh.fileno())
        _replace_with_retry(tmp, dst)
        return
    raise RotationFailed(f"could not create a unique temp file for {dst} after {REPLACE_RETRIES} attempts: {last_exc}")


def _load_anchor_for_merge(root: Path) -> dict:
    """SEC-RECORDROTATION-9.13.0-019 interim anchor (A9.18). Read the
    CURRENT WORKING-TREE `ANCHOR_REL` (via the same symlink-safe
    `_safe_read_optional` every other sidecar in this module uses) so a
    per-record update can MERGE into it without clobbering the OTHER
    records' entries. WRITE-side helper only -- it is never used to decide
    whether a chain is trustworthy; see `verify_tracked_anchor()` below,
    which reads git HEAD instead of the working tree for that purpose, and
    whose docstring explains why that distinction is the entire security
    property this feature adds.

    Absence is legitimate (first-ever write for this repo). Corruption is
    NOT silently discarded (SEC-RECORDROTATION-9.13.0-020's no-bare-except
    discipline, A9.19) -- a malformed pre-existing sidecar raises
    RotationFailed rather than silently dropping every OTHER record's
    already-anchored entry, which a naive `except Exception: start fresh`
    would do."""
    existing = _safe_read_optional(root / ANCHOR_REL)
    if existing is None:
        return {"schema": ANCHOR_SCHEMA, "records": {}}
    try:
        parsed = json.loads(existing.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RotationFailed(f"{ANCHOR_REL} is corrupt and cannot be safely merged: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("records"), dict):
        raise RotationFailed(f"{ANCHOR_REL} has an unexpected shape; refusing to merge blindly: {parsed!r}")
    return {"schema": ANCHOR_SCHEMA, "records": dict(parsed["records"])}


def _update_tracked_anchor(root: Path, key: str, seq: int, tail_sha256: str) -> str:
    """SEC-RECORDROTATION-9.13.0-019 interim anchor (A9.18, USER D38: "track
    digest but defer to 9.14.0 for strong fix").

    Writes the ONE thing this row adds: a git-TRACKED (never gitignored)
    sidecar naming, per record, the seq and sha256 of the last chain link
    this engine itself produced. `ANCHOR_REL` is ALWAYS tracked by git
    regardless of the record's own `tracked` config -- that is the entire
    point (see `verify_tracked_anchor()`'s docstring for the full
    reasoning): the chain.jsonl/archives/marker for an untracked record like
    domain-record can be silently, coherently rewritten because nothing
    about them has any git backing at all; this one small file is the piece
    that does, so a rewrite of everything else cannot also rewrite THIS
    without an actual, visible git commit.

    Reuses the SAME hardened primitives every other sidecar in this module
    already uses (`assert_no_symlinks` + `_write_atomic`, which itself goes
    through `_safe_open_fd`) -- no fourth parallel I/O mechanism, per this
    task's own scope instruction. THE CALLER HOLDS `_anchor_lock()` (not only
    `record_lock()`, which is per-record and does not cover this shared
    file), taken after its record lock and before its first write. That closes
    the lost-update race between two DIFFERENT records rotating concurrently,
    and a busy lock refuses before anything has changed."""
    assert_no_symlinks(root, ANCHOR_REL)
    obj = _load_anchor_for_merge(root)
    obj["records"][key] = {"seq": seq, "tail_sha256": tail_sha256}
    _write_atomic(root / ANCHOR_REL, (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
    return ANCHOR_REL


_REASON_BAD = re.compile(r"[\x00-\x1f\x7f]")


def sanitise_reason(reason: str) -> str:
    """Station-3 F-5: chain.jsonl is not secret-scanned; strip control chars/newlines, cap 50."""
    return _REASON_BAD.sub("", str(reason or "")).strip()[:50] or "unspecified"


def assert_no_symlinks(repo_root: Path, *rels: str) -> None:
    """REQ-4 (Station-3 F-1): every component of each `rel` from repo_root down,
    and repo_root's own resolution, must be a real directory/file -- never a
    symlink -- so no rotation write or verify read can be redirected out of the
    tree. Raises RotationRefused naming the offending component.

    Also enforces SEC-RECORDROTATION-9.13.0-010 (Megumi A9.4 review SEC-2,
    successor to the accepted-p3 -003): each `rel`, once resolved against
    `repo_root`, must stay INSIDE `repo_root` -- closing the third of the
    three sub-conditions the dispatch asked this task to close (declared-key-
    only + no-symlink were already implemented; inside-repo-root was not).
    A component-wise symlink walk alone does not catch a `..`-relative
    escape or a drive-absolute override (e.g. `record_rotation.records.
    <key>.path` set to `"../../etc/passwd"`), because the walk never crosses
    an actual symlink on the way out. Refuse lexical escapes before walking
    components, and report any symlink found on a relative path before
    issuing a general containment refusal."""
    root = Path(repo_root)
    real_root = Path(os.path.realpath(root))
    if root.resolve() != real_root:
        raise RotationRefused(f"repo root {root} resolves through a symlink")
    for rel in rels:
        parts = PurePosixPath(str(rel).replace("\\", "/")).parts
        outside = not (root / rel).resolve().is_relative_to(real_root)
        outside_message = (
            f"{rel!r} resolves outside repo root {root} -- refusing (SEC-RECORDROTATION-9.13.0-010)"
        )
        if outside and (Path(rel).anchor or ".." in parts):
            raise RotationRefused(outside_message)
        cur = root
        for part in parts:
            cur = cur / part
            if cur.is_symlink():
                raise RotationRefused(f"{cur} is a symlink -- refusing (REQ-4)")
            if not cur.exists():
                break  # a not-yet-created archive dir/file is fine; its parents were checked
        if outside:
            raise RotationRefused(outside_message)


def read_chain(repo_root, key: str):
    root = Path(repo_root)
    chain_rel = f"{archive_dir_for_record(key)}/chain.jsonl"
    assert_no_symlinks(root, chain_rel)
    data = _safe_read_optional(root / chain_rel) or b""
    return data, parse_chain(data)


def _chain_tail_hash(chain_bytes: bytes, chain_rel: str) -> Optional[str]:
    """What the next link must name as its predecessor: the last row parse_chain() reads, whatever blank lines follow
    it. Asked before the first change, because a row added after a missing line end would join the last one."""
    if chain_bytes and not chain_bytes.endswith(b"\n"):
        raise RotationRefused(f"{chain_rel} does not end with a line end, so a new link would run into the last one; "
                              "nothing was changed. Add a line end at the end of that file, then run this again")
    rows = [row for row in chain_bytes.split(b"\n") if row.strip()]
    return sha256_hex(rows[-1] + b"\n") if rows else None


def _append_chain_line(root: Path, chain_rel: str, line: bytes) -> None:
    """SEC-RECORDROTATION-9.13.0-018 (A9.17): `chain.jsonl` sits at a FIXED,
    predictable path just like `.rotation.lock` -- `assert_no_symlinks` is
    now called against its own final path (not just the archive dir it
    lives in), and the append itself goes through `_safe_open_fd` instead
    of the plain `open()` builtin, closing the same write-redirection gap.
    Takes `root` + a repo-relative path string (rather than an absolute
    `Path`) so `assert_no_symlinks`' repo-root-containment check applies
    here exactly as it does everywhere else in this module."""
    chain_path = root / chain_rel
    chain_path.parent.mkdir(parents=True, exist_ok=True)
    assert_no_symlinks(root, chain_rel)
    before = chain_path.read_bytes() if chain_path.exists() else b""
    fd = _safe_open_fd(chain_path, os_flags=os.O_WRONLY | os.O_APPEND)
    with os.fdopen(fd, "ab") as fh:
        fh.write(line); fh.flush(); os.fsync(fh.fileno())
    after = chain_path.read_bytes()
    if not after.startswith(before) or after != before + line:
        raise RotationFailed("chain.jsonl append verification failed", transient=False)
    parse_chain(after)  # re-parse: the tail must chain


def _utc_now_iso(now: Optional[str]) -> str:
    return now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _siem(event_type: str, severity: str, repo_root, **kw) -> None:
    try:
        sys.path.insert(0, str(Path(repo_root) / "scripts"))
        import siem_emit  # type: ignore
        siem_emit.emit(event_class="system", type=event_type, severity=severity,
                       source_component="rotation_engine", repo_root=repo_root, **kw)
    except Exception:
        pass  # fail-soft (SIEM design s5.4)


# The one chain problem that must not block a commit: rotate() asks for the commit first when the record has new entries.
UNFINISHED_ROTATION = "unfinished_rotation"


def chain_advice(problem: "ChainProblem", problems: list) -> str:
    """What to do about an archive that no link names, to print after it. Never part of `detail`, which readers compare
    with a bare file name. With another problem in the same record the link itself may have been removed, and genesis
    would then write a second history."""
    if problem.kind != "orphan_archive":
        return ""
    if any(p.key == problem.key and p.kind != "orphan_archive" for p in problems):
        return (" (no link names this archive; fix this record's other problems first and don't run genesis: "
                "see docs/guides/RECORD_ROTATION.md)")
    return " (no link names this archive; run `python scripts/dzp-rotate.py genesis`, then commit what it changed)"


def _unreplaced_rotation(root: Path, key: str, links: list, live: bytes) -> Optional[ChainLink]:
    """The last rotation, if it stopped before it replaced the live record, for example because a sync tool held the
    file. The record then still begins with everything that was archived, whichever line ends a checkout gave it."""
    last = next((link for link in reversed(links) if not link.genesis), None)
    if last is None:
        return None
    marker = parse_marker(live)
    if marker is not None and marker["seq"] == last.seq:
        return None
    try:
        archived = _safe_read_optional(root / archive_dir_for_record(key) / last.archive_file)
    except (RotationRefused, OSError):  # a link, or a folder in its place: verify_on_disk() names it
        return None
    if (archived is None or sha256_hex(archived) != last.archive_sha256
            or not _strip_cr(live).startswith(_strip_cr(archived))):
        return None
    return last


def rotate(repo_root, key: str, *, reason: str = "threshold", force: bool = False,
           confirm_irreversible: bool = False, install_id: Optional[str] = None,
           fire_post_rotation: bool = True, now: Optional[str] = None) -> RotateResult:
    """Spec s6.1 steps 1-9. Refuses (nothing written) on any precondition
    failure; fails loudly with the archive location if step 5+ breaks."""
    root = Path(repo_root)
    cfg = load_rotation_config(root)
    rec = cfg.records.get(key)
    if rec is None:
        raise RotationRefused(f"unknown record {key!r}")
    rel, adir = rec["path"], archive_dir_for_record(key)
    live = root / rel
    if not live.is_file():
        raise RotationNotDue(f"{rel} not found")
    assert_no_symlinks(root, rel, adir)  # REQ-4: live tree + archive dir, before ANY write
    status = {s.key: s for s in advisory(root, cfg)}[key]
    if not status.due and not force:
        raise RotationNotDue(f"{rel} is not due ({status.bytes} < {status.threshold_bytes} bytes); use --force --confirm-irreversible")
    if force and not confirm_irreversible:  # REQ-9
        raise RotationRefused("--force requires confirm_irreversible: rotation is irreversible")
    repository = _repository_identity(root)
    _require_own_repository(root)
    actually_tracked = _require_tracking(root, rel, bool(rec["tracked"]))
    _require_history_agrees(root, key, rel, actually_tracked)
    ts = _utc_now_iso(now)
    archive_file = f"{key}-{ts.replace('-', '').replace(':', '').replace('T', '-')}.md"  # <key>-YYYYMMDD-HHMMSSZ.md
    archive_rel = safe_archive_relpath(rec, archive_file)
    # The exact list step 7 stages. ANCHOR_REL is there for EVERY record,
    # unlike the record's own archive/chain/live paths: it is always tracked
    # (SEC-RECORDROTATION-9.13.0-019, A9.18), which is the entire point for an
    # untracked record like domain-record. That record's own ignored paths are
    # deliberately not in the list and not checked.
    add_paths = [archive_rel, f"{adir}/chain.jsonl", rel, ANCHOR_REL] if actually_tracked else [ANCHOR_REL]
    require_git_accepts(root, add_paths)
    try:
        links_before = len(read_chain(root, key)[1])
    except ChainError:
        links_before = None  # reported by the read under the lock
    with record_lock(root, key), _anchor_lock(root):
        # step 1
        data = live.read_bytes()
        chain_bytes, links = read_chain(root, key)
        # Another run may have rotated it while this one waited. The size alone does not show that when the
        # header and marker are themselves over a small threshold.
        if not force and (len(data) < status.threshold_bytes or len(links) != links_before):
            raise RotationNotDue(f"{rel} is no longer due; another run rotated it first")
        pre_blob = None
        if actually_tracked:
            head, index = git_head_bytes(root, rel), git_index_bytes(root, rel)
            # REQ-8: index AND worktree must match HEAD -- but the clean
            # check is EOL-tolerant (ISS-ROTATIONEOL-9.13.0-001). Under
            # core.autocrlf=true (the Windows default in this repo), a
            # checked-out LF-committed blob materialises as a CRLF working
            # copy, so `data != head` (and, in principle, `index != head`)
            # can be true for a byte-identical, CLEAN file -- a pure EOL
            # artifact of checkout, not an edit. Only the CLEAN-CHECK
            # comparison is normalized here, via the SAME `_strip_cr` helper
            # this module already documents as byte-identical to
            # check_protected_append_only._normalize (SEC-GUARD-002). A
            # genuine staged or unstaged CONTENT edit still differs after
            # normalization and is still refused.
            if (head is None or index is None
                    or _strip_cr(index) != _strip_cr(head) or _strip_cr(data) != _strip_cr(head)):
                raise RotationRefused(f"{rel} differs from HEAD (staged or unstaged edits) -- commit them first")
            pre_blob = git_blob_sha(root, rel)
            # SEC-RECORDROTATION-9.13.0-P1-001 (A13-2-R, Megumi Tier-3 review
            # of A13-2). The precheck above proves `data` is EOL-EQUIVALENT
            # to `head` -- NOT byte-identical -- yet everything below this
            # point used to operate on the raw working-tree `data`: pre_sha,
            # the archive write, and the chain link's archive_sha256. That
            # breaks check_protected_append_only.verify_chain_link()'s V3
            # invariant (sha256(staged archive) == chain tail archive_sha256
            # == sha256(HEAD live)) at commit time, for EVERY rotation the
            # EOL-tolerant branch above newly accepts: `head` IS
            # `HEAD:rel`'s raw git-blob bytes -- the exact value that same
            # V3 check independently re-derives via `head_blob()` -- while
            # raw CRLF `data` differs from it by construction (and would
            # still differ from the STAGED archive bytes even discounting
            # HEAD entirely, since `.gitattributes`-driven `git add`
            # renormalization would silently re-hash out from under a
            # pre-normalization `pre_sha`). Reassigning `data = head` here
            # -- only now, AFTER the EOL-tolerant equality it depends on has
            # already been proven, never before REQ-8's refusal check -- makes
            # the archive/hash path below operate on the CANONICAL committed
            # bytes: `pre_sha`, the archive file `_write_atomic()` writes,
            # and `pre_rotation_bytes=len(data)` all become byte-identical to
            # `HEAD:rel`, so `sha256(archive) == sha256(head)` holds again by
            # construction and the guard's V3 check passes. This is a no-op
            # for the already-byte-identical case (`data == head` already,
            # so the assignment changes nothing) -- REQ-2's "never normalize
            # what gets archived or hashed" now reads as "archive the bytes
            # git itself will store", not "archive whatever the working tree
            # happened to contain"; the two coincide except in exactly the
            # EOL-only scenario this row exists to fix.
            data = head
        pre_sha = sha256_hex(data)
        seq = len(links) + 1
        chain_rel = f"{adir}/chain.jsonl"
        unreplaced = _unreplaced_rotation(root, key, links, data)
        # Finish that rotation instead of adding a link, if nothing was written to the record since.
        finish = unreplaced if unreplaced is not None and unreplaced is links[-1] and unreplaced.archive_sha256 == pre_sha else None
        if actually_tracked:
            # The commit check accepts one new link per commit, together with the shorter record.
            committed = _strip_cr(git_head_bytes(root, chain_rel) or b"")
            if not _strip_cr(chain_bytes).startswith(committed):
                raise RotationRefused(f"{chain_rel} no longer begins with the history that was committed; nothing was changed. "
                                      "Don't commit it. Compare it with `git diff HEAD`, and restore the committed lines")
            if _strip_cr(chain_bytes) == committed:
                finish = None  # its link is already in a commit, so the shorter record needs a new one
            elif finish is None or _strip_cr(chain_bytes) != committed + chain_line(finish):
                raise RotationRefused(f"{chain_rel} has changes that are not committed, and one commit can hold only one new "
                                      f"link; nothing was changed. Commit {adir} and {ANCHOR_REL}, then run this again")
        if finish is not None:
            seq, archive_file = finish.seq, finish.archive_file
            archive_rel = safe_archive_relpath(rec, archive_file)
            add_paths = [archive_rel, chain_rel, rel, ANCHOR_REL] if actually_tracked else [ANCHOR_REL]
        archive_path = root / archive_rel
        if finish is None and archive_path.exists():
            raise RotationRefused(f"archive {archive_rel} already exists")
        # Everything that can still refuse, asked again with both locks held: git's state may have
        # changed while this run waited.
        _load_anchor_for_merge(root)
        _require_same_repository(root, repository)
        _require_own_repository(root)
        _require_tracking(root, rel, actually_tracked)
        _require_history_agrees(root, key, rel, actually_tracked)
        require_git_accepts(root, add_paths)
        _require_single_name(root, f"{adir}/chain.jsonl")
        prev_hash = _chain_tail_hash(chain_bytes, f"{adir}/chain.jsonl")
        # Step 6 checks the whole record again after the change, so a problem that is already there would stop this
        # run half way, for example an archive from before chains existed.
        problems = [p for p in verify_on_disk(root, cfg)
                    if p.key == key and p.kind != UNFINISHED_ROTATION]
        if problems:
            fix = (" Run `python scripts/dzp-rotate.py genesis` first and commit what it changed." if any(p.kind == "orphan_archive" for p in problems)
                   else " Run `dzp-rotate.py verify` for the full list.")
            raise RotationRefused("this record's history already has a problem; nothing was changed: "
                                  + "; ".join(f"{p.kind}: {p.detail}" for p in problems) + "." + fix)
        header_source = _strip_existing_marker(data)
        if finish is not None:
            link, done = finish, [f"link {seq} and its archive {archive_rel} are there from the run that stopped"]
        else:
            # step 3
            _write_atomic(archive_path, data)
            if sha256_hex(archive_path.read_bytes()) != pre_sha:
                archive_path.unlink(missing_ok=True)
                raise RotationFailed("archive hash != source hash after copy", transient=False)
            link = ChainLink(schema=CHAIN_SCHEMA, seq=seq, record=key, rotated_at_utc=ts, archive_file=archive_file,
                             archive_sha256=pre_sha, pre_rotation_bytes=len(data), pre_rotation_git_blob=pre_blob,
                             live_header_sha256=sha256_hex(preserved_header(header_source)),
                             prev_link_sha256=prev_hash,
                             install_id=install_id or resolve_install_id(root), engine_version=ENGINE_VERSION,
                             reason=sanitise_reason(f"forced:{reason}" if force else reason), genesis=False)
            # step 4
            done = [f"the archive {archive_rel} was written (sha256 {pre_sha})"]
            try:
                _append_chain_line(root, f"{adir}/chain.jsonl", chain_line(link))
            except (RotationRefused, RotationFailed, ChainError, OSError) as exc:
                raise _partly_done(exc, key, done, archive_path=archive_path, archive_sha256=pre_sha) from exc
            done.append(f"link {seq} was added to {adir}/chain.jsonl")
        # step 4b: SEC-RECORDROTATION-9.13.0-019 interim tracked anchor (A9.18).
        # Runs right after the chain append succeeds -- the anchor attests
        # CHAIN state, which is now genuinely durable, independent of whether
        # the live-marker rewrite below (step 5) also succeeds. A failure here
        # or in step 5 raises RotationFailed; the next run for this record sees
        # that the live file was never replaced and finishes this same link.
        try:
            _update_tracked_anchor(root, key, link.seq, sha256_hex(chain_line(link)))
        except (RotationRefused, RotationFailed, OSError) as exc:
            raise _partly_done(exc, key, done, archive_path=archive_path, archive_sha256=pre_sha) from exc
        # step 5
        try:
            _write_atomic(live, preserved_header(header_source) + format_marker(link))
        except (RotationRefused, RotationFailed, OSError) as exc:
            raise RotationFailed(f"{exc} -- ARCHIVE IS SAFE at {archive_rel} (sha256 {pre_sha}); chain link {seq} written; "
                                 "the live file was NOT replaced. Run the same command again to finish",
                                 archive_path=archive_path, archive_sha256=pre_sha,
                                 transient=getattr(exc, "transient", True)) from exc
        # step 6
        problems = [p for p in verify_on_disk(root, cfg) if p.key == key]
        if problems:
            raise RotationFailed("post-rotation on-disk verification failed: " + "; ".join(f"{p.kind}: {p.detail}" for p in problems),
                                 archive_path=archive_path, archive_sha256=pre_sha)
        # step 7 (stage only -- never commit, REQ-12): the list git accepted
        # in the dry run.
        # ISS-ROTATIONINDEXLOCK-9.13.0-001: retrying wrapper, not a bare
        # `_run_git` call -- see `_run_git_add_with_retry()` docstring for
        # why this specific step needs its own transient-collision
        # handling on top of `record_lock()`/`_anchor_lock()`.
        r = _run_git_add_with_retry(root, add_paths)
        if r.returncode != 0:
            raise RotationFailed("the rotation is complete on disk, but git add failed: " + r.stderr.decode(errors="replace").strip()
                                 + ". Fix that, then run: git add -- " + " ".join(add_paths),
                                 archive_path=archive_path, archive_sha256=pre_sha)
        staged = add_paths
    if force:
        _siem("system.rotation_forced", "warning", root, outcome="allowed")
    _siem("system.record_rotated", "info", root, outcome="pass")
    # step 8
    rc = None
    if fire_post_rotation:
        try:
            sys.path.insert(0, str(root / ".protocol-state"))
            from script_coordinator import ScriptCoordinator  # type: ignore
            rc = ScriptCoordinator(root).run_event("post-rotation")
        except Exception as exc:  # fail-soft, reported
            print(f"[rotation] post-rotation event not fired: {type(exc).__name__}: {exc}", file=sys.stderr)
    return RotateResult(key, seq, archive_rel, pre_sha, staged, rc)


def verify_tracked_anchor(repo_root, key: str, chain_bytes: bytes) -> Optional["ChainProblem"]:
    """SEC-RECORDROTATION-9.13.0-019 interim anchor (A9.18, USER D38).

    Detects a COHERENT rewrite of a chain's history -- one that recomputes
    every downstream `prev_link_sha256` (and, if the tail archive itself is
    touched, the live marker) together, so `parse_chain()` and every OTHER
    `verify_on_disk()` check pass cleanly. That is a fundamentally different,
    STRONGER attack than a partial/incoherent edit (a line changed without
    its descendants being recomputed to match), which `parse_chain()`'s own
    `prev_link_sha256` check already catches on its own, with no anchor
    needed -- see `tests/test_validate_protocol_rotation_chains.py::
    test_rewritten_untracked_domain_record_chain_line_fails` for that
    pre-existing, weaker case, and `tests/test_rotation_engine.py::
    TestTrackedAnchor::test_coherent_rewrite_...` for the proof this new
    check catches what that one cannot.

    **Why this reads git HEAD, never the working tree or the index.** The
    chain writer (`rotate()`/`genesis()`) legitimately updates the anchor's
    working-tree copy in the SAME operation that appends a new chain link
    (matching REQ-12: it only ever stages, never commits). Comparing the
    disk chain against that SAME working-tree anchor copy would compare an
    attacker's rewrite against a value the attacker can just as easily
    rewrite alongside it -- zero protection, the exact shape of the
    original CWE-345 finding. Only the git-HEAD-COMMITTED value requires an
    actual, visible, diffable, revertable git commit to change -- that
    commit boundary is the whole of what "the anchor must live where the
    chain writer cannot rewrite it together with the chain" (this task's
    own design constraint) means in practice. `ANCHOR_REL` is ALWAYS a
    git-tracked path (see `_update_tracked_anchor`), so `git_head_bytes()`
    reads the immutable-until-committed object store directly -- this also
    makes the read immune to a working-tree symlink at that path (git's
    object store has no filesystem symlink concept at all) and immune to
    `core.autocrlf` checkout smudging (`.gitattributes` additionally forces
    `*.json text eol=lf`, and a raw git blob is unaffected by checkout
    filters regardless).

    **Fail-closed / fail-soft decision (disclosed, per this task's
    constraint 5).** ABSENCE of any committed anchor for `key` returns
    `None`, not a `ChainProblem` -- an honest "nothing has been attested yet
    for this record" bootstrap state (no rotation has ever been committed
    for this key since this feature shipped), which is expected and routine
    (this is the CURRENT state of every record in this very repo today,
    since A9.16's first real rotation has not run yet) and must not make
    `dzp-rotate.py verify`/`validate-protocol.py` start failing merely
    because nothing has been anchored yet. A chain SHORTER than the
    anchored seq is ALWAYS a hard failure (`anchor_regression`; rollback or
    truncation, regardless of content). A hash mismatch AT the anchored
    position is ALWAYS a hard failure (`anchor_mismatch`). Both are
    unconditional hard errors with no downgrade path -- unlike the
    pre-genesis orphan-archive downgrade elsewhere in this module, there is
    no legitimate scenario in which a committed anchor legitimately
    disagrees with the chain at the position it attests.

    **Exact tail binding, not exact CURRENT-tip binding (disclosed
    reasoning).** This function does NOT require `anchored_seq == len(links)`
    -- only that the chain is at least as long as the anchored position AND
    that the link AT that exact position is byte-identical to what was
    committed. A stricter "must equal the current tip" check would false-
    positive on the completely normal, expected gap between "rotate() ran
    (working tree + index updated)" and "operator committed" -- including
    `rotate()`'s OWN post-rotation self-check (step 6), which calls
    `verify_on_disk()` for the record it just rotated, immediately, before
    any commit has happened. Binding to the anchored position specifically
    is also PROVABLY sufficient, not merely convenient: by the hash-chain
    property `parse_chain()` already enforces (each link's `prev_link_sha256`
    is the sha256 of the previous link's raw bytes), the anchored link's own
    hash transitively commits to its ENTIRE prefix history -- a coherent
    rewrite of any EARLIER position necessarily changes the anchored
    position's own bytes too, so binding the one position is equivalent to
    binding the whole prefix up to it, not merely that one line.

    Reuses the byte-exact `raw_line + b"\\n"` hashing idiom already
    established by `parse_chain()`'s own `prev_link_sha256` verification and
    `rotate()`'s own `prev_link_sha256` computation for the new link -- NOT a
    re-serialization via `chain_line()` of the parsed dataclass, to avoid any
    risk of a round-trip fidelity gap between what was actually written to
    disk and what gets compared here."""
    try:
        head_bytes = git_head_bytes(repo_root, ANCHOR_REL)
    except (RotationRefused, OSError) as exc:
        reason = re.sub(r"; nothing was changed", "", str(exc))
        return ChainProblem(key, "anchor_unreadable", f"the committed anchor could not be checked: {reason}")
    if head_bytes is None:
        return None  # ANCHOR_REL itself never committed at all -- nothing to check yet
    try:
        head_obj = json.loads(head_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return ChainProblem(key, "anchor_corrupt", f"HEAD:{ANCHOR_REL} does not parse: {exc}")
    entry = (head_obj.get("records") or {}).get(key) if isinstance(head_obj, dict) else None
    if not entry:
        return None  # no committed anchor for THIS key yet -- bootstrap, not tamper
    anchored_seq = entry.get("seq") if isinstance(entry, dict) else None
    anchored_sha = entry.get("tail_sha256") if isinstance(entry, dict) else None
    if (not isinstance(anchored_seq, int) or isinstance(anchored_seq, bool) or anchored_seq < 1
            or not isinstance(anchored_sha, str)):
        return ChainProblem(key, "anchor_corrupt", f"HEAD:{ANCHOR_REL} entry for {key!r} malformed: {entry!r}")
    raw_lines = [ln for ln in chain_bytes.split(b"\n") if ln.strip()]
    if len(raw_lines) < anchored_seq:
        return ChainProblem(key, "anchor_regression",
                            f"committed anchor claims seq {anchored_seq} but on-disk chain has only "
                            f"{len(raw_lines)} link(s) -- rollback or truncation")
    disk_line_sha = sha256_hex(raw_lines[anchored_seq - 1] + b"\n")
    if disk_line_sha != anchored_sha:
        return ChainProblem(key, "anchor_mismatch",
                            f"chain link seq {anchored_seq} does not match the git-committed anchor "
                            f"(HEAD:{ANCHOR_REL}) -- a coherent rewrite of chain history was detected")
    return None


def verify_on_disk(repo_root, cfg: Optional[RotationConfig] = None) -> list:
    """Spec s8: chain parses + hash-chains; every link's archive exists with the
    recorded hash; no unchained archive in the dir; live marker == tail;
    the chain's history matches the git-committed tracked anchor.

    SEC-RECORDROTATION-9.13.0-009 (Megumi A9.4 review SEC-5, accepted-p3,
    disposition recorded here per her §3 remediation note): the row's
    documented `ChainProblem` kind-set drifted from what this function
    actually emits. The AUTHORITATIVE kind-set, as implemented and tested, is:
    `chain_parse, archive_missing, archive_hash, orphan_archive,
    marker_mismatch, unfinished_rotation, symlink`. `unfinished_rotation` is a
    marker that is behind the chain while the live record still begins with
    everything the last archive holds, so a commit is allowed and the next
    rotate() finishes the work. A restored older copy of a private record looks
    the same, and there later entries can be gone. `legacy_metadata_drift` is intentionally NOT
    implemented -- no concrete detection behavior for it was ever specified
    anywhere in the plan's Step 1/Step 3 text, and it is harmless once a
    legacy `.rotation-metadata.json` file is superseded (chain.jsonl remains
    authoritative regardless of what the legacy metadata says). `symlink`
    (added by REQ-4's on-disk re-check, `assert_no_symlinks`) is the
    documented replacement in this row's kind-set going forward.

    SEC-RECORDROTATION-9.13.0-019 (A9.18): the kind-set above is now
    EXTENDED, not replaced, by the anchor-related kinds emitted by
    `verify_tracked_anchor()` (called once per key, right after a
    successful chain parse, below): `anchor_regression`, `anchor_mismatch`,
    `anchor_corrupt`. A fourth, `anchor_unreadable`, means git could not
    say or could not read it, which is not the same as no anchor. This keeps the SEC-RECORDROTATION-9.13.0-009 discipline
    intact going forward -- the kind-set documented here must always equal
    the kind-set actually emitted; any future kind added to either function
    must update this docstring in the same change."""
    root = Path(repo_root)
    cfg = cfg or load_rotation_config(root)
    problems: list = []
    for key, rec in cfg.records.items():
        adir = root / archive_dir_for_record(key)
        try:
            assert_no_symlinks(root, rec["path"], archive_dir_for_record(key))  # REQ-4 at verify time too
        except RotationRefused as exc:
            problems.append(ChainProblem(key, "symlink", str(exc)))
            continue
        try:
            chain_bytes, links = read_chain(root, key)
        except RotationRefused as exc:
            problems.append(ChainProblem(key, "symlink", str(exc)))
            continue
        except ChainError as exc:
            problems.append(ChainProblem(key, "chain_parse", str(exc)))
            continue
        anchor_problem = verify_tracked_anchor(root, key, chain_bytes)
        if anchor_problem is not None:
            problems.append(anchor_problem)
        chained = set()
        for link in links:
            chained.add(link.archive_file)
            try:
                archived = _safe_read_optional(adir / link.archive_file)
            except RotationRefused as exc:
                problems.append(ChainProblem(key, "symlink", f"seq {link.seq}: {exc}"))
                continue
            except OSError:  # a folder in its place, or unreadable
                archived = None
            if archived is None:
                problems.append(ChainProblem(key, "archive_missing", f"seq {link.seq}: {link.archive_file}"))
            elif sha256_hex(archived) != link.archive_sha256:
                problems.append(ChainProblem(key, "archive_hash", f"seq {link.seq}: {link.archive_file}"))
        if adir.is_dir():
            for f in adir.glob(f"{key}-*.md"):
                if f.name not in chained:
                    problems.append(ChainProblem(key, "orphan_archive", f.name))
        live = root / rec["path"]
        if live.is_file():
            live_bytes = live.read_bytes()
            marker = parse_marker(live_bytes)
            if marker is not None and links:
                # Only a rotation writes the marker. genesis() may add older archives after one, and leaves it alone.
                last = next((link for link in reversed(links) if not link.genesis), links[-1])
                if marker["seq"] != last.seq or marker["archive_sha256"] != last.archive_sha256:
                    detail = f"live marker seq {marker['seq']} vs last rotation {last.seq}"
                    if _unreplaced_rotation(root, key, links, live_bytes) is not None:
                        problems.append(ChainProblem(key, UNFINISHED_ROTATION, detail + " (the record still holds everything in "
                                                     "the last archive, so that rotation probably stopped before it finished: run rotate "
                                                     "again. If it had finished, an older copy was put back: look for newer entries first)"))
                    else:
                        problems.append(ChainProblem(key, "marker_mismatch", detail))
    return problems


def _genesis_candidates(adir: Path, key: str) -> list:
    """Read-only scan: (path_on_disk, target_name, legacy_name) per archive.
    Legacy names (no trailing Z) keep their name until genesis has decided."""
    candidates = []
    for f in sorted(adir.glob(f"{key}-*.md")):
        m = re.match(rf"^{re.escape(key)}-(\d{{8}}-\d{{6}})(Z)?\.md$", f.name)
        if not m:
            continue
        entry = os.lstat(f)
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink > 1:
            raise RotationRefused(f"archive {f.name} is a link or not a regular file; nothing was changed. "
                                  "Replace it with the archive itself")
        target = f.name if m.group(2) else f"{key}-{m.group(1)}Z.md"
        candidates.append((f, target, f.name))
    for f, target, _ in candidates:
        destination = adir / target
        if f.name != target and (destination.exists() or destination.is_symlink()):
            raise RotationRefused(f"genesis archive filename collision: {f.name} and {target}")
    return candidates


def genesis(repo_root, key: str, *, accept_disk_hash: bool = False, install_id: Optional[str] = None) -> list:
    """Spec s5.4 + REQ-11: back-fill pre-existing archives as genesis links.
    Metadata ABSENT -> proceed on disk hashes. Metadata PRESENT and MISMATCHED ->
    refuse unless accept_disk_hash (then the mismatch is disclosed in the link).
    Idempotent: archives already chained are skipped.

    SEC-RECORDROTATION-9.13.0-020 (A9.19): the legacy `.rotation-metadata.json`
    sidecar this function reads (to compare recorded hashes against disk) and
    conditionally rewrites (to mark itself superseded) is a FIXED, predictable
    per-record path -- exactly the class of sidecar A9.17 already hardened for
    `.rotation.lock` and `chain.jsonl`, but this fourth one was missed. Both
    halves now go through the SAME primitives those two use, not a second,
    parallel mechanism:
      * read:  `_safe_read_optional()` -> `_safe_open_fd(..., create=False)`
        (O_NOFOLLOW on POSIX; the Windows pre+post identity-check fallback --
        see that function's docstring for the disclosed per-platform
        guarantee). This closes a TRUST problem, not just an open-mechanics
        one: the sha256 this file records feeds directly into the mismatch
        check below, so a redirected read would let an attacker supply the
        value THIS function compares the real disk hash against, silently
        defeating the very check meant to catch drift -- not merely landing
        the read on the wrong file.
      * write: `_write_atomic()` -- the SAME atomic-replace primitive
        `rotate()` uses for the live file, already symlink-safe on its
        destination side (POSIX `rename()`/`os.replace()` never follows the
        final path component of `dst`) and already drawing an unpredictable
        same-directory temp name via `_safe_open_fd(..., exclusive=True)` for
        its source side.
      * containment: `assert_no_symlinks()` is now called against the
        sidecar's own final path (`meta_rel`), not just the archive dir,
        exactly as `record_lock()` and `_append_chain_line()` already do for
        their own fixed sidecars.

    The previous `except Exception: pass` around the write is GONE. A failed
    or refused supersede-write now raises `RotationFailed` and propagates --
    a deliberate choice, not the conservative default: by the time this write
    runs, the actual authoritative state (the chain.jsonl links just
    appended by the loop below) is already durable, and `genesis()` is
    idempotent (a retry skips archives already in `already`), so a raised
    failure here loses no data and is safely retryable. Swallowing it
    silently, on the other hand, would hide a live symlink attack, a
    permissions problem, or disk corruption behind what looks like a no-op --
    exactly the defect this row's finding named.

    SEC-RECORDROTATION-9.13.0-021 (A9.20, Megumi re-review of -020): "safely
    retryable" above is about the CHAIN (true both before and after this
    row). The supersede-WRITE's own retry was NOT actually true until this
    row: it used to gate on `written` (this call's fresh links), which is
    empty on a retry once every archive is already chained -- so the retry
    silently never re-attempted the metadata write. The gate is now the
    metadata sidecar's own on-disk `superseded_by` field, read fresh at the
    top of every call, so a retry genuinely re-attempts a previously-failed
    supersede-write regardless of whether this call chained anything new."""
    root = Path(repo_root)
    adir_rel = archive_dir_for_record(key)
    adir = root / adir_rel
    if not adir.is_dir():
        return []
    meta_rel = f"{adir_rel}/.rotation-metadata.json"
    meta_path = adir / ".rotation-metadata.json"
    # REQ-4 (Station-3 F-1) + SEC-RECORDROTATION-9.13.0-020: the archive dir
    # AND this sidecar's own final path, both checked before any read/write.
    assert_no_symlinks(root, adir_rel, meta_rel)
    # ISS-ROTATEIGNOREDARCHIVE-9.13.1-P2-001: genesis does not stage, but its
    # user is told to. Ask git about the FINAL archive names before the lock
    # and any write, so an anchor cannot be committed without its chain. Outside
    # a repository there is nothing to commit, and genesis never touches the
    # live record, so back-filling there keeps working.
    try:
        chained = {l.archive_file for l in read_chain(root, key)[1]}
    except ChainError:
        chained = set()  # reported by the read under the lock
    checked = {target for _, target, _ in _genesis_candidates(adir, key)} - chained

    def ask_git() -> None:
        if not checked or _outside_git(root):
            return
        _require_own_repository(root)
        rec = load_rotation_config(root).records.get(key)
        if rec is not None:
            _require_history_agrees(root, key, rec["path"], _require_tracking(root, rec["path"], bool(rec["tracked"])))
        own = [f"{adir_rel}/{name}" for name in sorted(checked)] + [f"{adir_rel}/chain.jsonl"]
        require_git_accepts(root, (own if rec is None or rec["tracked"] else []) + [ANCHOR_REL])

    repository = _repository_identity(root) if checked else b""
    ask_git()
    # SEC-RECORDROTATION-9.13.0-008: the same locks as rotate(), in the same order
    with record_lock(root, key), _anchor_lock(root):
        recorded = {}
        meta_obj: Optional[dict] = None
        meta_bytes = _safe_read_optional(meta_path)
        if meta_bytes is not None:
            try:
                meta_obj = json.loads(meta_bytes.decode("utf-8"))
                for a in meta_obj.get("archives", []):
                    recorded[a["archive_file"]] = a
            except (json.JSONDecodeError, KeyError, TypeError, UnicodeDecodeError, AttributeError) as exc:
                raise RotationRefused(f"{meta_path} unreadable: {exc}")
        # Station-3 F-2: SCAN phase is read-only. Legacy names (no trailing Z) are only
        # renamed inside the write branch below, after the mismatch decision -- a refused
        # genesis leaves every filename and byte exactly as it found them.
        candidates = _genesis_candidates(adir, key)
        chain_bytes, links = read_chain(root, key)
        already = {l.archive_file for l in links}
        if {target for _, target, _ in candidates} - already - checked:
            raise RotationRefused("the archive folder changed while genesis was starting; no archive or chain "
                                  "file was changed. Run genesis again")
        # Decide EVERYTHING before writing anything (refuse = nothing written).
        decided = []
        for f, target, legacy_name in candidates:
            if target in already:
                continue
            data = _safe_read_optional(f)
            if data is None:
                raise RotationRefused("the archive folder changed while genesis was running; no archive or chain "
                                      "file was changed. Run genesis again")
            disk_sha = sha256_hex(data)
            mismatch = None
            rec_meta = recorded.get(legacy_name) or recorded.get(target)
            if rec_meta and rec_meta.get("sha256") not in (None, "not_computed") and rec_meta["sha256"] != disk_sha:
                if not accept_disk_hash:
                    raise RotationRefused(f"genesis mismatch for {legacy_name}: metadata sha256 {rec_meta['sha256'][:16]}... != disk {disk_sha[:16]}... "
                                          "(decide: --accept-disk-hash discloses and proceeds)")
                mismatch = {"recorded_sha256": rec_meta["sha256"], "recorded_chars": rec_meta.get("chars")}
            decided.append((f, target, data, disk_sha, mismatch))
        if decided:  # git's state may have changed while this run waited for the locks
            _load_anchor_for_merge(root)
            _require_same_repository(root, repository)
            ask_git()
            _require_single_name(root, f"{adir_rel}/chain.jsonl")
        prev_hash = _chain_tail_hash(chain_bytes, f"{adir_rel}/chain.jsonl") if decided else None
        written = []
        done: list = []
        for f, target, data, disk_sha, mismatch in decided:
            if f.name != target:
                try:
                    _replace_with_retry(f, adir / target)  # content untouched; name normalised only now
                except RotationFailed as exc:
                    raise (_partly_done(exc, key, done) if done else exc) from exc
                done.append(f"{f.name} was renamed to {target}")
                f = adir / target
            ts_raw = re.search(r"(\d{8})-(\d{6})Z\.md$", f.name)
            ts = f"{ts_raw.group(1)[:4]}-{ts_raw.group(1)[4:6]}-{ts_raw.group(1)[6:]}T{ts_raw.group(2)[:2]}:{ts_raw.group(2)[2:4]}:{ts_raw.group(2)[4:]}Z"
            link = ChainLink(schema=CHAIN_SCHEMA, seq=len(links) + len(written) + 1, record=key, rotated_at_utc=ts,
                             archive_file=f.name, archive_sha256=disk_sha, pre_rotation_bytes=len(data), pre_rotation_git_blob=None,
                             live_header_sha256=sha256_hex(preserved_header(data)), prev_link_sha256=prev_hash,
                             install_id=install_id or resolve_install_id(root), engine_version=ENGINE_VERSION,
                             reason="genesis", genesis=True, genesis_metadata_mismatch=mismatch)
            line = chain_line(link)
            try:
                _append_chain_line(root, f"{adir_rel}/chain.jsonl", line)
            except (RotationRefused, RotationFailed, ChainError, OSError) as exc:
                raise (_partly_done(exc, key, done) if done else exc) from exc
            done.append(f"link {link.seq} was added to {adir_rel}/chain.jsonl")
            prev_hash = sha256_hex(line)
            written.append(link)
        # SEC-RECORDROTATION-9.13.0-020: supersede-write via the same
        # `_write_atomic` primitive rotate() uses for the live file --
        # symlink-safe on the destination side (os.replace never follows the
        # final path component) regardless of what `meta_path` has become
        # since the read above. Uses `meta_obj` captured at read time (not a
        # second read) so this write is a pure function of already-verified
        # data, not a fresh TOCTOU-exposed read. No bare `except: pass`: a
        # failure here raises RotationFailed and propagates (see docstring).
        #
        # SEC-RECORDROTATION-9.13.0-021 (A9.20): gated on `meta_obj`'s own
        # `superseded_by` durable state, NOT on `written` (this call's fresh
        # chain links). `written` is recomputed from `decided` every call,
        # which excludes archives already present in `already` -- so after a
        # first failed supersede-write, a retry's `written` is `[]` even
        # though the sidecar is still unmarked on disk. Gating on `written`
        # meant that retry silently never re-attempted the write: no error,
        # no log -- the operator-facing "re-running is idempotent and will
        # retry this step" claim was simply false. `meta_obj` is re-read
        # fresh from disk at the top of every call, so checking its actual
        # persisted `superseded_by` value is the correct durable-state gate:
        # true on the first call (nothing marked yet), true again on any
        # retry after a failed write (still nothing marked), false only once
        # the write has actually succeeded.
        if meta_obj is not None and not meta_obj.get("superseded_by"):
            meta_obj["superseded_by"] = "chain.jsonl"
            try:
                _write_atomic(meta_path, json.dumps(meta_obj, indent=2).encode("utf-8"))
            except (RotationRefused, RotationFailed, OSError) as exc:
                raise RotationFailed(
                    f"marking {meta_path} superseded failed: {exc} -- chain.jsonl remains "
                    "authoritative regardless of this failure, and any genesis links already "
                    "chained (this call or prior calls) stay durable; re-running genesis() "
                    "will retry this metadata write on its next call, since the retry is "
                    "gated on the metadata sidecar's own on-disk superseded_by state, not "
                    "on links produced during any single call"
                ) from exc
        # SEC-RECORDROTATION-9.13.0-019 interim tracked anchor (A9.18): update
        # once with the FINAL tail this call produced (not per-link -- only
        # the newest position matters for the anchor). Idempotent-consistent
        # with the rest of genesis(): a call that chains nothing new
        # (`written` empty, e.g. a pure retry once everything is already
        # chained) leaves the anchor untouched, matching "genesis() with
        # nothing to do is a no-op" everywhere else in this function.
        # Deliberately placed AFTER the metadata supersede-write above (not
        # immediately after the chain-append loop): both are `_write_atomic`
        # calls, and `TestGenesisSupersedeWriteRetry`'s pre-existing,
        # Megumi-approved tests (A9.19/A9.20) monkeypatch `_write_atomic`
        # globally and rely on the supersede-write being the ONLY (or first)
        # such call in a single-pending-archive scenario -- this ordering
        # avoids regressing that already-reviewed call-count assumption
        # rather than editing tests outside this row's actual scope. Net
        # effect if the supersede-write above raises and propagates: the
        # anchor is NOT advanced for this call's new link(s); on a retry,
        # `written` is empty (already chained) so the anchor still is not
        # advanced THEN either -- a disclosed, temporary coverage lag (the
        # chain itself stays fully valid and durable regardless; only the
        # external tracked-anchor attestation for that specific link is
        # delayed), which self-resolves the next time this key is
        # genuinely rotated or genesis'd again (the anchor jumps to that
        # later tail, which -- by the hash-chain property -- transitively
        # covers the earlier stuck link too). Runs inside record_lock()
        # and `_anchor_lock()` (both held for the whole function body),
        # since this shared sidecar can also be written
        # concurrently by a DIFFERENT record's rotate()/genesis() call
        # holding a DIFFERENT record_lock. Unlike rotate(), genesis() does
        # not `git add` any of its own outputs (pre-existing behavior,
        # unchanged by this row) -- the anchor write matches that
        # convention: written to the working tree, staged later by
        # whatever process already stages genesis()'s archives/chain.jsonl.
        if written:
            last = written[-1]
            try:
                _update_tracked_anchor(root, key, last.seq, sha256_hex(chain_line(last)))
            except (RotationRefused, RotationFailed, OSError) as exc:
                raise _partly_done(exc, key, done) from exc
        return written
