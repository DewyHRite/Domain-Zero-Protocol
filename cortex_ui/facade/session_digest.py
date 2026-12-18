"""Facade: Mission Control session digest ("Since you were last here" panel)
read-slice (task T10.1, v9.13.0 dzp-train `train_20260817T210601Z_cortex-
ui-full-ship`, Amendment 4).

Governing design ruling (Nobara, 2026-08-22): `.protocol-state/pending-
appends/2026-08-22-nobara-session-digest-design.md` Sec2 (data slice: exact
dataclass shapes, field list, exclusions, max-`end_time` selection rule),
Sec4 (state/error mapping), Sec1 (first-session semantics). Plan-review
conditions (Megumi, 2026-08-22, BINDING) discharged here -- see the three
numbered sections below.

NOT A `cortex.*` DOMAIN READ (disclosed divergence from every sibling
facade module's own "wired functions call `cortex.*` directly" convention,
`cortex_ui/facade/__init__.py`'s own package docstring): this facade's data
source is `.protocol-state/project-state.json::session_tracking` -- Domain
Zero Protocol's OWN session-lifecycle state, written by `.protocol-state/
session_monitor.py`, never DZP Cortex's semantic-memory store. There is no
`cortex.control`-equivalent backend to call (matching `profile.py`'s own
module docstring precedent for a facade function with "a real function
body -- no typed stub, since the backend read... is trivial and self-
contained"); this module opens the JSON file directly, exactly as `cortex_
ui.facade.profile`'s module docstring anticipated for a facade with no
Phase-2 control-store dependency. `tests/cortex_ui/test_facade_contract.py`
carries a disclosed, narrow exception to its generic "wired module imports
`cortex.*` directly" check for this one module (see that file's own
`_MODULES_WITHOUT_CORTEX_DOMAIN_DATA_SOURCE` note) -- flagged for Megumi
review, not a silent contract bypass.

DELIBERATELY DOES NOT IMPORT `cortex_ui.service.watcher` (design ruling's
own explicit instruction: "this ruling recommends the implementation reuse
that scoping discipline as a stated requirement, not that code path"): the
watcher module is polling/delta infrastructure (offset tracking, resync
detection, an injectable event sink) a simple current-snapshot read-slice
has no use for. This module independently re-implements the SAME C-M2.2
scoping discipline `watcher.py::_read_session_tracking_namespace_sync()`
established -- extract ONLY the parsed JSON's `"session_tracking"` key and
discard the rest of the document before this function ever returns -- as
its own self-contained helper (`_read_session_tracking()` below), matching
this codebase's established per-module self-contained-helper convention
(`profile.py`'s own module docstring cites the same precedent for `_read_
json_body`/`_utc_now_iso`).

ERROR MAPPING (disclosed, flagged for Megumi review -- not spec-mandated
verbatim): two typed exceptions carry every failure this module can raise,
mirroring `cortex.errors`' own typed-exception convention rather than a
bare `OSError`/`ValueError`/`json.JSONDecodeError` escaping this layer:

  - `SessionDigestSourceUnavailableError` -- the file cannot be read at all
    (missing, permission error, or any other OS-level read failure).
  - `SessionDigestSourceMalformedError` -- the file was read but is not
    valid, well-shaped JSON (a torn/partial write matching `watcher.py`'s
    own "an atomic-replace tear should be rare but is an EXPECTED
    condition, not an anomaly" posture; a non-object root; or a
    `session_tracking` value that is present but not itself a JSON object).

`cortex_ui/service/api/session_digest.py` (the route layer) catches both
and maps them to the closed Sec11.2 taxonomy's `ErrorCode.CORTEX_DEGRADED`
(503, never a raw 500) -- see that module's own docstring for why
`CORTEX_DEGRADED` (a Cortex-semantic-memory-named code) is the disclosed,
"closest existing taxonomy member" reuse for a non-Cortex data source,
mirroring `cortex_ui.service.api.map_cortex_exception_to_error_code`'s own
identical reasoning for its `CortexError` catch-all branch. A missing file
is deliberately NOT treated as a valid empty digest (unlike `watcher.py`'s
own fail-soft "skip this poll" posture for its continuous background
poller) -- this route is a one-shot request-response with no next poll to
silently recover on, so the design ruling (Sec4) requires it surface as a
real, visible `degraded` condition instead.

MAX-`end_time` SELECTION -- CONDITION 1 (Megumi plan-review, BINDING):
`_parse_iso8601_utc()` below parses every candidate `end_time` as an
ISO-8601 instant, normalizes it to UTC (a bare/naive timestamp -- no `Z`,
no offset -- is ASSUMED to already be UTC, matching this project's own
`_utc_now_iso()`/`session_monitor.py` writer convention; an explicit
offset is converted), and compares PARSED `datetime` objects, never raw
strings -- so a mix of `Z`-suffixed and explicit-offset timestamps still
selects the chronologically correct entry (see `TestDegenerateSafeSelection
::test_timezone_naive_and_offset_timestamps_still_compare_correctly`).
A malformed, missing, `None`, or non-string `end_time` on any one
`session_history[]` entry is SKIPPED (never raises, never crashes the
selection loop) -- if every entry is unselectable this way, the facade
returns `is_first_session=True` rather than raising, on the same "nothing
truthful to report" principle the design ruling's own Sec1 states for the
genuine first-session case (a disclosed widening of that principle beyond
the literal "no history entries" case, flagged for Megumi review).

CLOCK-SKEW / NEGATIVE-GAP SAFETY -- CONDITION 1's OWN DOCUMENTED CHOICE:
this facade NEVER computes an elapsed-time subtraction of any kind. Per the
design ruling's own Sec1, the "gap since then" is deliberately computed
CLIENT-SIDE from the two verbatim ISO timestamps this facade returns (a
pure function of "now" vs. a given instant, which only makes sense at
render time) -- Megumi's Q2 ruling additionally forbids importing
`.protocol-state/time_envelope.py`'s ADR D5 continuity machinery here.
Consequently, a `previous_session.end_time` that is (due to clock skew or
corrupted data) chronologically AFTER `current_session.start_time` CANNOT
produce a crash in this module: the only cross-field, cross-record
operation this module ever performs is the plain `>` comparison used to
select which history entry is "most recent" (well-defined and total for
any two valid `datetime` objects regardless of their relative order, and
also well-defined against `current_session.start_time`, which this
selection step never even reads) -- there is no subtraction anywhere in
this file for a negative result to come from. This is the documented
choice Condition 1 asks for, not an incidental omission.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import capability

# Independently declared (never imported from `cortex_ui.service.watcher`
# -- see module docstring). Same literal value as that module's own
# `PROJECT_STATE_RELATIVE_PATH`/`_SESSION_TRACKING_KEY`-equivalent by
# construction, not by reuse.
_PROJECT_STATE_RELATIVE_PATH = ".protocol-state/project-state.json"
_SESSION_TRACKING_KEY = "session_tracking"


class SessionDigestSourceUnavailableError(Exception):
    """`project-state.json` could not be read at all (missing file, or any
    other OS-level read failure). See module docstring's ERROR MAPPING
    section."""


class SessionDigestSourceMalformedError(Exception):
    """`project-state.json` was read but is not valid, well-shaped JSON --
    a torn/partial write, a non-object root, or a `session_tracking` value
    present but not itself a JSON object. See module docstring's ERROR
    MAPPING section."""


@dataclass(frozen=True)
class SessionDigestRequest:
    repo_root: Any  # str | Path -- matches profile.py's own EffectiveProfileRequest convention


@dataclass(frozen=True)
class SessionDigestResult:
    """Exactly the six fields the governing design ruling's Sec2 declares --
    deliberately narrow (excludes `session_id`, `escalation_level`,
    `alert_count`, `user_last_choice`, `break_acknowledged`, `thresholds`,
    and every field of every namespace outside `session_tracking`; see the
    design ruling's own Sec2 for the full exclusion rationale). Every field
    is a plain scalar -- an ISO-8601 string or an int -- never a nested
    structure, matching Sec3's "typed scalars, not text content" finding."""

    current_session_start: str  # ISO-8601, verbatim from current_session.start_time
    previous_session_end: "str | None"  # ISO-8601, verbatim; None if no history
    previous_session_duration_minutes: "int | None"
    previous_session_breaks: "int | None"
    previous_session_alerts: "int | None"
    is_first_session: bool  # True when no history entry could be truthfully selected


def _read_session_tracking(repo_root: Any) -> dict:
    """Reads and parses `project-state.json`, returning ONLY the
    `"session_tracking"` sub-object -- the rest of the parsed document is
    discarded before this function returns (independently re-implements
    `watcher.py::_read_session_tracking_namespace_sync()`'s own C-M2.2
    scoping discipline -- see module docstring for why that function itself
    is never imported/called). A missing `session_tracking` key on an
    otherwise-valid document returns `{}` (matches `watcher.py`'s own
    fallback for a missing-but-parseable source -- design Sec4 row 3, a
    valid degenerate-empty digest, never an error)."""
    abs_path = Path(repo_root) / _PROJECT_STATE_RELATIVE_PATH
    try:
        with open(abs_path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError as exc:
        raise SessionDigestSourceUnavailableError(str(exc)) from None
    except OSError as exc:
        raise SessionDigestSourceUnavailableError(str(exc)) from None

    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SessionDigestSourceMalformedError(str(exc)) from None

    if not isinstance(document, dict):
        raise SessionDigestSourceMalformedError("project-state.json root is not an object")

    session_tracking = document.get(_SESSION_TRACKING_KEY)
    del document  # never retain any other namespace beyond this call (C-M2.2-style scoping)

    if session_tracking is None:
        return {}
    if not isinstance(session_tracking, dict):
        raise SessionDigestSourceMalformedError("session_tracking is not an object")
    return session_tracking


def _parse_iso8601_utc(value: object) -> "datetime | None":
    """Parses an ISO-8601 instant to a UTC-normalized, timezone-aware
    `datetime`. Returns `None` (never raises) for anything malformed,
    missing, `None`, or not a string -- the caller SKIPS such candidates
    rather than crashing (Condition 1). A bare/naive timestamp (no `Z`, no
    offset) is ASSUMED already UTC, matching this project's own
    `_utc_now_iso()` writer convention (`watcher.py`, `cortex_ui.service.
    api.utc_now_rfc3339`, `cortex/control/*`'s own helpers of the same
    name) -- an explicit non-UTC offset is converted, never assumed."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed


def _int_or_none(value: object) -> "int | None":
    """`bool` is deliberately rejected even though `isinstance(True, int)`
    is `True` in Python -- a stray boolean in this field would be a data
    shape bug, not a legitimate count, and silently coercing it to `0`/`1`
    would misrepresent the source (Condition 1's own "must not crash" duty
    extended here to "must not silently fabricate a plausible-looking
    number either")."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _select_previous_session(session_history: object) -> "dict | None":
    """The design ruling's own selection rule (Sec2): the entry with the
    MAXIMUM `end_time`, not `session_history[-1]` -- order-independent by
    construction. Entries that are not a `dict`, or whose `end_time` does
    not parse (see `_parse_iso8601_utc`), are skipped, never crashed on
    (Condition 1)."""
    if not isinstance(session_history, list):
        return None
    best: "dict | None" = None
    best_parsed: "datetime | None" = None
    for entry in session_history:
        if not isinstance(entry, dict):
            continue
        parsed = _parse_iso8601_utc(entry.get("end_time"))
        if parsed is None:
            continue
        if best_parsed is None or parsed > best_parsed:
            best = entry
            best_parsed = parsed
    return best


@capability("read")
def get_session_digest(request: SessionDigestRequest) -> SessionDigestResult:
    session_tracking = _read_session_tracking(request.repo_root)

    current_session = session_tracking.get("current_session")
    current_session_start = ""
    if isinstance(current_session, dict):
        start = current_session.get("start_time")
        if isinstance(start, str):
            current_session_start = start

    previous = _select_previous_session(session_tracking.get("session_history"))

    if previous is None:
        return SessionDigestResult(
            current_session_start=current_session_start,
            previous_session_end=None,
            previous_session_duration_minutes=None,
            previous_session_breaks=None,
            previous_session_alerts=None,
            is_first_session=True,
        )

    previous_end = previous.get("end_time")
    return SessionDigestResult(
        current_session_start=current_session_start,
        previous_session_end=previous_end if isinstance(previous_end, str) else None,
        previous_session_duration_minutes=_int_or_none(previous.get("total_duration_minutes")),
        previous_session_breaks=_int_or_none(previous.get("total_breaks")),
        previous_session_alerts=_int_or_none(previous.get("alerts_issued")),
        is_first_session=False,
    )
