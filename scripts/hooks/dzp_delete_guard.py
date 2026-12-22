#!/usr/bin/env python3
"""G5 -- Harness delete guard (AMD10-55 batch 3, `ISS-LIVEDATADIRDELETE-9.13.0-001`,
spec `docs/superpowers/specs/2026-09-18-cortex-data-dir-delete-guards.md` section "G5").

A Claude Code `PreToolUse` hook for the `Bash` and `PowerShell` tools. Reads
the hook's JSON payload from stdin, looks for a recursive-delete verb whose
target resolves inside a protected root, and BLOCKS (exit 2, reason on
stderr) when it finds one. Every other command is ALLOWED (exit 0).

PROTECTED ROOTS
  - The per-user Cortex root (`cortex.paths.per_user_cortex_root()`) or any
    child of it that is not marked `throwaway` (G1 install marker) -- or the
    root itself, or an ancestor of it (deleting a container deletes it too).
  - The G3 off-directory backup mirror (`cortex.paths.backup_mirror_root()`).
  - This project's `.protocol-state/`, `.dzp-domain/`, `.dzp-killswitch/`,
    `.git/` -- the directory itself, anything inside it, or an ancestor of
    it.
  - The Cortex OS-keyring entry (`cortex.crypto.KEYRING_SERVICE`,
    `"dzp-cortex"`) via `cmdkey /delete` or `keyring del`/`delete` (G8).

THIS IS A TRIPWIRE, NOT A SANDBOX (spec's own words). It is a best-effort,
regex/tokenization-based scanner over shell command TEXT -- it cannot
understand every possible quoting/escaping/encoding an adversarial or
merely-creative command could use, and it does not execute in a sandboxed
environment that could observe the ACTUAL filesystem calls a command makes.
Its purpose is to catch the ordinary, accidental case that caused the
2026-09-18 incident this row answers (a plain `rm -rf` on a path an agent
mistook for a throwaway) -- see `docs/guides/CORTEX_DATA_SAFETY.md` for the
full disclosure of what it does and does not cover.

FAILS CLOSED on a command containing a recognized delete-verb signature that
also names one of the protected roots by substring, when this script cannot
fully parse out a specific target path (better a false block than a missed
real one). Never blocks a command with NO recognized delete-verb signature
at all -- this is a targeted tripwire, not a general command blocker.

NO AGENT-READABLE ENV BYPASS: there is no environment variable this script
consults that an agent invocation could set to silence it. The USER disables
this hook by editing `.claude/settings.json` directly (never shipped;
generated from `.claude/settings.template.json`).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Locate and import the cortex package (mirrors scripts/brain-index-hook.sh's
# own established pattern for reaching .protocol-state/brain from a hook).
# ---------------------------------------------------------------------------


def _find_repo_root(start: Path) -> "Path | None":
    cur = start.resolve()
    for _ in range(64):
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent
    return None


def _script_own_repo_root() -> "Path | None":
    """The repo root implied by THIS SCRIPT's own on-disk location
    (`<repo>/scripts/hooks/dzp_delete_guard.py` -> two parents up), used to
    locate `.protocol-state/brain`'s Cortex package for import.

    Deliberately NOT the same as `_find_repo_root(cwd)`: a Bash/PowerShell
    command's `cwd` can legitimately be ANYWHERE (a temp dir, a sibling
    project, an unrelated path outside any repo at all) while this hook
    itself is always installed at a fixed, known location relative to the
    ONE DZP installation it protects -- deriving the Cortex import path from
    the invoked command's `cwd` instead would silently disable per-user
    Cortex root protection (the marker/ledger checks) for any command whose
    `cwd` does not happen to resolve up to a `.git` directory, which is a
    real and unnecessary gap: the per-user Cortex root itself
    (`cortex.paths.per_user_cortex_root()`) takes no repo-root argument at
    all, so it needs no `cwd`-derived context to check correctly."""
    try:
        here = Path(__file__).resolve()
        candidate = here.parents[2]
        return candidate
    except (IndexError, OSError):
        return None


def _import_cortex(repo_root: "Path | None"):
    """Best-effort. Returns (paths_module, install_marker_module, crypto_module)
    -- any of which may be `None` if the import fails (e.g. a fresh/minimal
    install with no Cortex deps). A missing import degrades protected-root
    resolution to the project-directory checks only (.protocol-state/ etc.),
    which need no Cortex import at all -- see main()'s own fail-open-on-
    missing-interpreter-or-import posture, documented in this module's
    docstring and in CORTEX_DATA_SAFETY.md.

    `repo_root` here is deliberately this script's OWN repo root
    (`_script_own_repo_root()`), not the invoked command's `cwd`-derived
    one -- see that function's docstring."""
    if repo_root is not None:
        brain_dir = repo_root / ".protocol-state" / "brain"
        if brain_dir.is_dir() and str(brain_dir) not in sys.path:
            sys.path.insert(0, str(brain_dir))
    try:
        from cortex import paths as cortex_paths  # type: ignore
        from cortex import install_marker as cortex_install_marker  # type: ignore
    except Exception:
        return None, None, None
    try:
        from cortex import crypto as cortex_crypto  # type: ignore
    except Exception:
        cortex_crypto = None
    return cortex_paths, cortex_install_marker, cortex_crypto


# ---------------------------------------------------------------------------
# Command unwrapping: peel back cmd /c, powershell -Command, wsl.exe, bash -c,
# sh -c wrappers to reach the inner command text they actually run. Bounded
# recursion depth guards against pathological input.
# ---------------------------------------------------------------------------

_MAX_UNWRAP_DEPTH = 6


class _UndecodableEncodedCommand(Exception):
    """Raised by `_unwrap_once()` when a PowerShell `-EncodedCommand`-shaped
    invocation is found but its base64 argument cannot be decoded. The
    command cannot be inspected AT ALL in that case -- there is no fallback
    text to scan for a protected-root substring, unlike every other
    fail-closed path in this script -- so this signals an UNCONDITIONAL
    BLOCK, regardless of whether anything resembling a protected root
    appears anywhere else in the outer command text. See NEWID-B
    (`SEC-DELETEGUARD-9.13.0-P2-002`)."""

    def __init__(self, snippet: str):
        super().__init__(snippet)
        self.snippet = snippet


# PowerShell's `-EncodedCommand` and every ABBREVIATION its own CLI argument
# binder accepts for it (NEWID-B, `SEC-DELETEGUARD-9.13.0-P2-002`). Verified
# directly against both `pwsh` (7.x) and Windows `powershell.exe` (5.1) on
# this machine with harmless payloads before shipping this pattern: `-e`,
# `-en`, `-enc`, `-enco`, ..., up to the full `-EncodedCommand` all bind to
# EncodedCommand (case-insensitive); `-ex`/`-exe`/`-execu...` instead bind to
# the UNRELATED `-ExecutionPolicy` parameter (confirmed: `pwsh -ex Bypass`
# printed normal output, never treating `Bypass` as base64) -- so the
# pattern below requires the second letter to be `n` (or nothing) after the
# leading `e`, which accepts every EncodedCommand abbreviation and excludes
# every ExecutionPolicy one. `[-/]` covers both the POSIX-style `-` switch
# prefix and the `/` prefix Windows argument binders also commonly accept.
# The argument itself is captured as a base64 CHARACTER CLASS
# (`[A-Za-z0-9+/=]+`), not `\S+` -- a bare `\S+` would also swallow a
# trailing quote/semicolon/`&`/etc. left over from an OUTER wrapper (e.g.
# `cmd /c "powershell -EncodedCommand ABC123=="`), producing a spurious
# "malformed base64" failure on a perfectly well-formed nested command; an
# optional surrounding quote is also tolerated.
_PS_ENCODED_COMMAND_RE = re.compile(
    r"(?is)\b(?:powershell|pwsh)(?:\.exe)?\b(?:\s+[-/]\S+)*?\s+[-/]e(?:n[a-z]*)?\s+"
    r"[\"']?([A-Za-z0-9+/=]+)[\"']?"
)


def _decode_powershell_encoded_command(b64_text: str) -> "str | None":
    """Base64-decodes `b64_text` as UTF-16LE -- PowerShell's own documented
    convention for `-EncodedCommand`'s argument. Returns the decoded command
    text, or `None` when the input is not valid base64, or does not decode
    to valid UTF-16LE text (a caller-visible signal for
    `_UndecodableEncodedCommand`'s fail-closed path)."""
    import base64

    cleaned = b64_text.strip()
    try:
        raw_bytes = base64.b64decode(cleaned, validate=True)
        return raw_bytes.decode("utf-16-le")
    except Exception:
        return None


_WRAPPER_PATTERNS = [
    # cmd /c "..."  or  cmd.exe /c ...
    re.compile(r"(?is)\bcmd(?:\.exe)?\s+/c\s+(.*)$"),
    # powershell/pwsh -Command "..."  or  -c "..."
    re.compile(r"(?is)\b(?:powershell|pwsh)(?:\.exe)?\b(?:\s+-\S+)*?\s+-(?:Command|c)\s+(.*)$"),
    # bash -c "..."  or  sh -c "..."
    re.compile(r"(?is)\b(?:bash|sh)\s+-c\s+(.*)$"),
    # wsl.exe [args] -- <linux command...>   (also bare `wsl`)
    re.compile(r"(?is)\bwsl(?:\.exe)?\b.*?--\s+(.*)$"),
    # wsl.exe bash -c "..." / wsl bash -c "..." without a literal `--`
    re.compile(r"(?is)\bwsl(?:\.exe)?\s+(?:bash|sh)\s+-c\s+(.*)$"),
    # wsl.exe/wsl WITHOUT a literal `--` at all -- everything after `wsl`
    # (and its own distro-selector flags, best-effort skipped) is re-parsed
    # by wsl.exe's own launcher as the Linux command line to run. Ordered
    # LAST among the wsl patterns so the more specific `--`/bash -c forms
    # above are preferred when present (a `--` split is more reliable than
    # this catch-all's own flag-skipping heuristic).
    re.compile(r"(?is)\bwsl(?:\.exe)?\s+(?:-[A-Za-z-]+(?:\s+\S+)?\s+)*(\S.*)$"),
    # node -e "..."  /  python -c "..."  (one-liners; unwrap to scan the
    # embedded source text for e.g. shutil.rmtree/fs.rmSync)
    re.compile(r"(?is)\b(?:python3?|node)(?:\.exe)?\s+-[ec]\s+(.*)$"),
]


_PY_STRING_PREFIX_RE = re.compile(r'^[rRbBuUfF]{1,2}(?=["\'])')


def _strip_matching_quotes(s: str) -> str:
    s = s.strip()
    # A Python string-literal prefix (r'...', rb"...", f'...', etc.) --
    # strip it BEFORE the quote check below, or shutil.rmtree(r'...')'s
    # captured argument text never matches the quote-stripping branch at
    # all (the leading 'r' is not a quote character) and the whole path
    # string is left with an unstrippable "r'...'" wrapper.
    s = _PY_STRING_PREFIX_RE.sub("", s)
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    # PowerShell here-string: @"..."@ or @'...'@
    m = re.match(r'(?is)^@["\'](.*)["\']@$', s)
    if m:
        return m.group(1)
    return s


def _unwrap_once(text: str) -> "str | None":
    # NEWID-B (SEC-DELETEGUARD-9.13.0-P2-002): checked FIRST, ahead of the
    # generic wrapper patterns below -- a single PowerShell invocation uses
    # either -Command/-c OR -EncodedCommand/its abbreviations, never both, so
    # there is no ordering conflict; this just keeps the encoded-command
    # decode (and its distinct fail-closed-on-malformed-base64 behavior)
    # colocated with its own dedicated regex/decoder above.
    m = _PS_ENCODED_COMMAND_RE.search(text)
    if m:
        decoded = _decode_powershell_encoded_command(m.group(1))
        if decoded is None:
            raise _UndecodableEncodedCommand(m.group(0))
        if decoded != text:
            return decoded
    for pat in _WRAPPER_PATTERNS:
        m = pat.search(text)
        if m:
            inner = _strip_matching_quotes(m.group(1))
            if inner and inner != text:
                return inner
    return None


def _all_unwrapped_texts(text: str) -> "list[str]":
    """Returns [text] plus every layer of successfully-unwrapped inner text,
    so BOTH the outer wrapper form and the innermost payload get scanned --
    a wrapper itself might also contain a bare delete verb Windows knows
    about (e.g. `cmd /c rd /s C:\\foo`), and the inner payload might contain
    another wrapper nested inside it (including a `-EncodedCommand` layer
    nested inside another wrapper, or vice versa -- `_unwrap_once()` is
    re-invoked on each successive layer, so a decoded layer's own nested
    wrappers are unwrapped in turn on the next iteration).

    May raise `_UndecodableEncodedCommand` (propagated from `_unwrap_once()`,
    NEWID-B) when a `-EncodedCommand`-shaped invocation's argument cannot be
    base64-decoded -- callers (`_evaluate()`) must catch this and fail
    CLOSED unconditionally, since there is no fallback text to inspect."""
    seen = [text]
    cur = text
    for _ in range(_MAX_UNWRAP_DEPTH):
        nxt = _unwrap_once(cur)
        if nxt is None or nxt in seen:
            break
        seen.append(nxt)
        cur = nxt
    return seen


_FRAGMENT_SPLIT_RE = re.compile(r"(?:&&|\|\||;|\n|\r\n|\|(?!\|)|&(?!&))")


def _split_fragments(text: str) -> "list[str]":
    """Splits on shell command separators (;, &&, ||, |, newlines, and a
    single cmd.exe-style `&` statement separator -- NEWID-A,
    `SEC-DELETEGUARD-9.13.0-P2-001`, needed so `set T=...& rd /s /q %T%`
    splits into its assignment and delete fragments instead of `rd` being
    buried mid-fragment where `_detect_verbs()`'s own first-token check
    would never find it; a literal `&&` is still matched as ONE two-char
    separator by the earlier `&&` alternative, tried first at each position,
    so this addition does not split an existing `&&` chain into two
    single-`&` fragments).
    Deliberately NOT quote-aware (a full shell tokenizer is out of scope for
    a tripwire) -- a separator INSIDE a quoted string will over-split, which
    only makes each fragment's own protected-root substring check MORE
    conservative (more, smaller fragments to scan), never less."""
    parts = [p.strip() for p in _FRAGMENT_SPLIT_RE.split(text) if p.strip()]
    return parts or ([text.strip()] if text.strip() else [])


# ---------------------------------------------------------------------------
# Delete-verb detection. Each detector returns a list of RAW path-candidate
# strings (unresolved) found for that verb in the fragment, or None if the
# verb was not found at all in this fragment.
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r'"[^"]*"|\'[^\']*\'|\S+')


def _tokenize(fragment: str) -> "list[str]":
    return [_strip_matching_quotes(t) for t in _TOKEN_RE.findall(fragment)]


def _non_flag_tokens(tokens: "list[str]", *, keep_absolute: bool = False) -> "list[str]":
    """The tokens that are not option flags. A token starting with `/` is a Windows switch (`/s`, `/q`, `/MIR`) for
    the cmd.exe verbs and robocopy, so those callers leave it out (the default); for `rm`, `find`, `git clean` and
    PowerShell's Remove-Item it is an absolute POSIX path and must be kept, or `rm -rf /abs/protected ./build` is
    checked as `./build` alone (Megumi PR #121 finding 89)."""
    return [
        t for t in tokens
        if t and not t.startswith("-") and (keep_absolute or not t.startswith("/"))
    ]


def _extract_literal_or_none(raw: str) -> "str | None":
    """For an embedded-code verb's captured argument text (`shutil.rmtree(X)`,
    `fs.rmSync(X)`): returns the unwrapped string when `X` was a genuine
    quoted string literal, or `None` when `X` is a bare identifier/call/
    expression (e.g. a variable name, `compute_target()`) that cannot be
    resolved to a concrete path by this script at all. `Path(...)` itself
    would happily (and misleadingly) accept ANY text as a nominal path
    component, so this check -- "was it actually quoted" -- is what makes
    the fail-closed-on-unresolvable-target path in `_evaluate()` reachable
    for this verb class; without it, a non-literal argument would silently
    resolve to a harmless-looking (but meaningless) Path and never trip the
    fail-closed fallback at all."""
    raw = raw.strip()
    stripped = _strip_matching_quotes(raw)
    if stripped != raw:
        return stripped
    return None


class _VerbMatch:
    __slots__ = ("verb", "targets", "fragment")

    def __init__(self, verb: str, targets: "list[str]", fragment: str):
        self.verb = verb
        self.targets = targets
        self.fragment = fragment


def _detect_verbs(fragment: str) -> "list[_VerbMatch]":
    matches: "list[_VerbMatch]" = []
    tokens = _tokenize(fragment)
    if not tokens:
        return matches
    lowered = [t.lower() for t in tokens]
    joined_lower = fragment.lower()

    # --- rm -r/-rf (POSIX) ---
    if tokens[0].lower() in ("rm", "/bin/rm", "/usr/bin/rm") or lowered[0].endswith("/rm"):
        flags = [t for t in tokens[1:] if t.startswith("-")]
        recursive = any(
            f in ("-r", "-R", "--recursive") or (f.startswith("-") and not f.startswith("--") and "r" in f.lower())
            for f in flags
        )
        if recursive:
            matches.append(_VerbMatch("rm -r", _non_flag_tokens(tokens[1:], keep_absolute=True), fragment))

    # --- rmdir /s  and  rd /s (cmd.exe) ---
    if tokens[0].lower() in ("rmdir", "rd") and any(t.lower() in ("/s", "-s") for t in tokens[1:]):
        verb_name = "rmdir /s" if tokens[0].lower() == "rmdir" else "rd /s"
        rd_targets = [t for t in tokens[1:] if not t.startswith("/") and not t.startswith("-")]
        matches.append(_VerbMatch(verb_name, rd_targets, fragment))

    # --- del /s (cmd.exe) ---
    if tokens[0].lower() == "del" and any(t.lower() == "/s" for t in tokens[1:]):
        matches.append(_VerbMatch("del /s", [t for t in tokens[1:] if not t.startswith("/")], fragment))

    # --- PowerShell Remove-Item -Recurse (and common aliases) ---
    _PS_REMOVE_ALIASES = {"remove-item", "ri", "rm", "rmdir", "del", "erase", "rd"}
    if tokens[0].lower() in _PS_REMOVE_ALIASES and any(
        t.lower() in ("-recurse", "-r") for t in tokens[1:]
    ):
        # Prefer an explicit -Path/-LiteralPath value; else first positional.
        targets: "list[str]" = []
        for i, t in enumerate(tokens[1:], start=1):
            if t.lower() in ("-path", "-literalpath") and i + 1 < len(tokens):
                targets.append(tokens[i + 1])
        targets.extend(_non_flag_tokens(tokens[1:], keep_absolute=True))
        if targets:
            matches.append(_VerbMatch("Remove-Item -Recurse", targets, fragment))

    # --- robocopy /MIR|/PURGE (target = DEST, the 2nd positional arg) ---
    if tokens[0].lower() == "robocopy" and any(t.lower() in ("/mir", "/purge") for t in tokens[1:]):
        positionals = _non_flag_tokens(tokens[1:])
        if len(positionals) >= 2:
            matches.append(_VerbMatch("robocopy /MIR|/PURGE", [positionals[1]], fragment))
        elif positionals:
            matches.append(_VerbMatch("robocopy /MIR|/PURGE", positionals, fragment))

    # --- git clean -x (implicit target: cwd, or trailing pathspec args) ---
    if len(tokens) >= 2 and tokens[0].lower() == "git" and tokens[1].lower() == "clean":
        flags_joined = "".join(t for t in tokens[2:] if t.startswith("-"))
        if "x" in flags_joined:
            positionals = _non_flag_tokens(tokens[2:], keep_absolute=True)
            matches.append(_VerbMatch("git clean -x", positionals or ["."], fragment))

    # --- find ... -delete (target = first positional after `find`) ---
    if tokens[0].lower() == "find" and any(t.lower() == "-delete" for t in tokens[1:]):
        positionals = _non_flag_tokens(tokens[1:], keep_absolute=True)
        matches.append(_VerbMatch("find -delete", positionals[:1] if positionals else [], fragment))

    # --- shutil.rmtree(...) (Python) ---
    for m in re.finditer(r"shutil\.rmtree\(\s*([^,)]+)", fragment):
        arg = m.group(1).strip()
        literal = _extract_literal_or_none(arg)
        matches.append(_VerbMatch("shutil.rmtree", [literal] if literal is not None else [], fragment))

    # --- Node: (fs.)rmSync/rmdirSync/rm/rimraf with a recursive-shaped call.
    # Deliberately matches a BARE `.rmSync(`/`rimraf(` too (not only a
    # literal `fs.` prefix) so `require('fs').rmSync(...)` -- a common
    # one-liner form -- is still caught. ---
    for m in re.finditer(
        r"(?:\bfs\.rm(?:Sync|dirSync)?|\brimraf(?:\.sync)?|\)\.rm(?:Sync|dirSync)?)\(\s*([^,)]+)[^)]*\)",
        fragment,
    ):
        call_text = fragment[m.start():m.end()]
        if "rimraf" in m.group(0).lower() or "recursive" in call_text.lower() or "rmsync" in m.group(0).lower() or "rmdirsync" in m.group(0).lower():
            arg = m.group(1).strip()
            literal = _extract_literal_or_none(arg)
            matches.append(
                _VerbMatch("node fs.rm(Sync)/rimraf", [literal] if literal is not None else [], fragment)
            )

    return matches


# --- G8: keyring/cmdkey deletion of the Cortex service entry -------------

_CMDKEY_DELETE_RE = re.compile(r"(?is)\bcmdkey\b[^\n;&|]*?/delete[^\n;&|]*")
_KEYRING_DEL_RE = re.compile(r"(?is)\bkeyring\b[^\n;&|]*?\b(?:del|delete)\b[^\n;&|]*")
_PY_KEYRING_DELETE_RE = re.compile(r"(?is)keyring\.delete_password\([^)]*\)")


def _detect_keyring_deletes(text: str, service_name: str) -> "list[str]":
    hits: "list[str]" = []
    for pat in (_CMDKEY_DELETE_RE, _KEYRING_DEL_RE, _PY_KEYRING_DELETE_RE):
        for m in pat.finditer(text):
            snippet = m.group(0)
            if service_name.lower() in snippet.lower() or "dzp-cortex" in snippet.lower():
                hits.append(snippet)
    return hits


# ---------------------------------------------------------------------------
# Path resolution + protected-root containment.
# ---------------------------------------------------------------------------


def _expand(raw: str, cwd: Path, env: "dict[str, str]") -> "tuple[str, bool]":
    """Expands `%VAR%`/`$env:VAR`/`${VAR}`/`$VAR` references using `env`
    (this script's own inherited environment -- `dict(os.environ)`), and
    expands a leading `~` to a home directory. Returns
    `(expanded_text, had_unresolved_reference)`.

    `had_unresolved_reference` is `True` when a variable-reference syntax
    form above was found in `raw` but its name was NOT present in `env` --
    the common, unremarkable case being a SHELL-LOCAL variable assigned
    earlier in the SAME command text (e.g. `TARGET=$LOCALAPPDATA/dzp-cortex;
    rm -rf $TARGET`), which this scanner has no way to track (it never
    executes the command, so `TARGET` never actually enters this process's
    own environment). Before this fix, the substitution regexes' own
    fallback (`m.group(0)`, "leave it unchanged when the key is missing")
    silently produced a syntactically-valid-looking but MEANINGLESS literal
    path string (`Path("$TARGET")` parses fine), which sailed straight past
    `_resolve_candidate()`'s fail-closed fallback instead of triggering it.
    `_resolve_candidate()` now treats `had_unresolved_reference=True` as
    UNRESOLVABLE (returns `None`), which is what makes the caller's existing
    "target could not be resolved, fail CLOSED" branch in `_evaluate()`
    reachable for this shape at all. See NEWID-A
    (`SEC-DELETEGUARD-9.13.0-P2-001`). An inherited-environment variable
    (the ORIGINAL, correctly-handled case -- see
    `test_env_var_indirected_path_*` in the test corpus) is unaffected: its
    name IS present in `env`, so it is substituted normally and
    `had_unresolved_reference` stays `False`.

    The `~` (home) expansion below always resolves (falling back to
    `Path.home()`) and never marks `had_unresolved_reference`."""
    had_unresolved = [False]

    def _sub(m: "re.Match[str]") -> str:
        key = m.group(1)
        if key in env:
            return env[key]
        had_unresolved[0] = True
        return m.group(0)

    s = raw
    # %VAR%
    s = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", _sub, s)
    # $env:VAR (PowerShell)
    s = re.sub(r"\$env:([A-Za-z_][A-Za-z0-9_]*)", _sub, s, flags=re.IGNORECASE)
    # ${VAR} and $VAR (POSIX)
    s = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", _sub, s)
    s = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", _sub, s)
    # ~ (home) -- always resolvable, never marks had_unresolved.
    if s == "~" or s.startswith("~/") or s.startswith("~\\"):
        home = env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
        s = home + s[1:]
    return s, had_unresolved[0]


def _resolve_candidate(raw: str, cwd: Path, env: "dict[str, str]") -> "Path | None":
    # `.` and `..` are real targets (`git clean -fdx` defaults to `.`; `find . -delete`): they resolve against the
    # command's own cwd below. Only an empty token and a bare `-` (stdin, not a path) are skipped.
    if not raw or raw == "-":
        return None
    expanded, had_unresolved = _expand(raw, cwd, env)
    if had_unresolved:
        # NEWID-A (SEC-DELETEGUARD-9.13.0-P2-001): a variable reference that
        # could not be found in this process's own inherited environment is
        # treated as UNRESOLVABLE, not as the literal (meaningless) text --
        # see _expand()'s own docstring.
        return None
    try:
        p = Path(expanded)
        if not p.is_absolute():
            p = cwd / p
        return p.resolve(strict=False)
    except (OSError, ValueError):
        return None


class ProtectedRoots:
    def __init__(self, repo_root: "Path | None", cortex_paths, install_marker_mod):
        self.repo_root = repo_root
        self._paths_mod = cortex_paths
        self._marker_mod = install_marker_mod
        self.per_user_root: "Path | None" = None
        self.mirror_root: "Path | None" = None
        # SEC-LEASEROOTGUARD-9.13.0-P3-001 (AMD10-147): the host capacity lease root is outside every install and
        # outside the mirror, so the three roots above never covered it. Both the DEFAULT root and the one an
        # environment override points at are protected (the override is read in THIS process's own environment).
        self.lease_roots: "list[Path]" = []
        if cortex_paths is not None:
            _getters = (
                lambda: cortex_paths.default_host_lease_root(),
                lambda: cortex_paths.host_lease_root(None, repo_root=repo_root),
            )
            for _getter in _getters:
                try:
                    _root = _getter()
                except Exception:
                    # SEC-LEASEROOTLINKRESOLVE-9.13.0-P2-001 (F2): host_lease_root now REFUSES a linked override, and
                    # the root must stay protected anyway -- fall back to the override's own resolved value.
                    _env = os.environ.get("DZP_CORTEX_LEASE_DIR", "").strip()
                    if _getter is _getters[0] or not _env:
                        continue
                    try:
                        _root = Path(_env).expanduser().resolve(strict=False)
                    except (OSError, ValueError):
                        continue
                if _root not in self.lease_roots:
                    self.lease_roots.append(_root)
        if cortex_paths is not None:
            try:
                self.per_user_root = cortex_paths.per_user_cortex_root()
            except Exception:
                self.per_user_root = None
            try:
                self.mirror_root = cortex_paths.backup_mirror_root(repo_root or Path.cwd(), {})
            except Exception:
                self.mirror_root = None
        self.project_dirs: "list[Path]" = []
        if repo_root is not None:
            for name in (".protocol-state", ".dzp-domain", ".dzp-killswitch", ".git"):
                self.project_dirs.append((repo_root / name).resolve(strict=False))

    def _is_or_under_or_over(self, target: Path, protected: Path) -> "str | None":
        """Returns a reason string when `target` deleting would destroy
        `protected` -- either target==protected, target is an ancestor of
        protected (deleting the container), or target is INSIDE protected
        (protected's whole subtree is off-limits for these 4 fixed roots)."""
        try:
            if target == protected:
                return "is exactly this protected root"
            if _is_relative_to(protected, target):
                return "is an ancestor of this protected root (would delete it as a side effect)"
            if _is_relative_to(target, protected):
                return "is inside this protected root"
        except Exception:
            return None
        return None

    def check(self, target: Path) -> "str | None":
        """Returns a human-readable reason the target is protected, or
        `None` if it is not (including a legitimate throwaway install)."""
        for label, protected in (
            (".protocol-state/", self.project_dirs[0] if len(self.project_dirs) > 0 else None),
            (".dzp-domain/", self.project_dirs[1] if len(self.project_dirs) > 1 else None),
            (".dzp-killswitch/", self.project_dirs[2] if len(self.project_dirs) > 2 else None),
            (".git/", self.project_dirs[3] if len(self.project_dirs) > 3 else None),
        ):
            if protected is None:
                continue
            reason = self._is_or_under_or_over(target, protected)
            if reason:
                return f"{label} {reason}"

        if self.mirror_root is not None:
            reason = self._is_or_under_or_over(target, self.mirror_root)
            if reason:
                return f"the G3 backup mirror root {reason}"

        for lease_root in self.lease_roots:
            reason = self._is_or_under_or_over(target, lease_root)
            if reason:
                return f"the host capacity lease root {reason}"

        if self.per_user_root is not None:
            if target == self.per_user_root:
                return "is the per-user Cortex root itself"
            if _is_relative_to(self.per_user_root, target):
                return "is an ancestor of the per-user Cortex root (would delete it as a side effect)"
            if _is_relative_to(target, self.per_user_root):
                return self._check_child_of_cortex_root(target)
        return None

    def _check_child_of_cortex_root(self, target: Path) -> "str | None":
        """`target` is inside `per_user_root` -- find which top-level child
        install it belongs to (or IS) and check that install's G1 marker.
        A THROWAWAY-marked install is allowed; anything else (missing
        marker, live, unreadable) is protected."""
        assert self.per_user_root is not None
        try:
            rel = target.relative_to(self.per_user_root)
        except ValueError:
            return "is inside the per-user Cortex root"
        parts = rel.parts
        if not parts:
            return "is the per-user Cortex root itself"
        child = self.per_user_root / parts[0]
        if self._marker_mod is None:
            return f"is inside the per-user Cortex root (install marker unavailable to verify throwaway status for {child})"
        try:
            marker = self._marker_mod.read_marker(child)
        except Exception:
            marker = None
        if marker is None:
            return f"install {child} has no readable G1 marker -- refusing (cannot confirm throwaway)"
        if marker.get("kind") != self._marker_mod.KIND_THROWAWAY:
            return f"install {child} is marked kind={marker.get('kind')!r}, not throwaway"
        return None


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Main entry point.
# ---------------------------------------------------------------------------

_SUSPICIOUS_SUBSTRINGS = (
    "dzp-cortex",
    ".protocol-state",
    ".dzp-domain",
    ".dzp-killswitch",
    os.sep + ".git",
    "/.git",
    "\\.git",
)


def _looks_suspicious(fragment: str) -> bool:
    lowered = fragment.lower()
    return any(s.lower() in lowered for s in _SUSPICIOUS_SUBSTRINGS)


def _evaluate(command_text: str, cwd: Path, env: "dict[str, str]", roots: ProtectedRoots, keyring_service: str) -> "list[str]":
    violations: "list[str]" = []

    try:
        all_texts = _all_unwrapped_texts(command_text)
    except _UndecodableEncodedCommand as exc:
        # NEWID-B (SEC-DELETEGUARD-9.13.0-P2-002): a PowerShell
        # -EncodedCommand argument that will not base64-decode cannot be
        # inspected at all -- there is no fallback text to check for a
        # protected-root substring, so this is an UNCONDITIONAL fail-closed
        # BLOCK (never gated on _looks_suspicious(), unlike every other
        # fail-closed branch in this module).
        return [
            "PowerShell -EncodedCommand argument could not be base64-decoded "
            f"(malformed) -- the command cannot be inspected, failing CLOSED: "
            f"{exc.snippet!r}"
        ]

    for text in all_texts:
        for hit in _detect_keyring_deletes(text, keyring_service):
            violations.append(
                f"keyring/credential delete targeting the Cortex service entry: {hit.strip()!r}"
            )

        # Suspicion is evaluated against the FULL unwrapped text, not just
        # the one split fragment that happened to carry the delete verb: a
        # multi-statement one-liner (e.g. `p = compute_dzp_cortex_target();
        # shutil.rmtree(p)`) names the protected root in one statement and
        # deletes an unresolvable variable in another -- both must be read
        # together for the fail-closed check to mean anything.
        text_is_suspicious = _looks_suspicious(text)

        for fragment in _split_fragments(text):
            verb_matches = _detect_verbs(fragment)
            for vm in verb_matches:
                if not vm.targets:
                    if text_is_suspicious:
                        violations.append(
                            f"'{vm.verb}' verb found but no target path could be parsed, and the "
                            f"command mentions a protected root by name -- failing CLOSED: {fragment!r}"
                        )
                    continue
                for raw_target in vm.targets:
                    resolved = _resolve_candidate(raw_target, cwd, env)
                    if resolved is None:
                        if text_is_suspicious:
                            violations.append(
                                f"'{vm.verb}' target {raw_target!r} could not be resolved, and the "
                                f"command mentions a protected root by name -- failing CLOSED: {fragment!r}"
                            )
                        continue
                    reason = roots.check(resolved)
                    if reason:
                        violations.append(
                            f"'{vm.verb}' targets {resolved} -- {reason} (command: {fragment!r})"
                        )
    # De-duplicate while preserving order.
    seen = set()
    out = []
    for v in violations:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


# A byte-order mark in front of the JSON, in the forms it takes when a Windows host (PowerShell 5.1 with a UTF-8
# console writes one to a child's stdin) or a decoder in between got the bytes wrong: the real U+FEFF, and the
# three bytes EF BB BF read as cp1252/latin-1 or as cp437.
_BOM_PREFIXES = ("\ufeff", "\u00ef\u00bb\u00bf", "\u2229\u2557\u2510")


def _strip_leading_bom(text: str) -> str:
    changed = True
    while changed:
        changed = False
        for prefix in _BOM_PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix):]
                changed = True
    return text


def _decode_stdin_bytes(data: bytes) -> str:
    """UTF-8 (BOM stripped) by default; UTF-16 when it announces itself; an invalid UTF-8 body is read as cp1252
    with replacement so a stray byte can never make the guard crash (it would then fail open silently)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _strip_leading_bom(data.decode("utf-16", errors="replace"))
    try:
        return _strip_leading_bom(data.decode("utf-8"))
    except UnicodeDecodeError:
        return _strip_leading_bom(data.decode("cp1252", errors="replace"))


def _read_stdin_text() -> str:
    stream = sys.stdin
    if stream.isatty():
        return ""
    raw = getattr(stream, "buffer", None)
    if raw is not None:
        return _decode_stdin_bytes(raw.read())
    return _strip_leading_bom(stream.read())


def main(argv: "list[str] | None" = None) -> int:
    raw_stdin = _read_stdin_text()
    payload: "dict" = {}
    if raw_stdin.strip():
        try:
            parsed = json.loads(raw_stdin)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
        else:
            # Still fail open (this hook is a tripwire), but never silently: a payload nobody can read is a guard
            # that is not guarding, and the owner should be able to see that in the hook output.
            print(
                "DZP delete guard (G5): stdin was not a valid JSON object -- ALLOWING this command "
                "(fail-open); the hook payload could not be read.",
                file=sys.stderr,
            )

    tool_name = str(payload.get("tool_name") or "")
    if tool_name not in ("Bash", "PowerShell"):
        return 0

    tool_input = payload.get("tool_input") or {}
    command_text = ""
    if isinstance(tool_input, dict):
        command_text = str(tool_input.get("command") or tool_input.get("script") or "")
        if not command_text:
            # Fallback: concatenate any string values so we never silently
            # skip content this hook was meant to inspect.
            command_text = " ".join(str(v) for v in tool_input.values() if isinstance(v, str))
    if not command_text.strip():
        return 0

    cwd_raw = payload.get("cwd") or os.getcwd()
    cwd = Path(cwd_raw)
    # The invoked command's own project (for the .protocol-state/etc. meta-dir
    # checks) vs. this script's own installation (for the Cortex import) are
    # deliberately resolved independently -- see _script_own_repo_root()'s
    # docstring for why.
    invoked_repo_root = _find_repo_root(cwd)
    cortex_paths, install_marker_mod, crypto_mod = _import_cortex(_script_own_repo_root())

    keyring_service = "dzp-cortex"
    if crypto_mod is not None:
        keyring_service = getattr(crypto_mod, "KEYRING_SERVICE", keyring_service)

    roots = ProtectedRoots(invoked_repo_root, cortex_paths, install_marker_mod)
    violations = _evaluate(command_text, cwd, dict(os.environ), roots, keyring_service)

    if violations:
        print("DZP delete guard (G5) BLOCKED this command:", file=sys.stderr)
        for v in violations:
            print(f"  - {v}", file=sys.stderr)
        print(
            "This is a tripwire, not a sandbox (docs/guides/CORTEX_DATA_SAFETY.md). "
            "Never delete under the Cortex data root except through `brain purge-data-dir`. "
            "If this block is a false positive, the USER may disable this hook by editing "
            ".claude/settings.json directly.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
