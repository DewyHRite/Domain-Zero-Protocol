"""G4 -- Cortex per-user install ledger (AMD10-55 batch 2,
`ISS-LIVEDATADIRDELETE-9.13.0-001`, spec `docs/superpowers/specs/
2026-09-18-cortex-data-dir-delete-guards.md` section "G4 -- Vanished-install
tripwire", hardened by Revision 3 R3-1).

A single, plain-JSON file (`installs.json`) recording, per install segment
(the basename of a resolved Cortex data directory): `first_seen_utc` (first
time this segment was ever opened), `last_open_utc` (most recent open),
`declared_kind` (the G1 install-marker `kind` recorded the FIRST time this
segment was seen -- never overwritten thereafter, so a later marker
mutation cannot rewrite this install's own history), `has_data` (see below),
and `last_chunk_count` (best-effort, optional).

`has_data` (remediation round 2, `ISS-LEDGERVANISHFRESH-9.13.0-001`): a
STICKY boolean, `True` once any `record_open()` call observes `brain.db`
actually present, and NEVER reset back to `False` thereafter. This is the
field `cortex.paths._assert_not_vanished()` gates its tripwire on -- NOT mere
record presence. Root cause this closes: the ORIGINAL round-1 ledger design
recorded a segment on every `data_dir()` call regardless of whether
`brain.db` existed yet, so the ordinary create-then-reopen-before-first-write
sequence of a genuinely fresh install (call `data_dir()`, then call it again
before anything has written `brain.db`) produced a ledger record with no
corresponding data -- indistinguishable, under the original "any record at
all" gate, from a REAL vanished install. Gating on `has_data` instead means
a record that was never confirmed to hold data behaves exactly like no
record at all (a legitimate no-op), while a record that WAS once confirmed
to hold data continues to trip the tripwire if the directory later goes
missing or loses `brain.db` -- the actual protection this ledger exists for.

`owner_enrolled` / `owner_enrolled_utc` (AMD10-105,
`ISS-ENROLLAFTERDELETE-9.13.0-001`): a STICKY boolean (plus the first-write-wins
instant it was first recorded) meaning "an owner login identity has been
enrolled for this install". Set ONLY by `mark_owner_enrolled()`, never by
`record_open()`, and never cleared by anything -- so a later ordinary open, a
re-open with `has_data=False`, or a re-enrollment cannot erase it. It is the
field `cortex.paths.owner_enrollment_ledger_verdict()` reads so that
`owner_identity.enroll()` can refuse a fresh, unauthenticated enrollment on an
install whose `control.db` has lost its owner row (deleted file, wiped table).
It is deliberately a SEPARATE field from `has_data`: `has_data` tracks
`brain.db` and `control.db` can vanish while `brain.db` survives, so `has_data`
cannot answer "was an owner ever enrolled".

R3-1 (binding): this ledger is authoritative in TWO locations -- the
per-user Cortex root (`cortex.paths.per_user_cortex_root()`) AND the
off-directory backup-mirror root (`cortex.paths.backup_mirror_root()`, a
SIBLING of the per-user root that a delete of the per-user root does not
touch). `cortex.paths._assert_not_vanished()` is the sole consumer that
reads BOTH locations to decide whether a missing/empty directory is a
genuine first run or a vanished install; this module itself has no opinion
on which location is "the" ledger -- every function here takes an explicit
`root` and operates on exactly that one location, so a caller wanting the
R3-1 dual-location guarantee calls it twice (once per root), which is
exactly what `paths.py`'s tripwire and `data_dir()`'s recording step do.

Every public function is best-effort and NEVER raises for an expected I/O
condition (missing directory, malformed JSON, unwritable path) -- matching
this codebase's established "typed result, not an exception" convention for
non-exceptional filesystem conditions (see e.g. `cortex.install_marker`,
`cortex.recover.clear_stale_lock`).
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import install_lock as _install_lock

LEDGER_FILENAME = "installs.json"
LEDGER_SCHEMA = 1

#: AMD10-105 round 1 (`SEC-ENROLLLEDGER-9.13.0-P2-001`): the advisory lock every
#: read-modify-write of a ledger takes, named for the ledger so it can never
#: contend with `install_lock`'s per-data-directory guard. Lives INSIDE the
#: ledger root directory, next to `installs.json`, and is removed on release.
LEDGER_LOCK_FILENAME = "installs.json.lock"

#: Windows makes a read (or an `os.replace`) fail with `PermissionError` for the
#: instant another process/thread is replacing the file. A few short retries
#: turn that transient into a normal read/replace rather than a "corrupt" ledger
#: (`SEC-ENROLLLEDGER-9.13.0-P3-001`). Worst case for a genuinely persistent
#: failure: 0.02 + 0.04 + 0.06 = 0.12 s before it is reported.
_IO_RETRIES = 4
_IO_RETRY_STEP_SECONDS = 0.02

_UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _utc_now_iso() -> str:
    return time.strftime(_UTC_FMT, time.gmtime())


def _ledger_path(root: "str | Path") -> Path:
    return Path(root) / LEDGER_FILENAME


def _read_text(p: Path) -> str:
    """`p.read_text()` with a short bounded retry on `PermissionError` only (the
    transient a concurrent `os.replace()` produces on Windows). Raises exactly
    what `read_text` raises once the retries are spent; `FileNotFoundError` and
    every other error are NOT retried."""
    for attempt in range(_IO_RETRIES):
        try:
            return p.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == _IO_RETRIES - 1:
                raise
            time.sleep(_IO_RETRY_STEP_SECONDS * (attempt + 1))
    raise AssertionError("unreachable")  # pragma: no cover


def _well_formed(data: object) -> bool:
    """A ledger is well formed iff it is a JSON object whose `installs` is an
    object whose every record is itself an object that carries a BOOLEAN
    `has_data`. A non-object record cannot be interpreted, so the whole file is
    treated as corrupt rather than guessed at (`SEC-ENROLLLEDGER-9.13.0-P3-001`).

    AMD10-121 (`SEC-ENROLLLEDGER-9.13.0-P3-013`): a record whose `has_data` is
    absent or not a bool is damage too. Both writers (`record_open`,
    `mark_owner_enrolled`) always emit an explicit boolean `has_data` -- the
    contract stated in `record_open`'s docstring -- so `{}` or `{"has_data": null}`
    is not 'this install never held data', it is a record that has lost the one
    field the vanished-install tripwire reads. `1`/`0`/`"true"` are not booleans
    either; the type is checked, not the truthiness.

    Disclosed consequence: a record written before `has_data` existed (the first
    G4 revision, never released) makes the whole file `"corrupt"`, and the writers
    never overwrite a corrupt ledger, so such a file must be repaired by hand
    (add `"has_data": false`, or remove the record). It is not silently 'healed' to
    'never held data'."""
    if not isinstance(data, dict):
        return False
    installs = data.get("installs")
    if not isinstance(installs, dict):
        return False
    return all(
        isinstance(rec, dict) and isinstance(rec.get("has_data"), bool)
        for rec in installs.values()
    )


def _load(root: "str | Path") -> "tuple[str, dict | None]":
    """One read, one classification: `("absent", None)`, `("corrupt", None)` or
    `("ok", data)`. Never raises.

    "absent" means ONLY that nothing exists at the ledger path. A path that exists
    but cannot be read is "corrupt": a dangling symlink makes the read raise
    `FileNotFoundError` while `os.path.lexists` is true (AMD10-121,
    `SEC-ENROLLLEDGER-9.13.0-P3-014`), and parsing hostile or damaged input can
    raise `RecursionError` (deeply nested JSON) or `MemoryError`, neither of which
    is a `ValueError` -- they are corrupt, never an exception out of this function
    and never "absent"."""
    p = _ledger_path(root)
    try:
        raw = _read_text(p)
    except FileNotFoundError:
        return ("corrupt", None) if os.path.lexists(p) else ("absent", None)
    except (OSError, ValueError):  # ValueError: undecodable bytes
        return "corrupt", None
    except (RecursionError, MemoryError):
        return "corrupt", None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError, MemoryError):
        return "corrupt", None
    if not _well_formed(data):
        return "corrupt", None
    return "ok", data


def inspect_ledger(root: "str | Path") -> "tuple[str, dict | None]":
    """One read, one classification, for every caller that must DECIDE on the
    result rather than merely use it: `("absent", None)` (no ledger file at this
    root), `("corrupt", None)` (the file exists but is unreadable, not JSON, not an
    object, or carries an install record that is not an object) or `("ok", data)`
    (a well-formed ledger). Never raises.

    AMD10-119 (`SEC-ENROLLLEDGER-9.13.0-P3-007`): this is the ONE way a fail-closed
    decision reads a ledger -- the G4 vanished-install tripwire and the
    owner-enrollment verdict both classify and read from the SAME call, so a later
    read failure can never contradict the classification an earlier read produced
    (the double-read), and "corrupt" can never be mistaken for "absent"."""
    return _load(root)


def read_ledger(root: "str | Path") -> dict:
    """Best-effort read for TOLERANT callers only. Returns
    `{"schema": LEDGER_SCHEMA, "installs": {}}` (never raises, never `None`) when
    the file is absent, unreadable, or malformed -- callers can always safely
    index `["installs"]`, and every record under it is an object.

    Well-formed-aware (AMD10-119, `SEC-ENROLLLEDGER-9.13.0-P3-007`): "malformed"
    now includes an install record that is not an object, through the same
    `_well_formed()` the fail-closed readers use, so a string record can never
    reach a caller that calls `.get()` on it (it used to raise `AttributeError`
    out of `data_dir()`). This collapse of "absent" and "malformed" is DELIBERATE
    for tolerant callers and is exactly why a decision that must fail closed
    (the G4 tripwire, enrollment) uses `inspect_ledger()` / `ledger_state()`
    instead and never this function."""
    state, data = _load(root)
    if state == "ok":
        return data
    return {"schema": LEDGER_SCHEMA, "installs": {}}


def _replace_with_retry(src: str, dst: Path) -> None:
    for attempt in range(_IO_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _IO_RETRIES - 1:
                raise
            time.sleep(_IO_RETRY_STEP_SECONDS * (attempt + 1))


def write_ledger(root: "str | Path", data: dict) -> bool:
    """Atomic (unique temp file + `os.replace()`) best-effort write. Never
    raises -- an unwritable root (e.g. the per-user root vanished mid-run) must
    never crash an ordinary `data_dir()` call whose ledger-recording step is
    purely advisory bookkeeping. Returns `True` when the file was replaced,
    `False` when it could not be written.

    AMD10-105 round 1 (`SEC-ENROLLLEDGER-9.13.0-P2-001`): the temp file used to be
    named by PID alone (`installs.json.tmp-<pid>`), so two threads of one process
    shared one temp file and one update was silently dropped (or, on POSIX, a
    late writer wrote through into the live file). It is now created with
    `tempfile.mkstemp()` -- a unique, exclusively created, owner-only name in the
    same directory -- and removed on any failure, so it also cannot be
    pre-planted. This function alone is NOT a read-modify-write guard: a caller
    that reads, changes and writes must hold `_ledger_lock(root)` across all
    three."""
    p = _ledger_path(root)
    tmp_name: "str | None" = None
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(p.parent), prefix=LEDGER_FILENAME + ".", suffix=".tmp"
        )
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            fh.write(json.dumps(data, sort_keys=True) + "\n")
        _replace_with_retry(tmp_name, p)
        tmp_name = None
        return True
    except OSError:
        return False
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


@contextlib.contextmanager
def _ledger_lock(root: "str | Path"):
    """Serialise every read-modify-write of the ledger at `root` (across threads
    AND processes) behind one advisory lock file in that directory, reusing
    `install_lock`'s atomic-touch-plus-staleness-reaping primitive under the
    ledger's own file name. Yields `True` when held. Yields `False` (and the
    caller proceeds unlocked, loudly, on `install_lock`'s own stderr line) if it
    could not be acquired within its bounded wait -- this is defence in depth
    together with `write_ledger()`'s unique temp file, never a hard block."""
    d = Path(root)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        yield False
        return
    with _install_lock.acquire_install_guard_lock(d, lock_filename=LEDGER_LOCK_FILENAME) as held:
        yield held


def get_record(root: "str | Path", segment: str) -> "dict | None":
    """`None` when this ledger (at this ONE root) has no record for
    `segment` -- either because the ledger file itself is absent/malformed,
    or because it exists but never recorded this segment."""
    return read_ledger(root).get("installs", {}).get(segment)


def has_record(root: "str | Path", segment: str) -> bool:
    return get_record(root, segment) is not None


def ledger_state(root: "str | Path") -> str:
    """`"absent"` (no ledger file at this root), `"ok"` (a readable, well-formed
    ledger) or `"corrupt"` (a file EXISTS but is unreadable, not JSON, or the
    wrong shape). Never raises.

    `read_ledger()` deliberately collapses all three into one empty shape for
    the G4 tripwire's best-effort use. AMD10-105 needs the distinction: for an
    AUTHENTICATION decision, "no ledger" (a fresh install) and "a ledger I
    cannot read" (I cannot prove this install was never enrolled) must not be
    treated alike."""
    return _load(root)[0]


def owner_enrolled_recorded(record: object) -> bool:
    """True only when `record` is an object carrying the sticky `owner_enrolled`
    flag set to exactly `True`. `None`, a non-object record (string, list,
    number), a missing flag or any other flag value is `False` -- never a crash
    (`SEC-ENROLLLEDGER-9.13.0-P3-001`)."""
    return isinstance(record, dict) and record.get("owner_enrolled") is True


def mark_owner_enrolled(root: "str | Path", segment: str) -> bool:
    """Record (sticky, first-write-wins) that an owner identity has been
    enrolled for `segment` in the ledger at `root` (exactly ONE location -- the
    caller writes both, as with `record_open()`). Creates the segment record if
    absent, WITHOUT touching `last_open_utc`/`has_data`.

    Returns `True` when the flag is now recorded at this root, `False` when it
    could not be written. NEVER raises and NEVER overwrites a `"corrupt"`
    ledger: `write_ledger()` would replace the whole file, destroying every
    other install's record on the machine, so a corrupt ledger is left exactly
    as found for the user to inspect (AMD10-105 fail-closed contract).

    AMD10-105 round 1 (`SEC-ENROLLLEDGER-9.13.0-P2-001`): the read-modify-write
    runs under `_ledger_lock(root)`, so a concurrent `record_open()` (any thread
    or process) can no longer read a pre-stamp snapshot and write it back over
    the flag. An already-recorded flag returns `True` WITHOUT taking the lock or
    rewriting the file, so the every-sign-in and service-start back-fills are
    two cheap reads when there is nothing to heal."""
    state, data = _load(root)
    if state == "ok" and owner_enrolled_recorded(data["installs"].get(segment)):
        return True
    with _ledger_lock(root):
        state, data = _load(root)  # fresh, under the lock
        if state == "corrupt":
            return False
        if state == "absent":
            data = {"schema": LEDGER_SCHEMA, "installs": {}}
        installs = data.setdefault("installs", {})
        rec = installs.setdefault(segment, {})
        if not owner_enrolled_recorded(rec):
            now = _utc_now_iso()
            if "first_seen_utc" not in rec:
                rec["first_seen_utc"] = now
            if "last_open_utc" not in rec:
                rec["last_open_utc"] = now
            if "has_data" not in rec:
                rec["has_data"] = False
            rec["owner_enrolled"] = True
            rec["owner_enrolled_utc"] = now
            data["schema"] = LEDGER_SCHEMA
            write_ledger(root, data)
    state, data = _load(root)
    return state == "ok" and owner_enrolled_recorded(data["installs"].get(segment))


def record_open(
    root: "str | Path",
    segment: str,
    *,
    declared_kind: "str | None" = None,
    chunk_count: "int | None" = None,
    has_data: "bool | None" = None,
) -> None:
    """Record one successful open of `segment` into the ledger at `root`
    (exactly ONE location -- see module docstring for why the R3-1
    dual-location guarantee is the CALLER's responsibility, calling this
    once per root). `first_seen_utc` and `declared_kind` are written ONLY
    the first time this segment appears in this ledger (first-write-wins);
    `last_open_utc` is updated on every call; `last_chunk_count` is updated
    only when `chunk_count` is not `None`. Never raises.

    `has_data` (remediation round 2, `ISS-LEDGERVANISHFRESH-9.13.0-001`): the
    caller's OWN observation, at the moment of THIS open, of whether
    `brain.db` actually exists in the resolved data directory. `True` sets
    `rec["has_data"] = True` (sticky -- a later call, even with
    `has_data=False`, never flips it back). `None` or `False` on a segment
    that has never yet been confirmed leaves/sets `rec["has_data"] = False`
    explicitly, so the key is always present once a record exists and a
    reader never needs to distinguish "absent" from "known False".

    AMD10-105 (`ISS-ENROLLAFTERDELETE-9.13.0-001`): a `"corrupt"` ledger (see
    `ledger_state()`) is NEVER overwritten. `read_ledger()` reports it as empty,
    so a plain read-modify-write would replace the whole file with a
    freshly-empty one -- destroying every other install's record on the machine
    AND erasing the very evidence (`owner_enrolled`) that `owner_identity.
    enroll()` fails closed on, before `enroll()` could see it (`store.connect()`
    -> `data_dir()` -> this function runs first on every open). Left exactly as
    found, with a loud stderr notice (once per process per ledger root, so the
    many `data_dir()` calls of one process do not flood it,
    `SEC-ENROLLLEDGER-9.13.0-P3-005`), for the user to inspect or remove.

    AMD10-105 round 1 (`SEC-ENROLLLEDGER-9.13.0-P2-001`): the read-modify-write
    runs under `_ledger_lock(root)` so it can never write a stale snapshot over a
    concurrent `mark_owner_enrolled()`. To keep the every-`data_dir()`-call cost
    near zero, an UNLOCKED pre-check first computes what this open would change;
    when nothing would (the same-second repeat open, the overwhelmingly common
    case) it returns without locking or writing. The write path always re-reads
    under the lock, so a stale pre-check can never cause a lost update."""
    kwargs = dict(declared_kind=declared_kind, chunk_count=chunk_count, has_data=has_data)
    now = _utc_now_iso()  # ONE clock read per call, reused by the pre-check and the write
    state, data = _load(root)
    if state == "corrupt":
        _warn_corrupt_once(root)
        return
    if state == "ok":
        before = json.dumps(data, sort_keys=True)
        _apply_open(data, segment, now, **kwargs)
        if json.dumps(data, sort_keys=True) == before:
            return
    with _ledger_lock(root):
        state, data = _load(root)  # fresh, under the lock
        if state == "corrupt":
            _warn_corrupt_once(root)
            return
        if state == "absent":
            data = {"schema": LEDGER_SCHEMA, "installs": {}}
        _apply_open(data, segment, now, **kwargs)
        write_ledger(root, data)


def _apply_open(
    data: dict,
    segment: str,
    now: str,
    *,
    declared_kind: "str | None",
    chunk_count: "int | None",
    has_data: "bool | None",
) -> None:
    """Apply one open of `segment` to the in-memory ledger `data` (mutates it)."""
    installs = data.setdefault("installs", {})
    rec = installs.setdefault(segment, {})
    if "first_seen_utc" not in rec:
        rec["first_seen_utc"] = now
    rec["last_open_utc"] = now
    if declared_kind is not None and "declared_kind" not in rec:
        rec["declared_kind"] = declared_kind
    if has_data:
        rec["has_data"] = True
    elif "has_data" not in rec:
        rec["has_data"] = False
    if chunk_count is not None:
        rec["last_chunk_count"] = int(chunk_count)
    data["schema"] = LEDGER_SCHEMA


_CORRUPT_WARNED: "set[str]" = set()
_CORRUPT_WARNED_LOCK = threading.Lock()


def _warn_corrupt_once(root: "str | Path") -> None:
    key = str(Path(root))
    with _CORRUPT_WARNED_LOCK:
        if key in _CORRUPT_WARNED:
            return
        _CORRUPT_WARNED.add(key)
    print(
        f"WARNING (ISS-ENROLLAFTERDELETE-9.13.0-001): the install ledger "
        f"{LEDGER_FILENAME} at {root} is unreadable or malformed; it was NOT "
        "modified. Inspect or remove it. Until it is readable again, this "
        "install's open is not being recorded and first-run owner enrollment "
        "is refused.",
        file=sys.stderr,
    )


def is_sustained_use(record: "dict | None", *, threshold_seconds: int) -> bool:
    """True when `record`'s `first_seen_utc`..`last_open_utc` span is `>=`
    `threshold_seconds`. `False` (never raises) for `None`, a missing
    timestamp field, or a malformed timestamp -- this is a spoofing-guard
    HEURISTIC (SEC-DATADIRGUARD-9.13.0-P1-002), and an unparseable record
    must never be treated as stronger evidence than a parseable one that
    genuinely fails the threshold."""
    if not record:
        return False
    try:
        import calendar

        first = calendar.timegm(time.strptime(record["first_seen_utc"], _UTC_FMT))
        last = calendar.timegm(time.strptime(record["last_open_utc"], _UTC_FMT))
    except (KeyError, ValueError, TypeError):
        return False
    return (last - first) >= threshold_seconds


def sustained_use_state(record: object, *, threshold_seconds: int) -> str:
    """`"sustained"`, `"short"` or `"unknown"` -- the three-valued form of
    `is_sustained_use()` for a DELETE guard (AMD10-121 round 2,
    `SEC-ENROLLLEDGER-9.13.0-P3-019`).

    `is_sustained_use()` answers False for a record whose timestamps are missing or
    unparseable, which is right for a best-effort heuristic and wrong for a guard:
    there, damage would hide sustained-use history and let the decision fall
    through. Both writers (`record_open`, `mark_owner_enrolled`) always write both
    `first_seen_utc` and `last_open_utc`, so a record that cannot be dated is damage,
    reported as `"unknown"` (never raises). What the writers record is unchanged."""
    if not isinstance(record, dict):
        return "unknown"
    try:
        import calendar

        first = calendar.timegm(time.strptime(record["first_seen_utc"], _UTC_FMT))
        last = calendar.timegm(time.strptime(record["last_open_utc"], _UTC_FMT))
    except (KeyError, ValueError, TypeError, OverflowError):
        return "unknown"
    return "sustained" if (last - first) >= threshold_seconds else "short"
