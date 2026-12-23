#!/usr/bin/env python3
"""
Protected-document APPEND-ONLY enforcement guard (FEAT-GUARD-001).

CLAUDE.md classifies three files as PROJECT DOCUMENTS that are NEVER overwritten —
only appended to (history is permanent project memory):

  - .protocol-state/dev-notes.md        (Yuuji implementation log)
  - .protocol-state/security-review.md  (Megumi security findings)
  - .dzp-domain/domain.record.md        (Gojo + Sukuna strategic notes)

That rule was procedural only. On 2026-06-16 a full-file rewrite silently condensed
~366 lines of security-review.md history (recoverable only because it was uncommitted).
This guard makes the invariant MECHANICAL at pre-commit time: the committed (HEAD)
content of each protected doc must be a byte-PREFIX of the staged content.

  - pure append            -> OK (HEAD content preserved as prefix)
  - unchanged / equal      -> OK
  - first creation (no HEAD)-> OK
  - mid-file change        -> BLOCK
  - net deletion / shrink  -> BLOCK

Override (emergency restore ONLY -- rotation no longer needs this override):
set DZP_ALLOW_PROTECTED_REWRITE=1. The override is loud and intentional — it
warns and allows.

FEAT-RECORDROTATION-9.13.0-001 (A9.6, single shared verifier, REQ-1): a shrink
that is a hash-proven, chain-verified rotation (produced by
`.protocol-state/rotation.py`'s engine and staged via `scripts/dzp-rotate.py`)
is NOT a violation of the append-only invariant -- it is accepted via
`rotation.verify_chain_link()` (imported, never reimplemented) and logged as
`ROTATION ACCEPTED`, with no override needed. REQ-16: each protected path is
evaluated independently, so a legal rotation of one record never masks a real
violation on another. See `_legal_rotation()` / `find_violations_detailed()`
below.

Config surface (FEAT-GUARD-001 Phase 1):
  Add a `protected_documents` block to protocol.config.yaml to customize:
    protected_documents:
      enabled: true                         # false = no-op (exit 0)
      paths:
        - .protocol-state/dev-notes.md
        - .protocol-state/security-review.md
        - .dzp-domain/domain.record.md
      override_env: DZP_ALLOW_PROTECTED_REWRITE

  If the block is absent, the guard falls back to the hardcoded PROTECTED_DOCS
  constant.  On any config error the guard also falls back to hardcoded defaults
  (fail-safe, never fail-open).

SEC-GUARD-002 (CRLF normalization):
  The byte-prefix check normalizes both sides by stripping \\r before comparison
  so a working-tree CRLF append (repos lacking text=auto) never false-positives.

SEC-TOJI-102 (mechanical fabrication tripwire for the Toji audit-log stub):
  Toji (protocol/toji.agent.md Section 1.3.4) appends a standardized one-line
  "[TOJI AUDIT LOG]" stub to dev-notes.md and security-review.md after writing
  a full report to audits/<filename>.md. That tripwire was behavioral only —
  nothing verified the referenced report actually existed, so a forged stub
  was trivial to commit. This guard mechanizes it: for every NEWLY-ADDED
  staged line (never pre-existing/committed content) matching the
  "[TOJI AUDIT LOG]" format in dev-notes.md or security-review.md, the
  "full report: <path>" reference must resolve to a real file (on disk,
  staged in the index, or tracked in HEAD) or the commit is blocked.

  Override (legit exceptional case): set DZP_ALLOW_TOJI_STUB_UNVERIFIED=1.
  Separate from DZP_ALLOW_PROTECTED_REWRITE because this checks report
  *existence*, not the append-only byte-prefix invariant. The bypass is
  always printed to stderr — never silent.

Toji AI-001 (full stub grammar validation, Sukuna Block B5, v9.10.1):
  SEC-TOJI-102 above (and the AI-001 scoped fix that normalizes a backticked
  report path) only ever validated the "full report: <path>" field's
  EXISTENCE. Toji's own AI-001 finding (`audits/2026-07-18-toji-dzp-9-10-0-
  audit.md`) observed that the guard "does not validate the scope, counts,
  signature suffix, duplicate audit identifier, extension agreement, or full
  stub grammar" -- demonstrated by the two REAL committed stubs whose
  `scope:` value ("v9.10.0-idgov-full-audit (design+impl+review+go-live)")
  contains dots, spaces, parentheses, and a plus sign despite the mandatory
  `[a-z0-9-]+` safe-slug rule (protocol/toji.agent.md Section 1.3.4).

  This guard now validates every NEWLY-ADDED "[TOJI AUDIT LOG]" line against
  the FULL standardized grammar:

    > [TOJI AUDIT LOG] YYYY-MM-DD · scope: <safe-slug> · findings: N (C/H/M/L)
      · full report: <path> · —Toji (Sentinel) vX.Y.Z

  A line containing the TOJI_STUB_MARKER that does NOT match this grammar is
  now a MALFORMED STUB and BLOCKS the commit outright (fail-closed) -- this
  supersedes the prior "fails soft on parse ambiguity" behavior for a
  stub-like-but-unparseable line (AI-001's explicit recommendation: "Reject
  malformed marker lines instead of failing soft on parse ambiguity").
  A grammar-conforming stub is then further checked for:
    - a real calendar date (not just YYYY-MM-DD shape -- e.g. month 13 fails)
    - findings arithmetic: N must equal C+H+M+L
    - report path extension in _TOJI_STUB_ALLOWED_EXTENSIONS (.md/.docx, per
      Section 1.3.4: "<ext> MUST match the actual extension... md or docx")
    - report path existence (reusing the existing SEC-TOJI-102 check)
    - per-file (date, scope) uniqueness against every stub ALREADY PRESENT IN
      HEAD for that same protected file (a duplicate committed audit
      identifier is a violation), plus against other newly-added stubs in
      the SAME commit

  CRITICAL SCOPING (unchanged from SEC-TOJI-102): only NEWLY-ADDED staged
  content is ever validated -- a pre-existing, already-committed stub
  (including the two real 2026-07-18 stubs whose scope violates the
  safe-slug rule) is NEVER retroactively re-validated or re-blocked by a
  later, unrelated commit; it is permanent history. As of the P1 fix below,
  "newly-added" is now determined by an exact per-line text comparison
  against HEAD (see _existing_stub_line_identifiers), not by the
  byte-offset tail slice _added_lines() used to compute.

P1 (Megumi Tier-3 bundle review, v9.10.1): stub-marker splice bypass, FIXED.
  _added_lines() (still defined below, no longer called by
  find_toji_stub_violations) computed the newly-staged tail as a byte-OFFSET
  slice of the staged content (staged_norm[len(head_norm):]). When HEAD does
  NOT end with a trailing newline, a two-commit sequence could SPLICE a
  forged stub across the commit boundary: commit 1 appends a PARTIAL marker
  with no trailing newline (e.g. "> [TOJI AUDIT LO", not yet a complete
  "[TOJI AUDIT LOG]" substring -- nothing is flagged, commit passes clean);
  commit 2's staged bytes then complete that SAME physical line (e.g.
  "G] ... full report: <missing> ..."). The byte-offset tail computed for
  commit 2 starts MID-LINE at "G]" and never contains the literal marker
  text -- so the stub scan skipped it entirely, and a complete, well-formed-
  looking forged stub (referencing a report that does not exist) landed
  with ZERO warning.

  Fix (Megumi option (a)): find_toji_stub_violations now scans the FULL
  staged content (every line split from the whole normalized staged text,
  not just the byte-offset tail) for TOJI_STUB_MARKER lines, and exempts a
  line from re-validation ONLY when its exact (normalized) text was already
  present, byte-for-byte, as a line in HEAD -- i.e. genuinely unchanged
  history. _existing_stub_line_identifiers() is the identity function
  backing this exemption: "identity" is simply the full normalized line
  text, which works uniformly for well-formed AND malformed historical
  lines alike (no (date, scope) parsing required, so it is inherently
  robust for a malformed line that has no parseable scope field -- it
  "falls back" to the full line trivially, by construction). This is
  deliberately a DIFFERENT, coarser identity than _existing_stub_identifiers
  (date, scope) below, which remains dedicated to the semantic
  duplicate-audit-identifier check -- a NEW stub whose (date, scope) merely
  MATCHES an old one (but whose full line text differs, e.g. a different
  referenced report) is correctly NOT exempted by the per-line check and
  still surfaces as a "duplicates an existing audit identifier" violation.

  Same override: DZP_ALLOW_TOJI_STUB_UNVERIFIED=1 remains the single
  break-glass for this whole stub-guard family (existence, grammar, AND
  the splice bypass above).

Exit codes: 0 = clean (or overridden / disabled), 1 = violation(s) blocking commit.
"""

from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

PROTECTED_DOCS: tuple[str, ...] = (
    ".protocol-state/dev-notes.md",
    ".protocol-state/security-review.md",
    ".dzp-domain/domain.record.md",
)

OVERRIDE_ENV = "DZP_ALLOW_PROTECTED_REWRITE"

# SEC-GUARD-004: maximum config file size before _load_config falls back to
# hardcoded constants (fail-SAFE).  protocol.config.yaml is a small YAML file;
# 1 MB is a generous upper bound that no legitimate config should exceed.
_MAX_CONFIG_BYTES = 1_000_000


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def _load_config(config_path: Path) -> Optional[dict]:
    """Load and return the `protected_documents` section from config_path.

    Returns None if the file does not exist, does not have the key, or any
    error occurs — caller falls back to hardcoded constants.

    SEC-GUARD-004: if the file on disk exceeds _MAX_CONFIG_BYTES, skip loading
    and return None (fail-SAFE fallback).  protocol.config.yaml is a small YAML
    file; a multi-MB payload is never legitimate and should not be read.
    """
    if not config_path.is_file():
        return None
    # SEC-GUARD-004: size guard — reject oversized configs before reading
    try:
        if config_path.stat().st_size > _MAX_CONFIG_BYTES:
            return None
    except OSError:
        return None
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    try:
        with config_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        block = raw.get("protected_documents")
        if not isinstance(block, dict):
            return None
        return block
    except Exception:  # noqa: BLE001 — any YAML/IO error -> fall back
        return None


def _resolve_config_path(repo_root: Path, config_path: Optional[Path]) -> Path:
    """Return the effective config path: explicit arg > repo_root/protocol.config.yaml."""
    if config_path is not None:
        return config_path
    return repo_root / "protocol.config.yaml"


def _effective_settings(
    repo_root: Path,
    config_path: Optional[Path],
) -> tuple[bool, tuple[str, ...], str]:
    """Return (enabled, protected_paths, override_env_name) from config or hardcoded fallback."""
    cfg_file = _resolve_config_path(repo_root, config_path)
    block = _load_config(cfg_file)

    if block is None:
        # Fall back to hardcoded constants — fail-safe
        return True, PROTECTED_DOCS, OVERRIDE_ENV

    enabled: bool = bool(block.get("enabled", True))

    # M2 (CodeRabbit PR#99): validate that `paths` is a list of non-empty strings.
    # A scalar (str/int/None/bool) must NOT be iterated — a string would be walked
    # character-by-character, silently replacing real paths with single-char entries
    # and effectively disabling enforcement. A non-list scalar crashes on iteration.
    # Any element that is not a str also triggers the fallback (fail-SAFE).
    # When validation fails, fall back to PROTECTED_DOCS (never fail-open).
    raw_paths = block.get("paths")
    if isinstance(raw_paths, (list, tuple)):
        valid = True
        parsed = []
        for p in raw_paths:
            if not isinstance(p, str):
                valid = False
                break
            s = p.strip()
            if s:
                parsed.append(s)
        paths: tuple[str, ...] = tuple(parsed) if valid else PROTECTED_DOCS
    else:
        # scalar (str, int, None, bool, …) — fall back to hardcoded constants
        paths = PROTECTED_DOCS

    override_env: str = str(block.get("override_env") or OVERRIDE_ENV)

    # If config provided no paths, fall back to hardcoded paths (but respect enabled flag)
    if not paths:
        paths = PROTECTED_DOCS

    return enabled, paths, override_env


# ---------------------------------------------------------------------------
# Core comparison logic (SEC-GUARD-002: CRLF-normalizing prefix check)
# ---------------------------------------------------------------------------


def _normalize(data: bytes) -> bytes:
    """Strip all \\r bytes for cross-platform line-ending normalization."""
    return data.replace(b"\r", b"")


def is_append_only(old: bytes, new: bytes) -> bool:
    """True iff `old` is a normalized byte-prefix of `new` (pure append; equal counts).

    SEC-GUARD-002: both sides are normalized (\\r stripped) before comparison so a
    working-tree CRLF append to a LF-HEAD doc is not falsely reported as a violation.
    """
    return _normalize(new).startswith(_normalize(old))


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git_show(repo_root: Path, ref_path: str) -> Optional[bytes]:
    """Return the raw bytes of `git show <ref_path>`, or None if it does not exist."""
    proc = subprocess.run(
        ["git", "show", ref_path],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def head_blob(repo_root: Path, path: str) -> Optional[bytes]:
    """Committed (HEAD) content of `path`, or None if not tracked in HEAD."""
    return _git_show(repo_root, f"HEAD:{path}")


def staged_blob(repo_root: Path, path: str) -> Optional[bytes]:
    """Staged (index) content of `path`, or None if not present in the index."""
    return _git_show(repo_root, f":{path}")


# ---------------------------------------------------------------------------
# Violation detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RotationAccepted:
    """FEAT-RECORDROTATION-9.13.0-001: a shrink that verified as a legal,
    hash-proven chain-link rotation. Purely informational (drives the
    `ROTATION ACCEPTED` stderr line and the `gate.rotation_accepted` SIEM
    event) -- it never affects the exit code."""

    path: str
    key: str
    seq: int
    archive_file: str
    archive_sha256: str


def _rotation_module():
    """REQ-1 (single shared verifier): import `.protocol-state/rotation.py`
    rather than reimplementing any of its legality logic here."""
    state = Path(__file__).resolve().parent.parent / ".protocol-state"
    if str(state) not in sys.path:
        sys.path.insert(0, str(state))
    import rotation  # noqa: WPS433 -- the ONE shared verifier (REQ-1)

    return rotation


# The archive folders, spelled out so an install without the rotation engine can still commit. A test keeps the list
# equal to rotation.ARCHIVE_DIRS. The domain record is normally git-ignored; an install that commits it gets the same
# protection, decided by what is in HEAD and not by the `tracked:` setting (ISS-DOMAINARCHIVEGUARD-9.13.1-P3-001).
_ARCHIVE_DIRECTORIES = (
    ".protocol-state/archive/dev-notes", ".protocol-state/archive/security-review", ".dzp-domain/archive",
)
_DOMAIN_CHAIN = ".dzp-domain/archive/chain.jsonl"


def changed_historical_archives(repo_root: Path) -> list[str]:
    """Return previously chained archives whose index blob or mode changed."""
    manifests = {
        directory: head_blob(repo_root, f"{directory}/chain.jsonl") for directory in _ARCHIVE_DIRECTORIES
    }
    manifests = {directory: blob for directory, blob in manifests.items() if blob is not None}
    if not manifests:
        # No record was ever rotated here, so an install without the rotation engine can still commit.
        return []
    rot = _rotation_module()
    archived = {
        f"{directory}/{link.archive_file}" for directory, blob in manifests.items() for link in rot.parse_chain(blob)
    }
    if not archived:
        return []
    changed = subprocess.run(
        ["git", "diff", "--cached", "--no-renames", "--name-only", "-z", "--"],
        cwd=repo_root, capture_output=True, check=True,
    ).stdout.split(b"\0")
    return sorted(path for path in archived if path.encode("utf-8") in changed)


def _legal_rotation(repo_root: Path, path: str, head: bytes, staged: bytes) -> Optional["RotationAccepted"]:
    """FEAT-RECORDROTATION-9.13.0-001 (spec s7): a shrink is legal iff it is a
    verified chain link. Reads ONLY the git index (staged_blob), never the
    working tree. Fails CLOSED: any error (missing rotation module, bad
    config, unexpected exception) means "not a legal rotation" -- the caller
    still treats the path as a violation."""
    try:
        rot = _rotation_module()
        cfg = rot.load_rotation_config(repo_root)
        key = next((k for k, r in cfg.records.items() if r["path"] == path), None)
        if key is None:
            return None
        rec = cfg.records[key]
        chain_rel = f"{rot.ARCHIVE_DIRS[key]}/chain.jsonl"
        staged_chain = staged_blob(repo_root, chain_rel) or b""
        head_chain = head_blob(repo_root, chain_rel) or b""
        marker = rot.parse_marker(staged)
        staged_archive = staged_blob(repo_root, marker["archive"]) if marker else None
        v = rot.verify_chain_link(
            head_live=head,
            staged_live=staged,
            staged_archive=staged_archive,
            head_chain=head_chain,
            staged_chain=staged_chain,
            record_key=key,
            record_cfg=rec,
        )
        if not v.ok:
            print(
                f"[protected-guard] {path}: not a legal rotation ({v.condition}: {v.reason})",
                file=sys.stderr,
            )
            return None
        tail = rot.parse_chain(staged_chain)[-1]
        return RotationAccepted(path, key, tail.seq, tail.archive_file, tail.archive_sha256)
    except Exception as exc:  # noqa: BLE001 -- fail CLOSED: any error means "not a legal rotation"
        print(
            f"[protected-guard] {path}: rotation check errored ({type(exc).__name__}: {exc}) -- treating as a violation",
            file=sys.stderr,
        )
        return None


def find_violations_detailed(
    repo_root: Path,
    protected: Optional[tuple[str, ...]] = None,
    config_path: Optional[Path] = None,
) -> tuple[list[str], list["RotationAccepted"]]:
    """Return (violations, rotations): the protected paths whose staged
    content breaks the append-only invariant, and the paths whose shrink was
    accepted as a hash-proven rotation chain link instead (FEAT-RECORDROTATION-
    9.13.0-001, REQ-16: each path is evaluated independently -- a legal
    rotation of one record never masks a real violation on another).

    When `protected` is None, paths are resolved from config_path (or hardcoded fallback).
    When `protected` is explicitly provided it is used as-is (for backward-compat / tests).

    SEC-GUARD-001: a staged deletion (git rm) is also a violation.  When
    staged_blob() returns None the file is absent from the index — either it
    was never tracked (not a violation) or it was removed via `git rm` (violation).
    We distinguish the two cases by checking HEAD: if the file existed in HEAD
    but is now gone from the index it was deleted, which breaks append-only.
    """
    if protected is None:
        _, protected, _ = _effective_settings(repo_root, config_path)

    violations: list[str] = []
    rotations: list[RotationAccepted] = []
    for path in protected:
        staged = staged_blob(repo_root, path)
        if staged is None:
            # File absent from index: check whether it existed in HEAD.
            head = head_blob(repo_root, path)
            if head is not None:
                # File was tracked in HEAD but is now removed from the index
                # (staged deletion via `git rm`) — this breaks append-only.
                violations.append(path)
            # else: never tracked in HEAD either -> first-absence, not a violation
            continue
        head = head_blob(repo_root, path)
        if head is None:
            continue  # first creation -> allowed
        if not is_append_only(head, staged):
            rotation = _legal_rotation(repo_root, path, head, staged)
            if rotation is None:
                violations.append(path)  # REQ-16: evaluated per path, independently
            else:
                rotations.append(rotation)
    return violations, rotations


def find_violations(
    repo_root: Path,
    protected: Optional[tuple[str, ...]] = None,
    config_path: Optional[Path] = None,
) -> list[str]:
    """Return the protected paths whose staged content breaks the append-only
    invariant. Thin wrapper over find_violations_detailed() -- see its
    docstring for the full contract, including the rotation-acceptance branch
    (FEAT-RECORDROTATION-9.13.0-001)."""
    return find_violations_detailed(repo_root, protected, config_path)[0]


# ---------------------------------------------------------------------------
# SEC-TOJI-102: Toji "[TOJI AUDIT LOG]" stub existence check
# ---------------------------------------------------------------------------

# Only these two protected records receive the standardized Toji stub check
# (per protocol/toji.agent.md Section 1.3.4 / CLAUDE.md). domain.record.md
# is out of scope for THIS mechanical check by design.
TOJI_STUB_SCOPE: tuple[str, ...] = (
    ".protocol-state/dev-notes.md",
    ".protocol-state/security-review.md",
)

TOJI_STUB_MARKER = "[TOJI AUDIT LOG]"
TOJI_STUB_OVERRIDE_ENV = "DZP_ALLOW_TOJI_STUB_UNVERIFIED"

# Matches the "full report: <path>" field in the standardized stub, e.g.:
#   ... · full report: audits/2026-07-09-toji-full-se-qa.md · —Toji ...
_TOJI_REPORT_RE = re.compile(r"full report:\s*(\S+)")

# Toji AI-001 (2026-07-18, promoted from the v9.10.1 queue -- USER-reported
# recurring operational pain): _TOJI_REPORT_RE's \S+ capture has no concept
# of markdown/prose formatting, so a report path wrapped in backticks (the
# standard style for a path reference in a stub, e.g.
# "full report: `audits/2026-07-18-toji-v9.10.0-idgov-full-audit.md`")
# captures the surrounding backticks AS PART OF the path, which then never
# matches a real file and fails the existence check even though the report
# genuinely exists -- forcing DZP_ALLOW_TOJI_STUB_UNVERIFIED every time.
# This is a SCOPED fix (strip common wrapping/trailing punctuation before
# the existence check); full stub-grammar validation is deferred to
# v9.10.1 per AI-001's own recommendation. Order matters: strip matched
# wrapping characters FIRST (a trailing ')' that pairs with a leading '('
# is wrapping, not sentence punctuation), then strip trailing sentence
# punctuation that can follow a bare or already-unwrapped path.
_TOJI_PATH_WRAP_CHARS = "`'\"()[]<>"
_TOJI_PATH_TRAILING_PUNCT_RE = re.compile(r"[.,;:]+$")


def _normalize_toji_report_ref(raw: str) -> str:
    """Strip surrounding backticks/quotes/brackets and trailing sentence
    punctuation from a captured 'full report: <path>' reference before the
    existence check. Never widens what is ACCEPTED as a path (no traversal/
    absolute-path handling here -- that stays _safe_audit_rel_path()'s job);
    this only removes formatting characters a human/Toji would never intend
    as part of the filename itself.

    Applied as a small fixed-point loop (bounded, each pass strictly
    shrinks or leaves the string unchanged, so this always terminates): a
    single wrap-strip-then-punct-strip pass leaves a dangling closer behind
    for a combined case like "`path`." (backtick-wrapped, sentence-final
    period right after the closing backtick) -- wrap-strip only removes the
    OPENING backtick there (the trailing char is '.', not in the wrap set,
    so the closing backtick is untouched on that pass), then punct-strip
    removes the trailing '.', leaving a lone trailing backtick. A second
    pass cleans that up.
    """
    normalized = raw
    for _ in range(6):
        stripped = normalized.strip(_TOJI_PATH_WRAP_CHARS)
        stripped = _TOJI_PATH_TRAILING_PUNCT_RE.sub("", stripped)
        if stripped == normalized:
            break
        normalized = stripped
    return normalized


def _added_lines(head: Optional[bytes], staged: bytes) -> list[str]:
    """Return the lines newly present in `staged` that are not part of `head`.

    SUPERSEDED (P1, v9.10.1): find_toji_stub_violations() no longer calls this
    function. Its byte-OFFSET tail-slice approach is exactly what enabled the
    stub-marker splice bypass (see the module docstring's "P1" section) — when
    `head` does not end with a trailing newline, a two-commit sequence can
    complete a partial marker line across the commit boundary, and the
    resulting tail slice starts mid-line, never containing the full marker
    text. find_toji_stub_violations() now scans the FULL staged content and
    exempts already-committed lines by exact per-line text comparison
    (_existing_stub_line_identifiers) instead. Kept defined (unused) for
    historical/API-compatibility reasons only — do not reintroduce it as the
    basis for the stub scan.

    Normalizes CRLF (consistent with is_append_only) before diffing. When the
    normalized `head` is a prefix of normalized `staged` (the expected,
    append-only case), this returns exactly the appended tail. If it is NOT a
    prefix (a mid-file rewrite — already a separate append-only violation),
    this falls back to scanning the full staged content so a forged stub
    is never silently missed; it does not raise.
    """
    staged_norm = _normalize(staged)
    head_norm = _normalize(head) if head is not None else b""
    if staged_norm.startswith(head_norm):
        tail = staged_norm[len(head_norm):]
    else:
        tail = staged_norm
    return tail.decode("utf-8", errors="replace").splitlines()


# ---------------------------------------------------------------------------
# Toji AI-001: full "[TOJI AUDIT LOG]" stub grammar validation
# ---------------------------------------------------------------------------

# protocol/toji.agent.md Section 1.3.4: "<ext> MUST match the actual
# extension of the written report file -- md or docx (Section 6.2 permits
# either format based on requestor preference)".
_TOJI_STUB_ALLOWED_EXTENSIONS = (".md", ".docx")

# Full standardized stub grammar:
#   > [TOJI AUDIT LOG] YYYY-MM-DD · scope: <safe-slug> · findings: N (C/H/M/L)
#     · full report: <path> · —Toji (Sentinel) vX.Y.Z
# The report-path group accepts an OPTIONAL surrounding backtick pair --
# Toji's natural markdown-path-reference style (see _normalize_toji_report_ref
# above; both committed real stubs use one convention or the other) -- in
# addition to a bare path, both are legitimate.
_TOJI_STUB_FULL_RE = re.compile(
    r"^\s*>\s*\[TOJI AUDIT LOG\]\s*"
    r"(?P<date>\d{4}-\d{2}-\d{2})\s*·\s*"
    r"scope:\s*(?P<scope>[a-z0-9-]+)\s*·\s*"
    r"findings:\s*(?P<total>\d+)\s*\(\s*(?P<c>\d+)/(?P<h>\d+)/(?P<m>\d+)/(?P<l>\d+)\s*\)\s*·\s*"
    r"full report:\s*(?P<report>`[^`]+`|\S+)\s*·\s*"
    r"—Toji \(Sentinel\)\s*v(?P<ver>\d+\.\d+\.\d+)\s*$"
)

# LOOSE (date, scope) extraction used ONLY for the per-file uniqueness dedup
# check against committed HEAD content. Deliberately looser than
# _TOJI_STUB_FULL_RE (which requires a safe [a-z0-9-]+ scope) so a
# pre-standardization / already-malformed HISTORICAL stub's raw scope text
# (e.g. "v9.10.0-idgov-full-audit (design+impl+review+go-live)") still
# registers as an existing identifier for dedup purposes -- a NEW stub must
# not be allowed to collide with an old malformed one's (date, scope) pair
# either, even though the old one would itself fail _TOJI_STUB_FULL_RE.
_TOJI_LOOSE_DATE_SCOPE_RE = re.compile(
    r"\[TOJI AUDIT LOG\]\s*(?P<date>\S+)\s*·\s*scope:\s*(?P<scope>[^·]+?)\s*·"
)


def _is_valid_calendar_date(date_str: str) -> bool:
    """True if `date_str` (already YYYY-MM-DD shaped by the regex) is also a
    REAL calendar date (e.g. rejects 2026-13-40)."""
    try:
        datetime.date.fromisoformat(date_str)
        return True
    except ValueError:
        return False


def _existing_stub_identifiers(head: Optional[bytes]) -> set[tuple[str, str]]:
    """Return the set of (date, scope) identifiers for every "[TOJI AUDIT
    LOG]" line already present in the COMMITTED (HEAD) content of a protected
    doc -- used only for the new-stub duplicate-identifier check. Uses the
    LOOSE extractor (see _TOJI_LOOSE_DATE_SCOPE_RE) so even a pre-existing
    malformed historical stub still counts."""
    ids: set[tuple[str, str]] = set()
    if head is None:
        return ids
    text = _normalize(head).decode("utf-8", errors="replace")
    for line in text.splitlines():
        if TOJI_STUB_MARKER not in line:
            continue
        m = _TOJI_LOOSE_DATE_SCOPE_RE.search(line)
        if m:
            ids.add((m.group("date").strip(), m.group("scope").strip()))
    return ids


def _existing_stub_line_identifiers(head: Optional[bytes]) -> set[str]:
    """Return the set of exact (normalized, stripped) "[TOJI AUDIT LOG]"
    line-texts already committed in HEAD for a protected doc.

    P1 fix (v9.10.1, Megumi Tier-3 bundle review): this is the identity
    function backing find_toji_stub_violations()'s full-content-scan
    exemption -- a candidate staged line is treated as genuinely unchanged
    history (and skipped, never re-validated) ONLY when its exact text is a
    member of this set. Using the full line text (rather than a parsed
    (date, scope) pair, as _existing_stub_identifiers above uses for the
    separate semantic duplicate-check) is deliberate and load-bearing:

      - It is trivially robust for a MALFORMED historical line (no scope:
        field to parse at all) -- there is no separate "parse failure"
        branch to get wrong; the full line text IS the identity, always.
      - It does NOT over-exempt a genuinely NEW line that merely shares a
        (date, scope) with an old one but differs in content (e.g. a
        different referenced report) -- that case must still surface as a
        "duplicates an existing audit identifier" violation via
        _existing_stub_identifiers, which this function does not replace.
    """
    ids: set[str] = set()
    if head is None:
        return ids
    text = _normalize(head).decode("utf-8", errors="replace")
    for line in text.splitlines():
        if TOJI_STUB_MARKER in line:
            ids.add(line.strip())
    return ids


def _existing_stub_identifiers_including_archives(
    repo_root: Path, path: str, head: Optional[bytes]
) -> set[tuple[str, str]]:
    """FEAT-RECORDROTATION-9.13.0-001 (Station-3 ruling c): after a record has
    been rotated, older [TOJI AUDIT LOG] stubs live in its ARCHIVES, not just
    HEAD. Megumi's ruling: scanning only the most recent archive is NOT
    sufficient -- a stub written before the second-to-last rotation would
    still be missed. This unions HEAD's (date, scope) identifiers with every
    `<key>-*.md` file directly under the record's declared archive_dir
    (bounded, non-recursive glob -- mirrors A9.9's collision-advisory glob
    pattern). Fail-soft: an unreadable archive, an unknown record, or a
    missing rotation module contributes nothing beyond HEAD's own set --
    this is a dedup convenience, never a security boundary, so it never
    raises past this function."""
    ids: set[tuple[str, str]] = set(_existing_stub_identifiers(head))
    try:
        rot = _rotation_module()
        cfg = rot.load_rotation_config(repo_root)
        key = next((k for k, r in cfg.records.items() if r["path"] == path), None)
        if key is None:
            return ids
        adir = repo_root / rot.ARCHIVE_DIRS[key]
        for f in (sorted(adir.glob(f"{key}-*.md")) if adir.is_dir() else []):
            try:
                ids |= set(_existing_stub_identifiers(f.read_bytes()))
            except OSError:
                continue
    except Exception:  # noqa: BLE001 -- fail-soft: dedup convenience, not a security boundary
        pass
    return ids


_AUDITS_DIRNAME = "audits"


def _safe_audit_rel_path(repo_root: Path, rel_path: str) -> Optional[str]:
    """Validate an untrusted 'full report: <path>' reference before any lookup.

    Returns the normalized (POSIX, forward-slash) relative path string if it is
    safe to use with filesystem/Git lookups, or None if it must be rejected.

    Rejected (fail-CLOSED -> caller treats the reference as not-existing):
      - absolute paths (POSIX `/...` or Windows `C:\\...`) — `Path.__truediv__`
        discards the left operand when the right side is absolute, so
        `repo_root / rel_path` would silently escape repo_root entirely and a
        forged stub could point at ANY file on disk to fake existence.
      - parent-directory traversal (any `..` path segment) — could resolve
        outside repo_root even when the raw string looks relative.
      - any path whose resolved, normalized form does not stay under
        `<repo_root>/audits/` — Toji audit reports only ever live there
        (protocol/toji.agent.md Section 1.3.4); nothing else is a legitimate
        reference target for this stub.
    """
    candidate = rel_path.strip()
    if not candidate:
        return None
    # Normalize to forward slashes so a Windows-style backslash traversal
    # (e.g. "..\\..\\secrets.txt") is caught by the same "/" segment check.
    normalized = candidate.replace("\\", "/")
    if PurePosixPath(normalized).is_absolute():
        return None
    # Windows drive-letter absolute paths (e.g. "C:/Windows/...") are not
    # flagged by PurePosixPath.is_absolute() — check explicitly.
    if re.match(r"^[A-Za-z]:/", normalized):
        return None
    segments = [seg for seg in normalized.split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in segments):
        return None
    if not segments or segments[0] != _AUDITS_DIRNAME:
        return None

    try:
        audits_root = (repo_root / _AUDITS_DIRNAME).resolve()
        resolved = (repo_root / Path(*segments)).resolve()
    except (OSError, ValueError):
        return None
    try:
        resolved.relative_to(audits_root)
    except ValueError:
        return None

    return "/".join(segments)


def _report_ref_exists(repo_root: Path, rel_path: str) -> bool:
    """True if `rel_path` exists on disk, is staged in the index, or is tracked in HEAD.

    SEC (CodeRabbit PR#108): `rel_path` is parsed from a NEW, untrusted staged
    line (the "full report: <path>" field of a "[TOJI AUDIT LOG]" stub) before
    this function ever runs. It is validated via `_safe_audit_rel_path()`
    first — rejecting absolute paths, `..` traversal, and anything outside
    `<repo_root>/audits/` — so a forged stub can never reference an arbitrary
    file elsewhere on disk (or escape the repo) to fake a passing existence
    check. Any rejected reference returns False, i.e. fails CLOSED — the
    stub is treated exactly like a reference to a genuinely missing report.
    """
    safe_rel_path = _safe_audit_rel_path(repo_root, rel_path)
    if safe_rel_path is None:
        return False
    try:
        if (repo_root / safe_rel_path).is_file():
            return True
    except OSError:
        pass
    if staged_blob(repo_root, safe_rel_path) is not None:
        return True
    if head_blob(repo_root, safe_rel_path) is not None:
        return True
    return False


def find_toji_stub_violations(
    repo_root: Path,
    paths: tuple[str, ...] = TOJI_STUB_SCOPE,
) -> list[str]:
    """Return violation messages for newly-staged "[TOJI AUDIT LOG]" stubs.

    Only NEWLY-ADDED staged content is inspected — pre-existing committed
    content, including old free-form Toji entries predating the standardized
    stub format AND already-committed stubs that do not conform to the
    safe-slug scope rule, is NEVER retroactively flagged; only new additions
    are validated. As of the P1 fix (v9.10.1), "newly-added" is determined by
    scanning the FULL staged content and exempting any line whose exact
    (normalized) text already exists as a line in HEAD (see
    _existing_stub_line_identifiers) — NOT by the byte-offset tail slice
    _added_lines() used to compute, which enabled a two-commit splice bypass
    (see the module docstring's "P1" section for the full mechanism).

    Toji AI-001 (full grammar validation, Sukuna Block B5, v9.10.1): a
    newly-added line containing TOJI_STUB_MARKER is now REQUIRED to match the
    full standardized stub grammar (_TOJI_STUB_FULL_RE) — a line that merely
    LOOKS stub-like but does not conform is now a MALFORMED-STUB violation
    (fail-CLOSED), superseding the prior fail-soft-on-parse-ambiguity
    behavior. A grammar-conforming stub is further checked for: a real
    calendar date, findings-count arithmetic (N == C+H+M+L), an allowed
    report-file extension, report existence (the original SEC-TOJI-102
    check), and per-file (date, scope) uniqueness against every stub already
    committed in HEAD (plus other newly-added stubs in the same commit).
    """
    violations: list[str] = []
    for path in paths:
        staged = staged_blob(repo_root, path)
        if staged is None:
            continue  # nothing staged for this file
        head = head_blob(repo_root, path)
        # FEAT-RECORDROTATION-9.13.0-001 (Station-3 ruling c): the duplicate-
        # identifier dedup check must also see stubs living in this record's
        # OLDER archives (post-rotation), not only HEAD.
        existing_ids = _existing_stub_identifiers_including_archives(repo_root, path, head)
        existing_line_ids = _existing_stub_line_identifiers(head)
        seen_this_commit: set[tuple[str, str]] = set()
        # P1 fix: scan the FULL staged content (every line), not the
        # byte-offset tail — see _existing_stub_line_identifiers' docstring.
        staged_text = _normalize(staged).decode("utf-8", errors="replace")
        for line in staged_text.splitlines():
            if TOJI_STUB_MARKER not in line:
                continue
            if line.strip() in existing_line_ids:
                # Byte-identical to a line already committed in HEAD — this
                # is permanent, already-validated history. Exempt from
                # re-validation regardless of well-formed/malformed shape.
                continue

            full_match = _TOJI_STUB_FULL_RE.match(line)
            if not full_match:
                violations.append(
                    f"{path}: malformed [TOJI AUDIT LOG] stub — does not match the "
                    "standardized grammar '> [TOJI AUDIT LOG] YYYY-MM-DD · scope: "
                    "<safe-slug> · findings: N (C/H/M/L) · full report: <path> · "
                    "—Toji (Sentinel) vX.Y.Z' (protocol/toji.agent.md Section 1.3.4) "
                    f"(offending line: {line.strip()!r})"
                )
                continue

            date = full_match.group("date")
            scope = full_match.group("scope")
            total = int(full_match.group("total"))
            c, h, m_, l_ = (int(full_match.group(g)) for g in ("c", "h", "m", "l"))
            report_ref_raw = full_match.group("report")
            # Toji AI-001 (scoped fix, retained): strip formatting characters
            # (backticks, quotes, brackets, trailing sentence punctuation)
            # before checking existence/extension — see
            # _normalize_toji_report_ref()'s docstring.
            report_ref = _normalize_toji_report_ref(report_ref_raw)

            if not _is_valid_calendar_date(date):
                violations.append(
                    f"{path}: [TOJI AUDIT LOG] stub date {date!r} is not a valid "
                    f"calendar date (offending line: {line.strip()!r})"
                )
                continue

            if total != c + h + m_ + l_:
                violations.append(
                    f"{path}: [TOJI AUDIT LOG] stub findings count {total} != sum "
                    f"of severities {c}/{h}/{m_}/{l_} = {c + h + m_ + l_} "
                    f"(offending line: {line.strip()!r})"
                )
                continue

            report_ext = Path(report_ref).suffix.lower()
            if report_ext not in _TOJI_STUB_ALLOWED_EXTENSIONS:
                violations.append(
                    f"{path}: [TOJI AUDIT LOG] stub report path {report_ref!r} has an "
                    f"unrecognized extension {report_ext!r} (allowed: "
                    f"{', '.join(_TOJI_STUB_ALLOWED_EXTENSIONS)}) "
                    f"(offending line: {line.strip()!r})"
                )
                continue

            if not _report_ref_exists(repo_root, report_ref):
                violations.append(
                    f"{path}: [TOJI AUDIT LOG] stub references a report that does not "
                    f"exist: '{report_ref_raw}' (offending line: {line.strip()!r})"
                )
                continue

            identifier = (date, scope)
            if identifier in existing_ids or identifier in seen_this_commit:
                violations.append(
                    f"{path}: [TOJI AUDIT LOG] stub duplicates an existing audit "
                    f"identifier (date={date}, scope={scope!r}) — the stable "
                    "audit-id (date, scope) pair must be unique per file "
                    f"(offending line: {line.strip()!r})"
                )
                continue
            seen_this_commit.add(identifier)
    return violations


# ---------------------------------------------------------------------------
# Repo detection
# ---------------------------------------------------------------------------


def _repo_toplevel() -> Optional[Path]:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


# ---------------------------------------------------------------------------
# SIEM emission (UI-73, SIEM design docs/superpowers/specs/2026-08-10-siem-
# integration-design-megumi.md §5.1/§5.4) -- LAST STEP ONLY, purely additive,
# fail-soft. Called exactly once, immediately before main()'s own
# `return exit_code`, after every real pass/blocked/overridden decision below
# has already been computed and printed -- this function never influences
# exit_code, stdout, or stderr in any way.
#
# The import of scripts/siem_emit.py is wrapped in its OWN try/except here, a
# second, belt-and-suspenders guard layered on top of siem_emit.emit()'s own
# internal catch-all (see that module's D3): a missing or broken shim must
# never affect this guard's exit code or output, and a broken IMPORT happens
# before emit()'s own fail-soft boundary would ever run.
# ---------------------------------------------------------------------------


def _siem_emit_precommit_guard_events(
    repo_root: Path, *, outcome: str, overrides_fired: list[str], rotations: list = (),
) -> None:
    """Emit one `gate.result` event for this run's final verdict (`outcome`
    is "pass" | "blocked" | "overridden"), plus one `gate.override_used`
    event for every `DZP_ALLOW_*` override that actually fired this run
    (`overrides_fired` — Check 1's DZP_ALLOW_PROTECTED_REWRITE and/or Check
    2's DZP_ALLOW_TOJI_STUB_UNVERIFIED, either, both, or neither), plus one
    `gate.rotation_accepted` event per accepted rotation (`rotations` --
    FEAT-RECORDROTATION-9.13.0-001). Silent no-op on any failure — see the
    fail-soft note above."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import siem_emit  # local import: this guard stays importable even if

        severity = "info" if outcome == "pass" else "warning"
        siem_emit.emit(
            event_class="gate",
            type="gate.result",
            severity=severity,
            source_component="precommit_guard",
            repo_root=repo_root,
            outcome=outcome,
        )
        for override_name in overrides_fired:
            siem_emit.emit(
                event_class="gate",
                type="gate.override_used",
                severity="warning",
                source_component="precommit_guard",
                repo_root=repo_root,
                outcome="overridden",
                override_reason=override_name,
            )
        for r in rotations:
            siem_emit.emit(
                event_class="gate",
                type="gate.rotation_accepted",
                severity="info",
                source_component="precommit_guard",
                repo_root=repo_root,
                outcome="pass",
                issue_id="FEAT-RECORDROTATION-9.13.0-001",
            )
    except Exception:
        # Fail-soft (SIEM design §5.4): an emission failure of any kind --
        # missing/broken siem_emit.py, an unwritable staging path, a
        # validation error -- must never affect this guard's own verdict.
        pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def is_path_tracked(repo_root: Path, path: str) -> bool:
    """True when `path` is tracked by git (i.e. has an index entry)."""
    proc = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", path],
        cwd=str(repo_root),
        capture_output=True,
    )
    return proc.returncode == 0


def coverage_report(repo_root: Path, protected: list) -> tuple:
    """Return (guarded, unguarded) repo-relative path lists.

    UPSTREAM-002 -- THE GUARD IS INERT ON UNTRACKED PATHS AND SAYS NOTHING.

    This guard enforces its invariant by comparing the HEAD blob against the
    STAGED blob. A protected path that is untracked or gitignored has no HEAD
    blob and can never be staged, so there is nothing to compare: the guard
    examines it, finds nothing, and exits 0. It fails SILENTLY OPEN, with no
    diagnostic of any kind.

    This is not hypothetical and it is not confined to a misconfigured
    consumer. In canonical, `.dzp-domain/domain.record.md` is untracked AND
    gitignored -- verified directly while implementing this -- so
    FEAT-GUARD-001 currently protects 2 of the 3 documents it claims. Agents
    have appended to that file believing it mechanically protected; it is
    protected by convention only. In at least one consumer install the coverage
    was exactly INVERTED (`.protocol-state/` ignored wholesale, so dev-notes.md
    and security-review.md were unguarded while domain.record.md was tracked)
    and nothing reported it -- the guard ran, printed nothing, and exited 0.

    An operator receives an identical silent success whether the guard verified
    three documents or zero. **Silent success and verified success must not
    look identical.** That is the entire defect, and it is the same class as
    every other finding in this release: a control that is present, documented,
    and not doing what its documentation asserts.

    DELIBERATELY NOT FAIL-CLOSED IN THIS PASS. Making an untracked protected
    path block the commit is a behaviour change at a version boundary, and it
    would immediately block every commit in this repository (domain.record.md
    is gitignored by design today). Reporting first, enforcing later, is the
    correct order -- and the report is what makes the later decision reviewable
    rather than theoretical.
    """
    guarded, unguarded = [], []
    for path in protected:
        (guarded if is_path_tracked(repo_root, path) else unguarded).append(path)
    return guarded, unguarded


def main(
    argv: Optional[list[str]] = None,
    repo_root: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> int:
    if repo_root is None:
        repo_root = _repo_toplevel()
        if repo_root is None:
            print("[protected-guard] not a git repository — skipping", file=sys.stderr)
            return 0

    # Resolve effective settings (config-driven or hardcoded fallback)
    enabled, protected, override_env = _effective_settings(repo_root, config_path)

    if not enabled:
        print(
            "[protected-guard] protected_documents.enabled=false — skipping append-only check",
            file=sys.stderr,
        )
        return 0

    domain_chain_committed = head_blob(repo_root, _DOMAIN_CHAIN) is not None
    if domain_chain_committed and _DOMAIN_CHAIN not in protected:
        protected = (*protected, _DOMAIN_CHAIN)

    exit_code = 0
    overrides_fired: list[str] = []

    # --- Check 0 (UPSTREAM-002): explicit COVERAGE reporting ---------------
    # Always printed, on every run, pass or fail. A guard that cannot say how
    # much it guarded is indistinguishable from one that guarded nothing.
    guarded, unguarded = coverage_report(repo_root, protected)
    total = len(guarded) + len(unguarded)
    if unguarded:
        print(
            f"[protected-guard] COVERAGE: {len(guarded)}/{total} paths guarded "
            f"({len(unguarded)} UNTRACKED: {', '.join(unguarded)})\n"
            "   *** THE APPEND-ONLY GUARD IS INERT FOR THE PATH(S) ABOVE. ***\n"
            "   They are untracked or gitignored, so they have no HEAD blob and\n"
            "   can never be staged -- there is nothing for the byte-prefix\n"
            "   invariant to compare, and this check silently passes them.\n"
            "   They are protected by CONVENTION ONLY, not mechanically.\n"
            "   Fix: bring them under version control, or accept the gap\n"
            "   knowingly. Do not read this run's exit 0 as 'all protected\n"
            "   documents were verified' (UPSTREAM-002).",
            file=sys.stderr,
        )
    else:
        print(
            f"[protected-guard] COVERAGE: {len(guarded)}/{total} paths guarded",
            file=sys.stderr,
        )
    print(
        "[protected-guard] .dzp-domain/domain.record.md rotation chain: "
        + (
            "committed in this repository, so its chain and archives are checked here"
            if domain_chain_committed
            else "verified ON DISK by validate-protocol.py (validate_rotation_chains), not from git"
        ),
        file=sys.stderr,
    )

    try:
        changed_archives = changed_historical_archives(repo_root)
    except Exception as exc:
        print(f"[protected-guard] COMMIT BLOCKED - cannot verify historical archive retention: {exc}", file=sys.stderr)
        return 1
    if changed_archives:
        for path in changed_archives:
            print(f"[protected-guard] COMMIT BLOCKED - historical archive changed in the index: {path}", file=sys.stderr)
        exit_code = 1

    # --- Check 1: append-only byte-prefix invariant ------------------------
    violations, rotations = find_violations_detailed(repo_root, protected=protected)
    for r in rotations:
        print(
            f"[protected-guard] ROTATION ACCEPTED - {r.key} chain link {r.seq} verified "
            f"(archive {r.archive_file}, sha256 {r.archive_sha256[:16]}...) -- no override needed "
            "(FEAT-RECORDROTATION-9.13.0-001)",
            file=sys.stderr,
        )
    if violations:
        override = os.environ.get(override_env) == "1"
        bullet = "\n".join(f"    - {v}" for v in violations)

        if override:
            print(
                "[protected-guard] APPEND-ONLY OVERRIDE ACTIVE "
                f"({override_env}=1) - allowing non-append change to protected doc(s):\n"
                f"{bullet}\n"
                "    This rewrites permanent project memory. Ensure it is intentional "
                "(emergency restore ONLY -- rotation no longer needs this override).\n"
                f"    Scope this variable to the single commit invocation "
                f"(e.g. `{override_env}=1 git commit ...`) — "
                "do not export it globally in CI.",
                file=sys.stderr,
            )
            overrides_fired.append(override_env)
        else:
            print(
                "[protected-guard] COMMIT BLOCKED - protected document(s) are APPEND-ONLY but the\n"
                "   staged change is NOT a pure append (mid-file edit or deletion detected):\n"
                f"{bullet}\n\n"
                "   These files are permanent project memory (CLAUDE.md PROJECT DOCUMENTS PROTECTION).\n"
                "   Fix: restore the file from HEAD and re-append only your new content, e.g.:\n"
                "     git restore --staged <file> && git checkout -- <file>\n"
                "     # then append your additions to the end and re-stage\n\n"
                f"   Rotation? Use scripts/dzp-rotate.py (chain-verified, no override). "
                f"Emergency restore only: re-run with {override_env}=1.",
                file=sys.stderr,
            )
            exit_code = 1

    # --- Check 2 (SEC-TOJI-102): "[TOJI AUDIT LOG]" stub report existence --
    toji_violations = find_toji_stub_violations(repo_root)
    if toji_violations:
        toji_override = os.environ.get(TOJI_STUB_OVERRIDE_ENV) == "1"
        toji_bullet = "\n".join(f"    - {v}" for v in toji_violations)

        if toji_override:
            print(
                "[toji-stub-guard] OVERRIDE ACTIVE "
                f"({TOJI_STUB_OVERRIDE_ENV}=1) - allowing unverifiable [TOJI AUDIT LOG] stub(s):\n"
                f"{toji_bullet}\n"
                "    Ensure this is an authorized exception (e.g. report published separately).\n"
                f"    Scope this variable to the single commit invocation "
                f"(e.g. `{TOJI_STUB_OVERRIDE_ENV}=1 git commit ...`) — "
                "do not export it globally in CI.",
                file=sys.stderr,
            )
            overrides_fired.append(TOJI_STUB_OVERRIDE_ENV)
        else:
            print(
                "[toji-stub-guard] COMMIT BLOCKED - a newly-added [TOJI AUDIT LOG] stub references\n"
                "   a report file that does not exist (fabrication tripwire, SEC-TOJI-102):\n"
                f"{toji_bullet}\n\n"
                "   Per protocol/toji.agent.md Section 1.3.4, a stub must never be committed\n"
                "   without a real, written report at the stated audits/ path.\n"
                "   Fix: write the missing report, or correct the stub's report path, then re-stage.\n\n"
                f"   Authorized exception? Re-run with {TOJI_STUB_OVERRIDE_ENV}=1.",
                file=sys.stderr,
            )
            exit_code = 1

    # --- SIEM emission (UI-73) -- LAST STEP, purely additive, fail-soft ----
    outcome = "blocked" if exit_code != 0 else ("overridden" if overrides_fired else "pass")
    _siem_emit_precommit_guard_events(
        repo_root, outcome=outcome, overrides_fired=overrides_fired, rotations=rotations
    )

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
