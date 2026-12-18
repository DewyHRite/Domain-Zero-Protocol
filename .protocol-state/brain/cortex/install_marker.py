"""G1 -- Cortex data-directory install marker (AMD10-55 batch 1,
`ISS-LIVEDATADIRDELETE-9.13.0-001`, spec `docs/superpowers/specs/
2026-09-18-cortex-data-dir-delete-guards.md` section "G1 -- Install marker").

Every Cortex data directory carries a small, plain-JSON marker file,
`.dzp-cortex-install.json`, recording whether that specific directory was
created as a genuine, permanent installation ("live") or as an explicitly
declared, disposable one ("throwaway"). This closes gap 1 of the incident
this train row answers: nothing on disk previously distinguished a live
data directory from a throwaway one, so a cleanup script (or a human) had
no way to tell them apart before deleting.

GOVERNING RULES (spec, verbatim):
  - Written at directory CREATION time.
  - BACKFILLED as "live" on first open of a PRE-EXISTING directory that has
    no marker -- this is the critical anti-spoofing rule: an operator or a
    test cannot retroactively make an old, unknown-history directory count
    as throwaway just by setting an env var before the NEXT command touches
    it. Only a directory this exact mechanism CREATED can ever be marked
    throwaway.
  - `kind: "throwaway"` is set ONLY when the directory is created under an
    explicit throwaway declaration, `DZP_CORTEX_THROWAWAY=1` (the literal
    string "1" -- no other truthy-looking value substitutes for it). A
    label prefix (e.g. an install_group starting with "dzp-e2e-") is never,
    on its own, sufficient.

The marker is ADVISORY EVIDENCE, never sole authority (spec Revision 2,
SPEC-1) -- `cortex.recover.safe_remove_data_dir()` (G2) treats a marker's
`kind: "throwaway"` claim as necessary but not sufficient, and layers
additional heuristics (own-default check, size ceiling, control.db
owner-enrollment check) on top of it. The full ledger-backed
cross-check described by SPEC-1 needs G4 (a later batch) and is not
implemented by this module alone.

This module NEVER raises for an expected I/O failure (missing directory,
malformed JSON, unwritable path) -- every public function degrades to a
documented "nothing to report" / best-effort result instead, matching this
codebase's established "typed result, not an exception" convention for
non-exceptional filesystem conditions (see e.g. `cortex.recover.
clear_stale_lock`).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

MARKER_FILENAME = ".dzp-cortex-install.json"
MARKER_SCHEMA = 1

KIND_LIVE = "live"
KIND_THROWAWAY = "throwaway"
_VALID_KINDS = frozenset({KIND_LIVE, KIND_THROWAWAY})

# The literal, exact value that opts a NEW directory into "throwaway" at
# creation time. Deliberately a single exact string, not any truthy-looking
# value -- see module docstring.
_THROWAWAY_ENV_VAR = "DZP_CORTEX_THROWAWAY"
_THROWAWAY_ENV_VALUE = "1"


def _utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_marker(
    data_dir: "str | Path",
    *,
    install_id: str,
    install_segment: str,
    repo_root_hash: str,
    kind: str,
) -> Path:
    """Write (or overwrite) the marker file directly. Callers that must
    never overwrite an existing marker should use `ensure_marker()` instead
    -- this function always writes, unconditionally, and is the low-level
    primitive `ensure_marker()` calls.

    Raises `ValueError` for a `kind` outside `{"live", "throwaway"}` (a
    caller-contract violation, never a runtime/environment condition) but
    otherwise never raises: an `OSError` while writing (unwritable/missing
    parent directory) is caught and swallowed -- the marker is best-effort
    safety evidence, and a write failure here must never block ordinary
    Cortex data-directory usage for every other caller of `data_dir()`.
    Returns the marker path regardless of whether the write actually
    succeeded (callers that need to know should use `read_marker()` to
    confirm).
    """
    if kind not in _VALID_KINDS:
        raise ValueError(
            f"install_marker.write_marker(): kind={kind!r} is not one of "
            f"{sorted(_VALID_KINDS)!r}"
        )
    d = Path(data_dir)
    marker_path = d / MARKER_FILENAME
    payload = {
        "schema": MARKER_SCHEMA,
        "install_id": install_id,
        "install_segment": install_segment,
        "repo_root_hash": repo_root_hash,
        "created_utc": _utc_now_iso(),
        "kind": kind,
    }
    try:
        tmp_path = marker_path.with_suffix(marker_path.suffix + f".tmp-{os.getpid()}")
        tmp_path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp_path, marker_path)
    except OSError:
        pass
    return marker_path


def is_marker_artifact(name: str) -> bool:
    """True for the marker filename itself, or one of `write_marker()`'s own
    atomic-write temp siblings (`<MARKER_FILENAME>.tmp-<pid>`).

    ISS-MARKERMIGRATECONFLICT-9.13.0-001: this module's marker file is
    bookkeeping metadata ABOUT a Cortex data directory, never Cortex data
    itself -- so any caller that inventories a data directory's contents to
    decide "does this directory have real data" (has-data / empty / conflict
    / already-migrated style predicates) must exclude it, or `data_dir()`'s
    own side effect of writing this marker on every resolution (see that
    function's docstring) makes a directory it JUST created for a caller
    look non-empty to that same caller before any real data has been
    written. `cortex.control.migrate_legacy_macos._scan_tree()` is the
    first, but not necessarily only, such caller -- hence a single named
    predicate here rather than a filename literal duplicated at each call
    site.
    """
    return name == MARKER_FILENAME or name.startswith(MARKER_FILENAME + ".tmp-")


def repo_root_hash(repo_root: "str | Path") -> str:
    """The ONE definition of the marker's `repo_root_hash`: sha256 of the lower-cased, resolved
    repo root. `_derive_ids()` (the writer) and `marker_matches_repo()` (the reader) both call it,
    so the two cannot drift. Never raises for an unresolvable path (falls back to the path as
    given, as the writer always has)."""
    try:
        resolved_repo_root = str(Path(repo_root).resolve())
    except OSError:
        resolved_repo_root = str(repo_root)

    import hashlib

    return hashlib.sha256(resolved_repo_root.lower().encode("utf-8")).hexdigest()


def marker_matches_repo(data_dir: "str | Path", repo_root: "str | Path") -> bool:
    """`SEC-CORTEXUIAMBIENTGROUP-9.13.0-P2-001` (AMD10-144, B7-c): True only when `data_dir` carries a
    readable install marker whose `repo_root_hash` equals the hash of `repo_root`, i.e. the directory was
    created (or first opened) FROM that repo root. A missing directory, an absent or unparseable marker,
    or a recorded hash that is empty or not a string all answer False -- "cannot show it belongs to this
    repo" is the refusal side. Read-only: never creates a directory or a marker, never raises."""
    marker = read_marker(data_dir)
    if marker is None:
        return False
    recorded = marker.get("repo_root_hash")
    if not isinstance(recorded, str) or not recorded:
        return False
    try:
        return recorded == repo_root_hash(repo_root)
    except Exception:
        return False


def _derive_ids(repo_root: "str | Path", config: "dict | None") -> "tuple[str, str, str]":
    """Shared (install_id, install_segment, repo_root_hash) derivation used
    by both `ensure_marker()` and `write_live_marker()` -- factored out so
    the two callers cannot drift into computing these three fields two
    different ways. Never raises (matches both callers' existing
    best-effort posture): any exception resolving `repo_root`/the segment
    degrades to an empty-string field rather than propagating.
    """
    from . import paths as _paths

    try:
        iid = _paths.install_id(repo_root)
    except Exception:
        iid = ""
    try:
        segment = _paths.resolve_install_segment(repo_root, config)
    except Exception:
        segment = iid

    return iid, segment, repo_root_hash(repo_root)


def write_live_marker(
    data_dir: "str | Path", *, repo_root: "str | Path", config: "dict | None"
) -> dict:
    """Force-write (never backfill-skip, unlike `ensure_marker()`) a
    `kind="live"` marker for `data_dir`, deriving `install_id`/
    `install_segment`/`repo_root_hash` the same way `ensure_marker()` does
    (via the shared `_derive_ids()` helper).

    ISS-MARKERMIGRATECONFLICT-9.13.0-001: used by
    `cortex.control.migrate_legacy_macos.run_cutover()` immediately after a
    successful "migrated" cutover. `execute_cutover()`'s Stage 2
    (backup-before-mutate) moves target_root's pre-existing marker away
    along with the rest of the pre-existing target_root directory it backs
    up, so target_root has NO marker at all immediately after the atomic
    move -- an `ensure_marker()` call there would correctly write one, but
    ONLY because none exists yet; if the legacy tree being migrated in
    happened to itself carry a stray marker file (never written by this
    codebase today, since `legacy_root_for()` never calls `data_dir()`, but
    not filesystem-impossible), the whole-directory move/copy in
    `_atomic_directory_move()` would carry it over physically, and
    `ensure_marker()`'s own "never overwrite an existing marker" rule would
    then wrongly preserve THAT marker's kind/ids (potentially
    `kind="throwaway"`, or ids belonging to a different repo entirely) for
    what must always be reported as a live install post-migration. This
    function's unconditional overwrite (via `write_marker()`, never
    `ensure_marker()`) is the deliberate fix for both cases: an absent
    marker gets a fresh correct one, and a carried-over stray one is
    replaced rather than trusted.

    Never raises: delegates entirely to `write_marker()`, which never
    raises for an I/O failure, and `_derive_ids()`, which never raises for
    an id-resolution failure.
    """
    iid, segment, repo_root_hash = _derive_ids(repo_root, config)
    write_marker(
        data_dir,
        install_id=iid,
        install_segment=segment,
        repo_root_hash=repo_root_hash,
        kind=KIND_LIVE,
    )
    written = read_marker(data_dir)
    if written is not None:
        return written
    return {
        "schema": MARKER_SCHEMA,
        "install_id": iid,
        "install_segment": segment,
        "repo_root_hash": repo_root_hash,
        "kind": KIND_LIVE,
        "write_failed": True,
    }


def read_marker(data_dir: "str | Path") -> "dict | None":
    """Best-effort read. Returns `None` (never raises) when the directory
    does not exist, the marker file is absent, or the marker file cannot be
    parsed as the expected JSON object shape."""
    marker_path = Path(data_dir) / MARKER_FILENAME
    try:
        raw = marker_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def ensure_marker(
    data_dir: "str | Path",
    *,
    repo_root: "str | Path",
    config: "dict | None",
    is_new_dir: bool,
) -> dict:
    """Orchestration entry point called by `cortex.paths.data_dir()` on
    every resolution. Governing rules (see module docstring):

      - An existing marker is NEVER overwritten -- read and return it as-is.
      - `is_new_dir=True` (this call is the one that just created the
        directory): kind is "throwaway" ONLY when `DZP_CORTEX_THROWAWAY`
        is set to the exact string "1" at this exact moment; otherwise
        "live".
      - `is_new_dir=False` (the directory already existed before this call,
        and simply has no marker yet): ALWAYS backfilled "live", regardless
        of any env var -- an already-existing directory's history is
        unknown, and the safe default is to never treat unknown history as
        disposable.

    Never raises. On a write failure the returned dict carries
    `"write_failed": True` in addition to whatever fields were determined,
    so a caller can distinguish "we know this dir is live/throwaway but
    could not persist that" from a successful write -- but this is
    diagnostic only; ordinary callers (starting with `cortex.paths.
    data_dir()` itself) treat this function as fire-and-forget.
    """
    existing = read_marker(data_dir)
    if existing is not None:
        return existing

    if is_new_dir:
        kind = (
            KIND_THROWAWAY
            if os.environ.get(_THROWAWAY_ENV_VAR) == _THROWAWAY_ENV_VALUE
            else KIND_LIVE
        )
    else:
        kind = KIND_LIVE  # backfill -- never inferred from a label/env at discovery time

    iid, segment, repo_root_hash = _derive_ids(repo_root, config)

    marker_path = write_marker(
        data_dir,
        install_id=iid,
        install_segment=segment,
        repo_root_hash=repo_root_hash,
        kind=kind,
    )
    written = read_marker(data_dir)
    if written is not None:
        return written
    # Write failed (e.g. the parent directory does not exist and was never
    # created by this call) -- degrade to a diagnostic, non-persisted result.
    return {
        "schema": MARKER_SCHEMA,
        "install_id": iid,
        "install_segment": segment,
        "repo_root_hash": repo_root_hash,
        "kind": kind,
        "write_failed": True,
        "attempted_path": str(marker_path),
    }
