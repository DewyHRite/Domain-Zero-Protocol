"""cortex_ui.service.watcher -- Protocol-events watcher (task UI-65, v9.13.0
Phase 3, T3).

Governing documents:
  - `docs/superpowers/plans/2026-08-09-cortex-ui-engineering-plan.md` row
    UI-65 (Phase 3, T3 -- "a new automated observation surface over
    protected records earns the enhanced review").
  - `docs/superpowers/specs/2026-08-09-cortex-ui-design-nobara-addendum-
    notifications.md` rev 2, A4.1 (the full compensating-control stack this
    module implements), A4.1.8 (the exact three-path watched set), A4.6
    (classification correctness / M11 ruling), A4.7 (issue-id emission /
    C-M5.1..5.5), A4.8 (watch-dependency obligations), A4.9 (cloud-synced
    tree hazard), A4.10 (fail-silent posture / C-M10.1..10.5).
  - `.protocol-state/security-review.md`, `megumi-notification-rev2-delta`
    -- the seven `SEC-UINOTIF-9.13.0-002/-003/-004/-005/-007/-015/-017`
    conditions this module closes with a test each (see the test module's
    own docstring for the exact id-to-test mapping).

SCOPE (deliberately narrow, matching this task's own "Key files" cell --
a single new module, no sibling wiring): this module is READ-ONLY, has
**no write path of any kind**, and holds **no database handle**. It
detects forward-only byte/state deltas on exactly three compile-time
paths, classifies them into the closed `agent.*`/`session.*`/
`system.watcher_resync` event shapes A4.2 declares, and hands each
resulting `EventEnvelope` (the SAME wire shape `cortex_ui.service.events`
already established for UI-23/UI-64 -- imported here, never redefined) to
an INJECTED `sink` callable. A future wiring task connects that sink to
`NotificationGateway`/`cortex.control.notifications.record_event()` (the
"service's event layer" `events.py`'s own module docstring already names
as the actual `notification_events` writer) -- precisely mirroring how
`NotificationGateway` itself was built fully real and independently
testable in UI-64 without being wired into `create_app()`'s default event
source. That wiring is future work, not this task's.

NO NEW THIRD-PARTY DEPENDENCY (A4.8, disclosed decision): this module
polls with the stdlib only (`os.stat`/`open`/`asyncio.to_thread`) rather
than adopting a native filesystem-watch library. This sidesteps A4.8's
"audit a candidate library's Windows share-mode/mmap behavior before
selection" obligation entirely for v9.13.0 -- there is no candidate to
audit. If a real watch library is adopted in a future phase, A4.8's full
process (pinning, integrity verification, share-mode/mmap audit, manifest
extension) applies THEN, not retroactively here. Bounded polling is the
compensating control in its place; `poll_interval_seconds` (default 2.0s)
is a disclosed judgment call, not a value the governing/addendum specs
name literally.

THE COMPENSATING-CONTROL STACK (A4.1.7's consolidated MUST/MUST NOT list,
one bullet per implementation site below):

  - **Read-only, non-exclusive, no locks** (A4.1.4): every watched-path
    read is a plain `open(path, "rb")` -- CPython's `Modules/_io/fileio.c`
    opens Windows files with `FILE_SHARE_READ | FILE_SHARE_WRITE |
    FILE_SHARE_DELETE` for this mode, so "non-exclusive share mode on
    Windows" (A4.8 item 2) already holds by construction; nothing here
    ever imports `msvcrt`/`fcntl`, calls `.lock()`, or touches
    `.protocol-state/.state.lock` -- see `_poll_text_record()` and
    `_read_session_tracking_namespace_sync()`.
  - **Forward-offset-only reads** (A4.1.1): `_TextWatchState.offset` is
    the ONLY read cursor; `_read_text_delta_sync()` seeks there and reads
    exactly `st_size - offset` bytes, never the whole file.
  - **EOF-anchored startup, zero backfill** (A4.1.3): `start()` records
    each text path's CURRENT `st_size` as its starting offset and the
    session-tracking source's current `session_id`/`len(session_history)`
    as its starting snapshot, WITHOUT ever calling the classifier -- see
    `start()`'s own docstring.
  - **Rotation/identity resync** (A4.1.2): `_read_text_delta_sync()`
    detects a size decrease OR a changed `(st_dev, st_ino)` pair (Windows:
    CPython's `os.stat().st_ino` has reported the real NTFS file index
    since Python 3.5, so this check is cross-platform with no extra
    dependency) and re-anchors at the NEW EOF, emitting zero `agent.*`
    events and exactly one `system.watcher_resync` event per detected
    resync.
  - **Classification only on complete structural units, anchored,
    position-sensitive, fence/quote-aware** (A4.6/M11): see
    `_split_complete_lines()` (never classify a partial trailing line) and
    `_classify_lines()` (column-0 anchor, closed status-tag shape, fence
    and blockquote state). The module docstring of
    `tests/cortex_ui/test_watcher.py` documents the REAL misattribution
    case this design was built against (a genuine self-referential
    sentence in the live `security-review.md` beginning "@remediation-
    required is not warranted...", and two indented quoted-example
    fragments ending "...@approved.\"`" -- both confirmed EXCLUDED by this
    module's column-0 + closed-remainder-shape rule during TDD).
  - **No lock on `.state.lock` or anywhere else** (A4.1.4/SEC-UINOTIF-
    9.13.0-007): structurally true (see first bullet); proven by a test
    that traps any `msvcrt.locking`/`fcntl.flock` call during a poll.
  - **Content retention bounded to the classification call** (A4.1.6):
    `_TextWatchState.tail_buffer` holds ONLY the not-yet-terminated tail of
    the last read (bounded by `_MAX_TAIL_BUFFER_BYTES`); nothing else is
    ever retained past a `poll_once()` return.
  - **Emit-nothing-on-doubt, boundary-only exceptions** (A4.1.5/A4.10):
    every per-path poll is wrapped so ANY exception (parse failure, I/O
    error, permission error, timeout) is caught at the boundary and
    reported ONLY as a `WatcherErrorCode` member plus an opaque
    correlation id via the injected `status_callback` -- never the
    offending bytes, a path, a line, or `repr()` of anything. See
    `_report_error()`.
  - **Bounded restart with backoff, crash isolation** (C-M10.2/C-M10.3):
    `run_forever()`'s own try/except+backoff loop; `poll_once()` itself is
    designed to never raise, so this is a defensive second layer, not the
    only one.
  - **Never expands the watched-path set, never reads the Gojo/Sukuna
    strategic record tree or the emergency-stop state tree** (A4.1.8/M2 --
    those two tree names are deliberately not spelled out anywhere in this
    module's own source, including this docstring, so a source-level test
    can assert their absence as a literal string, not merely check today's
    constant tuple): `WATCHED_RELATIVE_PATHS` is a module-level `tuple`
    literal (compile-time constant, no config/request-parameter input
    anywhere near it).
  - **Never triggers cloud-placeholder hydration** (A4.9 / task AMD10-30
    item d, closing the third of three required compensating-control
    components for `SEC-UINOTIF-9.13.0-014` -- the other two, bounded read
    timeout and fail-soft no-cross-path stall, already existed): a watched
    path can be a Windows "Files On-Demand" cloud placeholder (OneDrive is
    this deployment's concrete case, per A4.9's own naming) whose bytes are
    NOT locally materialized -- `open()`ing it (even read-only) is exactly
    the syscall that triggers rehydration, a real network operation this
    read-only, no-database, bounded-polling module must never cause as a
    side effect of merely checking a protected record for new lines.
    `_is_cloud_placeholder()` inspects `os.stat_result.st_file_attributes`
    (Windows-only; `getattr(..., 0)` makes the check a structural no-op on
    every other platform) for the three attribute bits Windows sets on a
    dehydrated placeholder (`FILE_ATTRIBUTE_OFFLINE`,
    `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`, `FILE_ATTRIBUTE_RECALL_ON_OPEN`)
    and, if any is set, `_read_text_delta_sync()` returns its "no delta
    this poll" tuple WITHOUT ever calling `open()` -- fail soft, zero
    hydration, exactly like a genuinely unchanged file. This check runs
    AFTER `os.stat()` (a metadata-only read that does not itself trigger
    hydration) but BEFORE any `open()` call, so it costs nothing when the
    bit is absent and completely prevents the one syscall this control
    exists to forbid when it is present.

Session-tracking namespace scoping (C-M2.2): `_read_session_tracking_
namespace_sync()` extracts ONLY the parsed JSON's `"session_tracking"` key
and immediately discards the rest of the parsed document -- content from
`agent_invocation_tracking`/`tier_tracking`/`troubleshooting` is never
inspected by any function in this module. A torn/partial JSON document
(the file is written by atomic-replace under `.state.lock`, per
`.protocol-state/project_state_manager.py`, so a genuine tear should be
rare, but the addendum requires treating it as an EXPECTED condition, not
an anomaly) raises `json.JSONDecodeError`/`KeyError`/`TypeError`, which
`_poll_session_tracking()` catches at the boundary exactly like any other
per-path failure -- "skip this poll," never an event, never a crash.

Issue-id emission (A4.7, C-M5.1..5.5): `ISSUE_ID_RE` below is loaded BY
FILE PATH from `scripts/idgov/grammar.py` via `importlib` (never a
hand-copied regex, never `sys.path` mutation, and never the module's OTHER,
looser, id-shaped-heuristic pattern -- C-M5.2 -- which this module's own
source deliberately never names by identifier either, so a source-level
test can assert that literal absence) -- see `_load_issue_id_re()`.
`_find_issue_id()` only ever tests a candidate token against this SAME
bound pattern (never the loose heuristic) before
accepting it; a non-matching or over-64-char candidate is DROPPED, never
truncated, never rendered raw (C-M5.4).

BOUNDED-WORKER-REUSE (task AMD10-29, closing previously-deferred
`SEC-CORTEXUI-9.13.0-023`): `asyncio.wait_for()`'s bounded read timeout,
wrapped around a plain `asyncio.to_thread()` call, CANNOT reclaim the
underlying worker on a persistent stall -- a timed-out `to_thread` future
that has already started running in its executor thread ignores
`.cancel()` (Python's `concurrent.futures.Future.cancel()` is a no-op
once the callable is running) and keeps that thread occupied until the
call eventually returns, however long that takes. The bug this closes was
never "a stall lasts too long" (that is an accepted, disclosed
consequence of no safe thread-kill mechanism existing in Python) -- it
was that EVERY subsequent poll cycle against the same still-wedged path
used to submit a BRAND NEW `to_thread()` call on top of the still-running
one, so a persistent stall accumulated one additional leaked OS thread
per `poll_interval_seconds` for as long as it lasted.

Fixed via `_start_worker()`: each watched source (the two text paths plus
the session-tracking JSON source -- three sources total, a hard, disclosed
cap) holds AT MOST ONE outstanding executor future at a time, referenced
across poll cycles in `self._text_pending`/`self._session_pending`. A poll
that finds a pending future already recorded for its source does not
submit a new one -- it re-awaits the SAME future, wrapped in
`asyncio.shield()` so `wait_for`'s timeout-driven cancellation targets
only the shield wrapper, never the underlying future (an unshielded
`wait_for` timeout would otherwise mark that future's OWN result
unusable -- `asyncio.futures.wrap_future()`'s cancel-propagation would
leave it in a cancelled state no later poll could re-await, which is
exactly what forced the old code to submit a fresh one every cycle in the
first place). The result: a persistent stall costs exactly ONE leaked OS
thread for its entire lifetime, never one per poll cycle -- proven by
`test_watcher.py::test_read_timeout_reclaims_worker`, which counts the
DISTINCT worker threads that ever entered a deliberately-wedged reader
across five consecutive timed-out polls and asserts exactly one.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import importlib.util
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Optional

from cortex_ui.service.events import EventEnvelope

__all__ = [
    "DEV_NOTES_RELATIVE_PATH",
    "SECURITY_REVIEW_RELATIVE_PATH",
    "PROJECT_STATE_RELATIVE_PATH",
    "WATCHED_RELATIVE_PATHS",
    "ISSUE_ID_RE",
    "WatcherErrorCode",
    "ProtocolEventsWatcher",
]

# ---------------------------------------------------------------------------
# A4.1.8 -- the watched-path set: exact, constant, nothing else.
# ---------------------------------------------------------------------------

DEV_NOTES_RELATIVE_PATH = ".protocol-state/dev-notes.md"
SECURITY_REVIEW_RELATIVE_PATH = ".protocol-state/security-review.md"
PROJECT_STATE_RELATIVE_PATH = ".protocol-state/project-state.json"

# Compile-time constant tuple -- never expanded at runtime, from config, or
# from any request parameter (A4.1.7 MUST NOT list). Order is stable and
# deliberate (both text records, then the JSON source) but not load-bearing.
WATCHED_RELATIVE_PATHS: "tuple[str, ...]" = (
    DEV_NOTES_RELATIVE_PATH,
    SECURITY_REVIEW_RELATIVE_PATH,
    PROJECT_STATE_RELATIVE_PATH,
)

_TEXT_RELATIVE_PATHS: "tuple[str, ...]" = (DEV_NOTES_RELATIVE_PATH, SECURITY_REVIEW_RELATIVE_PATH)

# SEC-UINOTIF-9.13.0-014 / task AMD10-30 item d -- Windows `FILE_ATTRIBUTE_*`
# bits a cloud-sync provider (OneDrive "Files On-Demand") sets on a
# dehydrated placeholder file. Any one of these means the bytes are NOT
# locally materialized; see module docstring's "Never triggers
# cloud-placeholder hydration" bullet for the full rationale.
_FILE_ATTRIBUTE_OFFLINE = 0x00001000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_PLACEHOLDER_ATTRIBUTE_MASK = (
    _FILE_ATTRIBUTE_OFFLINE
    | _FILE_ATTRIBUTE_RECALL_ON_OPEN
    | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)


def _is_cloud_placeholder(st: "os.stat_result") -> bool:
    """`True` if `st` (an already-taken `os.stat()` result) reports any
    Windows cloud-placeholder attribute bit. `os.stat_result.
    st_file_attributes` only exists on win32; `getattr(st, ..., 0)` makes
    this a structural no-op (`0 & mask == 0`, always `False`) on every
    other platform, matching this module's other cross-platform
    `getattr(st, "st_dev", None)` precedent in `_read_text_delta_sync()`
    below -- never a `sys.platform`/`os.name` branch, never a
    `pytest.skip`-gated code path."""
    attributes = getattr(st, "st_file_attributes", 0)
    return bool(attributes & _PLACEHOLDER_ATTRIBUTE_MASK)

# A4.2's `record` enum -- exists specifically so a path never has to travel
# in an emitted event (A4.3 item 3).
_RECORD_BY_RELATIVE_PATH: "MappingProxyType[str, str]" = MappingProxyType(
    {
        DEV_NOTES_RELATIVE_PATH: "dev_notes",
        SECURITY_REVIEW_RELATIVE_PATH: "security_review",
    }
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# C-M5.1: bind the issue-id validator to scripts/idgov/grammar.py::
# ISSUE_ID_RE BY FILE PATH -- never a hand-copied regex, never sys.path
# mutation (this is a service module, not a scripts/ entry point).
# ---------------------------------------------------------------------------


def _load_issue_id_re() -> "re.Pattern":
    grammar_path = _REPO_ROOT / "scripts" / "idgov" / "grammar.py"
    spec = importlib.util.spec_from_file_location(
        "_dzp_idgov_grammar_for_watcher", grammar_path
    )
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"cannot load idgov grammar module from {grammar_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ISSUE_ID_RE


ISSUE_ID_RE = _load_issue_id_re()
_ISSUE_ID_MAX_LEN = 64  # C-M5.3

# Splits a line into candidate tokens for issue-id extraction. Every
# candidate is validated ONLY against the strict, bound `ISSUE_ID_RE`
# above (C-M5.2: never the module's other, looser heuristic pattern) --
# this split pattern merely finds search boundaries, it never itself
# decides acceptance.
_ID_TOKEN_SPLIT_RE = re.compile(r'[\s`()\[\]{},;:"\'*]+')


def _find_issue_id(text: str) -> "Optional[str]":
    """Scans `text` for the first token that matches the bound, strict
    grammar. Returns `None` (drop, never truncate -- C-M5.4) if nothing
    qualifies."""
    for token in _ID_TOKEN_SPLIT_RE.split(text):
        candidate = token.strip(".")
        if not candidate or len(candidate) > _ISSUE_ID_MAX_LEN:
            continue
        if ISSUE_ID_RE.match(candidate):
            return candidate
    return None


# ---------------------------------------------------------------------------
# Boundary-only error taxonomy (A4.1.5/A4.10 C-M10.5) -- an enum member and
# an opaque correlation id are the ONLY things any failure path may report.
# ---------------------------------------------------------------------------


class WatcherErrorCode(str, Enum):
    PARSE_FAILURE = "parse_failure"
    IO_ERROR = "io_error"
    PERMISSION_DENIED = "permission_denied"
    TIMEOUT = "timeout"
    INTERNAL_FAILURE = "internal_failure"
    CRASH_LOOP_STOPPED = "crash_loop_stopped"


StatusCallback = Callable[[WatcherErrorCode, str], None]
WatcherEventSink = Callable[[EventEnvelope], None]


def _default_status_callback(_code: WatcherErrorCode, _correlation_id: str) -> None:
    """No-op default -- a caller that doesn't care about diagnostics still
    gets fail-silent behavior (A4.10); nothing here ever raises."""
    return None


def _default_sink(_envelope: EventEnvelope) -> None:
    """No-op default sink -- matches `NullEventSource`'s "never wired to a
    live route yet" precedent (`cortex_ui/service/events.py`); a future
    wiring task supplies the real one."""
    return None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_opaque(value: "Optional[str]", *, max_len: int = 256) -> "Optional[str]":
    """Same shape as `cortex.control.notifications._validate_opaque()` --
    duplicated rather than imported (this module holds no DB/control
    dependency at all; see module docstring's SCOPE section). Returns
    `None` (drop, never raise -- this is an emission-time field guard, not
    a hard validation boundary) on anything malformed."""
    if not isinstance(value, str) or not value:
        return None
    if len(value) > max_len:
        return None
    if any(ord(ch) < 0x20 for ch in value):
        return None
    return value


# ---------------------------------------------------------------------------
# Text-record classification (A4.6/M11)
# ---------------------------------------------------------------------------

_MAX_TAIL_BUFFER_BYTES = 65536  # 64 KiB -- generous for any real markdown line

_FENCE_RE = re.compile(r"^[ \t]{0,3}(```+|~~~+)")

# A4.2's closed `status_tag` enum, spelled with the hyphenated wire form
# these records actually use (`@user-review`, `@re-review`, ...). The
# trailing group requires the tag to be EITHER alone (optionally with a
# single trailing punctuation mark) OR followed by a clearly decorative
# " -- more text" annotation -- never a bare space into a lowercase verb
# continuation (the real misattribution case this was built against: a
# genuine prose sentence in security-review.md, "@remediation-required is
# not warranted...", is REJECTED by this shape because " is not warranted"
# matches neither alternative). See the test module for the full
# real-corpus regression this was verified against.
_STATUS_TAG_RE = re.compile(
    r"^@(user-review|approved|remediation-required|re-review|design-approved)"
    r"(?:[.,:]?|[ \t]+[—-][ \t]+\S.*)$"
)
_STATUS_TAG_TO_ENUM = MappingProxyType(
    {
        "user-review": "user_review",
        "approved": "approved",
        "remediation-required": "remediation_required",
        "re-review": "re_review",
        "design-approved": "design_approved",
    }
)

# Exactly two leading '#'s followed by whitespace -- naturally excludes H1
# ("# ...", only one '#') and H3+ ("### ...", the char after '##' is '#',
# not whitespace, so this pattern does not match it).
_H2_HEADING_RE = re.compile(r"^##[ \t]+\S")

# Best-effort, DISCLOSED, non-security-critical agent attribution (unlike
# the status-tag shape above, mis-attributing WHICH agent authored a
# routine entry/tag carries none of the "false security claim" risk a
# misclassified @approved/@remediation-required would -- it is cosmetic).
# `Todo` deliberately has NO bare-name alternative (collides with the
# extremely common code-comment token "TODO"); every other agent's bare
# first name is accepted alongside the full canonical name.
_AGENT_NAME_PATTERNS: "tuple[tuple[re.Pattern, str], ...]" = (
    (re.compile(r"Yuuji Itadori|\bYuuji\b", re.I), "yuuji"),
    (re.compile(r"Megumi Fushiguro|\bMegumi\b", re.I), "megumi"),
    (re.compile(r"Nobara Kugisaki|\bNobara\b", re.I), "nobara"),
    (re.compile(r"Aoi Todo", re.I), "todo"),
    (re.compile(r"Maki Zenin|\bMaki\b", re.I), "maki"),
    (re.compile(r"Toge Inumaki|\bInumaki\b", re.I), "inumaki"),
    (re.compile(r"Ryomen Sukuna|\bSukuna\b", re.I), "sukuna"),
    (re.compile(r"Satoru Gojo|\bGojo\b|Mission Control", re.I), "gojo"),
    (re.compile(r"Toji Fushiguro|\bToji\b", re.I), "toji"),
    (re.compile(r"\bPanda\b", re.I), "panda"),
)

# A record's default author when no explicit name is found in the line
# (CLAUDE.md: "dev-notes.md -- Yuuji implementation log",
# "security-review.md -- Megumi security findings").
_DEFAULT_AGENT_BY_RECORD = MappingProxyType({"dev_notes": "yuuji", "security_review": "megumi"})


def _match_agent(text: str, record: str) -> str:
    for pattern, key in _AGENT_NAME_PATTERNS:
        if pattern.search(text):
            return key
    return _DEFAULT_AGENT_BY_RECORD[record]


def _split_complete_lines(prev_tail: bytes, new_bytes: bytes) -> "tuple[list[bytes], bytes, bool]":
    """A4.6 item 2: never classify a partial final line. Returns
    (complete_lines_without_terminator, new_tail, oversized). `oversized`
    is `True` only in the pathological case of a single line exceeding
    `_MAX_TAIL_BUFFER_BYTES` with no terminator yet -- A4.1.6's bounded-
    retention safety valve: the fragment is dropped (never classified,
    never retained) rather than allowed to grow the buffer without bound."""
    combined = prev_tail + new_bytes
    if not combined:
        return [], b"", False
    parts = combined.split(b"\n")
    complete = parts[:-1]
    tail = parts[-1]
    oversized = False
    if len(tail) > _MAX_TAIL_BUFFER_BYTES:
        tail = b""
        oversized = True
    return complete, tail, oversized


def _classify_lines(
    lines: "list[bytes]", in_fence: bool, record: str
) -> "tuple[list[tuple[str, dict]], bool]":
    """A4.6's layered mechanism: fence/blockquote state tracking, column-0
    anchored + closed-shape status-tag matching, H2-heading entry
    detection. Returns (classified_events, new_in_fence). Each classified
    event is `(event_type, payload_dict)`; payload never contains raw line
    content -- only enum members and (optionally) a grammar-validated
    issue_id (A4.3's governing rule)."""
    events: "list[tuple[str, dict]]" = []
    for raw in lines:
        text = raw.decode("utf-8", errors="replace")
        if text.endswith("\r"):
            text = text[:-1]

        fence_match = _FENCE_RE.match(text)
        if fence_match:
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if text.lstrip(" \t").startswith(">"):
            continue  # blockquote line -- never classified (per-line marker, no cross-poll state needed)
        if text[:1] in (" ", "\t"):
            continue  # column-0 anchor -- excludes indented continuations/quoted fragments

        status_match = _STATUS_TAG_RE.match(text)
        if status_match:
            tag = _STATUS_TAG_TO_ENUM[status_match.group(1)]
            payload = {"status_tag": tag, "agent": _match_agent(text, record)}
            issue_id = _find_issue_id(text)
            if issue_id is not None:
                payload["issue_id"] = issue_id
            payload["record"] = record
            events.append(("agent.status_tag", payload))
            continue

        if _H2_HEADING_RE.match(text):
            payload = {"agent": _match_agent(text, record)}
            issue_id = _find_issue_id(text)
            if issue_id is not None:
                payload["issue_id"] = issue_id
            payload["record"] = record
            events.append(("agent.entry_filed", payload))
            continue

    return events, in_fence


# ---------------------------------------------------------------------------
# Per-path state (in-memory only -- never persisted, A4.1.6/A4.1.7)
# ---------------------------------------------------------------------------


@dataclass
class _TextWatchState:
    started: bool = False
    offset: int = 0
    file_id: "Optional[tuple]" = None
    tail_buffer: bytes = b""
    in_fence: bool = False


@dataclass
class _SessionWatchState:
    started: bool = False
    last_active_session_id: "Optional[str]" = None
    last_history_len: int = 0


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------

DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_READ_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_RESTART_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_MAX_SECONDS = 30.0


class ProtocolEventsWatcher:
    """Read-only, no-write-path, no-DB-handle observer over
    `WATCHED_RELATIVE_PATHS`. See module docstring for the full
    compensating-control stack. Not installed anywhere by this task --
    fully real and independently testable, matching UI-64's
    `NotificationGateway` precedent for a component built ahead of its own
    live wiring."""

    def __init__(
        self,
        *,
        repo_root: "Optional[Path]" = None,
        sink: "Optional[WatcherEventSink]" = None,
        status_callback: "Optional[StatusCallback]" = None,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        read_timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
        max_restart_attempts: int = DEFAULT_MAX_RESTART_ATTEMPTS,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
        clock: "Callable[[], float]" = time.monotonic,
        id_factory: "Callable[[], str]" = lambda: uuid.uuid4().hex,
        now_fn: "Callable[[], str]" = _utc_now_iso,
    ) -> None:
        self._repo_root = repo_root if repo_root is not None else _REPO_ROOT
        self._sink = sink if sink is not None else _default_sink
        self._status_callback = status_callback if status_callback is not None else _default_status_callback
        self._poll_interval_seconds = poll_interval_seconds
        self._read_timeout_seconds = read_timeout_seconds
        self._max_restart_attempts = max_restart_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._backoff_max_seconds = backoff_max_seconds
        self._clock = clock
        self._id_factory = id_factory
        self._now_fn = now_fn

        self._text_state: "dict[str, _TextWatchState]" = {
            p: _TextWatchState() for p in _TEXT_RELATIVE_PATHS
        }
        self._session_state = _SessionWatchState()
        self._started = False
        self._stop_requested = False
        self._permanently_stopped = False
        self._consecutive_failures = 0

        # SEC-CORTEXUI-9.13.0-023 (module docstring's BOUNDED-WORKER-REUSE
        # section): at most one outstanding executor future per watched
        # source, reused across poll cycles instead of resubmitted.
        self._text_pending: "dict[str, asyncio.Future]" = {}
        self._session_pending: "Optional[asyncio.Future]" = None

    # -- properties (observable state for tests/callers, never mutated externally) --

    @property
    def started(self) -> bool:
        return self._started

    @property
    def permanently_stopped(self) -> bool:
        return self._permanently_stopped

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    def request_stop(self) -> None:
        """Cooperative stop flag for `run_forever()`'s loop -- a caller
        managing this watcher as a background `asyncio.Task` may also just
        `task.cancel()` directly (see the watcher-kill test); this method
        exists for callers that prefer a clean drain instead."""
        self._stop_requested = True

    # -- boundary-only error reporting (A4.1.5/C-M10.5) --

    def _report_error(self, code: WatcherErrorCode) -> None:
        correlation_id = self._id_factory()
        try:
            self._status_callback(code, correlation_id)
        except Exception:
            # The status callback is caller-supplied; a broken callback
            # must never become a second failure on top of the first
            # (A4.10's fail-silent posture applies to this reporting path
            # too, not only to the primary poll).
            pass

    # -- startup: EOF-anchored, zero backfill (A4.1.3) --

    async def start(self) -> None:
        """Anchors every text path at its CURRENT end-of-file offset and
        snapshots the session-tracking source's current state, WITHOUT
        ever invoking the classifier or emitting a single event for
        pre-existing content. A missing file at startup anchors at offset
        0 (so its eventual creation is read from the beginning, which is
        correct -- "pre-existing content" only applies to bytes that exist
        NOW; a not-yet-created file has none)."""
        for relative_path in _TEXT_RELATIVE_PATHS:
            state = self._text_state[relative_path]
            abs_path = self._repo_root / relative_path
            try:
                st = os.stat(abs_path)
                state.offset = st.st_size
                state.file_id = (getattr(st, "st_dev", None), st.st_ino)
            except OSError:
                state.offset = 0
                state.file_id = None
            state.tail_buffer = b""
            state.in_fence = False
            state.started = True

        try:
            snapshot = self._read_session_tracking_namespace_sync()
        except Exception:
            snapshot = None
        if isinstance(snapshot, dict):
            current = snapshot.get("current_session")
            if isinstance(current, dict) and current.get("session_active") is True:
                sid = current.get("session_id")
                if isinstance(sid, str) and sid:
                    self._session_state.last_active_session_id = sid
            history = snapshot.get("session_history")
            if isinstance(history, list):
                self._session_state.last_history_len = len(history)
        self._session_state.started = True

        self._started = True

    # -- bounded-worker-reuse helper (SEC-CORTEXUI-9.13.0-023) --

    def _start_worker(self, func: "Callable", *args) -> "asyncio.Future":
        """Submits `func(*args)` to the running loop's default executor and
        returns the resulting Future WITHOUT awaiting it -- the Future-
        returning half of `asyncio.to_thread()`, reimplemented here (never
        imported from `asyncio.to_thread` itself, which only exposes an
        already-awaited coroutine) so a caller can hold the same Future
        across MULTIPLE poll cycles via `asyncio.shield()` instead of
        submitting a new worker every cycle. Preserves `contextvars`
        propagation exactly like `asyncio.to_thread()` does, for parity."""
        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        func_call = functools.partial(ctx.run, func, *args)
        return loop.run_in_executor(None, func_call)

    # -- synchronous, blocking I/O helpers (run via asyncio.to_thread) --

    def _read_text_delta_sync(
        self, relative_path: str
    ) -> "Optional[tuple[bytes, bool, int, Optional[tuple]]]":
        """Returns `(delta_bytes, resynced, new_offset, new_file_id)`, or
        `None` if the file is absent this poll (fail-soft, A4.10). Never
        acquires a lock, never `mmap`s, never opens with an exclusive
        share mode (see module docstring's first compensating-control
        bullet). Never opens a cloud-placeholder (dehydrated) file either
        (see module docstring's "Never triggers cloud-placeholder
        hydration" bullet, SEC-UINOTIF-9.13.0-014) -- `os.stat()` is a
        metadata-only read that never triggers hydration itself, so the
        placeholder check below runs safely BEFORE the one call
        (`open()`) that would."""
        state = self._text_state[relative_path]
        abs_path = self._repo_root / relative_path
        try:
            st = os.stat(abs_path)
        except OSError:
            return None

        file_id = (getattr(st, "st_dev", None), st.st_ino)

        if _is_cloud_placeholder(st):
            # Fail soft, zero hydration: treated identically to "no delta
            # this poll" -- never `open()`s the placeholder, never
            # advances past its own current offset, never resyncs.
            return (b"", False, state.offset, file_id)

        resynced = (state.file_id is not None and file_id != state.file_id) or (
            st.st_size < state.offset
        )
        if resynced:
            return (b"", True, st.st_size, file_id)
        if st.st_size == state.offset:
            return (b"", False, state.offset, file_id)

        with open(abs_path, "rb") as fh:
            fh.seek(state.offset)
            delta = fh.read(st.st_size - state.offset)
        return (delta, False, state.offset + len(delta), file_id)

    def _read_session_tracking_namespace_sync(self) -> "Optional[dict]":
        """Reads and parses `PROJECT_STATE_RELATIVE_PATH`, returning ONLY
        the `"session_tracking"` sub-object -- the rest of the parsed
        document is discarded before this function returns (C-M2.2). A
        missing file returns `None` (fail-soft); a torn/malformed document
        raises, which the caller treats as "skip this poll" (never an
        event).

        SEC-CORTEXUI-9.13.0-P2-009 remediation (Toji 2026-09-06 CODE-004,
        task A13-5): never opens a cloud-placeholder (dehydrated) file
        either -- mirrors `_read_text_delta_sync()`'s own guard above
        exactly (`os.stat()` is a metadata-only read that never triggers
        hydration itself, so the placeholder check runs safely BEFORE the
        one call, `open()`, that would). A placeholder is treated
        identically to a missing file (`None`, fail-soft) -- the caller's
        pre-existing `session_tracking is None: return []` branch already
        covers this with no change on that side."""
        abs_path = self._repo_root / PROJECT_STATE_RELATIVE_PATH
        try:
            st = os.stat(abs_path)
        except OSError:
            return None

        if _is_cloud_placeholder(st):
            # Fail soft, zero hydration: treated identically to "file
            # missing this poll" -- never `open()`s the placeholder.
            return None

        try:
            with open(abs_path, "rb") as fh:
                raw = fh.read()
        except FileNotFoundError:
            return None
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict):
            raise ValueError("project-state.json root is not an object")
        session_tracking = document.get("session_tracking")
        del document  # never retain any other namespace beyond this call (C-M2.2)
        if session_tracking is None:
            return {}
        if not isinstance(session_tracking, dict):
            raise ValueError("session_tracking is not an object")
        return session_tracking

    # -- envelope construction --

    def _build_envelope(self, event_type: str, data: dict, *, severity: str) -> EventEnvelope:
        full_data = dict(data)
        full_data["severity"] = severity
        full_data["source"] = "protocol_watcher" if event_type != "system.watcher_resync" else "service"
        return EventEnvelope(
            event_id=self._id_factory(),
            event_type=event_type,
            data=full_data,
            occurred_at=self._now_fn(),
        )

    def _publish(self, envelope: EventEnvelope) -> None:
        try:
            self._sink(envelope)
        except Exception:
            # The sink is caller-supplied; a broken sink must never crash
            # the watcher's own poll (A4.10 fail-silent posture extends to
            # the publish step, matching events.py's own "no secret
            # material / raw exception text" boundary discipline).
            self._report_error(WatcherErrorCode.INTERNAL_FAILURE)

    # -- per-path polls (each independently boundary-wrapped, A4.9's "a
    # stall on one path must never stall any other") --

    async def _poll_text_record(self, relative_path: str) -> "list[EventEnvelope]":
        state = self._text_state[relative_path]

        # SEC-CORTEXUI-9.13.0-023: reuse an already-outstanding worker for
        # this path instead of submitting a new one every poll (module
        # docstring's BOUNDED-WORKER-REUSE section).
        pending = self._text_pending.get(relative_path)
        if pending is None:
            pending = self._start_worker(self._read_text_delta_sync, relative_path)
            self._text_pending[relative_path] = pending

        try:
            result = await asyncio.wait_for(
                asyncio.shield(pending),
                timeout=self._read_timeout_seconds,
            )
        except asyncio.TimeoutError:
            # `pending` is shielded -- it survives this timeout and stays
            # referenced in `self._text_pending` for the NEXT poll to
            # re-await, rather than being abandoned while a fresh worker
            # is spawned on top of it.
            self._report_error(WatcherErrorCode.TIMEOUT)
            return []
        except PermissionError:
            self._text_pending[relative_path] = None
            self._report_error(WatcherErrorCode.PERMISSION_DENIED)
            return []
        except Exception:
            self._text_pending[relative_path] = None
            self._report_error(WatcherErrorCode.IO_ERROR)
            return []

        self._text_pending[relative_path] = None

        if result is None:
            return []  # missing file this poll -- fail soft, no event

        delta_bytes, resynced, new_offset, new_file_id = result
        record = _RECORD_BY_RELATIVE_PATH[relative_path]
        envelopes: "list[EventEnvelope]" = []

        if resynced:
            state.offset = new_offset
            state.file_id = new_file_id
            state.tail_buffer = b""
            state.in_fence = False
            envelopes.append(
                self._build_envelope("system.watcher_resync", {"record": record}, severity="warning")
            )
            for envelope in envelopes:
                self._publish(envelope)
            return envelopes  # A4.1.2: zero agent.* events on resync

        if not delta_bytes and new_offset == state.offset:
            return []  # no-delta -- natural no-op (A4.1.1 / A4.9 idempotence)

        try:
            lines, new_tail, oversized = _split_complete_lines(state.tail_buffer, delta_bytes)
            if oversized:
                self._report_error(WatcherErrorCode.INTERNAL_FAILURE)
            classified, new_in_fence = _classify_lines(lines, state.in_fence, record)
        except Exception:
            # Classification itself must never escape as a crash (A4.1.5);
            # the offset still advances below so we never re-read the same
            # bytes forever, but nothing is classified from this delta.
            self._report_error(WatcherErrorCode.PARSE_FAILURE)
            state.offset = new_offset
            state.file_id = new_file_id
            state.tail_buffer = b""
            return []

        for event_type, payload in classified:
            envelopes.append(self._build_envelope(event_type, payload, severity="info"))

        state.tail_buffer = new_tail
        state.in_fence = new_in_fence
        state.offset = new_offset
        state.file_id = new_file_id

        for envelope in envelopes:
            self._publish(envelope)
        return envelopes

    async def _poll_session_tracking(self) -> "list[EventEnvelope]":
        state = self._session_state

        # SEC-CORTEXUI-9.13.0-023: same bounded-worker-reuse posture as
        # `_poll_text_record()` above, applied to the third watched source.
        pending = self._session_pending
        if pending is None:
            pending = self._start_worker(self._read_session_tracking_namespace_sync)
            self._session_pending = pending

        try:
            session_tracking = await asyncio.wait_for(
                asyncio.shield(pending),
                timeout=self._read_timeout_seconds,
            )
        except asyncio.TimeoutError:
            self._report_error(WatcherErrorCode.TIMEOUT)
            return []
        except PermissionError:
            self._session_pending = None
            self._report_error(WatcherErrorCode.PERMISSION_DENIED)
            return []
        except Exception:
            # Includes json.JSONDecodeError / ValueError -- a torn or
            # malformed read is EXPECTED (C-M2.2), never an event.
            self._session_pending = None
            self._report_error(WatcherErrorCode.PARSE_FAILURE)
            return []

        self._session_pending = None

        if session_tracking is None:
            return []  # file missing this poll -- fail soft

        envelopes: "list[EventEnvelope]" = []

        current = session_tracking.get("current_session")
        if isinstance(current, dict) and current.get("session_active") is True:
            sid = _validate_opaque(current.get("session_id"))
            if sid is not None and sid != state.last_active_session_id:
                envelopes.append(
                    self._build_envelope("session.started", {"session_id": sid}, severity="info")
                )
                state.last_active_session_id = sid

        history = session_tracking.get("session_history")
        if isinstance(history, list):
            if len(history) > state.last_history_len:
                for entry in history[state.last_history_len :]:
                    if isinstance(entry, dict):
                        hsid = _validate_opaque(entry.get("session_id"))
                        if hsid is not None:
                            envelopes.append(
                                self._build_envelope(
                                    "session.ended", {"session_id": hsid}, severity="info"
                                )
                            )
                state.last_history_len = len(history)
            elif len(history) < state.last_history_len:
                # Shrink (e.g. a hand-authored reset) -- re-anchor to the
                # smaller length, same "resync, no synthesized events"
                # posture as the text-record rotation case.
                state.last_history_len = len(history)

        for envelope in envelopes:
            self._publish(envelope)
        return envelopes

    # -- one full poll across all three watched paths --

    async def poll_once(self) -> "list[EventEnvelope]":
        """Polls all three `WATCHED_RELATIVE_PATHS` once, independently.
        Never raises -- every per-path helper above already catches at its
        own boundary. Returns every `EventEnvelope` produced (and already
        handed to `sink`) this call, in path order."""
        if not self._started:
            await self.start()
            return []  # the poll immediately following start() classifies nothing (A4.1.3)

        envelopes: "list[EventEnvelope]" = []
        for relative_path in _TEXT_RELATIVE_PATHS:
            envelopes.extend(await self._poll_text_record(relative_path))
        envelopes.extend(await self._poll_session_tracking())
        return envelopes

    # -- bounded-restart loop (C-M10.2/C-M10.3) --

    async def run_forever(self) -> None:
        """Defensive outer loop: `poll_once()` is designed to never raise,
        so under ordinary operation this is just `poll_once()` on a timer
        until `request_stop()`/cancellation. If something truly
        unanticipated escapes `poll_once()` anyway, this loop catches it,
        backs off, and after `max_restart_attempts` CONSECUTIVE failures
        stops permanently in a visible degraded state (`permanently_
        stopped` becomes `True`, reported once via `CRASH_LOOP_STOPPED`) --
        it never thrashes the filesystem or the event channel forever."""
        while not self._stop_requested and not self._permanently_stopped:
            try:
                await self.poll_once()
                self._consecutive_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                self._consecutive_failures += 1
                self._report_error(WatcherErrorCode.INTERNAL_FAILURE)
                if self._consecutive_failures >= self._max_restart_attempts:
                    self._permanently_stopped = True
                    self._report_error(WatcherErrorCode.CRASH_LOOP_STOPPED)
                    return
                backoff = min(
                    self._backoff_base_seconds * (2 ** (self._consecutive_failures - 1)),
                    self._backoff_max_seconds,
                )
                await asyncio.sleep(backoff)
                continue
            await asyncio.sleep(self._poll_interval_seconds)
