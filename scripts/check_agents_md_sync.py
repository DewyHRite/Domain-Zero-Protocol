#!/usr/bin/env python3
"""AGENTS.md <-> CLAUDE.md drift gate (FEAT-AGENTSMD-9.13.0-001, train row AMD10-63, v9.13.0+).

Problem this closes
-------------------
`AGENTS.md` is Domain Zero Protocol's harness-neutral entry point: harnesses that
read AGENTS.md instead of CLAUDE.md (Codex, Cursor, Gemini CLI, ...) get the DZP
safety core from it. It carries the SAME binding force as CLAUDE.md but DEFERS to
it, and CLAUDE.md stays the sole source of truth (USER ruling, 2026-09-21). Prose
saying the two files are "kept in sync" is not sync -- this project has already
seen a coverage table drift away from the coverage it documented. This gate makes
the sync mechanical.

Design: the AGENTS.md design spec, rev 4, section 4 (4.1 mechanism, 4.2 CHECKs
1-6, 4.4 override, 4.5 sentinel table, 4.6 placement). The spec is a maintainer
planning document and is not part of a distribution; this docstring is the
shipped statement of what the gate does.
Hardened in fix round 1 after Megumi's Tier-3 review (SEC-AGENTSMD-9.13.0-P2-004,
SEC-AGENTSMD-9.13.0-P2-005 and five P3 findings).

What it does
------------
Six independent checks. None short-circuits another, so one failure never hides
a second; every check prints what it verified -- OK, FAIL, SKIP or OVERRIDDEN --
never silent success. File content echoed in any message is escaped first
(C0/C1 controls, zero-width and bidi characters), so a committed file cannot
drive a terminal, a CI log or an agent reading hook output.

  CHECK 1  existence: `<root>/AGENTS.md` and the CLAUDE.md it is synced FROM are
           regular UTF-8 files and NOT symlinks or junctions (spec 0.1 rejects the
           symlink interop pattern; a linked file is refused, never followed).
  CHECK 2  marker parity: the set of `AGENTS-SYNC` block names in CLAUDE.md equals
           the set in AGENTS.md; every marker is well-formed (alone on its line,
           exact grammar, begin/end paired, no nesting, no duplicate names; a
           near-miss such as `:ned` is reported, never silently ignored); and the
           8 spec-named safety blocks (REQUIRED_BLOCKS) are present. Every message
           names the file to fix; blocks originate only in CLAUDE.md, so the
           guidance never says to copy anything from AGENTS.md into CLAUDE.md.
  CHECK 3  byte identity: each block present (well-formed) in both files is
           identical after normalising line endings (rule 4b: a CRLF working copy
           is not drift) and outer-edge whitespace. Internal whitespace is NEVER
           normalised. A mismatch prints a zero-context, escaped diff.
  CHECK 4  authority clause, pinned strictly (SEC-AGENTSMD-9.13.0-P2-004):
             - only allowlisted preamble lines may precede it: blank lines, the
               single-line `<!-- [CORE FILE] ... -->` stamp, the exact title, a
               `**Version**: X.Y.Z` line and the exact `**Status**:` line, each at
               most once. Any other line -- prose, a `###` heading, a setext
               heading, an opening `<!--` -- fails, so the clause is always the
               first rendered content and can never sit inside a comment;
             - the heading line is exactly `## Authority`;
             - the body is AUTHORITY_CLAUSE byte for byte (spec section 3,
               paragraphs 1-2; paragraph 3 was reworded in AMD10-62 under
               SEC-AGENTSMD-9.13.0-P2-002 and is not pinned);
             - the clause is followed by a blank line or end of file, so its
               last paragraph cannot be extended on the same or the next line.
  CHECK 5  manifest presence: `scripts/distro/publish-manifest.yaml` lists
           `AGENTS.md` under `include_files`. SKIPPED -- loudly -- when the
           manifest is absent under --root: that is an already-published distro
           tree, which has no dev-only publish tooling (same posture as
           check_notice_presence.py's CHECK 2).
  CHECK 6  pointer targets in AGENTS.md's free-form prose (everything outside the
           AGENTS-SYNC blocks, whose paths are CLAUDE.md's responsibility):
           path-shaped inline-code tokens AND Markdown link targets
           (`[text](path)`, images, reference definitions; URLs, mailto and
           anchor-only links are skipped, `#anchor` suffixes dropped). Each must
             - resolve under --root, CASE-EXACT (a `notice.md` pointer passes on
               Windows and is a dead link on POSIX), with no `..` segment and no
               absolute path; a code-token glob must match something; a trailing
               `/` must be a directory;
             - not pass through a symlink or junction at any component -- links
               are refused, never followed, so resolution cannot leave the root;
             - when the manifest is present, SHIP: be covered by the manifest's
               ALLOWLIST with dzp_publish_core.stage() semantics (at or under an
               include_folders / include_files / include_optional / include_state
               entry, or scripts/<include_scripts entry>) and not be pruned by
               exclude_subpaths (SEC-AGENTSMD-9.13.0-P2-005). AGENTS.md naming
               itself is exempt from the shipping rule: that is CHECK 5's job.
               An include or exclude list that parses EMPTY is a failure, never
               "nothing to check".
           Zero pointers found is a failure, not a pass.

Override: DZP_ALLOW_AGENTSMD_DRIFT=1 (spec 4.4, USER ruling 2026-09-21)
----------------------------------------------------------------------
Bypasses CHECK 2, 3 and 6 ONLY -- content that is transiently in flux during an
authorized multi-step edit. Because the required safety-block floor is part of
CHECK 2, overriding CHECK 2 also waives that floor (as overriding CHECK 3 already
allows any block content). CHECK 1 (file missing or linked), CHECK 4 (authority
clause stripped, weakened or displaced) and CHECK 5 (silently unshipped) are
fail-closed under every environment: no variable bypasses them. Only the exact
value "1" activates it; any other value is reported and ignored. Use is always
printed to stderr and recorded in the result's `overrides_used` field (see
--json). Single-invocation scope only (`DZP_ALLOW_AGENTSMD_DRIFT=1 git commit
...`); never export it globally, never set it in CI.

--no-override (SEC-AGENTSMD-9.13.0-P2-008): the release events and CI must not be
bypassable by an ambient variable, so this flag makes the gate NEVER consult
DZP_ALLOW_AGENTSMD_DRIFT: a CHECK 2/3/6 failure is a failure whatever the
environment holds. If the variable is set anyway, a NOTE on stderr says it was
IGNORED and the JSON result records it (`override_requested`, `no_override`); the
exit code comes purely from the checks (neutralise and disclose -- a clean tree
is never refused over a hygiene slip). The pre-commit hooks do NOT pass it, so
the per-commit break-glass stays legal there.

Where it runs (AMD10-64): scripts/git-hooks/pre-commit and pre-commit.ps1 run it
whenever CLAUDE.md or AGENTS.md is staged, including a staged deletion, and refuse
a commit whose staged bytes differ from the working tree (the gate reads the
working tree, so its verdict would otherwise be about a different commit) or
whose index no longer holds BOTH files (`git rm --cached` leaves the working-tree
copy the gate reads, so the gate alone cannot see that removal). It also runs,
with --no-override, as a required, fail-closed `check-agents-md-sync` step in both
the `pre-release` and `pre-publish` events of
.protocol-state/script_dependencies.yaml, and in the maintainer's own CI workflow.
The commit hook's publish-branch stage exits before this gate, which is why
pre-publish carries it.

Usage:
  python scripts/check_agents_md_sync.py [--root PATH] [--json] [--no-override]

Exit codes: 0 = in sync (possibly with a recorded override), 1 = a check failed,
2 = setup error (bad --root).
"""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote

OVERRIDE_ENV = "DZP_ALLOW_AGENTSMD_DRIFT"
# Spec 4.4: the override's legal scope. CHECK 1, 4 and 5 are never in it.
OVERRIDABLE_CHECKS = frozenset({2, 3, 6})

# Spec 2.2 / 4.5: the 8 CLAUDE.md-sourced sentinel blocks. `authority-clause` is
# deliberately absent -- it has no CLAUDE.md source span and is CHECK 4's job.
REQUIRED_BLOCKS: tuple[str, ...] = (
    "legal-notice",
    "kill-switch",
    "safety-hierarchy",
    "rule1-core",
    "rule2",
    "rule5",
    "rule8-core",
    "rule9-full",
)

AUTHORITY_HEADING = "## Authority"

# Spec section 3, heading + paragraphs 1-2, verbatim (line wrapping included).
AUTHORITY_CLAUSE = """\
## Authority

This file, `AGENTS.md`, is an official Domain Zero Protocol document. For any AI coding agent or harness that
reads it, the instructions in this file carry the **same binding force** as `CLAUDE.md` — treat them as
mandatory project rules, not suggestions.

**`CLAUDE.md` is the sole source of truth for Domain Zero Protocol.** Where `AGENTS.md` and `CLAUDE.md` conflict,
`CLAUDE.md` governs, without exception. This file exists to carry that authority to harnesses that read
`AGENTS.md` instead of `CLAUDE.md` — either because your harness does not read `CLAUDE.md` at all, or because a
project-level setting has it read both. **If your harness can read `CLAUDE.md` directly, prefer it — it is more
complete than this file by design, and this file does not attempt to reproduce everything it contains.**"""

# CHECK 4 preamble allowlist: the ONLY lines that may precede `## Authority`.
PREAMBLE_TITLE = "# AGENTS.md — Domain Zero Protocol"
PREAMBLE_STATUS = "**Status**: Official, harness-neutral entry point for Domain Zero Protocol"
_STAMP_RX = re.compile(r"<!-- \[CORE FILE\] - Domain Zero Protocol v\d+\.\d+\.\d+ -->")
_VERSION_RX = re.compile(r"\*\*Version\*\*: \d+\.\d+\.\d+")

MANIFEST_REL = Path("scripts") / "distro" / "publish-manifest.yaml"
# stage() copies these repo-relative; include_scripts is scripts/-relative.
_INCLUDE_KEYS = ("include_folders", "include_files", "include_optional", "include_state")
_INCLUDE_SCRIPTS_KEY = "include_scripts"

# A well-formed marker: alone on its line (leading indentation allowed, per spec
# 4.6), exact grammar, lowercase kebab-case name.
_MARKER_RX = re.compile(r"<!-- AGENTS-SYNC:(?P<name>[a-z0-9]+(?:-[a-z0-9]+)*):(?P<edge>begin|end) -->")
# Anything that looks like an attempt at a marker. Prose that merely names the
# syntax (`<!-- AGENTS-SYNC:... -->`) does not match: '.' is outside the class.
_MARKERISH_RX = re.compile(r"AGENTS-SYNC:[A-Za-z0-9_-]+:[A-Za-z]+")

_INLINE_CODE_RX = re.compile(r"`([^`\n]+)`")
_PATH_TOKEN_RX = re.compile(r"(?:[A-Za-z0-9_.*?-]+/)*[A-Za-z0-9_.*?-]*")
_FILE_EXT_RX = re.compile(r"\.(?:md|py|yaml|yml|json|toml|txt|ps1|sh|cfg|ini|html)$", re.IGNORECASE)
_GLOB_CHARS = frozenset("*?[")
# Inline links and images: [text](target "title"), target optionally in <...>.
_LINK_RX = re.compile(r"!?\[[^\]\n]*\]\(\s*(<[^>\n]*>|[^)\s]+)(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
# Reference definitions: [label]: target
_REFDEF_RX = re.compile(r"^ {0,3}\[[^\]\n]+\]:[ \t]*(<[^>\n]*>|\S+)", re.MULTILINE)
_SCHEME_RX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+:")
_DRIVE_RX = re.compile(r"[A-Za-z]:")

# Characters never echoed raw: C0 controls except TAB, DEL, C1 controls,
# zero-width / directional marks, line/paragraph separators, bidi embeddings,
# overrides and isolates, and the BOM.
_UNSAFE_CHARS_RX = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]")

_MAX_DIFF_LINES = 16
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003


@dataclass
class CheckResult:
    number: int
    title: str
    status: str  # "OK" | "FAIL" | "SKIP" | "OVERRIDDEN"
    detail: list[str] = field(default_factory=list)


@dataclass
class GateResult:
    exit_code: int
    checks: list[CheckResult]
    overrides_used: list[str] = field(default_factory=list)
    override_requested: bool = False
    no_override: bool = False
    notes: list[str] = field(default_factory=list)

    def check(self, number: int) -> CheckResult:
        return next(c for c in self.checks if c.number == number)

    def to_dict(self) -> dict:
        return {
            "exit_code": self.exit_code,
            "checks": [asdict(c) for c in self.checks],
            "overrides_used": list(self.overrides_used),
            "override_requested": self.override_requested,
            "no_override": self.no_override,
            "notes": list(self.notes),
        }

    @property
    def message(self) -> str:
        if self.exit_code != 0:
            header = "AGENTS.MD SYNC FAIL"
        elif self.overrides_used:
            header = f"AGENTS.MD SYNC OK (WITH OVERRIDE: {', '.join(self.overrides_used)})"
        else:
            header = "AGENTS.MD SYNC OK"
        lines = [header + ":"]
        for c in self.checks:
            head, *rest = c.detail or [f"CHECK {c.number} {c.status}"]
            lines.append(f"  - {head}")
            lines.extend(f"      {r}" for r in rest)
        lines.extend(f"  NOTE: {n}" for n in self.notes)
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _esc(text: str) -> str:
    """Escape characters that must never reach a terminal or agent context raw."""

    def _one(m: re.Match[str]) -> str:
        code = ord(m.group())
        return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"

    return _UNSAFE_CHARS_RX.sub(_one, text)


def _normalise_eol(text: str) -> str:
    """Rule 4b: byte-level comparisons are EOL-normalised."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _is_link(path: Path | str) -> bool:
    """True for a symlink or a Windows junction (mount point). Deliberately NOT
    any reparse point: OneDrive/cloud placeholders are reparse points too."""
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)  # Python 3.12+
    if isjunction is not None:
        return bool(isjunction(path))
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", 0) == _IO_REPARSE_TAG_MOUNT_POINT


def _read_text(path: Path, refuse_links: bool = False) -> tuple[str | None, str | None]:
    """Return (text, error). Strict UTF-8: a lossy decode could map two
    different invalid byte runs to the same replacement text."""
    if refuse_links and _is_link(path):
        return None, (
            f"{path.name} at {path} is a symlink or junction -- refused, never followed "
            "(spec section 0.1 rejects the symlink interop pattern)"
        )
    if not path.exists():
        return None, f"{path.name} not found at {path}"
    if not path.is_file():
        return None, f"{path.name} at {path} is not a regular file"
    try:
        return _normalise_eol(path.read_bytes().decode("utf-8")), None
    except UnicodeDecodeError as exc:
        return None, f"{path.name} ({path}) is not valid UTF-8 text: {exc}"
    except OSError as exc:
        return None, f"{path.name} ({path}) could not be read: {exc}"


@dataclass
class _Parsed:
    blocks: dict[str, str]  # complete, unambiguous blocks: name -> raw inner text
    seen: list[str]  # every name used by a well-formed marker, first-seen order
    errors: list[str]
    block_lines: set[int]  # 0-based line indexes covered by complete blocks


def _parse_blocks(text: str, label: str) -> _Parsed:
    lines = text.split("\n")
    blocks: dict[str, str] = {}
    seen: list[str] = []
    errors: list[str] = []
    poisoned: set[str] = set()
    block_lines: set[int] = set()
    begun: set[str] = set()
    open_name: str | None = None
    open_idx = -1
    buf: list[str] = []
    fix = f"(fix {label})"

    def _see(name: str) -> None:
        if name not in seen:
            seen.append(name)

    for idx, line in enumerate(lines):
        stripped = line.strip()
        m = _MARKER_RX.fullmatch(stripped)
        if m is None:
            if (stripped.startswith("<!--") and "AGENTS-SYNC" in stripped) or _MARKERISH_RX.search(line):
                errors.append(
                    f"{label}:{idx + 1}: malformed AGENTS-SYNC marker {stripped!r} -- a marker must be "
                    f"alone on its line, exactly '<!-- AGENTS-SYNC:<name>:begin -->' or ':end -->' {fix}"
                )
            if open_name is not None:
                buf.append(line)
            continue

        name, edge = m.group("name"), m.group("edge")
        _see(name)
        if edge == "begin":
            if open_name is not None:
                errors.append(
                    f"{label}:{idx + 1}: '{name}' begins inside still-open block '{open_name}' "
                    f"(opened at line {open_idx + 1}) -- blocks may not nest {fix}"
                )
                poisoned.update({open_name, name})
            if name in begun:
                errors.append(f"{label}:{idx + 1}: duplicate block name '{name}' -- each name may appear once {fix}")
                poisoned.add(name)
            begun.add(name)
            open_name, open_idx, buf = name, idx, []
        else:
            if open_name is None:
                errors.append(f"{label}:{idx + 1}: '{name}' end marker has no matching begin {fix}")
                poisoned.add(name)
            elif name != open_name:
                errors.append(
                    f"{label}:{idx + 1}: '{name}' end marker closes nothing -- the open block is "
                    f"'{open_name}' (opened at line {open_idx + 1}) {fix}"
                )
                poisoned.update({open_name, name})
                open_name = None
            else:
                blocks[name] = "\n".join(buf)
                block_lines.update(range(open_idx, idx + 1))
                open_name = None
    if open_name is not None:
        errors.append(f"{label}:{open_idx + 1}: '{open_name}' begins but never ends {fix}")
        poisoned.add(open_name)

    for name in poisoned:
        blocks.pop(name, None)
    return _Parsed(blocks=blocks, seen=seen, errors=errors, block_lines=block_lines)


def _manifest_list(text: str, key: str) -> list[str]:
    """Items of a top-level block-style YAML list, without a YAML dependency
    (mirrors check_notice_presence.py). Scoped to `key` -- a value listed under
    a different key does not count. A flow-style list is not recognised and
    parses EMPTY; callers treat an empty list as a failure, never as "none"."""
    values: list[str] = []
    in_block = False
    for raw in _normalise_eol(text).split("\n"):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw[0].isspace() and not raw.startswith("-"):
            in_block = raw.split("#", 1)[0].strip() == f"{key}:"
            continue
        if in_block and stripped.startswith("-"):
            value = stripped[1:].split("#", 1)[0].strip().strip("'\"")
            if value:
                values.append(value)
    return values


def _diff(expected: str, actual: str, a_label: str, b_label: str) -> list[str]:
    lines = [
        _esc(line)
        for line in difflib.unified_diff(
            expected.split("\n"), actual.split("\n"), a_label, b_label, n=0, lineterm=""
        )
    ]
    if len(lines) > _MAX_DIFF_LINES:
        lines = lines[:_MAX_DIFF_LINES] + [f"... ({len(lines) - _MAX_DIFF_LINES} more diff line(s))"]
    return lines


def _under(rel: str, entry: str) -> bool:
    """rel is entry itself or lies under it -- per path SEGMENT, never a string
    prefix (`protoco` does not cover `protocol/`)."""
    return rel == entry or rel.startswith(entry + "/")


# ---------------------------------------------------------------------------
# The six checks
# ---------------------------------------------------------------------------


def _check1(claude_err: str | None, agents_err: str | None) -> CheckResult:
    errs = [e for e in (agents_err, claude_err) if e]
    if errs:
        return CheckResult(1, "existence", "FAIL", ["CHECK 1 FAIL: " + "; ".join(errs) + "."])
    return CheckResult(
        1,
        "existence",
        "OK",
        ["CHECK 1 OK: AGENTS.md and CLAUDE.md exist at the root as regular UTF-8 files (not symlinks/junctions)."],
    )


def _check2(claude: _Parsed, agents: _Parsed) -> CheckResult:
    problems: list[str] = list(claude.errors) + list(agents.errors)
    only_claude = [n for n in claude.seen if n not in agents.seen]
    # A REQUIRED block present only in AGENTS.md is a loss in the source of
    # truth; it is reported by the floor below, never as "remove it".
    only_agents = [n for n in agents.seen if n not in claude.seen and n not in REQUIRED_BLOCKS]
    if only_claude:
        problems.append(
            "block(s) in CLAUDE.md missing from AGENTS.md: "
            + ", ".join(f"'{n}'" for n in only_claude)
            + " -- fix AGENTS.md: copy it from CLAUDE.md (the source of truth) into AGENTS.md verbatim."
        )
    if only_agents:
        problems.append(
            "block(s) in AGENTS.md with no CLAUDE.md source: "
            + ", ".join(f"'{n}'" for n in only_agents)
            + " -- fix AGENTS.md: remove it from AGENTS.md. Blocks originate only in CLAUDE.md; CLAUDE.md is "
            "the source of truth -- never copy an AGENTS.md-originated block into CLAUDE.md."
        )
    for name in REQUIRED_BLOCKS:
        in_claude, in_agents = name in claude.seen, name in agents.seen
        if not in_claude and not in_agents:
            problems.append(
                f"required safety block '{name}' is absent from BOTH files -- fix CLAUDE.md first: restore it "
                "there (the source of truth, via its protected-edit process), then copy it into AGENTS.md."
            )
        elif not in_claude:
            problems.append(
                f"required safety block '{name}' is missing from CLAUDE.md -- fix CLAUDE.md: restore it there "
                "(the source of truth, via its protected-edit process) from CLAUDE.md's own git history "
                "(e.g. `git log -p -- CLAUDE.md`), never from AGENTS.md's copy; keep AGENTS.md's copy in "
                "place, which must then match it byte for byte."
            )
    if not claude.seen and not claude.errors:
        # ISS-PROJECTCLAUDEMD-9.13.1-P2-001: no git history to restore from.
        problems.append(
            "CLAUDE.md has no AGENTS-SYNC blocks at all. If it holds your project's own instructions and never had "
            "them, copy the blocks, with their marker lines, from the CLAUDE.md of the verified release you "
            "installed. See 'Projects with their own CLAUDE.md' in docs/guides/MIGRATION_v9.13.0.md."
        )
    if problems:
        return CheckResult(
            2,
            "marker parity",
            "FAIL",
            [f"CHECK 2 FAIL: AGENTS-SYNC marker parity broken ({len(problems)} problem(s)):"] + problems,
        )
    return CheckResult(
        2,
        "marker parity",
        "OK",
        [
            f"CHECK 2 OK: both files carry the same {len(claude.seen)} well-formed AGENTS-SYNC block(s), "
            f"including all {len(REQUIRED_BLOCKS)} required: {', '.join(claude.seen)}."
        ],
    )


def _check3(claude: _Parsed, agents: _Parsed) -> CheckResult:
    common = [n for n in claude.seen if n in claude.blocks and n in agents.blocks]
    not_compared = [n for n in dict.fromkeys(claude.seen + agents.seen) if n not in common]
    differing: list[str] = []
    detail: list[str] = []
    for name in common:
        expected = claude.blocks[name].strip()
        actual = agents.blocks[name].strip()
        if expected != actual:
            differing.append(name)
            detail.append(
                f"block '{name}' differs -- CLAUDE.md governs: edit CLAUDE.md, then copy the span into "
                "AGENTS.md verbatim:"
            )
            detail.extend("  " + line for line in _diff(expected, actual, "CLAUDE.md", "AGENTS.md"))
    tail = []
    if not_compared:
        tail.append("not compared (missing or malformed, see CHECK 2): " + ", ".join(not_compared))
    if not common:
        return CheckResult(
            3,
            "byte identity",
            "FAIL",
            ["CHECK 3 FAIL: no block is present and well-formed in both files -- nothing was compared."] + tail,
        )
    if differing:
        return CheckResult(
            3,
            "byte identity",
            "FAIL",
            [f"CHECK 3 FAIL: {len(differing)} of {len(common)} block(s) drifted: {', '.join(differing)}."]
            + detail
            + tail,
        )
    return CheckResult(
        3,
        "byte identity",
        "OK",
        [
            f"CHECK 3 OK: {len(common)} block(s) byte-identical (line endings and outer-edge whitespace "
            f"normalised only): {', '.join(common)}."
        ]
        + tail,
    )


def _preamble_kind(line: str) -> str | None:
    if line.strip(" \t") == "":
        return "blank"
    if _STAMP_RX.fullmatch(line):
        return "stamp"
    if line == PREAMBLE_TITLE:
        return "title"
    if _VERSION_RX.fullmatch(line):
        return "version"
    if line == PREAMBLE_STATUS:
        return "status"
    return None


def _clause_terminated(rest: str) -> bool:
    """After the clause: end of file, or a newline followed by a blank line."""
    if rest == "":
        return True
    return rest.startswith("\n") and rest[1:].split("\n", 1)[0].strip(" \t") == ""


def _check4(agents_text: str) -> CheckResult:
    problems: list[str] = []
    seen: set[str] = set()
    offset = 0
    heading_found = False
    for idx, line in enumerate(agents_text.split("\n")):
        if line == AUTHORITY_HEADING:
            heading_found = True
            break
        kind = _preamble_kind(line)
        if kind is None:
            problems.append(
                f"AGENTS.md:{idx + 1}: '{_esc(line)}' precedes the authority clause -- only blank lines, the "
                f"version stamp, the title '{PREAMBLE_TITLE}', one **Version** line and the exact **Status** "
                "line may come first (spec section 3: the clause is the first rendered content, so precedence "
                "is resolved before anything else is read)"
            )
            break
        if kind != "blank":
            if kind in seen:
                problems.append(f"AGENTS.md:{idx + 1}: duplicate preamble line '{_esc(line)}' -- each may appear once")
                break
            seen.add(kind)
        offset += len(line) + 1
    if not problems and not heading_found:
        problems.append(f"AGENTS.md has no exact '{AUTHORITY_HEADING}' heading line")

    if not problems:
        body = agents_text[offset:]
        if not body.startswith(AUTHORITY_CLAUSE):
            problems.append("the spec section 3 authority clause is not present verbatim under the heading")
            n_lines = AUTHORITY_CLAUSE.count("\n") + 1
            actual = "\n".join(body.split("\n")[:n_lines])
            problems.extend("  " + line for line in _diff(AUTHORITY_CLAUSE, actual, "spec section 3", "AGENTS.md"))
        elif not _clause_terminated(body[len(AUTHORITY_CLAUSE):]):
            rest = body[len(AUTHORITY_CLAUSE):]
            tail = rest[1:].split("\n", 1)[0] if rest.startswith("\n") else rest.split("\n", 1)[0]
            problems.append(
                f"text extends the clause's last paragraph: '{_esc(tail)}' -- the clause must be followed by a "
                "blank line or end of file"
            )

    if not problems:
        return CheckResult(
            4,
            "authority clause",
            "OK",
            [
                "CHECK 4 OK: AGENTS.md's first rendered content is the spec section 3 authority clause, "
                "verbatim, under an exact heading, preceded only by allowlisted preamble lines."
            ],
        )
    return CheckResult(
        4,
        "authority clause",
        "FAIL",
        ["CHECK 4 FAIL: AGENTS.md's authority clause is missing, weakened, displaced or not live:"] + problems,
    )


def _check5(root: Path) -> CheckResult:
    manifest = root / MANIFEST_REL
    if not manifest.is_file():
        return CheckResult(
            5,
            "manifest presence",
            "SKIP",
            [
                f"CHECK 5 SKIP: {manifest} not found -- distro tree detected (no dev-only publish tooling "
                "under --root); the manifest-listing check does not apply here. CHECKs 1-4 and 6 still apply."
            ],
        )
    text, err = _read_text(manifest)
    if err:
        return CheckResult(5, "manifest presence", "FAIL", [f"CHECK 5 FAIL: {err}."])
    if "AGENTS.md" in _manifest_list(text or "", "include_files"):
        return CheckResult(
            5, "manifest presence", "OK", [f"CHECK 5 OK: AGENTS.md is listed under include_files in {manifest}."]
        )
    return CheckResult(
        5,
        "manifest presence",
        "FAIL",
        [
            f"CHECK 5 FAIL: AGENTS.md is not listed under include_files in {manifest} -- it will not ship "
            "with the distro. Fix: add '  - AGENTS.md' to include_files."
        ],
    )


@dataclass(frozen=True)
class _Pointer:
    display: str  # what the message shows (escaped at print time)
    path: str  # the path to resolve
    glob: bool  # inline-code tokens may glob; link targets are literal


def _pointer_tokens(agents_text: str, agents: _Parsed) -> list[_Pointer]:
    prose = "\n".join(
        line for idx, line in enumerate(agents_text.split("\n")) if idx not in agents.block_lines
    )
    found: dict[str, _Pointer] = {}

    for m in _INLINE_CODE_RX.finditer(prose):
        token = m.group(1)
        if token.startswith("/") or not _PATH_TOKEN_RX.fullmatch(token):
            continue
        if "/" not in token and not _FILE_EXT_RX.search(token):
            continue
        found.setdefault(token, _Pointer(token, token, True))

    # Links inside inline code are literal text, not links.
    link_prose = _INLINE_CODE_RX.sub(" ", prose)
    targets = [m.group(1) for m in _LINK_RX.finditer(link_prose)]
    targets += [m.group(1) for m in _REFDEF_RX.finditer(link_prose)]
    for raw in targets:
        target = raw[1:-1] if raw.startswith("<") and raw.endswith(">") else raw
        target = target.split("#", 1)[0].split("?", 1)[0]
        if not target:
            continue  # anchor-only link
        if _SCHEME_RX.match(target) and not _DRIVE_RX.fullmatch(target[:2]):
            continue  # URL, mailto:, ...
        target = unquote(target)
        found.setdefault(target, _Pointer(target, target, False))
    return list(found.values())


def _resolve_exact(root: Path, segments: list[str], allow_glob: bool) -> tuple[list[Path], str | None]:
    """Case-exact resolution by directory listing, so the verdict is identical
    on case-insensitive (Windows/macOS) and case-sensitive hosts. A symlink or
    junction at any component is refused and reported -- never followed, so
    resolution cannot leave the root. Returns (matches, link_problem)."""
    current = [root]
    for seg in segments:
        nxt: list[Path] = []
        for directory in current:
            if not directory.is_dir():
                continue
            try:
                names = sorted(os.listdir(directory))
            except OSError:
                continue
            if allow_glob and _GLOB_CHARS.intersection(seg):
                cands = [directory / n for n in names if fnmatch.fnmatchcase(n, seg)]
            else:
                cands = [directory / seg] if seg in names else []
            for cand in cands:
                if _is_link(cand):
                    rel = cand.relative_to(root).as_posix()
                    return [], f"'{rel}' is a symlink or junction -- links are not followed"
            nxt.extend(cands)
        current = nxt
    return current, None


def _check6(root: Path, agents_text: str, agents: _Parsed) -> CheckResult:
    pointers = _pointer_tokens(agents_text, agents)
    if not pointers:
        return CheckResult(
            6,
            "pointer targets",
            "FAIL",
            [
                "CHECK 6 FAIL: no pointer (path-shaped inline code or Markdown link) found in AGENTS.md's "
                "free-form prose -- a pointer list that resolves nothing proves nothing."
            ],
        )

    problems: list[str] = []
    manifest = root / MANIFEST_REL
    manifest_present = manifest.is_file()
    includes: list[str] = []
    excludes: list[str] = []
    if manifest_present:
        text, err = _read_text(manifest)
        if err:
            problems.append(f"publish manifest unreadable, shipping cannot be verified: {err}")
        text = text or ""
        for key in _INCLUDE_KEYS:
            includes += [e.strip("/") for e in _manifest_list(text, key)]
        includes += ["scripts/" + e.strip("/") for e in _manifest_list(text, _INCLUDE_SCRIPTS_KEY)]
        excludes = [e.strip("/") for e in _manifest_list(text, "exclude_subpaths")]
        if not err and not includes:
            problems.append(
                f"the manifest's include lists ({', '.join(_INCLUDE_KEYS + (_INCLUDE_SCRIPTS_KEY,))}) parse empty "
                f"in {manifest} -- a list that parses empty is a parse failure (renamed key, flow style), never an "
                "allowlist of nothing; shipping cannot be verified"
            )
        if not err and not excludes:
            problems.append(
                f"exclude_subpaths parses empty in {manifest} -- a list that parses empty is a parse failure "
                "(renamed key, flow style), never 'nothing is pruned'"
            )

    for ptr in pointers:
        shown = _esc(ptr.display)
        if ptr.path.startswith("/") or _DRIVE_RX.match(ptr.path) or "\\" in ptr.path:
            problems.append(f"`{shown}` is not a project-relative path")
            continue
        segments = [s for s in ptr.path.split("/") if s not in ("", ".")]
        if not segments:
            problems.append(f"`{shown}` names no path")
            continue
        if ".." in segments:
            problems.append(f"`{shown}` escapes the root ('..' segment) -- pointers must stay inside the project")
            continue
        matches, link_problem = _resolve_exact(root, segments, ptr.glob)
        if link_problem is not None:
            problems.append(f"`{shown}`: {_esc(link_problem)}")
            continue
        if ptr.path.endswith("/"):
            matches = [p for p in matches if p.is_dir()]
        if not matches:
            is_glob = ptr.glob and bool(_GLOB_CHARS.intersection(ptr.path))
            kind = "glob matches nothing" if is_glob else "does not exist (exact case)"
            if ptr.path.endswith("/") and not is_glob:
                kind = "is not an existing directory (exact case)"
            problems.append(f"`{shown}` {kind} under {root}")
            continue
        if not manifest_present:
            continue
        for match in matches:
            rel = match.relative_to(root).as_posix()
            if rel == "AGENTS.md":
                continue  # AGENTS.md's own shipping is CHECK 5's (non-overridable) job
            if includes and not any(_under(rel, e) for e in includes):
                problems.append(
                    f"`{shown}` resolves to {_esc(rel)}, which no include_* entry of the publish manifest covers -- "
                    "not shipped: a dead link in every consumer install"
                )
                break
            hit = next((e for e in excludes if _under(rel, e)), None)
            if hit is not None:
                problems.append(
                    f"`{shown}` resolves to {_esc(rel)}, which exclude_subpaths entry '{_esc(hit)}' prunes from the "
                    "published distro -- a dead link in every consumer install"
                )
                break

    listed = ", ".join(_esc(p.display) for p in pointers)
    if problems:
        return CheckResult(
            6,
            "pointer targets",
            "FAIL",
            [f"CHECK 6 FAIL: {len(problems)} problem(s) across {len(pointers)} pointer(s) in AGENTS.md's prose:"]
            + problems,
        )
    ship = (
        f"all ship per the manifest allowlist ({len(includes)} include entries) and none is pruned by "
        f"exclude_subpaths ({len(excludes)} entries)"
        if manifest_present
        else "manifest absent, shipping check not applicable"
    )
    return CheckResult(
        6,
        "pointer targets",
        "OK",
        [
            f"CHECK 6 OK: {len(pointers)} pointer target(s) (inline code and Markdown links) in AGENTS.md's "
            f"free-form prose resolve under the root (exact case, no links followed; {ship}): {listed}."
        ],
    )


def _skipped(number: int, title: str, why: str) -> CheckResult:
    return CheckResult(number, title, "SKIP", [f"CHECK {number} SKIP: cannot run -- {why} (see CHECK 1)."])


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


def check(root: Path, env: Mapping[str, str] | None = None, no_override: bool = False) -> GateResult:
    """Run all six checks against `root` and apply the override. Independent of
    argv/process exit so tests can call it directly. `env` defaults to
    os.environ. `no_override=True` never consults OVERRIDE_ENV (release events and
    CI): a set variable is reported as IGNORED and recorded, never honored."""
    env = os.environ if env is None else env
    root = Path(root)

    claude_text, claude_err = _read_text(root / "CLAUDE.md", refuse_links=True)
    agents_text, agents_err = _read_text(root / "AGENTS.md", refuse_links=True)
    claude = _parse_blocks(claude_text, "CLAUDE.md") if claude_text is not None else None
    agents = _parse_blocks(agents_text, "AGENTS.md") if agents_text is not None else None

    checks: list[CheckResult] = [_check1(claude_err, agents_err)]
    if claude is not None and agents is not None:
        checks.append(_check2(claude, agents))
        checks.append(_check3(claude, agents))
    else:
        why = "AGENTS.md is unavailable" if agents is None else "CLAUDE.md is unavailable"
        checks.append(_skipped(2, "marker parity", why))
        checks.append(_skipped(3, "byte identity", why))
    if agents is not None and agents_text is not None:
        checks.append(_check4(agents_text))
    else:
        checks.append(_skipped(4, "authority clause", "AGENTS.md is unavailable"))
    checks.append(_check5(root))
    if agents is not None and agents_text is not None:
        checks.append(_check6(root, agents_text, agents))
    else:
        checks.append(_skipped(6, "pointer targets", "AGENTS.md is unavailable"))

    raw = env.get(OVERRIDE_ENV)
    honored = raw == "1" and not no_override
    notes: list[str] = []
    if raw is not None and no_override:
        notes.append(
            f"{OVERRIDE_ENV}={_esc(repr(raw))} is set but IGNORED under --no-override -- release events and CI "
            "never honor the drift override; the exit code comes from the checks alone."
        )
    elif raw is not None and not honored:
        notes.append(
            f"{OVERRIDE_ENV}={_esc(repr(raw))} is set but NOT honored -- only the exact value '1' activates "
            "the override."
        )
    overrides_used: list[str] = []
    for c in checks:
        if c.status != "FAIL":
            continue
        if honored and c.number in OVERRIDABLE_CHECKS:
            c.status = "OVERRIDDEN"
            c.detail[0] = c.detail[0].replace(f"CHECK {c.number} FAIL", f"CHECK {c.number} OVERRIDDEN (was FAIL)", 1)
            c.detail.append(f"allowed through by {OVERRIDE_ENV}=1 (spec 4.4: CHECK 2/3/6 only) -- recorded.")
            overrides_used.append(f"CHECK {c.number}")
        elif honored:
            c.detail.append(
                f"{OVERRIDE_ENV}=1 does NOT apply to CHECK {c.number}: CHECK 1, 4 and 5 are fail-closed under "
                "every environment (spec 4.4)."
            )

    exit_code = 1 if any(c.status == "FAIL" for c in checks) else 0
    return GateResult(
        exit_code=exit_code,
        checks=checks,
        overrides_used=overrides_used,
        override_requested=raw is not None,
        no_override=no_override,
        notes=notes,
    )


def _safe_streams() -> None:
    """Never crash on a legacy console codepage while reporting a failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(
            "AGENTS.md <-> CLAUDE.md drift gate: fails closed if AGENTS.md is missing or linked, its "
            "AGENTS-SYNC blocks drift from CLAUDE.md, its authority clause is weakened, displaced or not "
            "live, it is unlisted in publish-manifest.yaml (dev repo only), or a pointer it names does not "
            f"resolve or does not ship. {OVERRIDE_ENV}=1 bypasses CHECK 2/3/6 only."
        )
    )
    ap.add_argument("--root", default=".", help="DZP project root (default: .)")
    ap.add_argument("--json", action="store_true", help="print the machine-readable result on stdout")
    ap.add_argument(
        "--no-override",
        action="store_true",
        help=(
            f"never consult {OVERRIDE_ENV} (for release events and CI); if it is set, print a NOTE that it "
            "was ignored and record it in the --json result"
        ),
    )
    args = ap.parse_args(argv)
    _safe_streams()

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"ERROR: root '{root}' is not a directory.", file=sys.stderr)
        return 2

    result = check(root, no_override=args.no_override)

    if result.overrides_used:
        print(
            f"OVERRIDE: {OVERRIDE_ENV}=1 consumed for {', '.join(result.overrides_used)} -- AGENTS.md drift "
            f"was allowed through. Scope it to a single invocation (`{OVERRIDE_ENV}=1 git commit ...`); "
            "never export it globally or set it in CI. CHECK 1, 4 and 5 are never bypassed.",
            file=sys.stderr,
        )
    elif os.environ.get(OVERRIDE_ENV) == "1" and not args.no_override:
        print(
            f"OVERRIDE: {OVERRIDE_ENV}=1 is set but was not consumed -- no overridable check (2, 3, 6) failed.",
            file=sys.stderr,
        )
    for note in result.notes:
        print(f"NOTE: {note}", file=sys.stderr)

    if args.json:
        print(result.message, file=sys.stderr)
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(result.message, file=sys.stderr if result.exit_code != 0 else sys.stdout)
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
