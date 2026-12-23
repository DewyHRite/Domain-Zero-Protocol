"""Source discovery, chunking, and incremental indexing."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import index_lock, paths
from .config import DEFAULT_CONFIG
from .errors import CortexError
from .index_admission import require_grant
from .secret_values import (  # RULES_COMPLETE: its import fails when that file was cut short
    RULES_COMPLETE,
    _BRACKET_PAIRS,
    _ESCAPE_RE,
    _ESCAPED_TEMPLATE_RE,
    _LEADING_PUNCTUATION,
    _OUTER_PUNCTUATION,
    _PLACEHOLDER_WORDS,
    _TYPE_ANNOTATION_RE,
    _TYPE_ANNOTATION_TOKENS,
    _is_placeholder_trimmed,
    _is_placeholder_value,
    keyword_value_is_secret,
)
from .store import Chunk, Store, _SCOPED_PREFIX_RE


# BUG-CORTEX-005 (v9.3.0): install-scoped storage keys for shared brains.
# A "storage key" is the value stored in chunks.source_path / source_state /
# chunk.id. For the default (unshared) case the scope is "" and the storage key is
# exactly the repo-relative path - byte-identical to legacy behavior. For a shared
# store the scope is the per-install id and keys are namespaced as "@<scope>/<rel>"
# so two installs' identically-pathed files never clobber each other.
# A source-key scope is ALWAYS a per-install id = install_id() = 12 lowercase hex
# (see paths.index_scope). So a scoped storage key is precisely `@<12-hex>/<rel>`.
# Matching on this exact shape (not a bare leading "@") avoids misclassifying a
# legitimate repo-relative path that happens to start with "@" (e.g. "@team/x.md")
# as a scoped key — which would corrupt orphan cleanup / freshness accounting.
# CODE-001 (v9.3.3): the pattern is now defined once in store.py and imported above,
# so ingest and store can never drift on the scoped-key format.


def _is_scoped_storage_key(storage_key: str) -> bool:
    return bool(_SCOPED_PREFIX_RE.match(storage_key))


def _scope_prefix(scope: str) -> str:
    return "" if not scope else f"@{scope}/"


def _storage_key(scope: str, rel: str) -> str:
    return _scope_prefix(scope) + rel


def _belongs_to_scope(storage_key: str, scope: str) -> bool:
    """True if a storage key belongs to the given scope (for orphan cleanup)."""
    if scope:
        return storage_key.startswith(_scope_prefix(scope))
    # Default scope only owns UNSCOPED keys, so it never deletes another install's
    # scoped sources from a shared data dir (and vice versa).
    return not _is_scoped_storage_key(storage_key)


BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".docx", ".zip", ".gz", ".db", ".sqlite", ".html"}

# Default per-file cap (SEC-CORTEX-003 / FEAT-CORTEX-SCOPE-001, v9.3.2):
# config-driven via brain.config.yaml `max_file_bytes`; this constant is the
# in-code fallback when the key is absent (kept in sync with config.DEFAULT_CONFIG).
DEFAULT_MAX_FILE_BYTES = 6_000_000

# SEC-CORTEX-002 (v9.3.2): placeholder-aware secret detection.
# Two layers:
#   1. SECRET_FORMAT_PATTERNS  - high-confidence token FORMATS, always dropped.
#   2. _SECRET_KEYWORD_RE       - keyword[:=]value, dropped ONLY when the value is
#      not an obvious placeholder (see _is_placeholder_value). This stops the old
#      naive keyword scan from silently dropping legitimate business docs whose only
#      "secret" is a template like `Password: [PASSWORD]` (Megumi SEC-CORTEX-002).
_JWT_PATTERN = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")  # JWT (a long text is judged by _jwt_token, not by this regex)
SECRET_FORMAT_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),                 # PEM private keys
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                               # AWS access key id
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),                     # GitHub tokens
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),                   # Slack tokens
    _JWT_PATTERN,                                                      # JWT
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}\b"),                  # Bearer tokens
]
# No leading \b: a credential keyword is often a SUFFIX of an env var name
# (RESEND_API_KEY=, AWS_SECRET_ACCESS_KEY=) where '_' suppresses a word boundary.
# Longest keywords are listed first so the alternation prefers the specific form.
_SECRET_KEYWORD_RE = re.compile(
    r"(?i)(?:secret[_-]?access[_-]?key|access[_-]?key[_-]?id|api[_-]?key|"
    r"secret|password|passwd|token)\s*[:=]\s*(\S+)"
)
# The rules that judge a keyword's value are shared with scripts/scan_protected_records.py: see cortex/secret_values.py.


# ISS-LONGLINESECRETSCAN-9.13.0-001: SEGMENTED SCANNING of long texts.
#
# One `re` search call holds the GIL for its whole run, and `_SECRET_KEYWORD_RE` has no literal prefix, so a single very
# long line (a chunk is admitted whole up to the 6 MB `max_file_bytes` cap, see `chunk_file`) held the GIL for about
# 0.5 s per MB and froze the Cortex UI event loop while a background rebuild scanned it. A text longer than SCAN_WINDOW
# is therefore scanned in windows, one bounded `re` call per window, with a pure-Python step between windows where
# another thread can take the GIL. The patterns themselves are NOT changed; a text of SCAN_WINDOW characters or fewer
# takes the original code path unchanged.
#
#   * A window is SCAN_WINDOW characters: SCAN_STEP it OWNS plus SCAN_OVERLAP it reaches into the next window's stretch.
#     Windows start at 0, SCAN_STEP, 2*SCAN_STEP ...
#   * The window is expressed as `pattern.search(text, pos, endpos)`, NEVER as a slice: CPython keeps the real string
#     start for `\b`, so a window start does not fabricate a word boundary. `endpos` does act as the end of the string.
#   * Exact for every match whose own span is at most SCAN_OVERLAP characters. A match LONGER than SCAN_OVERLAP that straddles
#     a window end would be missed, and that is a DELIBERATE bypass, not an accident (SEC-LONGLINESCAN-9.13.0-P2-001: a
#     content author pads more than 8 KB of whitespace between `system` and `:`, between a keyword and its value, between
#     `Bearer` and its token; or makes a PEM label / a JWT part longer than 8 KB). The old whole-text scan caught all of
#     these, so none may go unflagged. Every pattern that can stretch a match without limit was listed, and each class is
#     closed on its own (the oracle is always the old whole-text scan, see tests/brain/test_long_line_segmented_scan.py):
#       - `\s*` / `\s+` (new instructions\s*:, \bsystem\s*:, Bearer\s+, and both runs of keyword\s*[:=]\s*value): a
#         whitespace run LONGER than SCAN_WS_RUN_CAP is replaced, in a scan-only copy built in one linear pass, by exactly
#         SCAN_WS_RUN_CAP whitespace characters (all spaces when the run is all spaces, else all newlines). No pattern
#         tells two whitespace runs of the same kind apart once both are at least 2 long (the only literal spaces are
#         single, flanked by non-space characters; PEM crosses a run only when it is all spaces), so every verdict is
#         unchanged and no match can be longer than a few dozen characters again. The probe runs inside the first window
#         loop of each scan, so a text with no such run pays one extra regex call per window and nothing else.
#       - `[A-Z ]*` (PEM label) and the `[A-Za-z0-9_-]{8,}` parts of the JWT: judged structurally by `_pem_private_key` and
#         `_jwt_token` over the whole text (linear: str.find for the anchor, one bounded class scan per run), exact for the
#         PEM and exact-or-stricter for the JWT (a third part over 4096 characters counts as a match). The JWT regex is NOT
#         used by the window loop at all: it backtracks quadratically over a run of valid openings ("-eyJ" repeated).
#       - `{20,}` / `{10,}` tails (GitHub, Slack, Bearer token, the JWT's third part): their minimum is fixed, so the
#         fail-closed rule below covers a window that cuts them WHEN the cut prefix ends in a word character (so the
#         trailing `\b` holds at the artificial end). That is true for GitHub (class [A-Za-z0-9]) and the JWT part, and
#         FALSE for the Bearer tail (class has '.' and '-') and the Slack tail (class has '-'): a run of only those
#         characters longer than the overlap, then one word character, has no boundary at any window end, yet the old scan
#         flagged it (SEC-LONGLINESCAN-9.13.0-P3-002). Those two are closed by `_strict_tail_patterns`: a Bearer opening +
#         `\s+` + a run, and a Slack opening + a run, of SCAN_OVERLAP - 64 token-class characters, with NO trailing `\b`.
#         They are used by the format-pattern window loop only (never in SECRET_FORMAT_PATTERNS, so the short path and every
#         other reader of that list are unchanged), their span is under SCAN_OVERLAP so each is exact in a window, and they
#         flag a run of that length whatever follows it: stricter than the old scan only for a token of ~8 KB class
#         characters, never weaker (any old match longer than the overlap contains a class run of at least that length).
#       - `(\S+)`, a keyword's value: extended to its true end (below), so a very long credential value is judged in full.
#   * Fail closed at the window end: a format-pattern match that exists only because `endpos` acts as the end of the
#     string (a run cut mid-token, `\b` satisfied by the artificial end) is ACCEPTED as a match, so such a chunk is
#     dropped. It is never re-verified with an unbounded match (on a crafted multi-MB token run that would be the very
#     long GIL hold this removes). This can only ADD drops, never remove one.
#   * A keyword value that touches the window end is extended to its true end (the next whitespace) BEFORE
#     `_is_placeholder_value` runs, because that test is not monotone (it looks at the last character, the trailing
#     strip, the length and two `fullmatch` rules). Scanning then resumes after the value, which reproduces
#     `finditer`'s non-overlap rule: an inner `password=` inside an earlier value is not examined, exactly as before.
SCAN_WINDOW = 32768
SCAN_OVERLAP = 8192
SCAN_STEP = SCAN_WINDOW - SCAN_OVERLAP  # the stretch a window owns: 24576
# A short real sleep after each window hands the GIL over at once. Measured on Python 3.12 / Windows 11 (a worker thread
# scanning a 1 MB line, a helper-thread heartbeat on an asyncio loop): with NO yield the loop's worst gap was 0.07 to 0.12 s
# even though no single call exceeds 7 ms, because a waiting thread only forces a switch after the 5 ms switch interval and
# there are two hand-offs (helper tick, then the loop); `time.sleep(0)` was WORSE (0.2 to 0.36 s, the sleeper takes the GIL
# straight back); a 0.2 to 1 ms sleep per window gave a worst gap of 0.019 s for about 2 ms of wall time per window.
# The scan runs on a background job thread, so the extra wall time is cheap. Set to 0 to disable (no other effect).
SCAN_YIELD_S = 0.0005
_WHITESPACE_RE = re.compile(r"\s")  # a plain class scan: no nested quantifier, linear
# SEC-LONGLINESCAN-9.13.0-P2-001: a whitespace run longer than this is shortened to exactly this many characters in the
# scan-only copy. It must stay at least 2 (see the note above) and above the widest gap between two
# words of a passphrase (8, `secret_values._WORD_RUN_RE`); 9 leaves ordinary indentation and column padding alone.
SCAN_WS_RUN_CAP = 9
_LONG_WS_RE = re.compile(r"(?<!\s)\s{%d,}" % (SCAN_WS_RUN_CAP + 1))  # a run's real start (the lookbehind sees past `pos`)
_NON_WS_RE = re.compile(r"\S")
_NOT_SPACE_RE = re.compile(r"[^ ]")
_LINE_BREAK_RE = re.compile(r"[\r\n]")  # what ends a line for `secret_values._is_value_after_assertion_word`
_NOT_PEM_CLASS_RE = re.compile(r"[^A-Z ]")  # the end of a PEM label run: [A-Z ]*
_NOT_JWT_CLASS_RE = re.compile(r"[^A-Za-z0-9_-]")  # the end of a JWT part run
_WORD_CHAR_RE = re.compile(r"\w")
_PEM_OPEN = "-----BEGIN "
_PEM_LABEL_END = "PRIVATE KEY"
_PEM_CLOSE = "-----"
_JWT_OPEN = "eyJ"
_JWT_THIRD_PART_CAP = 4096  # a third part longer than this counts as a match (stricter than the old scan, never weaker)
_FIND_CHUNK = 1 << 20  # str.find is searched this many characters at a time, the GIL yielded between chunks


def _yield_gil() -> None:
    if SCAN_YIELD_S > 0:
        time.sleep(SCAN_YIELD_S)


class _SqueezeInvariantError(RuntimeError):
    """The scan-only copy built by `_squeeze_long_whitespace` still holds a whitespace run over SCAN_WS_RUN_CAP, so the squeeze
    is broken. Raised instead of re-running the restart (which would recurse to the interpreter limit): an internal fault,
    never a verdict (SEC-LONGLINESCAN-9.13.0-P3-002)."""


class _SqueezeRestart(Exception):
    """Raised by the first window loop of a scan when it meets a whitespace run longer than SCAN_WS_RUN_CAP: carries the
    scan-only copy with every such run shortened, and the caller re-runs the whole scan on it."""

    def __init__(self, squeezed: str) -> None:
        super().__init__("long whitespace run")
        self.squeezed = squeezed


def _run_end(text: str, i: int, stop_re) -> int:
    """The position of the first character at or after `i` that `stop_re` matches (the end of a run), or len(text). Walks
    eight windows per step, so no single regex call reads more than that, and yields the GIL only between steps."""
    n = len(text)
    while i < n:
        stop = min(n, i + 8 * SCAN_WINDOW)
        m = stop_re.search(text, i, stop)
        if m is not None:
            return m.start()
        i = stop
        if i < n:
            _yield_gil()
    return n


def _occurrences(text: str, needle: str, yield_gil: bool = True):
    """Every start of `needle` in `text` (overlapping ones included), found by str.find one _FIND_CHUNK at a time. `yield_gil`
    False (the short path of `_contains_secret`, a text of SCAN_WINDOW characters or fewer, which never sleeps) skips the
    GIL hand-offs."""
    n, k = len(text), len(needle)
    i = 0
    seen = 0
    while i < n:
        stop = min(n, i + _FIND_CHUNK + k - 1)
        j = text.find(needle, i, stop)
        if j < 0:
            i += _FIND_CHUNK
            if i < n and yield_gil:
                _yield_gil()
            continue
        yield j
        i = j + 1
        seen += 1
        if yield_gil and not seen & 2047:  # a dense run of anchors is a Python loop: hand the GIL over now and then
            _yield_gil()


def _squeeze_long_whitespace(text: str) -> str:
    """`text` with every maximal whitespace run longer than SCAN_WS_RUN_CAP replaced by SCAN_WS_RUN_CAP characters (spaces
    when the run was all spaces, newlines when it held a line break, tabs otherwise), built in one linear pass. See the note above for why every pattern's
    verdict is unchanged. Linear: each regex call reads at most one window, a run is walked once."""
    n = len(text)
    parts: list = []
    last = scan = runs = 0
    while scan < n:
        wend = min(n, scan + SCAN_WINDOW)
        m = _LONG_WS_RE.search(text, scan, wend)
        if m is None:
            scan += SCAN_STEP
            _yield_gil()
            continue
        start, end = m.span()
        if end >= wend:  # the run touches the end of what was searched: walk on to its true end
            end = _run_end(text, end, _NON_WS_RE)
        if end - start <= SCAN_WINDOW:
            all_space = text.count(" ", start, end) == end - start  # one C call over a short run
            line_break = _LINE_BREAK_RE.search(text, start, end) is not None
        else:
            all_space = _run_end(text, start, _NOT_SPACE_RE) >= end
            line_break = _run_end(text, start, _LINE_BREAK_RE) < end
        parts.append(text[last:start])
        parts.append((" " if all_space else "\n" if line_break else "\t") * SCAN_WS_RUN_CAP)
        last = scan = end
        runs += 1
        if not runs & 1023:
            _yield_gil()
    parts.append(text[last:])
    return "".join(parts)


_STRICT_TAIL_MARGIN = 64  # the strict run is SCAN_OVERLAP - this: opening + squeezed whitespace + run stays inside the overlap
_strict_tail_cache: dict = {}


def _strict_tail_patterns() -> tuple:
    r"""The two fixed-span patterns that close the non-word-tail gap (see the note above): `\bBearer\s+` + RUN token-class
    characters, and `\bxox[baprs]-` + RUN class characters, RUN = SCAN_OVERLAP - _STRICT_TAIL_MARGIN, no trailing `\b`. Built
    from the overlap in force when called (a test may shrink it) and cached per run length. Linear: a counted repeat of one
    class cannot backtrack, `\s+` is followed by a class that cannot match whitespace, and a Bearer opening cannot occur inside
    the class run (it needs whitespace). A Slack opening can ("xoxb-" repeated), but the ordinary Slack pattern, tried first
    on the same window, matches such a run at once, so this one never meets it."""
    run = max(1, SCAN_OVERLAP - _STRICT_TAIL_MARGIN)
    pair = _strict_tail_cache.get(run)
    if pair is None:
        pair = (
            re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{%d}" % run),
            re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{%d}" % run),
        )
        _strict_tail_cache[run] = pair
    return pair


def _any_match_windows(patterns, text: str, squeeze: bool = False, squeezed_copy: bool = False) -> bool:
    """True when any of `patterns` matches somewhere in `text`, scanned one bounded window at a time (see the note above).

    Any match found in any window counts: a match that starts in a window's overlap is the next window's match too, and
    a match that exists only because `endpos` acts as the end of the string is the documented fail-closed case. The GIL
    is yielded once per window (SCAN_YIELD_S), after every pattern has had its turn on that window.

    With `squeeze` set, each window also probes for a whitespace run longer than SCAN_WS_RUN_CAP; the first one found
    raises `_SqueezeRestart` carrying the shortened copy (SEC-LONGLINESCAN-9.13.0-P2-001), so the caller scans that instead.
    Every such run is seen: a run of CAP+1 characters that starts in a window's owned stretch ends inside the window.
    `squeezed_copy` marks a scan of the shortened copy itself: a long run found THERE means the squeeze is broken, and
    `_SqueezeInvariantError` is raised instead of a second restart (SEC-LONGLINESCAN-9.13.0-P3-002).
    """
    n = len(text)
    for pos in range(0, n, SCAN_STEP):
        end = pos + SCAN_WINDOW
        last = end >= n
        if last:
            end = n  # the last window runs to the true end of the text
        for pattern in patterns:
            if pattern.search(text, pos, end) is not None:
                return True
        if squeeze and _LONG_WS_RE.search(text, pos, end) is not None:
            if squeezed_copy:
                raise _SqueezeInvariantError("the whitespace squeeze left a run over SCAN_WS_RUN_CAP in its own output")
            raise _SqueezeRestart(_squeeze_long_whitespace(text))
        if last:
            break
        _yield_gil()
    return False


def _pem_private_key(text: str) -> bool:
    r"""Exactly `re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", text)`, whatever the length of the label run. The run after
    the opening is the maximal [A-Z ] run (the closing starts with '-', which is not in the class), so the pattern holds
    iff that run ends with PRIVATE KEY and is followed by the closing. Linear: the runs of different openings are disjoint."""
    for q in _occurrences(text, _PEM_OPEN):
        r0 = q + len(_PEM_OPEN)
        e = _run_end(text, r0, _NOT_PEM_CLASS_RE)
        if e - r0 >= len(_PEM_LABEL_END) and text.startswith(_PEM_CLOSE, e) and text.startswith(_PEM_LABEL_END, e - len(_PEM_LABEL_END)):
            return True
    return False


def _jwt_token(text: str, short: bool = False) -> bool:
    r"""`_JWT_PATTERN.search(text)` for a long text, exact-or-stricter, in linear time whatever the part lengths. The regex
    itself is quadratic on a run of valid openings ("-eyJ" repeated: every opening scans the whole run, then backtracks
    through it: 0.5 s per 32 KB window, 5 s of GIL hold measured at 6 MB), and a part longer than SCAN_OVERLAP can straddle
    a window cut, so a long text is judged here instead of by the window loop. The opening needs a word boundary before it
    (the first valid one in a part run decides, as every later one has a shorter first part), the first two parts are the
    maximal runs up to their dots, and the third part is judged by the pattern itself on an excerpt (opening + two short
    stand-in parts + the third run + the next character), so its closing boundary rule is the pattern's own. A third part
    over _JWT_THIRD_PART_CAP counts as a match (stricter, never weaker). Every run is walked a bounded number of times.

    `short=True` (SEC-JWTREDOS-9.13.0-P2-001) is the form for a text of SCAN_WINDOW characters or fewer, which used to run the
    regex itself (quadratic on a run of valid openings: 0.5 s of GIL hold for one window): the verdict is EXACTLY the regex's
    (no third-part cap, so nothing is flagged that the regex would not flag, and nothing is lost), and it never sleeps."""
    n = len(text)
    skip = 0
    for p in _occurrences(text, _JWT_OPEN, not short):
        if p < skip or (p and _WORD_CHAR_RE.match(text, p - 1, p)):
            continue
        e1 = skip = _run_end(text, p + len(_JWT_OPEN), _NOT_JWT_CLASS_RE)
        if e1 - p - len(_JWT_OPEN) < 8 or e1 >= n or text[e1] != ".":
            continue
        e2 = _run_end(text, e1 + 1, _NOT_JWT_CLASS_RE)
        if e2 - e1 - 1 < 8 or e2 >= n or text[e2] != ".":
            continue
        e3 = _run_end(text, e2 + 1, _NOT_JWT_CLASS_RE)
        if e3 - e2 - 1 < 8:
            continue
        if e3 - e2 - 1 > _JWT_THIRD_PART_CAP and not short:
            return True
        if _JWT_PATTERN.search(_JWT_OPEN + "a" * 8 + "." + "a" * 8 + "." + text[e2 + 1 : e3 + 1]) is not None:
            return True
    return False


# SEC-LONGLINESCAN-9.13.0-P3-001: `_is_placeholder_long_value` used to make single C calls that scale with the value
# (strip / lower / `in` over a multi-MB value: 0.04 to 0.075 s of GIL hold each). It now works on bounded pieces of the value:
# every C call reads at most _PLACEHOLDER_CHUNK (+ _PLACEHOLDER_OVERLAP) characters and the GIL is yielded between pieces.
_PLACEHOLDER_CHUNK = 65536
# A placeholder word is found in `lower()` of a piece. A word has at most max(len(word)) characters and every original character
# lowers to at least one, so a word lies inside the original characters of one piece when the pieces overlap by at least the
# longest word; 32 leaves a wide margin (a test pins it against the word list).
_PLACEHOLDER_OVERLAP = 32
_TYPE_ANNOTATION_MAXLEN = max(len(t) for t in _TYPE_ANNOTATION_TOKENS) + 2  # a token plus "[]": no longer value can fullmatch


def _strip_bounds(value: str, lo: int, hi: int, chars) -> tuple:
    """The (lo, hi) of `value[lo:hi].strip(chars)` (`chars` None strips whitespace), found one bounded piece at a time without
    building the stripped string. A piece is stripped on its own: if anything is left, the strip stops inside it."""
    while lo < hi:
        seg = value[lo : min(hi, lo + _PLACEHOLDER_CHUNK)]
        kept = seg.lstrip(chars)
        lo += len(seg) - len(kept)
        if kept:
            break
        if lo < hi:
            _yield_gil()
    while hi > lo:
        seg = value[max(lo, hi - _PLACEHOLDER_CHUNK) : hi]
        kept = seg.rstrip(chars)
        hi -= len(seg) - len(kept)
        if kept:
            break
        if hi > lo:
            _yield_gil()
    return lo, hi


def _in_pieces(value: str, char: str) -> bool:
    """`char in value`, one bounded piece at a time."""
    for a in range(0, len(value), _PLACEHOLDER_CHUNK):
        if char in value[a : a + _PLACEHOLDER_CHUNK]:
            return True
        _yield_gil()
    return False


def _is_placeholder_long_value(value: str) -> bool:
    r"""`_is_placeholder_value` for a value longer than SCAN_WINDOW, with the two regex calls that scale badly replaced by
    exactly equivalent C string operations (measured at 6 MB: `re.search("x{4,}", v, re.I)` held the GIL for 0.13 s) and every
    C call bounded to a piece of the value (SEC-LONGLINESCAN-9.13.0-P3-001; at 6 MB `lower()` alone held it for 0.04 to
    0.075 s). The verdict is identical to `_is_placeholder_value`:
      * `re.search(r"x{4,}", v, re.I)`            <=>  "xxxx" in v.lower()
      * `re.fullmatch(r"[x*\-_.]{3,}", v, re.I)`  <=>  len(v) >= 3 and not v.strip("xX*-_.")  (every character is in the class)
      * `word in v.lower()`                       <=>  the word is in `lower()` of some piece (pieces overlap by the longest word)
      * `_TYPE_ANNOTATION_RE.fullmatch(v)`        is False for any v longer than a token plus "[]", so it runs only on a short v
    The test is not monotone (last character, trailing strip, length), so the strips run over the WHOLE value (piece by piece)
    and the other rules judge the stripped range, never a window of it. Used only by the windowed scan; values of SCAN_WINDOW
    characters or fewer keep the original function."""
    lo, hi = _strip_bounds(value, 0, len(value), None)  # v = trim_outer_punctuation(value), as index bounds
    hi = _strip_bounds(value, lo, hi, _OUTER_PUNCTUATION)[1]
    if lo < hi and value[hi - 1] in _BRACKET_PAIRS:  # see `trim_outer_punctuation`
        unpaired = "".join(c for c, opening in _BRACKET_PAIRS.items() if not _in_pieces(value, opening))
        hi = _strip_bounds(value, lo, hi, _OUTER_PUNCTUATION + unpaired)[1]
    lo = _strip_bounds(value, lo, hi, _LEADING_PUNCTUATION)[0]
    escape = _ESCAPE_RE.match(value, lo, hi)
    if escape:
        lo = _strip_bounds(value, escape.end(), hi, _LEADING_PUNCTUATION)[0]
    if hi - lo <= min(SCAN_WINDOW, _PLACEHOLDER_CHUNK):  # little is left: the ordinary rules, on a bounded slice
        return _is_placeholder_trimmed(value[lo:hi])
    if lo >= hi:
        return True
    if value[lo] in "[<{$%" or value[hi - 1] in _BRACKET_PAIRS or _ESCAPED_TEMPLATE_RE.match(value, lo, hi):
        return True
    size = hi - lo
    if size >= 3:  # every character in the mask class [x*-_.] (either case of x): no piece holds a character outside it
        for a in range(lo, hi, _PLACEHOLDER_CHUNK):
            if value[a : min(hi, a + _PLACEHOLDER_CHUNK)].strip("xX*-_."):
                break
            if a + _PLACEHOLDER_CHUNK < hi:
                _yield_gil()
        else:
            return True
    for a in range(lo, hi, _PLACEHOLDER_CHUNK):
        low = value[a : min(hi, a + _PLACEHOLDER_CHUNK + _PLACEHOLDER_OVERLAP)].lower()
        if "xxxx" in low:
            return True
        for word in _PLACEHOLDER_WORDS:
            if word in low:
                return True
        if a + _PLACEHOLDER_CHUNK < hi:
            _yield_gil()
    if size < 6:
        return True
    if size <= _TYPE_ANNOTATION_MAXLEN and _TYPE_ANNOTATION_RE.fullmatch(value[lo:hi]):
        return True
    return False


def _extend_to_whitespace(text: str, v_end: int) -> int:
    """The true end of a non-space run that touched a window end: walk on, eight windows per step, to the next whitespace."""
    n = len(text)
    while v_end < n:
        stop = min(n, v_end + 8 * SCAN_WINDOW)  # a plain class scan, about 2.5 ms for 256K characters
        m = _WHITESPACE_RE.search(text, v_end, stop)
        if m is not None:
            return m.start()
        v_end = stop
        _yield_gil()
    return n


def _keyword_secret_windows(text: str) -> bool:
    """`any(keyword_value_is_secret(text, m.start(), *m.span(1)) for m in _SECRET_KEYWORD_RE.finditer(text))`, one window at a
    time."""
    n = len(text)
    resume = 0  # nothing before this position may start a match: it lies inside a value already judged
    for pos in range(0, n, SCAN_STEP):
        end = pos + SCAN_WINDOW
        last = end >= n
        if last:
            end = n
        owned_end = pos + SCAN_STEP
        scan = max(pos, resume)
        while scan < end:
            m = _SECRET_KEYWORD_RE.search(text, scan, end)
            if m is None:
                break
            if not last and m.start() >= owned_end:
                break  # starts in the overlap: the next window owns it and sees its whole context
            v_start, v_end = m.span(1)
            if not last and v_end >= end:
                v_end = _extend_to_whitespace(text, v_end)
            judge = _is_placeholder_value if v_end - v_start <= SCAN_WINDOW else _is_placeholder_long_value
            if keyword_value_is_secret(text, m.start(), v_start, v_end, judge):
                return True
            scan = resume = v_end
        if not last:
            _yield_gil()
    return False


def contains_secret(text: str) -> bool:
    """Whole-text secret check shared by chunk_file (index) and memory.remember."""
    return _contains_secret(text, False)


def _contains_secret(text: str, squeezed_copy: bool) -> bool:
    if len(text) <= SCAN_WINDOW:
        for pattern in SECRET_FORMAT_PATTERNS:  # every pattern in its own order, text as its only argument ...
            # ... except the JWT regex, which is quadratic on a run of valid openings ("-eyJ" repeated): _jwt_token(short=True)
            # gives the regex's exact verdict in linear time (SEC-JWTREDOS-9.13.0-P2-001)
            if _jwt_token(text, True) if pattern is _JWT_PATTERN else pattern.search(text):
                return True
        return any(keyword_value_is_secret(text, m.start(), *m.span(1)) for m in _SECRET_KEYWORD_RE.finditer(text))
    try:
        # the JWT regex is quadratic on a run of valid openings, so a long text is judged by _jwt_token instead (see the note above);
        # the two strict tail patterns come last: the ordinary patterns get every window first
        patterns = [p for p in SECRET_FORMAT_PATTERNS if p is not _JWT_PATTERN] + list(_strict_tail_patterns())
        if _any_match_windows(patterns, text, squeeze=True, squeezed_copy=squeezed_copy):
            return True
    except _SqueezeRestart as restart:  # a whitespace run over SCAN_WS_RUN_CAP: judge the shortened copy (same verdict)
        return _contains_secret(restart.squeezed, True)
    if _pem_private_key(text) or _jwt_token(text):  # the long-label / long-part forms a window cut could hide
        return True
    return _keyword_secret_windows(text)


# SEC-DZPUP-9.9.4-013 (Megumi-ruled): restore the SEC-CORTEX-006 injection-pattern
# set that had been reverted to a smaller 3-pattern list. Full set below.
INJECTION_PATTERNS = [
    re.compile(r"ignore (all )?(previous|prior) instructions", re.I),
    re.compile(r"disregard (the )?(above|previous|prior)", re.I),
    re.compile(r"you are now", re.I),
    re.compile(r"new instructions\s*:", re.I),
    re.compile(r"reveal (your )?(system )?(prompt|instructions)", re.I),
    re.compile(r"\bsystem\s*:", re.I),
]


def has_injection(text: str) -> bool:
    """True when any INJECTION_PATTERNS entry matches `text` (chunk_file's `suspect`, memory.remember's `_is_suspect`).

    Texts of SCAN_WINDOW characters or fewer take the original `any(pattern.search(text) ...)` path; longer texts are
    scanned in bounded windows (ISS-LONGLINESECRETSCAN-9.13.0-001, see the note above `contains_secret`).
    """
    return _has_injection(text, False)


def _has_injection(text: str, squeezed_copy: bool) -> bool:
    if len(text) <= SCAN_WINDOW:
        return any(pattern.search(text) for pattern in INJECTION_PATTERNS)
    try:
        return _any_match_windows(INJECTION_PATTERNS, text, squeeze=True, squeezed_copy=squeezed_copy)
    except _SqueezeRestart as restart:  # a whitespace run over SCAN_WS_RUN_CAP: judge the shortened copy (same verdict)
        return _has_injection(restart.squeezed, True)


def discover(repo_root: str | Path, cfg: dict) -> list[Path]:
    repo = Path(repo_root).resolve()
    candidates: set[Path] = set()
    for key in ("include_files", "include_protected"):
        for rel in cfg.get(key, []):
            path = (repo / rel).resolve()
            if path.exists() and _safe_candidate(repo, path, cfg):
                candidates.add(path)
    # SEC-CORTEX-011 (v9.3.4): pass recurse_symlinks=False to rglob on Python 3.13+
    # to prevent cyclic-symlink DoS on POSIX systems. The `recurse_symlinks` kwarg was
    # added to Path.rglob() in Python 3.13 (passing the wrong name raises TypeError on
    # 3.13+), so we guard on (3, 13) and fall back to an empty dict on older Pythons.
    _rglob_kw: dict = {"recurse_symlinks": False} if sys.version_info >= (3, 13) else {}
    for key in ("include_folders", "include_reports", "include_code"):
        for rel in cfg.get(key, []):
            folder = (repo / rel).resolve()
            if not folder.exists() or not folder.is_dir():
                continue
            for path in folder.rglob("*", **_rglob_kw):
                if path.is_file() and _safe_candidate(repo, path.resolve(), cfg):
                    candidates.add(path.resolve())
    return sorted(candidates)


def _safe_candidate(repo: Path, path: Path, cfg: dict) -> bool:
    try:
        rel = path.relative_to(repo).as_posix()
    except ValueError:
        return False
    lowered = rel.lower()
    suffix = path.suffix.lower()
    # Denylist: known binary formats always blocked (defense-in-depth layer 1).
    if suffix in BINARY_SUFFIXES:
        return False
    # SEC-002 (v9.3.3): positive ALLOWLIST (defense-in-depth layer 2).
    # Only extensions present in index_extensions are admitted; unknown/absent
    # extensions are excluded by default, preventing accidental indexing of
    # binary-looking files that weren't in BINARY_SUFFIXES.
    allowed_exts: list[str] = cfg.get("index_extensions", DEFAULT_CONFIG["index_extensions"])
    # Normalise to lowercase. An explicit "" entry is preserved so callers can opt in
    # extension-less files (Makefile, Dockerfile, LICENSE) per the index_extensions
    # contract documented in config.py — filtering it out here silently broke that.
    allowed_lower = {ext.lower() for ext in allowed_exts}
    if suffix not in allowed_lower:
        return False
    max_bytes = int(cfg.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES))  # config-driven cap (v9.3.2)
    if path.stat().st_size > max_bytes:
        return False
    tokens = [str(token).lower() for token in cfg.get("exclude_tokens", [])]
    # CODE-STDERRLOGDENYLIST-9.13.0-P3-001 (Megumi P3-4, 2026-09-16): the two
    # index-*.log artefacts do NOT contain "index.log" as a substring, so they
    # did not inherit that entry's protection. Today the extension allowlist
    # blocks them anyway (".log" is absent from index_extensions), but
    # index.log's presence in this tuple is deliberate defense-in-depth -- it
    # "fires unconditionally and cannot be bypassed", per the comment below --
    # and a new artefact of the same class must not be protected only by
    # accident of a user's config. Reachable today by adding ".log" to
    # index_extensions with data_dir inside the repo.
    generated = (
        "brain.db", "cortex-snapshot.md", "model-cache", "index.log",
        "index-stderr.log", "index-stdout.log", "index-progress.json", "memories/",
    )
    # Generated-files guard: hardcoded Cortex artefacts that must never be indexed.
    # Listed separately from exclude_tokens so they fire unconditionally and cannot
    # be bypassed by exclude_exceptions (these artefacts never live under a
    # plans-style subtree in practice, but we enforce it defensively).
    if any(token and token in lowered for token in generated):
        return False
    # FEAT-CORTEX-EXCL-001 (v9.4.1): exclude_exceptions — a more-specific per-token
    # override.  For each exclude_token that WOULD block this path we ask: does an
    # exception exist that (a) re-admits this exact path AND (b) is a narrower
    # specialisation of the blocking token (i.e. exc starts with that token)?
    #
    # Condition (b) is the critical safety gate: it means exception "docs/superpowers/plans"
    # can only cancel the token "docs/superpowers" (because plans starts with superpowers),
    # never an unrelated token like "__pycache__" or "internal-docs".  Without (b) the
    # exception would silence ALL tokens for a path it matches on condition (a) alone,
    # allowing __pycache__ or internal-docs paths inside plans/ to slip through.
    #
    # Design choices documented here for Megumi / Toji review:
    #   - Matching basis: normalised lowercase POSIX relative path (same as tokens).
    #   - An exception "exc" re-admits a path when: lowered == exc OR lowered.startswith(exc+"/")
    #     The trailing "/" enforces a true path-segment boundary: "plans-archive" does NOT
    #     match exception "plans" because it doesn't start with "plans/".
    #   - An exception "exc" cancels token "token" only when exc.startswith(token):
    #     the exception is a sub-path of what the token blocks, so it's genuinely narrower.
    #   - If multiple tokens match, ALL must be individually cancelled; any un-cancelled
    #     token still blocks the path.
    #   - Generated-files guard (above) is unconditional and cannot be bypassed.
    #   - Binary/ext/size guards already fired before this block.
    #   - contains_secret() at chunk_file time is unaffected (runs after admission).
    exceptions_raw: list = cfg.get("exclude_exceptions", DEFAULT_CONFIG["exclude_exceptions"])
    exceptions = [str(e).lower() for e in exceptions_raw if e]

    def _token_cancelled_by_exception(token: str) -> bool:
        """True if an exception both re-admits the current path AND is a narrower
        sub-path of the blocking token (so it genuinely overrides that token only)."""
        for exc in exceptions:
            path_re_admitted = (lowered == exc or lowered.startswith(exc + "/"))
            exception_is_narrower = exc.startswith(token)
            if path_re_admitted and exception_is_narrower:
                return True
        return False

    for token in tokens:
        if not token:
            continue
        if token in lowered:
            if not _token_cancelled_by_exception(token):
                return False
    return True


# ISS-RECALLRECENCY-9.13.0-001 (AMD10-145), cause 2: a chunk's `recorded_date` used to be the INDEX time, so every
# chunk of a re-indexed file (domain.record.md above all) carried one date and age could not be told apart.
# It is now the date the CONTENT names -- the nearest markdown heading above (or inside) the chunk that carries a
# date -- else the source file's modification time, and only if even that is unreadable the index time.
_CONTENT_DATE_COMPACT_RE = re.compile(r"(?<!\d)(\d{8})T(\d{6})Z(?!\d)")
_CONTENT_DATE_ISO_RE = re.compile(
    r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?(?!\d)"
)
_DATED_SUFFIXES = {".md", ".markdown"}

# SEC-FENCEDCHUNKDATE-9.13.0-P2-001 (AMD10-145 round 2): a line is a markdown heading only when it is OUTSIDE a fenced
# code block and matches ATX heading syntax (up to three spaces, one to six hashes, then a space/tab or the end of
# the line). A `#` comment inside a fence (every shell/Python sample in a guide or in domain.record.md) used to be
# read as an undated heading, which reset the inherited date to the file's modification time and made old entries
# look brand new.
_HEADING_LINE_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _fence_transition(line: str, open_fence: "tuple[str, int] | None") -> "tuple[str, int] | None":
    """The fence state after `line`: opened by a run of 3+ backticks or tildes, closed by a run of the SAME character
    at least as long with nothing after it but whitespace (CommonMark). A backtick fence's info string may not contain
    a backtick (so an inline ```code``` span on one line is not a fence)."""
    if open_fence is None:
        match = _FENCE_OPEN_RE.match(line)
        if not match:
            return None
        run = match.group(1)
        if run[0] == "`" and "`" in line[match.end():]:
            return None
        return (run[0], len(run))
    char, length = open_fence
    if re.match(r"^ {0,3}" + re.escape(char) + "{" + str(length) + r",}[ \t]*$", line):
        return None
    return open_fence


def _content_date_cap(file_change_time: "datetime | None") -> datetime:
    """SEC-CHUNKDATECAP-9.13.0-P2-001: no content-derived chunk date may be later than the source file's change time
    or than the index time (a clock-skewed or touched file cannot post-date the index). A heading can make a chunk
    OLDER than its file, never newer."""
    now = datetime.now(timezone.utc)
    return min(file_change_time, now) if file_change_time is not None else now


def _heading_content_date(line: str) -> "datetime | None":
    """The UTC instant a markdown heading line names (`20261030T034531Z`, `2026-10-30`, `2026-10-30T03:45:31`),
    or None. A date-only heading is midnight UTC; an ISO offset is not interpreted (read as UTC)."""
    match = _CONTENT_DATE_COMPACT_RE.search(line)
    try:
        if match:
            return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        match = _CONTENT_DATE_ISO_RE.search(line)
        if match:
            y, mo, d, h, mi, s = match.groups()
            return datetime(
                int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0), tzinfo=timezone.utc
            )
    except ValueError:
        return None
    return None


def chunk_file(
    repo_root: str | Path,
    path: str | Path,
    cfg: dict,
    install_scope: str = "",
    drop_reason: list[str] | None = None,
) -> list[Chunk]:
    """Chunk a file for indexing.

    SEC-DZPUP-9.9.4-012 (Megumi-ruled, decisive semantics per Sukuna): secret
    detection is now PER-CHUNK, not whole-file. A chunk whose text matches
    contains_secret() is OMITTED from the returned list — the rest of the file
    is still indexed. This replaces the prior `if contains_secret(text): return []`
    whole-file drop (Defect B, BUG-CORTEX-INGEST-SECRET-FP-001), which discarded
    an entire legitimate document (e.g. an 18,237-line typed spec) over a handful
    of false-positive lines.

    `drop_reason`, if provided, is an out-parameter: each secret-shaped chunk
    skipped appends a "{rel}:{line_start}" marker to it, letting callers (index())
    report per-file/per-chunk secret-drop counts (SEC-DZPUP-9.9.4-011).
    """
    repo = Path(repo_root).resolve()
    p = Path(path).resolve()
    rel = p.relative_to(repo).as_posix()
    # Storage key carries the install scope; classification/trust use the CLEAN rel.
    skey = _storage_key(install_scope, rel)
    text = p.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    # AMD10-145 (ISS-RECALLRECENCY-9.13.0-001): the date each line inherits from the nearest heading above it that
    # names one (a heading that names none resets it), and the file's modification time as the fallback.
    try:
        _change_time: "datetime | None" = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        _change_time = None
    # SEC-CHUNKDATECAP-9.13.0-P2-001: every date below (the fallback and every heading date) is capped here.
    date_cap = _content_date_cap(_change_time)
    fallback_date = date_cap
    line_dates: "list[datetime | None]" = []
    _inherited: "datetime | None" = None
    _fence: "tuple[str, int] | None" = None
    _dated_suffix = p.suffix.lower() in _DATED_SUFFIXES
    for _ln in lines:
        if _dated_suffix:
            _was_open = _fence is not None
            _fence = _fence_transition(_ln, _fence)
            # a fence's own opening and closing lines, and every line inside it, are never headings
            if not _was_open and _fence is None and _HEADING_LINE_RE.match(_ln):
                _heading = _heading_content_date(_ln)
                _inherited = min(_heading, date_cap) if _heading is not None else None
        line_dates.append(_inherited)
    max_chars = int((cfg.get("chunk") or {}).get("code_max_chars" if p.suffix == ".py" else "md_max_chars", 1200))
    chunks: list[Chunk] = []
    start = 0
    while start < len(lines):
        end = start
        chars = 0
        while end < len(lines) and chars + len(lines[end]) + 1 <= max_chars:
            chars += len(lines[end]) + 1
            end += 1
        if end == start:
            end += 1
        body = "\n".join(lines[start:end]).strip()
        if body:
            # SEC-DZPUP-9.9.4-012: per-chunk secret gate. Only THIS chunk is
            # dropped; sibling chunks in the same file are unaffected.
            if contains_secret(body):
                if drop_reason is not None:
                    drop_reason.append(f"{rel}:{start + 1}")
                # SEC-DZPUP-9.9.4-011: loud, unconditional stderr signal — a
                # knowledge base that silently omits content is unacceptable
                # (Defect C, BUG-CORTEX-INGEST-SECRET-FP-001).
                print(
                    f"[cortex:ingest] REDACT {rel}:{start + 1}: secret-shaped chunk dropped from index.",
                    file=sys.stderr,
                )
                start = end
                continue
            content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
            chunks.append(
                Chunk(
                    id=f"{skey}:{start + 1}:{content_hash[:16]}",
                    source_path=skey,
                    source_type=_source_type(rel),
                    line_start=start + 1,
                    line_end=end,
                    content_hash=content_hash,
                    recorded_date=(
                        max((d for d in line_dates[start:end] if d is not None), default=fallback_date)
                    ).isoformat(timespec="seconds"),
                    text=body,
                    trust=_trust_for(rel),
                    suspect=has_injection(body),
                )
            )
        start = end
    # SEC-002 (v9.3.3): per-file chunk cap. If max_file_chunks > 0 and we exceeded
    # it, drop the entire file and warn. We check AFTER chunking so we get an accurate
    # count; dropping partial chunks would create index drift, so the all-or-nothing
    # policy is the safe choice. (Unrelated to the per-chunk secret gate above — this
    # is a size/volume guard, not a secret-content guard.)
    max_chunks = cfg.get("max_file_chunks", DEFAULT_CONFIG["max_file_chunks"])
    if max_chunks and len(chunks) > max_chunks:
        print(
            f"[cortex:ingest] SKIP {rel}: chunk cap exceeded "
            f"({len(chunks)} chunks > max_file_chunks={max_chunks}). "
            "Increase max_file_chunks or exclude this file.",
            file=sys.stderr,
        )
        return []
    return chunks


# ---------------------------------------------------------------------------
# AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001): the WINDOW HOOK.
#
# A background rebuild job (and, later, AMD10-124's pressure control) must be able to stop an index run
# BETWEEN committed ingestion windows, report progress, and make the next window smaller. The existing
# `progress` callback cannot carry that: `_safe_progress` swallows every exception on purpose (ISS-
# CORTEXINDEXSTAMP-9.13.0-001), so a cancel raised from it would silently never happen. `window_hook` is the
# separate, NON-swallowing channel. Design: `.protocol-state/pending-appends/2026-10-10-yuuji-AMD10-102-
# phase0-design.md` sections 2.6 and 2.7 and `...-phase0-revision1.md` (R6a, R7, R13).
#
# The hook is called, on the thread running `index()`:
#   phase "discover"           once, before the filesystem walk (files_scanned is 0 here);
#   phase "window"             before EVERY embed window (`window_chunks` is the size of the window about to
#                              embed, `batch_size` the size the next ones will use);
#   phase "waiting_for_store"  while a window is backing off after "database is locked" (see
#                              `flush_retry_backoffs`), so a stop is honoured during the wait;
#   phase "finalize"           once before the end-of-run cleanup, then before each source it prunes.
# It may BLOCK (that is how a pause works; it blocks only the calling thread), may return a
# `WindowDecision` asking for a different batch size for the next windows (smaller to downshift, larger to RESTORE, never
# above the configured size -- AMD10-147 Step 4a), and may raise `IndexInterrupted`.
# Any other exception it raises propagates as a failure of the run.
#
# What an interruption leaves behind. Chunks are upserted per window and a file's `source_state` is advanced
# only after the flush holding its chunks returned, so a run that stops between windows leaves every flushed
# file marked and every other file unmarked (redone next run; content-hash dedup prevents re-embedding).
# The end-of-run stale-ref prune is the one step a stop would skip, so a stop prunes the files that WERE
# flushed (time-boxed) before returning a PARTIAL report. `last_index` is NOT stamped, and orphan cleanup and
# eviction do not run. A CRASH before that prune still leaves stale refs (ISS-STALEREFINTERRUPT-9.13.0-001
# keeps that half open: its correct fix reorders AMD15-1's reviewed flush/prune sequence and needs its own review).
# ---------------------------------------------------------------------------

MIN_DOWNSHIFT_BATCH_SIZE = 8  # a hook may shrink the batch size, but never below this (Maki R13)
_CANCEL_CLEANUP_BUDGET_S = 30.0  # the time box for the stale-ref prune after a stop (Maki R7 bar)
_BACKOFF_STEP_S = 0.25  # the back-off sleeps in steps this long so the hook can stop it
_sleep = time.sleep  # module attributes so a test can drive a fake clock
_monotonic = time.monotonic


class IndexInterrupted(CortexError):
    """Raised by a window hook to stop an index run between windows. `reason` is one of "cancelled" (the
    owner asked), "pressure" (the pressure control gave up: the machine stayed too busy past its ceiling, or free
    memory fell to the critical line), "pressure_unmeasurable" (the same ceiling reached while the machine could not
    be measured), "lease_lost" (the host capacity lease behind this run's admission is no longer held), "lock_lost"
    (the `index.lock` this run owns was taken over, SEC-GATECOMMIT-9.13.0-P3-012) or "shutdown" (the Cortex UI
    service is exiting, Maki 102a2 finding 5). `index()` catches it and returns a partial report."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = str(reason)
        super().__init__(detail or f"index run interrupted: {self.reason}")


@dataclass(frozen=True)
class WindowInfo:
    """What the hook is told. Numbers and fixed strings only (no paths), so a hook may forward them."""

    phase: str  # "discover" | "window" | "waiting_for_store" | "finalize"
    files_scanned: int
    files_done: int
    chunks_upserted: int
    window_chunks: int  # size of the window about to embed (0 outside "window")
    batch_size: int  # the window size currently in force


@dataclass(frozen=True)
class WindowDecision:
    """A hook's answer. `batch_size` asks for a different window size from the next one on. It is clamped to the
    floor `MIN_DOWNSHIFT_BATCH_SIZE` and it can never exceed the CONFIGURED size (`index.batch_size`): a hook may
    shrink the windows and later RESTORE them, up to that ceiling (AMD10-147 Step 4a; before it, every downshift was
    permanent for the run, so a pressure controller that calmed down could never get its windows back)."""

    batch_size: Optional[int] = None


WindowHook = Callable[[WindowInfo], Optional[WindowDecision]]


def _is_locked_error(exc: BaseException) -> bool:
    """True for a SQLite/SQLCipher "database is locked" OperationalError (either driver)."""
    return type(exc).__name__ == "OperationalError" and "database is locked" in str(exc).lower()


class _WindowCtl:
    """Run-scoped state shared by `index()` and `_flush_windowed()`: the hook, the batch size in force, the
    retry policy and the counters the hook is told. One per `index()` call; `hook` is None for a plain run."""

    __slots__ = ("hook", "batch_size", "max_batch_size", "backoffs", "files_scanned", "files_done", "chunks_upserted",
                 "progress_dir", "_progress_at", "_progress_phase")

    def __init__(self, hook: "Optional[WindowHook]", batch_size: int, backoffs: "tuple[float, ...]",
                 progress_dir: "Optional[Path]" = None) -> None:
        self.hook = hook
        self.batch_size = batch_size
        self.max_batch_size = batch_size  # the CONFIGURED size: the ceiling a restore may reach, never exceeded
        self.backoffs = backoffs
        self.files_scanned = 0
        self.files_done = 0
        self.chunks_upserted = 0
        self.progress_dir = progress_dir  # where other processes read this run's progress; None = not published
        self._progress_at = 0.0
        self._progress_phase = ""

    def publish(self, phase: str) -> None:
        """Save the counts for other processes: on every change of phase, else at most every PROGRESS_INTERVAL_S."""
        if self.progress_dir is None:
            return
        now = time.monotonic()
        if phase == self._progress_phase and now - self._progress_at < index_lock.PROGRESS_INTERVAL_S:
            return
        if index_lock.write_progress(
            self.progress_dir, phase=phase, files_done=self.files_done, files_total=self.files_scanned
        ):  # a write that failed is retried at the next call, not after the interval
            self._progress_at, self._progress_phase = now, phase

    def call(self, phase: str, window_chunks: int = 0) -> None:
        self.publish(phase)
        if self.hook is None:
            return
        decision = self.hook(
            WindowInfo(
                phase=phase,
                files_scanned=self.files_scanned,
                files_done=self.files_done,
                chunks_upserted=self.chunks_upserted,
                window_chunks=window_chunks,
                batch_size=self.batch_size,
            )
        )
        if phase == "window" and isinstance(decision, WindowDecision) and decision.batch_size is not None:
            requested = int(decision.batch_size)
            self.batch_size = min(self.max_batch_size, max(MIN_DOWNSHIFT_BATCH_SIZE, requested))


def _backoff_wait(seconds: float, ctl: "_WindowCtl") -> None:
    """Waits `seconds` in short steps, telling the hook "waiting_for_store" at each step so a stop (or a
    heartbeat) is honoured during the wait. Without a hook it simply sleeps."""
    deadline = _monotonic() + seconds
    while True:
        ctl.call("waiting_for_store")
        remaining = deadline - _monotonic()
        if remaining <= 0:
            return
        _sleep(min(_BACKOFF_STEP_S, remaining))


class _MemoEmbedder:
    """Wraps an embedder for ONE window's retries: `embed_many` computes a text's vector the first time it is asked
    for and returns the remembered vector afterwards. Only texts not yet seen reach the real embedder, in one call,
    so a window without a retry makes the identical single call it always did. A count mismatch from the real
    embedder is passed through un-remembered, so `_flush`'s own cardinality guard still fires."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self._vectors: "dict[str, object]" = {}

    def __getattr__(self, name):  # dim, stub, embed ... everything else is the real embedder's
        return getattr(self._inner, name)

    def embed_many(self, texts):
        items = list(texts)
        missing = [t for t in items if t not in self._vectors]
        if missing:
            computed = self._inner.embed_many(missing)
            if len(computed) != len(missing):
                return computed
            for text, vector in zip(missing, computed):
                self._vectors[text] = vector
        return [self._vectors[t] for t in items]


def _flush_with_retry(chunks: "list[Chunk]", store: Store, embedder, ctl: "_WindowCtl") -> int:
    """`_flush()` with the optional R6a retry policy: a window that finds the store locked by another
    writer (a Cortex UI remember, a hook) is retried after each back-off in `ctl.backoffs` (the job uses 1, 2
    and 4 seconds), then the original error surfaces. Only "database is locked" is retried. `_flush` is
    idempotent per window (its present-chunk refs upsert first; both transactions are keyed), so a retry
    after a failure in its second transaction re-applies nothing twice."""
    attempt = 0
    # Maki 102a2 finding 4: embed each text ONCE per window. A retry re-runs `_flush`, which would run
    # `embed_many` again for the same texts before reaching the store write that failed; the memo returns the
    # vectors computed by the first attempt instead.
    embedder = _MemoEmbedder(embedder)
    while True:
        try:
            return _flush(chunks, store, embedder)
        except Exception as exc:  # noqa: BLE001 - only a locked store is retried; everything else re-raises
            if attempt >= len(ctl.backoffs) or not _is_locked_error(exc):
                raise
            delay = ctl.backoffs[attempt]
        attempt += 1
        _backoff_wait(delay, ctl)


def _safe_progress(progress, data: dict) -> None:
    """ISS-CORTEXINDEXSTAMP-9.13.0-001: `progress` is a caller-supplied,
    best-effort observability callback (brain.py's `_progress` writes to
    stderr with flush=True). It must NEVER be load-bearing for index
    completion. In the orphaned-child topology that caused this incident
    (a coordinator timeout kills cortex_trigger.py; its `brain.py index`
    grandchild keeps running with stdout/stderr pipes whose reader is gone),
    a flush=True write to a broken pipe raises -- and an unguarded call here
    would abort the whole run (and lose already-flushed content's stamp)
    over a telemetry write nobody is reading. Fail-soft: log and continue.
    """
    if progress is None:
        return
    try:
        progress(data)
    except Exception as exc:  # fail-soft — never abort indexing over telemetry
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "Cortex: progress callback failed (fail-soft): %s", exc
        )


def index(repo_root: str | Path, cfg: dict, store: Store, embedder, *, dry_run: bool = False, force: bool = False, progress=None, install_scope: str | None = None, grant=None, window_hook: "Optional[WindowHook]" = None, flush_retry_backoffs: "tuple[float, ...]" = ()) -> dict:
    # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the admission tripwire. Index WORK (a real, non-STUB
    # embedder, not a dry run) cannot start without a valid grant issued by
    # cortex.index_admission.admit_index_run in this process, still fresh, matching the embedder
    # session's thread cap. It stops omission and accidental forgery, not a hostile in-process
    # caller (see index_admission's module docstring). Exempt: dry runs, no embedder, and an
    # embedder that declares `stub is True`. First statement on purpose: nothing is read or
    # discovered before it fires.
    require_grant(embedder, grant, dry_run=dry_run)
    batch_size = int((cfg.get("index") or {}).get("batch_size", 64))
    # BUG-CORTEX-005: derive the install scope (empty unless a shared store is opted
    # into). All source keys, state lookups, and orphan cleanup use the storage key.
    scope = paths.index_scope(repo_root, cfg) if install_scope is None else install_scope
    # AMD10-102a2: the window-hook control block (None hook for a dry run: a dry run embeds and writes
    # nothing, so there is nothing to interrupt). The names the interrupted-run report needs are bound
    # BEFORE the `try` so a stop requested at the very first hook call has them.
    ctl = _WindowCtl(
        None if dry_run else window_hook,
        batch_size,
        tuple(float(b) for b in (flush_retry_backoffs or ())),
        None if dry_run or getattr(store, "db_path", None) is None else Path(store.db_path).parent,
    )
    files: "list[Path]" = []
    all_chunks = upserted = skipped = removed = 0
    files_dropped_secret = files_fully_omitted_secret = chunks_dropped_secret = skipped_forgotten = 0
    pending_stale_cleanup: "dict[str, set[int]]" = {}
    pending_source_state: "dict[str, tuple[int, int, str]]" = {}
    try:
        ctl.call("discover")
        files = discover(repo_root, cfg)
        ctl.files_scanned = len(files)
        all_chunks = 0
        upserted = 0
        skipped = 0
        removed = 0
        # SEC-DZPUP-9.9.4-011: observability counters for the per-chunk secret gate
        # (SEC-DZPUP-9.9.4-012).
        #
        # CODE-001 (Toji audit 2026-07-11, MEDIUM): `files_dropped_secret` was named
        # as though it counted files whose content vanished from the index, but its
        # actual semantics were "had >=1 chunk redacted" -- clean sibling chunks from
        # the SAME file are still indexed (see the per-chunk gate in chunk_file()
        # above), so a telemetry consumer reading files_dropped_secret > 0 could
        # wrongly conclude an entire source disappeared. Three fields now report
        # this precisely:
        #   files_with_secret_redactions - files with >=1 redacted chunk, REGARDLESS
        #     of whether clean siblings from that file were still indexed. This is
        #     the accurately-named successor to the old field.
        #   files_fully_omitted_secret   - the STRICT SUBSET of the above where the
        #     file ended up with ZERO indexed chunks (every chunk in it was secret-
        #     shaped, or the file was otherwise fully dropped) -- i.e. content
        #     actually vanished from the index, not merely partially redacted.
        #   files_dropped_secret         - BACK-COMPAT ALIAS, always numerically
        #     equal to files_with_secret_redactions. Kept so existing consumers/
        #     tests reading this key are not broken by this rename.
        # chunks_dropped_secret is the total redacted-chunk count across the run
        # (unchanged). All four surface in the returned result dict so a knowledge
        # base can never silently omit content without it showing up in
        # `brain.sh index` output.
        files_dropped_secret = 0
        files_fully_omitted_secret = 0
        chunks_dropped_secret = 0
        # AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124): the
        # D124 tombstone read -- ONE query for the whole walk (never per-file),
        # matching list_indexed_sources()'s own established "scan the small
        # table into a Python set once" precedent (Todo design §3).
        forgotten = store.forgotten_sources()
        skipped_forgotten = 0
        pending: list[Chunk] = []
        # AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 2): for a re-processed
        # (changed, non-empty) file on a content-addressed schema, this maps
        # storage_key -> the set of line_start values its NEW chunk set uses.
        # See the "upsert-then-prune-stale" note at the delete_by_source call
        # site below for why this replaces the old "delete-then-reinsert" order.
        pending_stale_cleanup: dict[str, set[int]] = {}
        # AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-001, Megumi Finding 1, P1):
        # set_source_state() must not be called until a flush that actually
        # contains this file's chunks has durably returned -- see the deferred-
        # write site below (mirrors pending_stale_cleanup's own deferral
        # pattern). pending_source_state maps skey -> the (mtime_ns, size,
        # indexed_at) tuple to write once flushed; pending_skeys is the set of
        # skeys whose chunks are CURRENTLY sitting in `pending`, unflushed --
        # cleared together with `pending` right after each successful flush.
        pending_source_state: dict[str, tuple[int, int, str]] = {}
        pending_skeys: set[str] = set()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        discovered_sources: set[str] = set()
        for file_index, path in enumerate(files, 1):
            ctl.files_done = file_index
            ctl.publish("window")  # a long stretch of unchanged files flushes nothing and calls no hook
            rel = path.relative_to(Path(repo_root).resolve()).as_posix()
            skey = _storage_key(scope, rel)
            # AMD14-2: a tombstoned source is skipped BEFORE it is ever added to
            # discovered_sources -- it is never chunked, never touches
            # store.delete_by_source/store.set_source_state, and (having already
            # had its source_state row deleted at Forget time) was never going
            # to appear in `owned` for the post-loop orphan-cleanup diff either
            # way. This ordering makes "tombstoned sources are completely
            # untouched by this run" true by construction (Todo design §3).
            if skey in forgotten:
                skipped_forgotten += 1
                continue
            discovered_sources.add(skey)
            stat = path.stat()
            if not dry_run and not force and store.source_state(skey) == (stat.st_mtime_ns, stat.st_size):
                skipped += 1
                continue
            drop_reason: list[str] = []
            file_chunks = chunk_file(repo_root, path, cfg, install_scope=scope, drop_reason=drop_reason)
            if drop_reason:
                # CODE-001: this file had >=1 chunk redacted (files_with_secret_redactions
                # / files_dropped_secret alias). It is ADDITIONALLY counted as fully
                # omitted only when it produced zero indexed chunks overall.
                files_dropped_secret += 1
                chunks_dropped_secret += len(drop_reason)
                if not file_chunks:
                    files_fully_omitted_secret += 1
            all_chunks += len(file_chunks)
            if dry_run:
                continue
            if not file_chunks:
                # File produced zero chunks (fully redacted or now-empty): there is
                # no new chunk set to upsert-then-prune against, so the old
                # "delete everything for this source now" behavior is still
                # correct and unchanged here.
                removed += store.delete_by_source(skey)
                store.delete_source_state(skey)
                continue
            # AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 2): do NOT
            # delete_by_source() this file's EXISTING refs before re-chunking it.
            # content_refs upsert is keyed ON CONFLICT(storage_key, line_start),
            # so re-inserting the file's current chunks keeps every UNCHANGED
            # line_start's row (and its content_hash) alive and in place -- which
            # is exactly the state _flush()'s content-hash prefilter depends on.
            # Deleting first (the old order) immediately orphan-GCs a solely-
            # self-referenced file's content rows, so an APPENDED file's
            # unchanged head would already be gone by the time the prefilter ran
            # -- defeating part 2 for precisely the case it was built for
            # (measured provenance: domain.record.md, self-referenced, ~99%
            # unchanged content per re-index). Stale rows -- line_starts that no
            # longer exist in the NEW chunk set, e.g. the file shrank or was
            # rewritten -- are pruned AFTER this file's chunks are actually
            # flushed (main loop batch OR the tail flush below), via
            # pending_stale_cleanup, never before. v1 (legacy, non-content-
            # addressed) schema is unaffected -- out of scope for AMD15-1 -- and
            # keeps the original delete-then-insert order exactly.
            if store._active_schema >= 2:
                pending_stale_cleanup[skey] = {c.line_start for c in file_chunks}
            else:
                removed += store.delete_by_source(skey)
            pending.extend(file_chunks)
            # AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-001, Megumi Finding 1, P1):
            # do NOT call set_source_state() here. The OLD code called it
            # unconditionally at this point, before `pending` had necessarily
            # been flushed -- a crash between here and the next successful flush
            # left `source_state` durably claiming this file's NEW mtime/size
            # while its chunks were never committed, permanently skipping it on
            # every later incremental run (silent, no error). Instead, record
            # what WOULD be written, and this file's skey as "unflushed", then
            # write it for real only after a flush that actually contained it
            # has durably returned (both flush points below do this identically
            # -- applies uniformly to v1 and v2+, since the crash window is the
            # same shape on both: `pending`/`_flush()` batching is schema-
            # agnostic).
            pending_source_state[skey] = (stat.st_mtime_ns, stat.st_size, now)
            pending_skeys.add(skey)
            if len(pending) >= ctl.batch_size:
                # AMD10-82 (ISS-CORTEXINDEXMEM-9.13.0-001): _flush_windowed caps
                # any single embed call at batch_size, even though `pending`
                # itself may be much larger (one oversized file's whole chunk
                # set) -- see _flush_windowed's own docstring. (AMD10-102a2: the
                # size in force is `ctl.batch_size`, which a window hook may only
                # shrink; with no hook it is `batch_size` for the whole run.)
                upserted += _flush_windowed(pending, store, embedder, batch_size, ctl)
                _safe_progress(progress, {"files_scanned": len(files), "files_done": file_index, "chunks_upserted": upserted})
                pending = []
                # Only NOW, after _flush() has durably returned for this batch,
                # is it safe to advance source_state for every skey whose chunks
                # were just included in it.
                for flushed_skey in pending_skeys:
                    m_ns, sz, idx_at = pending_source_state.pop(flushed_skey)
                    store.set_source_state(flushed_skey, mtime_ns=m_ns, size=sz, indexed_at=idx_at)
                pending_skeys = set()
        if dry_run:
            return {
                "files_scanned": len(files),
                "files_skipped": 0,
                "chunks": all_chunks,
                "upserted": 0,
                "removed": 0,
                "files_dropped_secret": files_dropped_secret,  # back-compat alias (CODE-001)
                "chunks_dropped_secret": chunks_dropped_secret,
                "files_with_secret_redactions": files_dropped_secret,
                "files_fully_omitted_secret": files_fully_omitted_secret,
                "files_skipped_forgotten": skipped_forgotten,  # AMD14-2
            }
        if pending:
            # AMD10-82: same windowed cap as the mid-loop flush above.
            upserted += _flush_windowed(pending, store, embedder, batch_size, ctl)
            _safe_progress(progress, {"files_scanned": len(files), "files_done": len(files), "chunks_upserted": upserted})
            # AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-001): same deferred advance
            # for the tail flush -- see the mid-loop site above for the full
            # rationale. By construction every skey still in pending_skeys at
            # this point has its chunks in THIS pending list (nothing is added
            # to `pending` without also being added to pending_skeys, and both
            # are only ever cleared together, right after a flush), so this is
            # exactly the file set the tail flush just durably committed.
            for flushed_skey in pending_skeys:
                m_ns, sz, idx_at = pending_source_state.pop(flushed_skey)
                store.set_source_state(flushed_skey, mtime_ns=m_ns, size=sz, indexed_at=idx_at)
            pending_skeys = set()
        # AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 2): prune STALE refs now,
        # AFTER every file's chunks from this run (main-loop batches + the tail
        # flush above) have been durably upserted. Pruning any earlier would
        # destroy content_hash rows the content-hash prefilter in _flush() still
        # needed to see as "already present" for a LATER file/batch in this same
        # run (e.g. two files sharing byte-identical content, or this file's own
        # unchanged head being re-embedded needlessly if pruned before its own
        # flush lands). delete_stale_refs() only removes line_starts that are
        # genuinely gone from the file's current chunk set; every line_start
        # still present was already kept alive in place by the ON CONFLICT
        # upsert during the flush(es) above.
        ctl.call("finalize")
        for skey, keep_line_starts in list(pending_stale_cleanup.items()):
            # AMD10-102a2: cancel-aware. A stop requested here leaves the unprocessed sources in
            # `pending_stale_cleanup` for the time-boxed pass in the `except` below; a source already
            # pruned is dropped from the dict so that pass never repeats it.
            ctl.call("finalize")
            removed += store.delete_stale_refs(skey, keep_line_starts)
            del pending_stale_cleanup[skey]
    except IndexInterrupted as stop:
        # AMD10-102a2 (design 2.7): the stop is honoured BETWEEN windows, so every window that returned is
        # committed. Prune the stale refs of the files whose chunks WERE flushed (their `source_state` is
        # already advanced, so a later incremental run would skip them and the stale chunks would stay
        # searchable), inside a time box; files not yet flushed keep their old refs and are redone next run.
        # No `last_index` stamp, no orphan cleanup, no eviction: none of that is true of a partial run.
        flushed_cleanup = {k: v for k, v in pending_stale_cleanup.items() if k not in pending_source_state}
        cleaned = 0
        still_pending = 0
        # AMD10-102a2 round 1 (Megumi finding 1): a `lock_lost` stop means ANOTHER process now owns index.lock
        # (a restore, reset, compact or a second indexer), so this process must stop writing to the store. The
        # prune is a write; it runs only while the lock is still ours (`cancelled`, `pressure`). On `lock_lost`
        # every flushed source is reported in `stale_refs_pending` instead. Residual (disclosed): those files'
        # `source_state` is already advanced, so an incremental run skips them and their stale refs stay until
        # the file changes or a full (forced) index runs.
        # A `shutdown` stop (the service is exiting; its wait is 15 s, the prune box 30 s) is treated the same way for
        # the same disclosed residual (Maki 102a2 finding 5), though there the lock is still ours.
        prune_allowed = stop.reason not in ("lock_lost", "shutdown")
        deadline = _monotonic() + _CANCEL_CLEANUP_BUDGET_S
        for skey, keep_line_starts in flushed_cleanup.items():
            if not prune_allowed or _monotonic() >= deadline:
                still_pending += 1
                continue
            try:
                cleaned += store.delete_stale_refs(skey, keep_line_starts)
            except Exception as exc:  # noqa: BLE001 - fail-soft: a stale ref left behind is the pre-existing residual
                import logging as _logging

                _logging.getLogger(__name__).warning(
                    "Cortex: stale-ref cleanup after an interrupted index failed for one source (fail-soft): %s", exc
                )
                still_pending += 1
        return {
            "interrupted": True,
            "reason": stop.reason,
            "files_scanned": len(files),
            "files_skipped": skipped,
            "chunks": all_chunks,
            "upserted": ctl.chunks_upserted,
            "removed": removed + cleaned,
            "files_dropped_secret": files_dropped_secret,  # back-compat alias (CODE-001)
            "chunks_dropped_secret": chunks_dropped_secret,
            "files_with_secret_redactions": files_dropped_secret,
            "files_fully_omitted_secret": files_fully_omitted_secret,
            "files_skipped_forgotten": skipped_forgotten,  # AMD14-2
            "archive_recent": {"promoted": [], "demoted": []},
            "stale_refs_cleaned": cleaned,
            "stale_refs_pending": still_pending,
        }
    # ISS-CORTEXINDEXSTAMP-9.13.0-001: `last_index` is stamped HERE, immediately
    # after all content-level work (main loop + tail flush) has been durably
    # committed (each `_flush()` batch is durably committed via one or two
    # independent SQLite transactions -- AMD15-1, FEAT-CORTEXINDEXFAST-9.13.0-001
    # part 1/2: `store.upsert()` commits ONCE for the batch's genuinely-new
    # chunks, `store.upsert_refs()` commits ONCE more for chunks whose content
    # was already present -- see store.py `_upsert_v2`/`upsert_refs`, each
    # opens its own connection and commits the whole batch atomically on
    # success; PRIOR to AMD15-1 this was one commit PER CHUNK instead), and
    # BEFORE any non-essential tail work runs. Production incident 2026-09-08:
    # a coordinator timeout killed
    # cortex_trigger.py while its orphaned `brain.py index` grandchild kept
    # running with stdout/stderr pipes whose reader was gone; the run's content
    # was fully committed but `last_index` was never observed to update and no
    # `crypto.index_job` SIEM event was ever emitted -- proof the run crashed
    # somewhere in this tail. Ordering `set_meta` first, and fail-soft-isolating
    # everything after it, means a stamp is honest ("this content is indexed
    # as of `now`") independent of whether best-effort cleanup/telemetry work
    # later in this function succeeds.
    store.set_meta("last_index", now)
    # Orphan cleanup is SCOPE-AWARE: an install only removes its OWN sources, never
    # another install's entries from a shared data dir. Fail-soft (mirrors
    # _reclassify_archive_recent/_run_post_index_eviction below): a failure here
    # (e.g. a load-only "database is locked" from concurrent access, CLAUDE.md
    # rule 10c) must never discard the `last_index` stamp already written above,
    # nor crash a run whose actual content work already succeeded.
    try:
        owned = {s for s in store.list_indexed_sources() if _belongs_to_scope(s, scope)}
        for source in owned - discovered_sources:
            removed += store.delete_by_source(source)
    except Exception as exc:  # fail-soft, like _run_post_index_eviction
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "Cortex: orphan-source cleanup failed (fail-soft): %s", exc
        )
    # FEAT-RECORDROTATION-9.13.0-001 (spec s10, REQ-22/23): re-tag the newest
    # archive per protected record as 'archive_recent' (never-evict) BEFORE
    # eviction runs, so a just-indexed rotation is protected on the very same
    # index() call that discovered it. Fail-soft; never raises.
    reclass = _reclassify_archive_recent(store, repo_root, cfg, scope)
    # WI-S3-5 (Stage 3 Phase 1, v9.7.0): post-index eviction.
    # Run ONLY when storage_budget_mb is configured AND DB is over budget.
    # Fail-soft: eviction errors log a WARNING but never fail the index run.
    # Budget None (default) = unlimited = skip eviction entirely.
    _run_post_index_eviction(store, cfg)
    return {
        "files_scanned": len(files),
        "files_skipped": skipped,
        "chunks": all_chunks,
        "upserted": upserted,
        "removed": removed,
        "files_dropped_secret": files_dropped_secret,  # back-compat alias (CODE-001)
        "chunks_dropped_secret": chunks_dropped_secret,
        "files_with_secret_redactions": files_dropped_secret,
        "files_fully_omitted_secret": files_fully_omitted_secret,
        "files_skipped_forgotten": skipped_forgotten,  # AMD14-2
        "archive_recent": reclass,
    }


def _evict_stale_rotation_module(state_dir_str: str) -> None:
    """SEC-RECORDROTATION-9.13.0-015 (Megumi A9.10 review, Finding 1, CWE-706):
    evict a cached `sys.modules['rotation']` if it was NOT loaded from THIS
    call's `state_dir_str`.

    `_reclassify_archive_recent` imports the bare top-level module name
    `rotation`, guarded historically by a membership-only `if state_dir_str
    not in sys.path` check -- the exact anti-pattern class that
    `BUG-TESTORDER-9.13.0-001` (fixed 2026-08-24, commit `c23d2272`; codified
    in CLAUDE.md's Zero Failed Tests section) proved unsafe: Python caches
    modules by bare name in `sys.modules`, so a membership check on
    `sys.path` says nothing about *which* already-imported module a later
    bare `import rotation` will actually return.

    The 7 already-fixed sites for that bug anchor to one FIXED canonical
    directory, so re-asserting it at `sys.path[0]` immediately before the
    import is a complete fix there. Here `state_dir` is derived from the
    caller-supplied `repo_root`, which legitimately varies per call
    (multi-install / shared-brain Cortex is a supported deployment mode --
    see this module's BUG-CORTEX-005 header comment). A position-0 guard on
    a *variable* target does not prevent the hazard: once
    `sys.modules['rotation']` is bound to one repo_root's `rotation.py`, a
    later `import rotation` for a *different* repo_root silently returns the
    already-cached module regardless of what is newly inserted at
    `sys.path[0]`.

    This mirrors `tests/brain/_module_purge.py`'s own established pattern
    (evict-by-`__file__`-mismatch before trusting a cached module) rather
    than inventing a new mechanism, scoped to the single bare name
    `rotation`.
    """
    cached = sys.modules.get("rotation")
    if cached is None:
        return
    # SEC-RECORDROTATION-9.13.0-022 (CWE-706): boundary-aware equality of the
    # cached module's DIRECTORY against state_dir -- never a substring
    # startswith, which a sibling directory whose name merely extends this one
    # (".protocol-state-old") would satisfy. Both sides are normalised
    # (separators, "." segments, case on Windows) before comparing.
    cached_file = str(getattr(cached, "__file__", "") or "")
    fresh = False
    if cached_file:
        try:
            fresh = os.path.normcase(os.path.normpath(os.path.dirname(cached_file))) == os.path.normcase(
                os.path.normpath(state_dir_str)
            )
        except (TypeError, ValueError):
            fresh = False
    if not fresh:
        del sys.modules["rotation"]  # stale copy from a different repo_root -- evict before re-import


def _load_rotation_module(state_dir_str: str):
    """CODE-RECORDROTATION-9.13.0-001 (Toji audit 2026-08-29, confirmed by
    Megumi's Tier-3 triage; reopens SEC-RECORDROTATION-9.13.0-015):
    deterministically resolve `<state_dir_str>/rotation.py` via
    `importlib.util.spec_from_file_location`, bypassing `sys.path` entirely.

    The fix `_evict_stale_rotation_module` implements evicts a STALE CACHED
    module by `__file__` mismatch, but the caller previously still resolved
    a *fresh* import via a bare `import rotation`, guarded only by
    `if state_dir_str not in sys.path: sys.path.insert(0, state_dir_str)`.
    That guard proves MEMBERSHIP, never POSITION -- exactly the anti-pattern
    class `BUG-TESTORDER-9.13.0-001` named (fixed 2026-08-24, commit
    `c23d2272`). For that bug's 7 sites, a position-0 re-insert
    (`if sys.path[0] != target: sys.path.insert(0, target)`) was a complete
    fix because every site's target is ONE FIXED canonical directory --
    once always reinserted at position 0, it stays resolvable first forever.
    This call site is different: `state_dir` varies per caller-supplied
    `repo_root` (multi-install / shared-brain Cortex is a supported
    deployment mode -- see this module's BUG-CORTEX-005 header comment), so
    a position-0 re-insert here would still leave a SECOND, now-stale entry
    for a previously requested install's directory somewhere later in
    `sys.path` -- correct for a two-repo_root A/B alternation, but each
    additional distinct repo_root previously seen would accumulate its own
    now-irrelevant leftover entry, and the invariant "whichever the CALLER
    most recently asked for resolves first" would be re-established only by
    the *next* insert, not intrinsically guaranteed for any interleaving.
    Loading directly by file path removes `sys.path` -- and therefore
    position, membership, and interleaving order -- from the resolution
    path altogether: the module returned is always exactly the file at
    `state_dir_str/rotation.py`, independent of whatever else is cached in
    `sys.modules['rotation']` under a DIFFERENT repo_root or present
    anywhere in `sys.path`. `rotation.py` has zero local/relative imports
    (stdlib only, verified at CODE-RECORDROTATION-9.13.0-001 remediation
    time), so it does not itself need `state_dir_str` on `sys.path` to
    resolve its own imports -- nothing is lost by not adding it.
    BUG-TESTORDER-9.13.0-002 remediation (2026-09-02, root-caused live via a
    reproducible ~20-minute `tests/brain`-then-`tests/test_session_rotation_
    advisory.py` union: `4 failed` -- `test_three_lines`, `test_start_banner_
    when_due`, `test_envelope_carries_record_rotation`): this function
    previously bound `sys.modules["rotation"] = module` BEFORE calling
    `spec.loader.exec_module(module)`. For a `state_dir_str` whose
    `rotation.py` does not exist (the overwhelming majority of `tests/brain`
    fixtures that call `ingest.index()` on a bare `tmp_path` repo WITHOUT
    `test_archive_recent.py`'s own opt-in `.protocol-state/rotation.py`
    fixture -- see that file's `_repo_root_has_rotation_module` docstring),
    `exec_module` raises (`FileNotFoundError`) -- but the ALREADY-BOUND,
    NEVER-FULLY-EXECUTED placeholder module object is left behind in
    `sys.modules["rotation"]`, permanently missing every attribute
    `rotation.py` actually defines (`advisory`, `advisory_lines`,
    `ARCHIVE_DIRS`, ...). `_reclassify_archive_recent`'s own outer
    fail-soft `except Exception` swallows the `FileNotFoundError` here, so
    NOTHING in this module's own tests ever observed the poisoned cache --
    but any LATER, completely unrelated bare `import rotation` anywhere else
    in the same process (e.g. `.protocol-state/session_monitor.py`'s
    `_rotation_module()`) then hits this attribute-less placeholder as a
    `sys.modules` cache HIT, and every call like `rot.advisory(...)` raises
    `AttributeError` -- silently degrading (session_monitor's own advisory
    paths catch broadly and fall back to placeholder text / `None` fields)
    rather than crashing, which is exactly why this was invisible until a
    real cross-suite union was run. Fixed by only binding
    `sys.modules["rotation"]` AFTER `exec_module` succeeds, and explicitly
    removing any placeholder this call itself created on failure -- so a
    failed load here leaves `sys.modules` exactly as it was before this call
    (after `_evict_stale_rotation_module`'s own eviction, which is unchanged
    and correct on its own), never a broken stand-in for the bare name every
    OTHER caller in the process also depends on.
    """
    rotation_file = Path(state_dir_str) / "rotation.py"
    spec = importlib.util.spec_from_file_location("rotation", rotation_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot resolve rotation module spec at {rotation_file}")
    module = importlib.util.module_from_spec(spec)
    # `sys.modules["rotation"]` MUST be registered BEFORE `exec_module` runs --
    # this is the standard CPython import idiom, required because
    # `rotation.py`'s own `@dataclass(frozen=True)` decorators call
    # `sys.modules.get(cls.__module__).__dict__` DURING module execution
    # (`dataclasses._is_type`), which raises `AttributeError: 'NoneType'
    # object has no attribute '__dict__'` if "rotation" is not yet a
    # sys.modules key at that point (confirmed by direct repro while fixing
    # this function -- an earlier draft of this fix deferred registration
    # until after a successful exec_module and broke exactly this). The
    # BUG-TESTORDER-9.13.0-002 hazard this function closes is NOT about
    # registering early -- it is about a FAILED exec_module leaving that
    # early registration behind as a permanent, attribute-less placeholder.
    sys.modules["rotation"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # Never leave a partially-initialized module bound under the bare
        # name "rotation" -- see the BUG-TESTORDER-9.13.0-002 remediation
        # note above for the exact cross-suite poisoning this prevents.
        sys.modules.pop("rotation", None)
        raise
    return module


def _reclassify_archive_recent(store: "Store", repo_root: str | Path, cfg: dict, install_scope: str | None = None) -> dict:
    """FEAT-RECORDROTATION-9.13.0-001 (spec s10, REQ-22/23): the newest chain
    link per protected record (chain.jsonl TAIL seq -- NEVER mtime) is
    'archive_recent' (never evicted, see store._evict_to_budget); every OLDER
    link for that same record is 'archive' (evictable). Per-record scoped: a
    record's rotation only ever re-tags storage_keys under THAT record's own
    archive_dir. A pure re-tag via Store.reclassify_source_type() -- no
    re-chunk, no re-embed. Fail-soft (mirrors _run_post_index_eviction): any
    failure (missing/unimportable rotation.py, unreadable chain.jsonl, etc.)
    is logged as a WARNING and never fails the index run.

    Module resolution is POSITION-INDEPENDENT (CODE-RECORDROTATION-9.13.0-001):
    `_evict_stale_rotation_module` drops a cached module whose `__file__`
    does not belong to this call's `state_dir`, and `_load_rotation_module`
    (used only when nothing valid remains cached) loads the target file
    directly via `importlib.util.spec_from_file_location` -- never a bare
    `import rotation` resolved through `sys.path` search order. See
    `_load_rotation_module`'s docstring for why a `sys.path` membership (or
    even position-0) guard cannot fully close this for a variable,
    caller-supplied target.
    """
    promoted: list[str] = []
    demoted: list[str] = []
    try:
        state_dir = Path(repo_root).resolve() / ".protocol-state"
        state_dir_str = str(state_dir)
        _evict_stale_rotation_module(state_dir_str)
        cached = sys.modules.get("rotation")
        rot = cached if cached is not None else _load_rotation_module(state_dir_str)  # type: ignore

        scope = install_scope if install_scope is not None else paths.index_scope(repo_root, cfg)
        for key, adir in rot.ARCHIVE_DIRS.items():
            try:
                _, links = rot.read_chain(repo_root, key)
            except Exception:
                # No chain (record not yet rotated, or unreadable) -- nothing to reclassify
                # for this record this run.
                continue
            if not links:
                continue
            newest_rel = f"{adir}/{links[-1].archive_file}"
            for skey, st in store.source_types_for_prefix(adir + "/").items():
                rel = skey.split("/", 1)[1] if _is_scoped_storage_key(skey) else skey
                want = "archive_recent" if rel == newest_rel else "archive"
                if st != want and st in ("archive", "archive_recent"):
                    store.reclassify_source_type(skey, want)
                    (promoted if want == "archive_recent" else demoted).append(skey)
    except Exception as exc:  # fail-soft, like _run_post_index_eviction
        import logging as _logging
        _logging.getLogger(__name__).warning(
            "Cortex: archive_recent reclassification failed (fail-soft): %s", exc
        )
    return {"promoted": promoted, "demoted": demoted}


def _run_post_index_eviction(store: "Store", cfg: dict) -> None:
    """WI-S3-5 helper: invoke eviction if over budget (fail-soft).

    Separated from index() to keep the main function clean.
    Uses a SEPARATE connection to run eviction outside the index transaction.
    """
    import logging as _logging
    _elog = _logging.getLogger(__name__)

    budget_mb = cfg.get("storage_budget_mb")
    if budget_mb is None:
        return  # unlimited — no eviction

    try:
        current_mb = store._db_size_mb()
        if current_mb <= budget_mb:
            return  # within budget — skip

        _elog.info(
            "Cortex: post-index eviction triggered (%.1f MB > budget %.1f MB)",
            current_mb, budget_mb,
        )
        with store.connect() as conn:
            result = store._evict_to_budget(conn, target_mb=float(budget_mb))
        if result["evicted_count"] > 0:
            _elog.info(
                "Cortex: evicted %d chunks (~%.2f MB estimate) — tiers: %s",
                result["evicted_count"],
                result["evicted_mb_estimate"],
                result["tiers_used"],
            )
    except Exception as exc:
        # Fail-soft: eviction failure never fails the index run.
        import logging as _l
        _l.getLogger(__name__).warning(
            "Cortex: post-index eviction failed (fail-soft): %s", exc
        )


def _flush_windowed(pending: list[Chunk], store: Store, embedder, batch_size: int, ctl: "Optional[_WindowCtl]" = None) -> int:
    """AMD10-82 (ISS-CORTEXINDEXMEM-9.13.0-001): `index.batch_size` was a
    TRIGGER threshold for calling `_flush()` (the `if len(pending) >=
    batch_size` check in `index()`), never a CAP on how large any single
    `_flush()` call actually was -- `index()` always passed the WHOLE
    `pending` list to `_flush()`, however large it had grown. A single
    large tracked file (this repo's own `.protocol-state/dev-notes.md`,
    ~900+ chunks with the default `batch_size=64`) puts its entire chunk
    set into ONE `pending.extend()` call, so the very next flush embedded
    all of it in one uninterrupted `embedder.embed_many()` burst -- see
    `.protocol-state/pending-appends/2026-09-24-yuuji-AMD10-82-phase1-rootcause.md`
    Hypothesis B / Claim 2 for the full measurement-plan writeup.

    This wraps `_flush()` so every call it makes embeds AT MOST
    `batch_size` chunks, by slicing `pending` into `batch_size`-sized
    windows and calling `_flush()` once per window. `_flush()` itself --
    its content-hash prefilter and its present-before-new upsert ordering
    (`BUG-CORTEXINDEXFAST-9.13.0-001`) -- is completely UNCHANGED and runs
    once per window exactly as it already ran once per flush before this
    fix; only how much of `pending` reaches one `_flush()` call is capped.

    Correctness (dedup / incremental re-index unaffected): `_flush()`'s
    content-hash prefilter (`store.existing_content_hashes()`) always
    queries the STORE's current, durable state -- never `pending` itself --
    so splitting one file's chunks across multiple windows changes nothing
    about which chunks are seen as new vs. already-present. A chunk
    embedded and committed in window 1 is durably present in
    `content`/`content_vectors` by the time window 2's prefilter runs
    (each `_flush()` call is its own committed transaction pair), so no
    chunk is ever embedded twice across windows, and none is skipped.

    Failure tolerance (unchanged from pre-fix, not worsened): if a window
    raises partway through, windows already processed before it have
    already durably committed -- exactly the same per-flush transaction
    semantics `_flush()` always had (a crash between its two transactions
    was already possible pre-fix; see `_flush()`'s own docstring). The
    caller (`index()`) only advances a file's `source_state` after EVERY
    window containing that file's chunks has returned successfully
    (`pending_skeys`/`pending_source_state` bookkeeping, unchanged by this
    function), so a mid-run failure here leaves a file's state exactly as
    safe as before this fix: it is simply re-scanned and re-chunked on the
    next run, and content-hash addressing means anything already durably
    stored is detected as `present_chunks` there (no re-embedding) -- never
    silently lost, never silently duplicated.

    AMD10-102a2: with a `ctl` (index() always passes one) the window hook is told about EACH window
    BEFORE it embeds (`phase="window"`, `window_chunks` = that window's size), may stop the run there
    (`IndexInterrupted` propagates out of this function with every earlier window already committed), and
    may shrink the size of the NEXT windows (`WindowDecision`, floor `MIN_DOWNSHIFT_BATCH_SIZE`, never an
    increase). Each window runs through `_flush_with_retry` (the optional "database is locked" back-off).
    With no hook and no retry policy this slices exactly as before.
    """
    if ctl is not None:
        changed = 0
        pos = 0
        while pos < len(pending):
            size = ctl.batch_size if ctl.batch_size > 0 else len(pending)
            window = pending[pos:pos + size]
            ctl.call("window", len(window))
            done = _flush_with_retry(window, store, embedder, ctl)
            changed += done
            ctl.chunks_upserted += done
            pos += len(window)
        return changed
    if batch_size <= 0 or len(pending) <= batch_size:
        # Fast path, byte-for-byte the pre-fix call shape, for the common
        # case where nothing needs slicing at all (also defends against a
        # non-positive batch_size, which config.validate() already rejects
        # at load time -- this is belt-and-suspenders, never reachable via
        # a validated config).
        return _flush(pending, store, embedder)
    changed = 0
    for start in range(0, len(pending), batch_size):
        changed += _flush(pending[start:start + batch_size], store, embedder)
    return changed


def _flush(chunks: list[Chunk], store: Store, embedder) -> int:
    """AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 2, v9.13.0): content-hash
    prefilter BEFORE embedding. Content is content-addressed (store.py
    _upsert_v2): two chunks with byte-identical text share ONE content/vector
    row no matter which source_path/line they came from. chunk_file() is a
    deterministic, greedy line-packer with no incremental state, so an
    APPENDED file re-derives its ENTIRE chunk set from line 0 every run --
    without this prefilter, re-indexing it re-embeds its whole unchanged head
    every time (measured provenance: domain.record.md re-embedded all 685
    chunks per event although ~99% were already byte-identical to what the
    store already held). One batch `SELECT content_hash ... IN (...)` decides
    which chunks in THIS flush batch are genuinely new; only those go to
    `embedder.embed_many()`. Already-present chunks are routed through
    `store.upsert_refs()` instead, which still writes their content_refs /
    BM25 / old-hash orphan-GC exactly as `store.upsert()` would (Sukuna
    adversarial note: never skip that half -- see `upsert_refs()`'s
    docstring).

    BUG-CORTEXINDEXFAST-9.13.0-001 fix (2026-09-10): `present_chunks` is now
    upserted BEFORE `new_chunks`, reversing the original order. Root cause of
    the live-brain incident this fixed: `new_chunks` and `present_chunks` are
    written in TWO SEPARATE transactions (`store.upsert()` then
    `store.upsert_refs()`, each its own `BEGIN IMMEDIATE`/`COMMIT`). When a
    file's content reflows within ONE flush batch -- content C moves from
    line L1 to line L2, and L1 now holds brand-new content C2 -- the batch
    contains a "new" chunk at L1 (hash C2, `new_chunks`) and a "present"
    chunk at L2 (hash C, already in `content` from before this flush,
    `present_chunks`). With new-before-present ordering, processing the
    "new" chunk at L1 reassigns its ref away from C and runs old-hash
    orphan-GC (`_upsert_v2_one`): at that moment nothing else in
    `content_refs` yet points to C (the present-chunk ref that will
    re-claim it, at L2, has not been written -- it's in the SEPARATE, later
    transaction), so C looks orphaned and its `content`/`content_vectors`
    rows are deleted. The later `upsert_refs([...C at L2...])` call then
    finds C missing and raises `ValueError` ("was not found in content"),
    crashing the whole `_flush()` (and therefore the whole `index()` run).
    Reproduced verbatim on a copy of the live 594 MB SQLCipher store
    (`docs/superpowers/plans/2026-08-26-v9-13-0-release-completion-plan.md:
    723`, content_hash `a04bd57c...`) and with a minimal 2-chunk RED test
    (`tests/brain/test_amd15_1_index_fast.py::
    test_flush_moved_content_survives_within_same_batch`). Writing
    `present_chunks` first means any content a later `new_chunks` old-hash
    GC would consider orphaning has ALREADY been re-referenced (if a
    present chunk in this same batch still needs it) by the time that GC
    check runs, so it is correctly seen as still-referenced and survives.
    Content that is genuinely orphaned (no present chunk in this batch --
    or any later run -- re-claims it) is completely unaffected by this
    reordering: nothing in `present_chunks` mentions its hash either way,
    so the orphan-GC inside the `new_chunks` transaction still deletes it
    exactly as before. Embedding (`embedder.embed_many`) still runs OUTSIDE
    any DB transaction, computed only for `new_chunks`, immediately before
    `store.upsert()` -- moving it after the `present_chunks` block does not
    change when or how long any write lock is held.
    """
    candidate_hashes = {chunk.content_hash for chunk in chunks}
    existing_hashes = store.existing_content_hashes(candidate_hashes)
    new_chunks = [c for c in chunks if c.content_hash not in existing_hashes]
    present_chunks = [c for c in chunks if c.content_hash in existing_hashes]

    changed = 0
    if present_chunks:
        changed += store.upsert_refs(present_chunks)
    if new_chunks:
        vectors = embedder.embed_many(chunk.text for chunk in new_chunks)
        # A3: Guard against cardinality mismatch before upsert (ingest.py:153).
        # A mismatched list would silently zip to the shorter side and corrupt the index.
        if len(vectors) != len(new_chunks):
            raise ValueError(
                f"Cortex ingest: chunk/vector count mismatch — "
                f"{len(new_chunks)} chunks vs {len(vectors)} vectors. "
                "Aborting upsert to prevent index corruption."
            )
        changed += store.upsert(zip(new_chunks, vectors))
    return changed


def freshness_summary(repo_root: str | Path, cfg: dict, store: Store, install_scope: str | None = None) -> dict:
    repo = Path(repo_root).resolve()
    scope = paths.index_scope(repo, cfg) if install_scope is None else install_scope
    files = discover(repo, cfg)
    # Key on storage keys so freshness is computed against THIS install's namespace.
    discovered = {_storage_key(scope, path.relative_to(repo).as_posix()): path for path in files}
    indexed = {s for s in store.list_indexed_sources() if _belongs_to_scope(s, scope)}
    changed = []
    missing = sorted(indexed - set(discovered))
    recorded = store.source_states(discovered)
    for skey, path in discovered.items():
        stat = path.stat()
        if recorded.get(skey) != (stat.st_mtime_ns, stat.st_size):
            changed.append(skey)
    return {
        "files_discovered": len(discovered),
        "changed_sources": len(changed),
        "missing_sources": len(missing),
        "stale": bool(changed or missing),
    }


def top_sources_by_chunks(store: "Store", *, n: int = 10) -> list[dict]:
    """SEC-002 (v9.3.3): Return the top-n indexed sources ranked by chunk count (descending).

    READ-ONLY diagnostic. Returns a list of dicts with keys:
      source_path (str): repo-relative path (install-scope prefix stripped)
      chunk_count (int): number of chunks from this source in the index
    Returns [] if the index is empty.

    PLAN-DESIGN-001 Phase 1 (v9.4.0): dispatches on store._active_schema.
      v2: queries content_refs.storage_key (replaces chunks.source_path)
      v1: queries chunks.source_path (legacy behavior unchanged)
    """
    store.init_schema()
    with store.connect() as conn:
        # T2.6 (v9.13.0): widened from (2, 3, 4) to >= 2 when SUPPORTED_SCHEMA
        # bumped 4 -> 5 (cortex/store.py) — v5 is still content-addressed (v5's
        # research_* tables are additive and orthogonal to content_refs).
        if store._active_schema >= 2:
            # v2/v3: content-addressed — source paths are in content_refs.storage_key.
            rows = conn.execute(
                """
                SELECT storage_key AS source_path, COUNT(*) AS chunk_count
                FROM content_refs
                GROUP BY storage_key
                ORDER BY chunk_count DESC
                LIMIT ?
                """,
                (n,),
            ).fetchall()
        else:
            # v1 legacy — source paths are in chunks.source_path.
            rows = conn.execute(
                """
                SELECT source_path, COUNT(*) AS chunk_count
                FROM chunks
                GROUP BY source_path
                ORDER BY chunk_count DESC
                LIMIT ?
                """,
                (n,),
            ).fetchall()
    from .store import _display_source  # local import avoids circular at module level
    return [
        {"source_path": _display_source(str(row[0])), "chunk_count": int(row[1])}
        for row in rows
    ]


def _source_type(rel: str) -> str:
    # C2 (v9.5.0, S-RISK-007 Case A): archive roots are classified FIRST.
    # SEC-UNIFIED-001 (CLOSED, Megumi Tier-3 @approved): archived protected-doc content
    # uses source_type='archive', NOT 'protected'. This is intentionally distinct from
    # the live protected-doc classification so that STAGE 3 eviction can treat archives
    # as evictable (Priority 1) while live protected docs remain in the NEVER-evict block.
    # NOTE: The plan prose (S-RISK-007 line ~1361) says "protected/trusted-equivalent"
    # but SEC-UNIFIED-001 OVERRIDES that to 'archive'/'semi'. Implementation follows
    # SEC-UNIFIED-001. Megumi to rule on prose discrepancy in Tier-3 review.
    if rel.startswith(".dzp-domain/archive/") or rel.startswith(".protocol-state/archive/"):
        return "archive"
    # Live protected docs (must check AFTER archive guard above so archived rotations
    # of dev-notes/security-review/domain.record are not misclassified as 'protected').
    if rel.startswith(".protocol-state/dev-notes") or rel.startswith(".protocol-state/security") or rel.startswith(".dzp-domain/"):
        return "protected"
    if rel.startswith("scripts/") or rel.endswith(".py") or rel.endswith(".ps1") or rel.endswith(".sh"):
        return "code"
    if rel.startswith("internal-docs/"):
        return "report"
    return "doc"


def _trust_for(rel: str) -> str:
    # SEC-CORTEX-001 (v9.3.2): default-deny trust. Only canonical, instruction-bearing
    # protocol material is `trusted`; ALL other content (docs/, project data, memories,
    # newly-indexed business/project files) defaults to `semi`. This prevents trust
    # inflation when Cortex scope is expanded beyond the protocol layer.
    #
    # C2 (v9.5.0, S-RISK-007 Case A): archive roots are explicitly 'semi'.
    # SEC-UNIFIED-001 (CLOSED): archived content must use trust='semi' — they are
    # historical, re-indexable from disk, and not live protected documents. This also
    # ensures STAGE 3 can evict archive chunks under Priority 1 (evictable) without
    # hitting the NEVER-evict guard that covers trust='trusted' chunks.
    # Archive check must come BEFORE the scripts/ 'trusted' check since archive paths
    # ending in .py/.ps1/.sh (unlikely but possible) must not inherit 'trusted'.
    if rel.startswith(".dzp-domain/archive/") or rel.startswith(".protocol-state/archive/"):
        return "semi"
    if rel.startswith("protocol/") or rel in {"CLAUDE.md", "AI_INSTRUCTIONS.md", "README.md"} or rel.startswith("scripts/"):
        return "trusted"
    return "semi"
