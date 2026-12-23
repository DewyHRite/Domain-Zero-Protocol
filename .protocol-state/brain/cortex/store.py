"""SQLite storage and vector search for Cortex."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, NamedTuple

_log = logging.getLogger(__name__)

from .index_lock import INDEX_LOCK_STALE_SECONDS as _INDEX_LOCK_STALE_SECONDS  # AMD10-102a1: ONE staleness constant
from .index_lock import lock_is_stale as _index_lock_is_stale
from .index_lock import _reap as _index_lock_reap  # SEC-KILLEDSERVICEINDEXLOCK-9.13.0-P3-002: arbitrated reap, never a bare unlink
from .errors import (
    ContentGenerationRaceError,
    DependencyError,
    GraphSchemaError,
    MigrationKeyMismatchError,
    QueryUnavailable,
    SchemaMismatchError,
    SchemaTooNewError,
)

# P3-ENC-1: narrow except for the ALTER TABLE self-heal in init_schema.
# Build the tuple defensively so the module loads even without sqlcipher3.
_OPERATIONAL_ERRORS: tuple[type[Exception], ...] = (sqlite3.OperationalError,)
# BUG-MIGRATEV7ENC-9.13.0-001: same defensive-tuple pattern as _OPERATIONAL_ERRORS
# above, for _open_migration_connection's key-mismatch probe. sqlcipher3.dbapi2's
# DatabaseError is NOT a subclass of stdlib sqlite3.DatabaseError (verified: two
# distinct DB-API 2.0 exception hierarchies), so both must be caught explicitly.
_DATABASE_ERRORS: tuple[type[Exception], ...] = (sqlite3.DatabaseError,)
try:
    import sqlcipher3 as _sqlcipher3
    _OPERATIONAL_ERRORS = (sqlite3.OperationalError, _sqlcipher3.dbapi2.OperationalError)
    _DATABASE_ERRORS = (sqlite3.DatabaseError, _sqlcipher3.dbapi2.DatabaseError)
except Exception:
    pass


# SEC-CORTEX-ACCESS-008 (v9.7.1): Anti-destruction guard exceptions.

class SharedBrainError(Exception):
    """Raised when a full-wipe destructive op is attempted on a shared brain
    (cortex_installs has > 1 live member) without the required acknowledgment flags.

    The error message enumerates the peer install_ids and their last_seen timestamps
    so the operator can make an informed decision before re-issuing with
    --shared-ok (scope-self only) or --all-installs-acknowledged (full wipe).
    """


class ForeignInstallError(Exception):
    """Raised when the invoking install_id is absent from cortex_installs (non-empty
    ledger) and --force-foreign was not passed.

    Protects against an unrelated install accidentally wiping a shared brain that
    it has never written to (the generic ``<project>-shared`` root-cause scenario).
    """

# PLAN-DESIGN-001 Phase 1 (v9.4.0): the highest Cortex storage schema this engine
# understands. PRAGMA user_version is the single canonical authority; metadata.schema_version
# is only a diagnostic mirror.
#   v1 = legacy chunk-addressed storage (v9.3.x)
#   v2 = content-addressed storage (v9.4.0+)
#   v3 = graph layer (v9.6.0+) — cortex_entities, cortex_edges, cortex_query_cache, cortex_bm25
#   v4 = storage elasticity (v9.7.0+) — last_recalled_at column on content_refs (LRU opt-in)
#   v5 = research persistence (v9.13.0+, T2.6 Cortex UI train, D1 ruling) —
#        research_investigations, research_annotations, research_comparisons,
#        research_study_artifacts. Purely additive: no v2/v3/v4 table, column, or
#        row is altered. Cortex-domain application data lives in brain.db, not
#        control.db, per D1 (control.db's own header forbids scope beyond
#        identity/preferences/telemetry).
#   v6 = persisted evidence references (v9.13.0+, T3.34 Cortex UI train,
#        `IMPL-003` HIGH remediation, `AMD1-P1-1` binding: THIS table lives in
#        brain.db, NOT control.db, same D1 reasoning as v5) —
#        research_evidence_refs. A named, provenance-carrying, investigation-
#        scoped EvidenceSnapshot row (source_path/line_start/line_end/trust/
#        excerpt), the persisted form of the "pinned evidence" tray the
#        Toji 2026-08-19 delta-audit found was session-only
#        (`InvestigationWorkspace.tsx`'s own advisory: "lost on reload").
#        Mirrors `research_comparisons.subjects_json`'s own evidence-snapshot
#        shape field-for-field rather than inventing a divergent one — see
#        `_create_v6_schema`'s own docstring. Purely additive: no v2-v5 table,
#        column, or row is altered.
#   v7 = theme package content (v9.13.0+, dzp-train P3 wave P3-I dispatch
#        group I-B, task T3.27a, D1-consistent per Todo's persistence design
#        §1: theme package CONTENT is Cortex-domain application data, same
#        reasoning as v5/v6 above) — theme_packages, theme_package_token_
#        values, theme_package_assets, + trg_theme_packages_immutable.
#        Content-addressed by package_content_hash (sha256 over the typed
#        token map + asset-name list); theme_installations' IDENTITY/
#        provenance/activation-state row stays in control.db (Megumi
#        §10.7-required closed-vocabulary token shape — see
#        cortex.theme_content's own module docstring). Purely additive: no
#        v2-v6 table, column, or row is altered.
#   v8 = Forget-record tombstones (v9.13.0+, train row AMD14-2, USER rulings
#        D122/D123/D124, Todo's design record
#        .protocol-state/pending-appends/2026-09-09-todo-AMD14-2-design.md
#        §2) — forgotten_sources(source_path PK, forgotten_at, reason). A
#        row's PRESENCE means the ingest.py discovery walk must skip that
#        source_path unconditionally, until the row is explicitly removed
#        via un_forget_source() (D124: "a forgotten source stays forgotten
#        across re-index until explicitly un-forgotten"). Purely additive:
#        no v2-v7 table, column, or row is altered.
# Bumping this constant is how a future engine declares it can read the new schema.
# WI-1 (PLAN-CORTEX-GRAPH-001 Phase 1a): bumped from 2 → 3 for v9.6.0 graph layer.
# WI-S3 (Stage 3 Phase 1, v9.7.0): bumped from 3 → 4 for storage elasticity (last_recalled_at).
# T2.6 (v9.13.0 Cortex UI train): bumped from 4 → 5 for research persistence tables.
# T3.34 (v9.13.0 Cortex UI train, IMPL-003 remediation): bumped from 5 → 6 for
# persisted evidence references.
# T3.27a (v9.13.0 Cortex UI train, P3-I dispatch group I-B): bumped from 6 → 7
# for theme package content tables.
# AMD14-2 (v9.13.0 Cortex UI train): bumped from 7 → 8 for the Forget-record
# tombstone table.
SUPPORTED_SCHEMA = 8


@dataclass
class Chunk:
    id: str
    source_path: str
    source_type: str
    line_start: int
    line_end: int
    content_hash: str
    recorded_date: str
    text: str
    trust: str
    suspect: bool = False
    mem_type: str | None = None
    agent: str | None = None
    refs: list[str] | None = None


def _make_ref_id(storage_key: str, line_start: int, content_hash: str) -> str:
    """PLAN-DESIGN-001 §3 (OQ5 RESOLVED): deterministic ref_id.

    ref_id = sha256(f"{storage_key}:{line_start}:{content_hash}")[:16]

    Deterministic identity is REQUIRED (not a preference): autoincrement breaks
    idempotent re-migration (duplicate refs on re-run), violates the
    UNIQUE(storage_key, line_start) constraint, and makes rollback→re-run cycles
    non-reproducible for parity.
    """
    return hashlib.sha256(
        f"{storage_key}:{line_start}:{content_hash}".encode()
    ).hexdigest()[:16]


# ---------------------------------------------------------------------------
# ISS-BACKUPFRESHRACE-9.13.0-001 T1 (v9.13.0, A18-3): content_generation
# freshness counter -- module-level read helper, shared by Store.backup_db()
# (manifest-stamping read) and cortex_ui.service.api.backup.is_backup_current()
# (live-side comparison read), so both sides of the freshness comparison are
# read the exact same way.
# ---------------------------------------------------------------------------


def read_content_generation(db_path: "str | Path", encryption_key: "bytes | None" = None) -> "int | None":
    """Read `metadata.content_generation` from `db_path` via a LIGHTWEIGHT,
    schema-agnostic connection -- deliberately NOT a full `Store`.

    A full `Store(...).init_schema()` would run `_assert_schema_compatible()`,
    which can raise `SchemaMismatchError`/`SchemaTooNewError` on a DB this
    read has no business validating (confirmed against
    tests/brain/test_backup_manifest.py's own ad hoc fixture, whose
    `PRAGMA user_version` and `metadata.schema_version` deliberately disagree
    -- exactly the shape `_assert_schema_compatible` is built to reject). This
    function only ever issues one `SELECT` against a table that may or may
    not exist; it never mutates, never opens a write transaction, and never
    loads the `sqlite_vec`/`vec0` extension (irrelevant to a metadata read).

    Returns `None` on ANY failure -- missing file, missing `metadata` table,
    missing/wrong/unavailable encryption key, a locked DB, a corrupt (non-
    integer) value -- NEVER raises. Callers with a fail-closed contract
    (`is_backup_current`) must already treat `None` as "not current";
    `Store.backup_db()` treats it as "unknown", matching the additive
    manifest-field default (`RecoveryManifest.content_generation == ""`).

    `None` is ALSO returned (by design, not merely as a side effect of "the
    row is absent") when the counter has simply never been bumped yet -- a
    live DB that predates this feature and a live DB running this code that
    has never had a genuine content mutation are the SAME observable state,
    and both correctly resolve to "not current" until the first bump. See
    `Store._bump_content_generation`'s docstring for why the counter is never
    auto-seeded at schema-creation time.
    """
    path = Path(db_path)
    if not path.exists():
        return None
    try:
        if encryption_key is not None:
            if not isinstance(encryption_key, (bytes, bytearray)) or len(encryption_key) != 32:
                return None
            import sqlcipher3
            conn = sqlcipher3.connect(str(path), timeout=10.0)
            try:
                conn.execute("PRAGMA key = \"x'%s'\"" % encryption_key.hex())
                conn.execute("PRAGMA cipher_compatibility = 4")
                conn.execute("PRAGMA busy_timeout = 10000")
                row = conn.execute(
                    "SELECT value FROM metadata WHERE key = 'content_generation'"
                ).fetchone()
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(str(path), timeout=10.0)
            try:
                conn.execute("PRAGMA busy_timeout = 10000")
                row = conn.execute(
                    "SELECT value FROM metadata WHERE key = 'content_generation'"
                ).fetchone()
            finally:
                conn.close()
    except Exception:
        return None
    if row is None:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-004): the SNAPSHOT backup. `shutil.copy2`
# of a live database tears under a concurrent writer (spike T1/T2: 30 of 30 torn
# at 20 Hz on plaintext and encrypted stores) and `PRAGMA integrity_check` cannot
# see the tear (T5: 0 problems on 10 of 10). The SQLite online backup API takes one
# transactionally consistent snapshot (spike A: 0 torn of 60), and the content
# generation is then read from the FINISHED DESTINATION, so the manifest's
# generation is the snapshot's own. Single step only: the stepped form livelocks
# against a 5 Hz writer (spike A9/A10), so no restart bound exists to configure.
# ---------------------------------------------------------------------------

_SQLITE_MAGIC = b"SQLite format 3\x00"
SNAPSHOT_METHOD = "snapshot"
# Maki 102a1 ruling: warn above max(8 s, 1.25 x the candidate-tree idle figure) capped
# at 9 s. The idle figure is measured by Gojo on the candidate tree; until then 8 s.
BACKUP_WARN_SECONDS = 8.0
# Maki finding 8 (AMD10-102a1 round 1): a backup needs room for a full second copy of the live file. Same
# rule the restore preflight uses (`cortex.recover.stage_restore`): 1.1 x the live size plus 256 MB. A
# refusal leaves no partial file behind and is reported by the caller as a failed backup.
BACKUP_SPACE_FACTOR = 1.1
# Maki findings 5 and 14 (round 1): the phase walls of the LAST snapshot backup made by this process
# (`snapshot_step_s` is the span the source's shared lock is held; `fsync_s` and `reopen_s` follow it), for the
# candidate-tree measurement harness and for a log line that names the step separately from the whole call.
LAST_BACKUP_PHASES: "dict[str, float]" = {}


def backup_space_shortfall(db_path, backups_dir) -> "tuple[int, int] | None":
    """(free_bytes, needed_bytes) when the volume holding `backups_dir` cannot take a full second copy of the
    live file (1.1 x its size plus 256 MB), else None (enough room, or the question cannot be asked). One rule,
    used by `Store.backup_db` and by the UI route that must tell the owner WHY a backup was refused."""
    import shutil as _sh

    try:
        needed = int(Path(db_path).stat().st_size * BACKUP_SPACE_FACTOR) + BACKUP_SPACE_HEADROOM_BYTES
        free = _sh.disk_usage(str(backups_dir)).free
    except OSError:
        return None
    return (free, needed) if free < needed else None
BACKUP_SPACE_HEADROOM_BYTES = 256 * 1024 * 1024
# Maki 2(e): the destination uses relaxed sync/journal settings during the snapshot with
# ONE explicit fsync of the finished file. A module flag so the candidate-tree
# measurement can A/B it against the default.
SNAPSHOT_RELAXED_DESTINATION = True


class SnapshotUnavailable(Exception):
    """The source cannot be snapshotted (not a readable database, or an encrypted
    file with no key to open it with). `backup_db` then falls back to the legacy
    copy and records NO snapshot method, so the backup is never reported current."""


class SnapshotVerificationError(RuntimeError):
    """The finished snapshot destination failed the mandatory reopen-and-read, or
    the source could not be opened with the supplied key. NEVER placed."""


def _is_operational_error(exc: BaseException) -> bool:
    """True for a locked/busy style error from sqlite3 or sqlcipher3 (retryable,
    never a reason to fall back to a torn-prone byte copy)."""
    return any(c.__name__ == "OperationalError" for c in type(exc).__mro__)


def _backup_clock() -> float:
    """Wall clock for the backup duration log (a seam so a test can fake the duration
    without patching the process-wide `time.monotonic`)."""
    import time as _time_mod

    return _time_mod.monotonic()


def _snapshot_destination_page_size(source_page_size: int) -> int:
    """The page size the snapshot destination is given: the SOURCE's, always. A
    separate function only so a test can break that rule on purpose and prove the
    mandatory reopen-and-read refuses the unopenable file this produces.

    MEASURED 2026-10-10 (AMD10-102a1): a destination of the wrong page size makes
    `backup()` return without error and write an unopenable file for a SMALL source,
    but for a source of a few hundred pages it crashes the whole process (an access
    violation inside sqlcipher3). So this rule is not only about verification: never
    change the destination page size away from the source's."""
    return source_page_size


def _apply_snapshot_key(conn, key: bytes) -> None:
    conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
    conn.execute("PRAGMA cipher_compatibility = 4")
    conn.execute("PRAGMA busy_timeout = 10000")


def _snapshot_backup_to(
    db: Path,
    tmp_dest: Path,
    encryption_key: "bytes | None",
    data_dir: "str | Path | None" = None,
) -> "tuple[int | None, str | None]":
    """Writes a consistent snapshot of `db` to the private `tmp_dest` and returns
    `(content_generation, restore_epoch)` read from the finished destination (None =
    unknown, which the caller maps to the fail-closed empty string). Raises `SnapshotUnavailable`
    when the source cannot be snapshotted at all (caller falls back to the legacy
    copy), `SnapshotVerificationError` on a wrong key or a destination that does
    not reopen, and lets a locked/busy `OperationalError` propagate (the caller's
    fail-soft handler returns None; an unfinished or failed backup is never placed).

    Steps (Megumi 102a1 delta item 7 / conditions 6a, 10; Maki 2):
      * the destination is pre-created EXCLUSIVELY, owner-only (`os.open` mode 0o600
        on POSIX; the product's ACL helper on Windows, where the mode is a no-op),
      * keyed with the SAME key after `PRAGMA key`, `cipher_compatibility = 4`, and the
        cipher page size READ FROM THE SOURCE, applied before the first backup call
        (a page-size mismatch makes `backup()` return WITHOUT error and write an
        unopenable file: spike a_small2),
      * relaxed destination sync/journal settings, ONE explicit fsync at the end,
      * a MANDATORY reopen-and-read of the destination, with the same key, before
        the caller may place it."""
    with open(db, "rb") as fh:
        header = fh.read(16)
    encrypted = header != _SQLITE_MAGIC
    key = encryption_key
    if encrypted and key is None and data_dir is not None:
        # The CLI reset/restore callers do not thread a key through. Resolve it the
        # way the rest of the product does (never prompting); no key = no snapshot.
        try:
            from . import crypto as _crypto

            key = _crypto.resolve_key(data_dir, allow_prompt=False)
        except Exception:  # noqa: BLE001 - fall back to the legacy copy below
            key = None
    if encrypted:
        if key is None:
            raise SnapshotUnavailable("encrypted source and no key to open it with")
        if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
            raise SnapshotUnavailable("encryption key must be exactly 32 bytes")
        try:
            import sqlcipher3 as _mod
        except Exception as exc:  # noqa: BLE001
            raise SnapshotUnavailable("sqlcipher3 is not installed") from exc
    else:
        _mod = sqlite3

    from . import recovery as _recovery

    _recovery.ensure_owner_only_new_file(tmp_dest)
    _phases: "dict[str, float]" = {}
    src = dst = None
    try:
        src = _mod.connect(str(db), timeout=10.0)
        if encrypted:
            _apply_snapshot_key(src, key)
        try:
            page_size = int(
                src.execute("PRAGMA cipher_page_size" if encrypted else "PRAGMA page_size").fetchone()[0]
            )
            src_objects = int(src.execute("SELECT count(*) FROM sqlite_master").fetchone()[0])
        except Exception as exc:  # noqa: BLE001
            if _is_operational_error(exc):
                raise
            if encrypted and encryption_key is not None:
                raise SnapshotVerificationError(
                    "the source could not be opened with the supplied key; nothing was backed up"
                ) from None
            raise SnapshotUnavailable(f"source is not a readable database ({type(exc).__name__})") from None
        dst = _mod.connect(str(tmp_dest), timeout=10.0)
        if encrypted:
            _apply_snapshot_key(dst, key)
            dst.execute("PRAGMA cipher_page_size = %d" % _snapshot_destination_page_size(page_size))
        else:
            dst.execute("PRAGMA page_size = %d" % _snapshot_destination_page_size(page_size))
        if SNAPSHOT_RELAXED_DESTINATION:
            dst.execute("PRAGMA synchronous = OFF")
            dst.execute("PRAGMA journal_mode = OFF")
        _step_started = _backup_clock()
        src.backup(dst)
        _phases["snapshot_step_s"] = round(_backup_clock() - _step_started, 3)
    finally:
        for conn in (dst, src):
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    _fsync_started = _backup_clock()
    fd = os.open(str(tmp_dest), os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _phases["fsync_s"] = round(_backup_clock() - _fsync_started, 3)

    # MANDATORY reopen-and-read of the finished destination, with the same key.
    _reopen_started = _backup_clock()
    try:
        verify = _mod.connect(str(tmp_dest), timeout=10.0)
        try:
            if encrypted:
                _apply_snapshot_key(verify, key)
            dst_objects = int(verify.execute("SELECT count(*) FROM sqlite_master").fetchone()[0])
        finally:
            verify.close()
    except Exception as exc:  # noqa: BLE001
        raise SnapshotVerificationError(
            f"the finished snapshot does not reopen with the source's key and settings "
            f"({type(exc).__name__}); it was not placed"
        ) from None
    if dst_objects != src_objects:
        raise SnapshotVerificationError(
            f"the finished snapshot has {dst_objects} schema objects against {src_objects} in the source; "
            "it was not placed"
        )
    _phases["reopen_s"] = round(_backup_clock() - _reopen_started, 3)
    LAST_BACKUP_PHASES.clear()
    LAST_BACKUP_PHASES.update(_phases)
    return (
        read_content_generation(tmp_dest, key if encrypted else None),
        read_restore_epoch(tmp_dest, key if encrypted else None),
    )


# ---------------------------------------------------------------------------
# AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-005, Megumi change 11 / condition 4): the
# RESTORE EPOCH. `content_generation` is a counter a restore can REWIND to a value
# an older backup already carries (restore backup A at generation 7, an older backup
# B also at 7, and B would read "current" over a store whose history is A's). A
# random 32-hex epoch is regenerated on every restore and every reset scope, written
# into each backup's manifest, and `is_backup_current` requires epoch AND generation
# equality, so every backup made before the restore (mirror copies and hand-copied
# backups included) mismatches. A live store that has never had an epoch ("") and an
# old manifest ("") still compare equal and fall back to the generation-only rule
# until the first restore or reset. Anything that is not 32 hex characters is
# UNKNOWN and never current.
# ---------------------------------------------------------------------------

import re as _re_epoch

_RESTORE_EPOCH_RE = _re_epoch.compile(r"^[0-9a-f]{32}$")


def is_valid_restore_epoch(value: object) -> bool:
    return isinstance(value, str) and _RESTORE_EPOCH_RE.match(value) is not None


def read_restore_epoch(db_path: "str | Path", encryption_key: "bytes | None" = None) -> "str | None":
    """Reads `metadata.restore_epoch` through the same light, schema-agnostic connection
    as `read_content_generation`. Returns "" when the store has never had an epoch,
    the epoch string otherwise, and None on ANY failure (never raises). The caller
    decides what an invalid value means (`is_valid_restore_epoch`)."""
    path = Path(db_path)
    if not path.exists():
        return None
    try:
        if encryption_key is not None:
            if not isinstance(encryption_key, (bytes, bytearray)) or len(encryption_key) != 32:
                return None
            import sqlcipher3

            conn = sqlcipher3.connect(str(path), timeout=10.0)
            try:
                conn.execute("PRAGMA key = \"x'%s'\"" % encryption_key.hex())
                conn.execute("PRAGMA cipher_compatibility = 4")
                conn.execute("PRAGMA busy_timeout = 10000")
                row = conn.execute("SELECT value FROM metadata WHERE key = 'restore_epoch'").fetchone()
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(str(path), timeout=10.0)
            try:
                conn.execute("PRAGMA busy_timeout = 10000")
                row = conn.execute("SELECT value FROM metadata WHERE key = 'restore_epoch'").fetchone()
            finally:
                conn.close()
    except Exception:  # noqa: BLE001
        return None
    return "" if row is None else str(row[0])


_STALE_PARTIAL_TEMP_FILE_AGE_SECONDS = 3600  # 1 hour


def _sweep_stale_partial_temp_files(backups_dir: Path) -> None:
    """SEC-BACKUPFRESHRACE2-9.13.0-P3-001 (v9.13.0, A18-5-R): best-effort
    cleanup of a `brain-*.partial` temp file left behind by a HARD crash
    (process killed mid-copy, before `Store.backup_db()`'s own except/
    success handler could run to clean up after itself). Never touches a
    `.partial` file younger than `_STALE_PARTIAL_TEMP_FILE_AGE_SECONDS` --
    an ordinary `shutil.copy2` of a Cortex brain.db never takes anywhere
    close to that long, so this sweep can never race a genuinely in-flight
    concurrent caller's own temp file. Fail-soft throughout: any error here
    must never abort the caller's own backup attempt.

    This sweep exists ONLY to reclaim disk space from an abandoned attempt
    -- it is not what protects any trust decision. That protection is
    structural: `*.partial` never matches ANY consumer's `brain-*.db` glob
    (this function's own caller's retention pruning, `is_backup_current()`,
    `list_backups()`, `_resolve_backup_candidate()`'s own suffix check), so
    a leftover `.partial` file is already invisible to every "latest
    backup" / "valid candidate" decision in this codebase even if this
    sweep never ran at all.
    """
    try:
        import time as _time

        now = _time.time()
        for stray in backups_dir.glob("brain-*.partial"):
            try:
                if now - stray.stat().st_mtime > _STALE_PARTIAL_TEMP_FILE_AGE_SECONDS:
                    stray.unlink()
            except OSError as stray_exc:
                # SEC-BACKUPSWEEPQUIET-9.13.0-P3-001 (v9.13.0, A18-5-R2): a
                # per-file failure here (e.g. an AV scanner or sync client
                # transiently locking the stray) is non-fatal by design --
                # this sweep is best-effort disk reclamation only, never a
                # trust decision (see this function's own docstring) -- but
                # a PERSISTENT failure must not be permanently invisible to
                # an operator, matching this file's own established
                # convention for a swallowed, non-fatal error
                # (`_stamp_install_soft()`, `backup_db`'s own prune handler).
                _log.warning(
                    "SEC-BACKUPSWEEPQUIET-9.13.0-P3-001: could not reclaim "
                    "stale partial backup temp file %s — %s",
                    stray,
                    stray_exc,
                )
                continue
    except OSError as sweep_exc:
        # Same rationale as above, for a failure in the sweep itself (e.g.
        # `backups_dir.glob()` failing) rather than a single stray file.
        _log.warning(
            "SEC-BACKUPSWEEPQUIET-9.13.0-P3-001: stale partial-file sweep "
            "failed for %s — %s",
            backups_dir,
            sweep_exc,
        )


def _reserve_and_place_backup(tmp_path: Path, base_dest: Path, max_attempts: int = 1000) -> Path:
    """SEC-BACKUPFRESHRACE2-9.13.0-P3-001 (v9.13.0, A18-5-R): atomically
    claims a not-yet-existing final path for `tmp_path`'s already-copied
    content and moves it into place -- this call NEVER overwrites a file it
    did not itself just reserve.

    `base_dest`'s name has 1-second timestamp granularity (see
    `Store.backup_db`'s own docstring). Two concurrent calls landing in the
    same wall-clock second previously collided silently (`shutil.copy2`
    writing directly onto the shared `dest`, one caller's good backup
    clobbered by the other's copy) -- `tests/cortex_ui/test_api_forget.py`
    already carries a disclosed `time.sleep(1.1)` workaround for exactly
    this window. On a collision, a numeric disambiguator (`_1`, `_2`, ...)
    is appended immediately before the `.db` suffix -- chosen specifically
    because `_` (0x5F) sorts AFTER `.` (0x2E), so a disambiguated name
    always sorts immediately after its un-suffixed sibling in the SAME
    lexicographic order `Store.backup_db`'s own retention pruning already
    relies on (`sorted(backups_dir.glob(...))`). A disambiguated name is
    still a well-formed `brain-<...>.db` candidate for every downstream
    consumer (`_resolve_backup_candidate`'s prefix/suffix/separator checks,
    the identical `brain-*.db` glob used everywhere else).

    Reservation technique (portable -- no hardlink or filesystem-specific
    behavior required): `os.O_CREAT | os.O_EXCL` atomically claims an EMPTY
    file at the candidate path. This fails with `FileExistsError` if ANY
    other process already holds that exact name, on both POSIX and Windows
    (CPython maps this combination to Windows' `CREATE_NEW` disposition).
    Once reserved, `os.replace()` overwrites ONLY the empty placeholder this
    call just created -- no other process can have claimed the identical
    name in between, since `O_EXCL` already made that atomically
    impossible.

    SEC-BACKUPFRESHRACE3-9.13.0-P2-001 (v9.13.0, A18-5-R2): if `os.replace()`
    itself fails AFTER the `O_EXCL` claim already succeeded (a hard crash
    between the claim and the replace, or a transient Windows sharing
    violation from an AV scanner / a synced-file lock momentarily holding
    the just-created placeholder), the empty placeholder this call just
    reserved would otherwise be orphaned: no other consumer in this codebase
    can reclaim it (it is not a `.partial` file, so `_sweep_stale_partial_
    temp_files()` never sees it; `backup_db`'s own caller-side cleanup only
    knows about `tmp_path`, never a candidate name this function reserved
    internally). On a replace failure, this function now best-effort
    unlinks ONLY `candidate` -- the exact name THIS call itself just
    claimed, never a name it did not create -- then re-raises the ORIGINAL
    `os.replace()` exception so `backup_db`'s own except handler still runs
    and cleans up `tmp_path`, preserving the existing fail-closed contract.
    A failure to unlink the placeholder is logged, never silently
    swallowed, and can never mask the original exception (it is caught in
    its own nested try/except before the original is re-raised).
    """
    candidate = base_dest
    attempt = 0
    while True:
        try:
            fd = os.open(str(candidate), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            attempt += 1
            if attempt > max_attempts:
                raise
            candidate = base_dest.with_name(f"{base_dest.stem}_{attempt}{base_dest.suffix}")
            continue
        else:
            os.close(fd)
            break
    try:
        os.replace(str(tmp_path), str(candidate))
    except Exception as replace_exc:
        try:
            os.unlink(str(candidate))
        except OSError as unlink_exc:
            _log.warning(
                "SEC-BACKUPFRESHRACE3-9.13.0-P2-001: failed to unlink "
                "orphaned backup placeholder %s after os.replace failure: %s",
                candidate,
                unlink_exc,
            )
        raise replace_exc
    return candidate


class _ClosingConnection(sqlite3.Connection):
    """`sqlite3.Connection` whose context manager also CLOSES the connection (ISS-STORECONNCLOSE-9.13.0-001).

    The stdlib context manager only commits (or rolls back) and leaves the connection open. On CPython 3.12 an
    unclosed connection sits in a reference cycle (its statement cache wraps it), so every
    `with store.connect() as conn:` left a handle on `brain.db` that Windows kept open (WinError 32 on a rename or
    delete) until the cyclic collector happened to run; that is why reset and restore needed `gc.collect()`.
    Passing this class as `factory=` in `Store.connect()` fixes all of the roughly eighty `with` sites at once:
    `__exit__` finishes the commit-or-rollback exactly as before and then closes, in a `finally`, so a failing
    commit still closes and the exception still propagates. The encrypted path has its own subclass of the
    sqlcipher3 connection (`crypto._closing_sqlcipher_connection_class`) with the same `__exit__`.

    A `with` over a connection that the caller keeps using AFTER the block would now hit a closed database;
    `tests/brain/test_store_connection_close.py` has an AST guard that fails on such a use, and on a new raw
    connect path. A connection that is not entered with `with` is unaffected and is still closed explicitly."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class SchemaPeek(NamedTuple):
    version: int
    #: Whether a verified restore would accept the schema markers of a copy of this database.
    restorable: bool


class Store:
    def __init__(
        self,
        db_path: str | Path,
        *,
        dim: int = 384,
        vector_backend: str = "sqlite_vec",
        install_id: str | None = None,
        lru_eviction_enabled: bool = False,
        include_protected: list[str] | None = None,
        encryption_key: bytes | None = None,
    ):
        # SEC-CORTEX-009 (v9.3.4): dim is interpolated into DDL; reject anything that
        # is not a plain positive integer (bool is a subclass of int, so it must be
        # explicitly excluded to avoid CREATE VIRTUAL TABLE ... float[True]).
        if not isinstance(dim, int) or isinstance(dim, bool) or dim <= 0:
            raise ValueError(f"Store dim must be a positive integer, got {dim!r}")
        self.db_path = Path(db_path)
        self.dim = dim
        self.vector_backend = vector_backend
        # PLAN-DESIGN-001 §0 (Phase 3, v9.4.0): install-membership ledger.
        # When set, init_schema() stamps a row in cortex_installs so the migration
        # script can check whether all sharing engines are v9.3.4+.
        # When None (the default, and in most unit tests), ledger stamping is skipped
        # and no existing tests are affected.
        self._install_id: str | None = install_id
        self._schema_initialized: bool = False  # PERF (v9.3.4): memoize schema guard
        self._active_schema: int = 0  # set after init_schema(); drives method dispatch
        # WI-S3-4 (v9.7.0): LRU recall-hit tracking flag.
        # When True, search() and hybrid_search() update last_recalled_at on every hit.
        # DEFAULT: False — S3-RISK-004 (privacy): last_recalled_at is a new data-collection
        # surface. Opt-in only. Requires _active_schema >= 4 to have the column.
        self._lru_eviction_enabled: bool = bool(lru_eviction_enabled)
        # WI-S3-3 (v9.7.0): set of protected source paths for the eviction NEVER-evict guard.
        # Paths here (repo-relative) are never evicted regardless of trust/source_type.
        self._include_protected: set[str] = set(include_protected or [])
        # PLAN-CORTEX-ENC-001 (v9.8.0, Task 7): optional 32-byte AES-256 key.
        # When set, connect() routes through open_encrypted_connection (SQLCipher).
        # When None (default), the existing plaintext sqlite3 path is byte-for-byte unchanged.
        # SEC-CORTEX-ENC-004 (v9.8.0): validate key length up front — reject non-32-byte keys
        # before any DB operation so callers get a clear error rather than a SQLCipher page-1
        # HMAC failure or silent weak-key acceptance.
        if encryption_key is not None:
            from .errors import CortexKeyUnavailableError
            if not isinstance(encryption_key, (bytes, bytearray)) or len(encryption_key) != 32:
                raise CortexKeyUnavailableError("encryption key must be exactly 32 bytes")
        self._encryption_key: bytes | None = encryption_key
        # SEC-001 (CWE-732, Toji audit 2026-08-03, v9.12.0 Wave B2): owner-only
        # directory creation for the brain.db PARENT directory, replacing the
        # prior bare mkdir(parents=True, exist_ok=True). On POSIX, a 0700
        # directory already blocks other local accounts from reaching brain.db
        # at all (opening any file requires search/execute permission on every
        # ancestor directory), which is the practical read vector the audit
        # describes. Deliberately does NOT also pre-create brain.db itself via
        # recovery.ensure_owner_only_new_file(): Store(db_path) today never
        # touches db_path (see _probe_fts5's own docstring -- it uses an
        # in-memory DB specifically so __init__ never touches db_path), and
        # two existing, tested invariants rely on that absence:
        # _check_shared_brain_access's SEC-ACCESS-008 fail-open branch (whose
        # own docstring names "DB does not exist (pre-creation state)" as a
        # fail-OPEN case) and cortex/orphans.py's _is_stub_db/_has_foreign_ledger
        # orphan-GC classifiers (INV-4/INV-7), which both treat "no brain.db"
        # as an unambiguous immediate-stub signal. File-level hardening that
        # preserves both invariants (e.g. applied inside connect() at the
        # point brain.db is ACTUALLY first created, not here) is deferred to
        # v9.12.0 Wave B4, not invented here.
        # ISS-INSTALLLOCKLATE-9.13.0-001: creates the directory only while its install root still exists (a
        # purge that landed after paths.data_dir() returned must not be undone by recreating the root bare,
        # unmarked and so un-purgeable); owner-only creation is unchanged. See paths.ensure_install_child_dir.
        from . import paths as _paths
        _paths.ensure_install_child_dir(self.db_path.parent)
        # WI-6/WI-9 (PLAN-CORTEX-GRAPH-001 Phase 1a): single probe at __init__ time.
        # FTS5 is standard from SQLite 3.9+ but can be compiled out on some Linux distros.
        # If absent, BM25 component is gracefully disabled — all upsert/search still works
        # (the BM25 block in _upsert_v2 is gated on both _active_schema>=3 AND this flag).
        self._bm25_available: bool = self._probe_fts5()

    def connect(self) -> sqlite3.Connection:
        # PLAN-CORTEX-ENC-001 (v9.8.0, Task 7): route through encrypted factory when keyed.
        # Lazy import keeps sqlcipher3 optional — not required unless encryption is enabled.
        if self._encryption_key is not None:
            from .crypto import open_encrypted_connection
            return open_encrypted_connection(self.db_path, self._encryption_key)
        # SEC-001 (PLAN-DESIGN-001 §4/§6): set busy_timeout before any lock acquisition
        # so write transactions do not silently fail-fast on contention.
        # ISS-STORECONNCLOSE-9.13.0-001: `factory=_ClosingConnection` makes `with store.connect() as conn:` close the
        # connection at the end of the block (see that class).
        conn = sqlite3.connect(self.db_path, timeout=10.0, factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        # busy_timeout via PRAGMA (belt-and-suspenders: timeout= covers connect; PRAGMA
        # covers any WAL mode set by a concurrent engine).
        conn.execute("PRAGMA busy_timeout = 10000")
        if self.vector_backend == "sqlite_vec":
            self._load_sqlite_vec(conn)
        return conn

    def _load_sqlite_vec(self, conn: sqlite3.Connection) -> None:
        try:
            import sqlite_vec
        except Exception as exc:  # pragma: no cover - optional package
            raise DependencyError("sqlite-vec is not installed; install requirements-brain.txt or use STUB model for tests") from exc
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)

    def _probe_fts5(self) -> bool:
        """WI-6/WI-9: Single FTS5 availability probe at Store.__init__ time.

        Result cached in self._bm25_available. Uses an in-memory DB so the probe
        never touches self.db_path (safe to call before schema init). FTS5 is
        compiled into SQLite on most platforms but can be absent on hardened Linux
        builds. When absent, BM25 is gracefully disabled — hybrid retrieval runs
        without the lexical component; no hard failure.
        """
        probe_conn = None
        try:
            probe_conn = sqlite3.connect(":memory:")
            probe_conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)")
            probe_conn.execute("DROP TABLE IF EXISTS _fts5_probe")
            return True
        except Exception:
            return False
        finally:
            if probe_conn is not None:
                probe_conn.close()

    @staticmethod
    def _read_meta_schema_version(conn: sqlite3.Connection) -> int | None:
        """Return metadata.schema_version, or None if the table/key is absent
        (fresh DB, or a pre-v9.3.4 DB that never wrote the mirror)."""
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'metadata'"
        ).fetchone()
        if has_meta is None:
            return None
        row = conn.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()
        if row is None:
            return None
        try:
            return int(row[0])
        except (TypeError, ValueError) as exc:
            # SEC-CORTEX-008 (v9.3.4): cap the echoed value so a crafted metadata
            # row cannot produce unbounded / log-injecting error output.
            raise SchemaMismatchError(
                f"metadata.schema_version is not an integer: {str(row[0])[:64]!r}"
            ) from exc

    def _assert_schema_compatible(self, conn: sqlite3.Connection) -> int:
        """Preflight guard (v9.3.4+). Fail closed on a too-new or inconsistent DB
        BEFORE any table creation or write. Returns the current user_version.

        This is the single chokepoint: every public instance method AND every
        module-level function that receives a Store calls init_schema() first,
        so the guard fires before any DB op.
        """
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current > SUPPORTED_SCHEMA:
            # UX (Nobara P1-A, v9.3.4): actionable shared-install upgrade guidance.
            raise SchemaTooNewError(
                f"Cortex DB schema v{current} is newer than this engine supports "
                f"(v{SUPPORTED_SCHEMA}).\n\n"
                f"  The shared brain was upgraded by a newer DZP install; this install\n"
                f"  cannot read or write it until you upgrade.\n\n"
                f"  To fix:\n"
                f"    1. Upgrade THIS install to the DZP version that wrote schema "
                f"v{current} (v9.4.0+).\n"
                f"    2. Run `brain status` to confirm access is restored.\n"
                f"    3. Re-run your command.\n\n"
                f"  Cortex recall is unavailable on this install until then, but your\n"
                f"  workflow continues (Cortex is fail-soft).\n\n"
                f"  DB location : {self.db_path}\n"
                f"  This engine : schema v{SUPPORTED_SCHEMA}  |  DB requires: schema v{current}"
            )
        mirror = self._read_meta_schema_version(conn)
        if mirror is not None and mirror != current:
            # UX (Nobara P1-B, v9.3.4): a partially-migrated DB is recoverable — show exits.
            raise SchemaMismatchError(
                f"Cortex DB schema markers disagree (partially migrated or interrupted).\n\n"
                f"  PRAGMA user_version     : {current}\n"
                f"  metadata.schema_version : {mirror}\n\n"
                f"  The database is in an inconsistent state; refusing to operate (fail-closed).\n\n"
                f"  To recover:\n"
                f"    - Full reset (destroys the local index; re-run `brain index` after):\n"
                f"        brain reset --yes\n"
                f"    - (v9.4.0+) roll back the migration:\n"
                f"        python .protocol-state/migrate_cortex_storage_9_4.py --rollback\n\n"
                f"  DB location: {self.db_path}"
            )
        return current

    def _stamp_install_soft(self) -> None:
        """SEC-ACCESS-008-NEW-001 (v9.7.1): Attempt ledger stamp in a separate transaction.

        Called AFTER the main DDL transaction commits in init_schema(). Because this
        runs in its own transaction, a sqlite3.OperationalError (database is locked /
        busy) is caught and logged as a WARNING — stamping is best-effort.

        This keeps brain status and brain query (which now call init_schema()) safe
        under concurrent writers: the DDL portion always succeeds (fresh schema is
        already present); only the stamp may be skipped on contention. The stamp is
        idempotent so the next invocation will succeed.

        NON-NEGOTIABLE: only OperationalError (locked/busy) is swallowed. All other
        exceptions (IntegrityError, ProgrammingError, corruption) propagate normally.
        """
        if self._install_id is None:
            return
        # AMD10-102a1 (Megumi condition 8): the first-use install stamp needs the
        # exclusive lock at commit and would wait out the busy timeout behind a
        # snapshot's shared lock. It is idempotent and retried on the next
        # invocation, so skip (and count) it during an in-process COPY/REPLACE hold.
        from . import advisory as _advisory

        if _advisory.suspended():
            _advisory.note_skip("install_stamp")
            return
        try:
            with self.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._stamp_install(conn)
                    conn.execute("COMMIT")
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    raise
        except sqlite3.OperationalError as exc:
            # Locked/busy: stamp is best-effort. Log and continue.
            _log.warning(
                "SEC-ACCESS-008-NEW-001: ledger stamp skipped (DB locked/busy) — "
                "%s. Stamp will be retried on the next invocation (idempotent).", exc
            )

    def peek_schema(self) -> "SchemaPeek | None":
        """The database's schema version, or None when there is no database yet. Unlike `init_schema()` it opens the
        file read-only and never creates, repairs or stamps the database (SQLite may still make its own -wal and -shm
        files beside one that uses them). Raises the same errors for a store this engine cannot use."""
        path = Path(self.db_path)
        if not path.is_file():
            if path.exists():
                raise sqlite3.OperationalError("unable to open database file: it is not a regular file")
            return None
        if self._encryption_key is not None:
            from .crypto import open_encrypted_connection
            conn = open_encrypted_connection(path, self._encryption_key, read_only=True)
        else:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        try:
            conn.execute("BEGIN")  # both markers are read from one moment
            version = self._assert_schema_compatible(conn)
            if version == 0 and conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None:
                return None  # an empty file, which init_schema() would treat as new
            if self._read_meta_schema_version(conn) is None:
                return SchemaPeek(version, False)
            mirror = str(conn.execute("SELECT value FROM metadata WHERE key = 'schema_version'").fetchone()[0])
            return SchemaPeek(version, version > 0 and mirror.isascii() and mirror.isdigit())
        finally:
            conn.close()

    def init_schema(self) -> None:
        # PERF (v9.3.4): memoize. The guard still fires on first call because
        # _schema_initialized starts False. Subsequent calls return immediately,
        # avoiding a connect + PRAGMA + sqlite_master round-trip per public op.
        # CRITICAL: the fail-closed schema guard (SchemaTooNewError) is preserved
        # on the first call because we only set the flag AFTER a successful pass.
        if self._schema_initialized:
            return
        with self.connect() as conn:
            current = self._assert_schema_compatible(conn)
            # --- Dispatch on current schema version ---
            if current == 0:
                # Fresh DB: WI-2 (PLAN-CORTEX-GRAPH-001 Phase 1a): initialize directly as v3.
                # WI-S3 (Stage 3, v9.7.0): when SUPPORTED_SCHEMA >= 4 also add v4 schema.
                # v3 = v2 tables + graph tables (cortex_entities, cortex_edges,
                #      cortex_query_cache, cortex_bm25).
                # v4 = v3 + last_recalled_at column on content_refs (LRU opt-in, S3-RISK-004)
                # SEC-001 (PLAN-DESIGN-001 §4/§6): wrap DDL in BEGIN IMMEDIATE so no
                # concurrent writer can see a partially-created schema.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                # Only add v3 graph tables when the engine actually supports v3.
                # When SUPPORTED_SCHEMA is patched to 2 for test isolation, a fresh
                # DB should not receive v3 tables — the schema gate in run_extraction_for_chunk
                # (and all other v3 callers) relies on the table's absence to confirm v2.
                if SUPPORTED_SCHEMA >= 3:
                    self._create_v3_schema(conn)
                if SUPPORTED_SCHEMA >= 4:
                    self._create_v4_schema(conn)
                if SUPPORTED_SCHEMA >= 5:
                    self._create_v5_schema(conn)
                if SUPPORTED_SCHEMA >= 6:
                    self._create_v6_schema(conn)
                if SUPPORTED_SCHEMA >= 7:
                    self._create_v7_schema(conn)
                if SUPPORTED_SCHEMA >= 8:
                    self._create_v8_schema(conn)
                # PLAN-DESIGN-001 §0 (Phase 3): create ledger.
                self._create_installs_ledger(conn)
                conn.execute(f"PRAGMA user_version = {SUPPORTED_SCHEMA}")
                conn.execute(
                    "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
                    (str(SUPPORTED_SCHEMA),),
                )
                # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-005): a newly CREATED store gets its own random
                # restore epoch, so every reset that deletes the file (all, unrecoverable) leaves any
                # backup of the previous history non-current even when the new store's generation counter
                # later reaches the same integer. Written through the one guarded primitive.
                import secrets as _secrets

                self._set_restore_epoch(conn, _secrets.token_hex(16))
                conn.execute("COMMIT")
                self._active_schema = SUPPORTED_SCHEMA

            elif current == 1:
                # Legacy v1 DB with real data. MUST NOT auto-upgrade to v2 — that is
                # the Phase 3 migration's job. Auto-stamping v1→v2 without migrating
                # data is the corruption vector (PLAN-DESIGN-001 §3, §5 Phase 1 note).
                # Keep v1 tables, keep user_version = 1, keep running on v1 paths.
                # Backfill the mirror if it is absent (pre-v9.3.4 DB).
                # PLAN-DESIGN-001 §0 (Phase 3): also create ledger on the v1-path so
                # the table exists regardless of DB schema.
                mirror = self._read_meta_schema_version(conn)
                conn.execute("BEGIN IMMEDIATE")
                if mirror is None:
                    # SEC-CORTEX-015 (Phase 1 review): wrap the backfill write in
                    # BEGIN IMMEDIATE for consistency with every other write path.
                    conn.execute(
                        "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', '1')"
                    )
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 1

            elif current == 2:
                # v2 DB opened by v3 engine: run v2 path only.
                # Do NOT auto-add v3 tables — migration is explicit (WI-7, Phase 1b).
                # The _assert_schema_compatible guard already confirmed 2 <= SUPPORTED_SCHEMA(=3).
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                # PLAN-DESIGN-001 §0 (Phase 3): ensure ledger exists in v2-path too
                # (idempotent — CREATE TABLE IF NOT EXISTS).
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                # Mirror is already correct (set at v2 init time).
                self._active_schema = 2
                # A v2 DB never has cortex_bm25 — disable BM25 for this store instance.
                # (The probe flag reflects SQLite FTS5 availability, not DB state;
                # we override it here so _upsert_v2 does not try to write to a missing table.)
                self._bm25_available = False

            elif current == 3:
                # WI-2 (PLAN-CORTEX-GRAPH-001 Phase 1a): v3 DB opened by v4 engine.
                # Run in v3 mode — do NOT auto-upgrade to v4. That is the migration
                # script's job (migrate_cortex_elastic_9_7.py --execute). Auto-upgrading
                # without explicit migration would bypass the backup-first / ledger-gate
                # safety checks.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 3

            elif current == 4:
                # WI-S3 (Stage 3, v9.7.0): v4 DB opened by v5 engine.
                # T2.6 (v9.13.0): do NOT auto-upgrade to v5 — same "explicit migration
                # only" posture the v1→v2/v2→v3/v3→v4 upgrades already use (shared-brain
                # safety: bumping user_version silently would break any peer engine still
                # on SUPPORTED_SCHEMA=4). Run in v4 mode; call migrate_v4_to_v5() (below,
                # module-level) to explicitly upgrade this DB.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_v4_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 4

            elif current == 5:
                # T3.34 (v9.13.0): v5 DB opened by v6 engine.
                # Same "explicit migration only" posture as the v4->v5 boundary above
                # (shared-brain safety: bumping user_version silently would break any
                # peer engine still on SUPPORTED_SCHEMA=5). Run in v5 mode; call
                # migrate_v5_to_v6() (below, module-level) to explicitly upgrade this DB.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_v4_schema(conn)
                self._create_v5_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 5

            elif current == 6:
                # T3.27a (v9.13.0): v6 DB opened by v7 engine.
                # T3.27a (v9.13.0): do NOT auto-upgrade to v7 -- same
                # "explicit migration only" posture the v4->v5/v5->v6
                # boundaries above already use (shared-brain safety: bumping
                # user_version silently would break any peer engine still on
                # SUPPORTED_SCHEMA=6). Run in v6 mode; call migrate_v6_to_v7()
                # (below, module-level) to explicitly upgrade this DB.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_v4_schema(conn)
                self._create_v5_schema(conn)
                self._create_v6_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 6

            elif current == 7:
                # AMD14-2 (v9.13.0): v7 DB opened by v8 engine.
                # AMD14-2 (v9.13.0): do NOT auto-upgrade to v8 -- same
                # "explicit migration only" posture the v4->v5/v5->v6/v6->v7
                # boundaries above already use (shared-brain safety: bumping
                # user_version silently would break any peer engine still on
                # SUPPORTED_SCHEMA=7). Run in v7 mode; call migrate_v7_to_v8()
                # (below, module-level) to explicitly upgrade this DB.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_v4_schema(conn)
                self._create_v5_schema(conn)
                self._create_v6_schema(conn)
                self._create_v7_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 7

            elif current == 8:
                # AMD14-2 (v9.13.0): v8 DB opened by v8 engine.
                # Idempotent re-init: ensure v2 + v3 + v4 + v5 + v6 + v7 + v8 tables all present.
                conn.execute("BEGIN IMMEDIATE")
                self._create_v2_schema(conn)
                self._create_v3_schema(conn)
                self._create_v4_schema(conn)
                self._create_v5_schema(conn)
                self._create_v6_schema(conn)
                self._create_v7_schema(conn)
                self._create_v8_schema(conn)
                self._create_installs_ledger(conn)
                conn.execute("COMMIT")
                self._active_schema = 8

            # current > SUPPORTED_SCHEMA is already handled by _assert_schema_compatible
            # (raises SchemaTooNewError before reaching here).

        # Only mark initialized AFTER a successful pass — if _assert_schema_compatible
        # raised (SchemaTooNewError / SchemaMismatchError), we never reach here, so the
        # flag stays False and the guard will re-fire correctly on the next call.
        self._schema_initialized = True

        # SEC-ACCESS-008-NEW-001 (v9.7.1): stamp the ledger in a SEPARATE fail-soft
        # transaction after the main DDL commits. This decouples the read-path
        # (status/query) from the stamp write so a locked DB never crashes a read-op.
        self._stamp_install_soft()

        # RISK-RECOVERY-R1-003 / R1b Task 1 Step 5: record high-water baseline on every
        # successful Store open (fail-soft — never block a normal open).
        try:
            from . import recovery as _recovery
            with self.connect() as _hw_conn:
                _recovery.record_high_water(_hw_conn, self.db_path.parent)
        except Exception:
            pass  # high-water is advisory baseline; never block a normal open

    # -------------------------------------------------------------------------
    # cortex_installs ledger helpers (PLAN-DESIGN-001 §0, Phase 3, v9.4.0)
    # -------------------------------------------------------------------------

    @staticmethod
    def _create_installs_ledger(conn: sqlite3.Connection) -> None:
        """Create cortex_installs table (idempotent).

        PLAN-DESIGN-001 §0: the install-membership ledger is created in BOTH the
        v1-path and v2-path of init_schema so it exists regardless of DB schema.
        For a legacy v1 DB this call creates the ledger table WITHOUT touching any
        v1 data tables.

        Schema:
            install_id       TEXT PK  — stable per-repo/per-group id (12-hex from paths.install_id)
            supported_schema INTEGER  — SUPPORTED_SCHEMA constant at write time
            protocol_version TEXT     — optional DZP version string (may be NULL)
            last_seen        TEXT     — UTC ISO-8601 timestamp, updated on every engine run

        HONEST LIMITATION: this ledger only records engines that HAVE this code
        (v9.4.0+). Pre-v9.3.4 engines never write a row; the v9.3.4 too-new guard
        is the actual mixed-version protection for guard-bearing installs. The ledger
        is best-effort detection of v9.4.0+ peers — useful for migration pre-flight
        but not a complete census of all engines sharing the DB.
        """
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cortex_installs (
              install_id       TEXT PRIMARY KEY,
              supported_schema INTEGER NOT NULL,
              protocol_version TEXT,
              last_seen        TEXT NOT NULL,
              first_seen       TEXT
            )
            """
        )
        # SEC-CORTEX-ACCESS-008 (v9.7.1): self-heal for older DBs created before
        # the first_seen column was added.  ALTER TABLE ... ADD COLUMN is idempotent-
        # safe: we catch the OperationalError that SQLite raises if the column already
        # exists (it does not support IF NOT EXISTS for columns).
        # P3-ENC-1: narrowed from broad Exception to _OPERATIONAL_ERRORS tuple so that
        # programming errors (AttributeError, TypeError, etc.) are never swallowed.
        # The tuple includes both sqlite3.OperationalError and (when installed)
        # sqlcipher3.dbapi2.OperationalError — the two are distinct classes even though
        # sqlcipher3 mirrors the stdlib DB-API 2.0 interface.
        try:
            conn.execute(
                "ALTER TABLE cortex_installs ADD COLUMN first_seen TEXT"
            )
        except _OPERATIONAL_ERRORS as _alter_exc:
            if "duplicate column name" not in str(_alter_exc).lower():
                raise  # re-raise unexpected OperationalErrors
            # column already exists — older DB is now self-healed

    def _stamp_install(self, conn: sqlite3.Connection, *, protocol_version: str | None = None) -> None:
        """Upsert this engine's row into cortex_installs.

        Called inside the init_schema transaction ONLY when self._install_id is set.
        When _install_id is None (most unit tests, callers without a repo root),
        this is a no-op so existing tests are unaffected.
        """
        if self._install_id is None:
            return
        now = datetime.now(timezone.utc).isoformat()
        # SEC-CORTEX-ACCESS-008 (v9.7.1): first_seen is set on initial INSERT and
        # NEVER overwritten on subsequent stamps (it must remain the oldest timestamp
        # to allow owner-by-first_seen derivation).
        conn.execute(
            """
            INSERT INTO cortex_installs(install_id, supported_schema, protocol_version, last_seen, first_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(install_id) DO UPDATE SET
              supported_schema = excluded.supported_schema,
              protocol_version = excluded.protocol_version,
              last_seen        = excluded.last_seen
            """,
            (self._install_id, SUPPORTED_SCHEMA, protocol_version, now, now),
        )

    def installs_ledger(self) -> list[dict]:
        """Return all rows from cortex_installs as a list of dicts.

        Returns an empty list if the ledger table does not exist (e.g., a pre-v9.4.0
        DB that was never stamped). The ledger is best-effort — absence of a row does
        NOT mean an engine is absent (see _create_installs_ledger docstring).
        """
        self.init_schema()
        with self.connect() as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cortex_installs'"
            ).fetchone()
            if has_table is None:
                return []
            rows = conn.execute(
                "SELECT install_id, supported_schema, protocol_version, last_seen, first_seen"
                " FROM cortex_installs"
            ).fetchall()
        return [
            {
                "install_id": str(r[0]),
                "supported_schema": int(r[1]),
                "protocol_version": r[2],
                "last_seen": str(r[3]),
                "first_seen": str(r[4]) if r[4] is not None else None,
            }
            for r in rows
        ]

    # -------------------------------------------------------------------------
    # SEC-CORTEX-ACCESS-009 (v9.7.1): Backup and Integrity Check
    # -------------------------------------------------------------------------

    @staticmethod
    def backup_db(
        db_path: "str | Path",
        data_dir: "str | Path",
        retention_count: int = 3,
        *,
        encryption_key: "bytes | None" = None,
        mirror_dir: "str | Path | None" = None,
        protect: "Iterable[str | Path] | None" = None,
        required_snapshot_schema: int | None = None,
    ) -> "Path | None":
        """Copy brain.db to <data_dir>/backups/brain-<UTC-ISO8601>.db.

        SEC-CORTEX-ACCESS-009 (v9.7.1): pre-op backup before destructive operations
        (full reset, compact with deletions, migration).

        Args:
            db_path:         Path to the live brain.db.
            data_dir:        External Cortex data directory (data_dir from paths.py).
            retention_count: Maximum number of backup files to keep. Older files
                             are pruned after the new backup is written. Default 3.
            encryption_key:  ISS-BACKUPFRESHRACE-9.13.0-001 T1 / SEC-BACKUPENCKEY-
                             9.13.0-001 (v9.13.0, A18-3): the LIVE db's SQLCipher
                             key, if the install is encrypted, threaded through so
                             the new content_generation manifest read (below) can
                             open the live db. This function still never opens a
                             connection for the COPY itself (a plain shutil.copy2,
                             unchanged) -- the key is ONLY used for the manifest
                             stamp. Callers on an encrypted install that omit this
                             (e.g. reset.py's two call sites, out of this row's
                             scope) still get a successful backup; only the
                             manifest's content_generation field degrades to ""
                             (unknown), which is the safe, fail-closed direction.
            mirror_dir:      AMD10-55 batch 2 (G3, ISS-LIVEDATADIRDELETE-9.13.0-001):
                             when given, `cortex.recover.mirror_backup()` is called
                             as a best-effort, fail-soft TRAILING step after this
                             backup + its manifest are written -- a mirror failure
                             NEVER aborts or affects this function's own return
                             value. Optional, default None -- zero behavior change
                             for a caller that omits it. Disclosed scope limit: not
                             every `backup_db()` call site in this codebase passes
                             this yet (see this row's implementation record).

            required_snapshot_schema: When provided, require a verified snapshot and its manifest,
                             recording this schema checked by the caller while holding the write transaction.
                             Other callers retain the legacy byte-copy fallback.

            protect:         AMD10-142 (ISS-REFUSEDRESTOREPRUNE-9.13.0-001): backup files
                             retention pruning must never delete (the file a restore is
                             reading from). A protected file still counts toward
                             `retention_count`, so the OLDEST unprotected files go
                             instead. The backup this call has just written is ALWAYS
                             protected too (SEC-RESTORESELFPRUNE-9.13.0-P2-001: with
                             retention 1 and a protected file present, pruning used to
                             delete the new backup itself), so the directory may hold
                             retention_count files PLUS the protected ones. If any
                             protect entry cannot be normalised, pruning is skipped for
                             this call and a warning is logged (SEC-PROTECTFAILOPEN-
                             9.13.0-P3-001: fail closed, never delete on a doubt).
                             Optional, default None -- zero behavior change.

        Returns:
            Path to the new backup file, or None if backup failed (fail-soft).
            A18-5 (SEC-BACKUPFRESH-9.13.0-P3-001): on a None return, NO
            partial/truncated destination file is ever left behind in
            backups/ -- a caught shutil.copy2 failure deletes whatever it
            already wrote before the exception is re-raised into this
            function's own fail-soft outer handler.
            A18-5-R (SEC-BACKUPFRESHRACE2-9.13.0-P3-001): the copy is now
            made to a private `*.partial` temp name FIRST, never to the
            shared, second-granular `brain-<ts>.db` name directly -- a
            caught failure therefore only ever deletes THIS call's own temp
            file, never a concurrent caller's already-completed good
            backup that happens to share the same wall-clock second. On
            success, the temp file is atomically placed at its final name
            via `_reserve_and_place_backup()`, which picks a disambiguated
            name instead of overwriting if a concurrent caller already won
            the identical name.

        Pruning: after writing the new backup, all brain-*.db files in backups/
        are sorted by name (ISO-8601 names sort lexicographically = chronologically).
        The oldest are deleted until at most retention_count remain. A failed
        copy attempt never reaches this step (its cleaned-up temp file never
        existed under a `brain-*.db` name to begin with), so a truncated file
        can never survive pruning by being newer, by name, than a genuinely
        good backup. A `*.partial` temp file (in-flight or, rarely, an
        abandoned leftover from a hard crash) never matches this glob either,
        so it is never a pruning candidate; see `_sweep_stale_partial_temp_
        files()` for the separate, age-gated reclamation of a genuinely
        abandoned one.

        The backups/ directory lives inside data_dir, which is OUTSIDE the repo
        scan root — Cortex never indexes it.
        """
        import shutil as _shutil

        db = Path(db_path)
        if not db.exists():
            _log.warning("backup_db: brain.db does not exist at %s — skipping backup", db)
            return None

        try:
            backups_dir = Path(data_dir) / "backups"
            backups_dir.mkdir(parents=True, exist_ok=True)

            # A18-5-R (SEC-BACKUPFRESHRACE2-9.13.0-P3-001): reclaim any
            # `.partial` temp file abandoned by a hard crash on a PRIOR
            # call, before this call creates its own. Age-gated and
            # fail-soft -- see the function's own docstring.
            _sweep_stale_partial_temp_files(backups_dir)

            # Maki finding 8: free-space preflight BEFORE a byte is written.
            _short = backup_space_shortfall(db, backups_dir)
            if _short is not None:
                _free, _needed = _short
                _log.warning(
                    "backup_db: refusing to start a backup, %d bytes free in %s but %d are needed "
                    "(1.1 x the live file plus 256 MB); nothing was written",
                    _free, backups_dir, _needed,
                )
                return None

            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%S")
            base_dest = backups_dir / f"brain-{now_str}.db"
            # A18-5-R: copy to a name ONLY this call can be using --
            # never the shared `brain-<ts>.db` name a same-second
            # concurrent caller could also be targeting. `.partial` never
            # matches any consumer's `brain-*.db` glob (retention pruning
            # just below, is_backup_current(), list_backups(),
            # _resolve_backup_candidate()'s own suffix check) -- no
            # separate allow/ignore-list is needed anywhere else in the
            # codebase for this temp file to stay invisible to every
            # "latest backup" / "valid candidate" decision.
            tmp_dest = backups_dir / f"brain-{now_str}.{os.getpid()}.{uuid.uuid4().hex[:8]}.partial"

            _backup_method = ""  # "" = the legacy byte copy (never reported current)
            _snapshot_generation: "int | None" = None
            _snapshot_epoch: "str | None" = None
            _backup_started = _backup_clock()
            try:
                try:
                    _snapshot_generation, _snapshot_epoch = _snapshot_backup_to(
                        db, tmp_dest, encryption_key, data_dir
                    )
                    _backup_method = SNAPSHOT_METHOD
                except SnapshotUnavailable as snap_exc:
                    if required_snapshot_schema is not None:
                        raise
                    _log.warning(
                        "SEC-GATECOMMIT-9.13.0-P1-004: snapshot backup unavailable (%s); falling "
                        "back to the legacy byte copy. This backup is NOT recorded as a snapshot "
                        "and will never be reported current.",
                        snap_exc,
                    )
                    try:
                        if tmp_dest.exists():
                            tmp_dest.unlink()
                    except OSError:
                        pass
                    _shutil.copy2(str(db), str(tmp_dest))
            except Exception as copy_exc:
                # A18-5 (SEC-BACKUPFRESH-9.13.0-P3-001): shutil.copy2 can
                # raise AFTER it has already created/partially written its
                # destination (a disk-full mid-write, a permission error
                # partway through, an interrupted OS-level copy) -- shutil
                # itself does not clean up after a failed copy. A18-5-R:
                # that destination is now ALWAYS this call's own private
                # `tmp_dest` -- cleaning it up here can therefore never
                # touch a file any other caller wrote or is writing.
                # Guarded by its OWN try/except so a cleanup failure (e.g.
                # the file is locked by another process) can never mask
                # the ORIGINAL copy failure by raising a different
                # exception in its place.
                try:
                    if tmp_dest.exists():
                        tmp_dest.unlink()
                except OSError:
                    pass  # best-effort; the original copy_exc still propagates
                raise copy_exc

            try:
                dest = _reserve_and_place_backup(tmp_dest, base_dest)
            except Exception as place_exc:
                # Reservation/placement failed (e.g. exhausted
                # max_attempts, or a placement-time OSError) -- clean up
                # OUR OWN temp file identically to the copy-failure branch
                # above, then let the outer fail-soft handler log and
                # return None. Never touches any other caller's file: the
                # only path this branch unlinks is tmp_dest, which no
                # other caller can be targeting (its name embeds this
                # process's own pid + a random token).
                try:
                    if tmp_dest.exists():
                        tmp_dest.unlink()
                except OSError:
                    pass
                raise place_exc

            _log.info("SEC-ACCESS-009: backup created at %s", dest)
            _backup_wall = _backup_clock() - _backup_started
            try:
                _backup_size = dest.stat().st_size
            except OSError:
                _backup_size = -1
            _log.info(
                "SEC-GATECOMMIT-9.13.0-P1-004: backup method=%s wall=%.1fs size=%d bytes",
                _backup_method or "copy", _backup_wall, _backup_size,
            )
            if _backup_method == SNAPSHOT_METHOD and _backup_wall > BACKUP_WARN_SECONDS:
                _log.warning(
                    "SEC-GATECOMMIT-9.13.0-P1-004: the snapshot backup took %.1fs, longer than the "
                    "%.0fs warning threshold. Cortex waits 10 s for a locked database, so a write from "
                    "another process during that time (for example a manual `brain remember`) may have "
                    "failed with 'database is locked'. The backup and the store are not damaged; run "
                    "the write again.",
                    _backup_wall,
                    BACKUP_WARN_SECONDS,
                )

            # Prune to retention_count (keep newest)
            if retention_count > 0:
                all_backups = sorted(backups_dir.glob("brain-*.db"))
                excess = len(all_backups) - retention_count
                if excess > 0:
                    # SEC-RESTORESELFPRUNE-9.13.0-P2-001: the file THIS call just placed is protected first, so
                    # retention can never delete the backup it wrote (retention 1 plus a protected restore source
                    # used to prune the brand-new pre-restore backup). SEC-PROTECTFAILOPEN-9.13.0-P3-001: any
                    # failure to normalise a protect entry (or a candidate) skips pruning for this call, fail closed.
                    _protected = set()
                    try:
                        _protected.add(os.path.normcase(os.path.realpath(str(dest))))
                        for _p in protect or ():
                            _protected.add(os.path.normcase(os.path.realpath(str(_p))))
                        _candidates = [
                            b for b in all_backups
                            if os.path.normcase(os.path.realpath(str(b))) not in _protected
                        ]
                    except Exception as protect_exc:  # noqa: BLE001 - fail closed on any doubt
                        _log.warning(
                            "SEC-PROTECTFAILOPEN-9.13.0-P3-001: could not normalise a protected backup path "
                            "(%s); skipping retention pruning for this backup so nothing is deleted on a doubt",
                            protect_exc,
                        )
                        _candidates = []
                    for old in _candidates[:excess]:
                        try:
                            old.unlink()
                            _log.info("SEC-ACCESS-009: pruned old backup %s", old)
                        except OSError as prune_exc:
                            _log.warning("SEC-ACCESS-009: could not prune backup %s — %s", old, prune_exc)

            # Task 6 IMPL-NEW-001 (§18.5): write a sibling recovery manifest so
            # `restore --verify` can digest-check and key-match this backup.
            # Fail-soft: a manifest hiccup must NEVER abort a backup.
            try:
                import time as _time
                from cortex import recovery as _recovery
                _enc_state = (
                    "encrypted"
                    if open(dest, "rb").read(16) != b"SQLite format 3\x00"
                    else "plaintext"
                )
                _install_id = _recovery.current_install_id(data_dir)
                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: read the LIVE db's
                # content_generation at the moment of this backup -- NEVER
                # the just-copied dest (both are byte-identical at this
                # instant, but reading db_path/db is the documented,
                # canonical source of truth this backup is claiming to
                # reflect). read_content_generation() never raises; None
                # (absent/unreadable) maps to "" (unknown), the additive-
                # field default, so a manifest whose live read failed is
                # indistinguishable from an old-format manifest to
                # is_backup_current() -- both fail closed identically.
                if _backup_method == SNAPSHOT_METHOD:
                    # AMD10-102a1: the snapshot's OWN generation (read from the
                    # finished destination), never a later read of the live store.
                    _content_generation = _snapshot_generation
                    _restore_epoch = _snapshot_epoch
                else:
                    _content_generation = read_content_generation(db, encryption_key)
                    _restore_epoch = read_restore_epoch(db, encryption_key)
                _recovery.write_manifest(
                    dest,
                    _recovery.RecoveryManifest(
                        1,
                        _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime()),
                        _recovery.current_key_generation(data_dir) or "unknown",
                        SUPPORTED_SCHEMA if required_snapshot_schema is None else required_snapshot_schema,
                        _enc_state,
                        _install_id,
                        _install_id,
                        _recovery.sha256_digest(dest),
                        "Store.backup_db",
                        content_generation=(
                            str(_content_generation) if _content_generation is not None else ""
                        ),
                        method=_backup_method,
                        restore_epoch=_restore_epoch or "",
                    ),
                )
            except Exception:
                if required_snapshot_schema is not None:
                    raise
                # Legacy callers accept a backup without a manifest.

            # AMD10-55 batch 2 (G3, ISS-LIVEDATADIRDELETE-9.13.0-001): best-effort,
            # fail-soft trailing mirror step -- see mirror_dir's own docstring above.
            #
            # Remediation round 3 (Megumi NEWID-C / SEC-DATADIRGUARD-9.13.0-P2-004):
            # spec Section 4 requires "mirror failure is loud and non-blocking" --
            # the original version discarded mirror_backup()'s own typed
            # {"ok": False, "reason": ...} result AND logged nothing on an
            # unexpected exception, so it was non-blocking but not loud at
            # all: an operator had no signal their G3 disaster-recovery
            # mirror was silently failing, possibly for a long time, until
            # the day they needed `--from-mirror` and it had nothing to
            # restore. Fixed to log via the SAME _log.warning channel the
            # primary backup's own failure path (three lines below) already
            # uses, in BOTH failure shapes (typed ok=False, and an
            # unexpected raise) -- still never affecting the primary
            # backup's own return value.
            if mirror_dir is not None:
                try:
                    from . import recover as _recover
                    _mirror_result = _recover.mirror_backup(data_dir, mirror_dir)
                    if not _mirror_result.get("ok"):
                        _log.warning(
                            "SEC-DATADIRGUARD-9.13.0-P2-004: mirror_backup failed "
                            "(fail-soft, primary backup unaffected) — %s",
                            _mirror_result.get("reason"),
                        )
                except Exception as _mirror_exc:
                    _log.warning(
                        "SEC-DATADIRGUARD-9.13.0-P2-004: mirror_backup raised "
                        "unexpectedly (fail-soft, primary backup unaffected) — %s",
                        _mirror_exc,
                    )

            return dest
        except Exception as exc:
            _log.warning("SEC-ACCESS-009: backup_db failed (fail-soft) — %s", exc)
            return None

    def run_integrity_check(self, data_dir: "str | Path | None" = None) -> dict:
        """Run PRAGMA integrity_check and PRAGMA foreign_key_check.

        SEC-CORTEX-ACCESS-009 (v9.7.1): post-compact and post-migration health check.

        Returns:
            {
              "ok":               bool — True iff both checks pass.
              "integrity_check":  str  — "ok" or the first error line.
              "foreign_key_check": str — "ok" or the first violation.
              "errors":           list[str] — all error lines from integrity_check.
            }

        Fail-soft contract:
          - If the DB cannot be opened (e.g. SchemaTooNewError), returns ok=False
            with an error description. NEVER raises.
          - On a non-OK result: prints CRITICAL to stderr AND writes
            <data_dir>/integrity-fail.flag (if data_dir provided). The flag makes
            brain status report DEGRADED.
          - A failed integrity check does NOT crash the calling command.
        """
        import sys as _sys

        result = {
            "ok": False,
            "integrity_check": "not_run",
            "foreign_key_check": "not_run",
            "errors": [],
        }

        try:
            conn = self.connect()
            try:
                # PRAGMA integrity_check returns rows; "ok" = single row with value "ok"
                ic_rows = conn.execute("PRAGMA integrity_check").fetchall()
                ic_values = [str(r[0]) for r in ic_rows]
                if ic_values == ["ok"]:
                    result["integrity_check"] = "ok"
                else:
                    result["integrity_check"] = ic_values[0] if ic_values else "unknown"
                    result["errors"] = ic_values

                # PRAGMA foreign_key_check returns rows only if violations exist
                fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
                if not fk_rows:
                    result["foreign_key_check"] = "ok"
                else:
                    result["foreign_key_check"] = f"{len(fk_rows)} violation(s)"
                    result["errors"].extend([str(r) for r in fk_rows])

                result["ok"] = (result["integrity_check"] == "ok" and result["foreign_key_check"] == "ok")
            finally:
                conn.close()
        except Exception as exc:
            result["integrity_check"] = f"error: {exc}"
            result["errors"] = [str(exc)]

        if not result["ok"]:
            print(
                f"CRITICAL (SEC-ACCESS-009): Cortex DB integrity check FAILED — "
                f"{result['integrity_check']}",
                file=_sys.stderr,
            )
            if data_dir is not None:
                try:
                    flag = Path(data_dir) / "integrity-fail.flag"
                    flag.write_text(
                        f"integrity_check failed at {datetime.now(timezone.utc).isoformat()}: "
                        f"{result['integrity_check']}",
                        encoding="utf-8",
                    )
                    _log.warning("SEC-ACCESS-009: integrity-fail.flag written at %s", flag)
                except OSError as flag_exc:
                    _log.warning("SEC-ACCESS-009: could not write integrity-fail.flag — %s", flag_exc)

        return result

    # -------------------------------------------------------------------------
    # SEC-CORTEX-ACCESS-008 (v9.7.1): Anti-destruction guard
    # -------------------------------------------------------------------------

    def check_reset_safety(
        self,
        invoking_install_id: str,
        *,
        shared_ok: bool = False,
        all_installs_acknowledged: bool = False,
        force_foreign: bool = False,
    ) -> None:
        """Guard a destructive brain reset against shared-brain data loss.

        Raises SharedBrainError when the ledger contains > 1 live member and
        neither shared_ok nor all_installs_acknowledged is set.

        Raises ForeignInstallError when invoking_install_id is absent from a
        non-empty ledger and force_foreign is False.

        Fail-OPEN behaviors (no raise):
        - DB does not exist (pre-creation state).
        - Ledger table is absent in the DB (pre-v9.4.0 DB).
        - Ledger is empty (no stamps recorded yet).

        In all fail-OPEN cases a WARNING is printed to stderr so the operator is
        not silently left without feedback.

        Args:
            invoking_install_id: The install_id of the calling install.
            shared_ok: If True, allow scope-self wipe on a shared brain (no full-wipe ack needed).
            all_installs_acknowledged: If True, allow full wipe even on a shared brain.
            force_foreign: If True, bypass the foreign-install check.
        """
        # Fail-OPEN: DB does not exist yet.
        if not self.db_path.exists():
            import sys as _sys
            print(
                "WARNING (SEC-ACCESS-008): Cortex DB does not exist; "
                "skipping shared-brain ledger check (fail-OPEN).",
                file=_sys.stderr,
            )
            return

        ledger = self.installs_ledger()

        # Fail-OPEN: empty ledger (no stamps, or pre-ledger DB).
        if not ledger:
            import sys as _sys
            print(
                "WARNING (SEC-ACCESS-008): cortex_installs ledger is empty; "
                "cannot enumerate peers — proceeding with caution (fail-OPEN). "
                "Pass --shared-ok if this is a known shared brain.",
                file=_sys.stderr,
            )
            return

        # Foreign-install check: invoking install is not in the ledger.
        known_ids = {r["install_id"] for r in ledger}
        if invoking_install_id not in known_ids:
            if not force_foreign:
                raise ForeignInstallError(
                    f"SEC-ACCESS-008: invoking install '{invoking_install_id}' is not "
                    f"registered in cortex_installs (known: {sorted(known_ids)}). "
                    "This may be a foreign install accidentally targeting a shared brain. "
                    "Pass --force-foreign to override (requires explicit acknowledgment)."
                )
            # force_foreign set — allow, but warn
            import sys as _sys
            print(
                f"WARNING (SEC-ACCESS-008): --force-foreign set; proceeding despite "
                f"'{invoking_install_id}' being absent from the ledger.",
                file=_sys.stderr,
            )
            return

        # Multi-member shared brain check.
        peers = [r for r in ledger if r["install_id"] != invoking_install_id]
        if peers and not shared_ok and not all_installs_acknowledged:
            peer_summary = ", ".join(
                f"{r['install_id']} (last_seen={r['last_seen']})" for r in peers
            )
            raise SharedBrainError(
                f"SEC-ACCESS-008: shared brain detected — {len(peers)} other install(s) "
                f"share this DB: {peer_summary}. "
                "A bare 'brain reset --yes' would destroy ALL installs' data. "
                "Safe options:\n"
                "  --scope self --yes                 delete only YOUR install's data (safe)\n"
                "  --yes --all-installs-acknowledged  full wipe with explicit acknowledgment\n"
                "  --yes --shared-ok                  same as --scope self (alias)"
            )

    def reset_scope_self(self, install_id: str) -> dict:
        """Delete ONLY the rows namespaced under @<install_id>/.

        This is the SAFE reset path for shared brains.  It removes:
          - content_refs rows where storage_key LIKE '@<install_id>/%'
          - source_state rows where source_path LIKE '@<install_id>/%'
          - The install's own row in cortex_installs

        Peer installs' data is left completely intact.

        Returns:
            {"deleted_refs": int, "deleted_sources": int}
        """
        prefix = f"@{install_id}/"
        deleted_refs = 0
        deleted_sources = 0

        def _like_escape_prefix(s: str) -> str:
            """Escape LIKE special chars in s and append % for a prefix match."""
            return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # SEC-CORTEXBM25ORPHAN-9.13.0-P2-003 (ISS-BM25ORPHANS-
                # 9.13.0-001): capture the ref_ids about to become
                # unreachable from content_refs BEFORE the delete below, so
                # the matching cortex_bm25 rows can be purged in the SAME
                # transaction -- mirrors _delete_by_source_v2's step 1/3b
                # pattern (store.py, `_delete_by_source_v2`). Previously this
                # method deleted content_refs by install-id prefix without
                # ever touching cortex_bm25 -- a live, independent leak.
                ref_ids: list[str] = []
                if self._active_schema >= 3 and self._bm25_available:
                    ref_ids = [
                        str(r[0])
                        for r in conn.execute(
                            "SELECT ref_id FROM content_refs WHERE storage_key LIKE ? ESCAPE '\\'",
                            (_like_escape_prefix(prefix),),
                        ).fetchall()
                    ]

                # Remove content_refs for this install's namespace.
                cur = conn.execute(
                    "DELETE FROM content_refs WHERE storage_key LIKE ? ESCAPE '\\'",
                    (_like_escape_prefix(prefix),),
                )
                deleted_refs = int(cur.rowcount or 0)

                # SEC-CORTEXBM25ORPHAN-9.13.0-P2-003: purge the matching
                # cortex_bm25 rows in the same transaction.
                if self._active_schema >= 3 and self._bm25_available:
                    self._bm25_delete_many(conn, ref_ids)

                # Remove source_state for this install's namespace.
                cur2 = conn.execute(
                    "DELETE FROM source_state WHERE source_path LIKE ? ESCAPE '\\'",
                    (_like_escape_prefix(prefix),),
                )
                deleted_sources = int(cur2.rowcount or 0)

                # Remove ledger row for this install.
                conn.execute(
                    "DELETE FROM cortex_installs WHERE install_id = ?",
                    (install_id,),
                )
                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: content_refs rows for
                # this install's namespace were genuinely mutated above --
                # bump the freshness counter iff something was actually
                # deleted (a scope with zero rows is a no-op for this
                # counter, matching every other conditional bump site).
                if deleted_refs:
                    self._bump_content_generation(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {"deleted_refs": deleted_refs, "deleted_sources": deleted_sources}

    # -------------------------------------------------------------------------
    # v2 DDL helpers
    # -------------------------------------------------------------------------

    def _create_v2_schema(self, conn: sqlite3.Connection) -> None:
        """Create (idempotent) the v2 content-addressed schema tables and indexes.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE) so
        the DDL batch is atomic. Uses CREATE TABLE IF NOT EXISTS / CREATE INDEX IF
        NOT EXISTS for idempotency.
        """
        # --- Core tables ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS content (
              content_hash TEXT PRIMARY KEY,
              vector_rowid  INTEGER UNIQUE NOT NULL,
              text          TEXT NOT NULL,
              dim           INTEGER NOT NULL,
              model         TEXT NOT NULL,
              created_at    TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS content_refs (
              ref_id       TEXT PRIMARY KEY,
              content_hash TEXT NOT NULL,
              storage_key  TEXT NOT NULL,
              source_type  TEXT NOT NULL,
              line_start   INTEGER NOT NULL,
              line_end     INTEGER NOT NULL,
              trust        TEXT NOT NULL,
              suspect      INTEGER NOT NULL DEFAULT 0,
              mem_type     TEXT,
              agent        TEXT,
              recorded_date TEXT NOT NULL,
              refs         TEXT,
              UNIQUE (storage_key, line_start)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS metadata (
              key   TEXT PRIMARY KEY,
              value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_state (
              source_path TEXT PRIMARY KEY,
              mtime_ns    INTEGER NOT NULL,
              size        INTEGER NOT NULL,
              indexed_at  TEXT NOT NULL
            )
            """
        )

        # --- content_vectors: vec0 virtual table (or stub fallback) ---
        if self.vector_backend == "sqlite_vec":
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS content_vectors USING vec0(embedding float[{self.dim}])"
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS content_vectors (
                  rowid     INTEGER PRIMARY KEY,
                  embedding TEXT NOT NULL
                )
                """
            )

        # --- Required indexes (PLAN-DESIGN-001 §3, Todo + Maki all-hands) ---
        # idx_content_refs_content_hash: ref-count delete path + doctor/dedup;
        # without it every delete full-scans content_refs.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_content_refs_content_hash ON content_refs(content_hash)"
        )
        # idx_content_refs_storage_key: source orphan cleanup (delete all refs for a storage_key).
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_content_refs_storage_key ON content_refs(storage_key)"
        )
        # idx_content_refs_hash_trust: covering index for the trust-filtered query join
        # (vec kNN -> content -> refs).
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_content_refs_hash_trust ON content_refs(content_hash, trust)"
        )

    def _create_v3_schema(self, conn: sqlite3.Connection) -> None:
        """WI-2 (PLAN-CORTEX-GRAPH-001 Phase 1a): Create (idempotent) the v3 graph tables.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE) so the DDL
        batch is atomic. Uses CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS.

        v3 adds four tables:
          cortex_entities   — typed entity registry (Decision, SEC-ID, WorkItem, ...)
          cortex_edges      — typed relationship registry (blocks, supersedes, ...)
          cortex_query_cache — content-hash-keyed result cache for hybrid retrieval
          cortex_bm25       — FTS5 virtual table for lexical search (BM25)

        Design decisions:
          - anchor_content_hash is intentionally ABSENT from cortex_entities (Todo B4):
            denorm goes stale on re-index; join goes through content_refs via anchor_ref_id.
          - cortex_bm25 DDL is wrapped in try/except — FTS5 may be absent on some SQLite
            builds. If FTS5 creation fails, the virtual table is silently skipped.
          - idx_entities_type_status_install uses (entity_type, status, install_id) per
            Todo finding to support install-scoped queries efficiently.
          - edge_id = sha256(f"{from_id}:{rel_type}:{to_id}")[:16] (deterministic).
          - Trust stored on edges is ADVISORY; query-time dual-filter is authoritative
            (SEC-GRAPH-001).
        """
        # --- cortex_entities: first-class typed entity registry ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cortex_entities (
              entity_id        TEXT PRIMARY KEY,
              entity_type      TEXT NOT NULL CHECK(entity_type IN (
                                 'Decision', 'SEC-ID', 'WorkItem', 'Version',
                                 'File', 'Blocker', 'Release', 'Lesson'
                               )),
              label            TEXT NOT NULL,
              status           TEXT NOT NULL DEFAULT 'open'
                                 CHECK(status IN ('open', 'closed', 'superseded', 'cascaded', 'resolved')),
              trust            TEXT NOT NULL DEFAULT 'untrusted'
                                 CHECK(trust IN ('trusted', 'semi', 'untrusted')),
              anchor_ref_id    TEXT,
              install_id       TEXT NOT NULL,
              created_at       TEXT NOT NULL,
              updated_at       TEXT NOT NULL,
              metadata_json    TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        # install-scoped covering index for query_open_by_type() (Todo B4 + index fix)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_type_status_install ON cortex_entities(entity_type, status, install_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_trust ON cortex_entities(trust)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_anchor_ref ON cortex_entities(anchor_ref_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_install ON cortex_entities(install_id)"
        )

        # --- cortex_edges: typed directed relationship registry ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cortex_edges (
              edge_id          TEXT PRIMARY KEY,
              from_entity_id   TEXT NOT NULL,
              to_entity_id     TEXT NOT NULL,
              rel_type         TEXT NOT NULL CHECK(rel_type IN (
                                 'blocks', 'supersedes', 'resolves', 'maps-to',
                                 'cascades-into', 'decided-by'
                               )),
              trust            TEXT NOT NULL DEFAULT 'untrusted',
              weight           REAL NOT NULL DEFAULT 1.0,
              install_id       TEXT NOT NULL,
              created_at       TEXT NOT NULL,
              provenance_ref_id TEXT
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_edges_unique ON cortex_edges(from_entity_id, rel_type, to_entity_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_edges_from ON cortex_edges(from_entity_id, rel_type)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_edges_to ON cortex_edges(to_entity_id, rel_type)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_edges_trust ON cortex_edges(trust)"
        )

        # --- cortex_query_cache: content-hash-keyed result cache for hybrid retrieval ---
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cortex_query_cache (
              cache_key        TEXT PRIMARY KEY,
              query_hash       TEXT NOT NULL,
              trust_filter     TEXT NOT NULL,
              k                INTEGER NOT NULL,
              created_at       TEXT NOT NULL,
              expires_at       TEXT NOT NULL,
              result_json      TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_cache_expires ON cortex_query_cache(expires_at)"
        )

        # --- cortex_bm25: FTS5 virtual table for lexical search ---
        # Wrapped in try/except: FTS5 is standard from SQLite 3.9+ but can be compiled
        # out on some Linux distros. If absent, the virtual table is silently skipped
        # and _bm25_available remains False. All other v3 tables are still created.
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS cortex_bm25
                  USING fts5(
                    ref_id   UNINDEXED,
                    text,
                    trust    UNINDEXED,
                    tokenize = 'unicode61 remove_diacritics 1'
                  )
                """
            )
        except Exception:
            # FTS5 not available — cortex_bm25 not created; _bm25_available stays False.
            pass

    def _create_v4_schema(self, conn: sqlite3.Connection) -> None:
        """WI-S3 (Stage 3 Phase 1, v9.7.0): Add last_recalled_at column to content_refs.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE).

        v4 adds:
          - content_refs.last_recalled_at TEXT (nullable) — LRU recall-hit timestamp.
            NULL by default (S3-RISK-004: privacy — opt-in only via lru_eviction_enabled).
            Only written when lru_eviction_enabled=True in Store config.

        SQLite does NOT support ALTER TABLE ... ADD COLUMN IF NOT EXISTS, so we check
        for column existence via PRAGMA table_info before issuing the ALTER.
        """
        # Check whether last_recalled_at already exists (idempotent).
        existing_cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(content_refs)").fetchall()
        }
        if "last_recalled_at" not in existing_cols:
            conn.execute(
                "ALTER TABLE content_refs ADD COLUMN last_recalled_at TEXT"
            )

    @staticmethod
    def _create_v5_schema(conn: sqlite3.Connection) -> None:
        """T2.6 (v9.13.0 Cortex UI train, D1 ruling): Create (idempotent) the v5
        research-persistence tables.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE) so the
        DDL batch is atomic. Uses CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT
        EXISTS for idempotency — matches the _create_v2/v3/v4_schema convention.

        v5 adds four tables, entirely orthogonal to the content/content_refs/graph
        tables (no existing table, column, or row is touched):

          research_investigations — one row per investigation (D4: rename is the
            `title` UPDATE path; no separate rename table/column needed).
          research_annotations    — owner annotations, FK'd to an investigation.
            App-level FK only: brain.db has no FOREIGN KEY constraints anywhere in
            this schema (matches existing convention — content_refs.content_hash is
            also an app-level, not SQL-level, reference).
          research_comparisons    — Nobara design spec §3.1 (train P1 design,
            2026-08-17, docs/superpowers/specs/2026-08-17-nobara-cortexui-train-p1-design.md).
            `subjects_json` stores the ordered EvidenceSnapshot[]/EntityRef[] list as
            a JSON TEXT blob — Nobara's spec explicitly left "normalized child table
            vs single JSON column" as "a Todo storage-engineering call, not a design
            constraint" (§3.1); JSON column is the storage-representation choice made
            here, not a deviation from her logical shape (id, investigation_id, title,
            subject_type, subjects, note, created_at, updated_at — all present).
          research_study_artifacts — Nobara design spec §3.2. `source_row_ids_json`
            stores the nullable string-array as JSON TEXT for the same reason.

        Content-size/charset bounds on the text columns (title/note/content/excerpt)
        are enforced at the write layer by the validate_research_*() helpers below
        (PRC-P3-1), not by SQL CHECK constraints — SQLite CHECK cannot easily express
        "no control characters" and the facade (T2.14) needs a single Python-level
        error type (ResearchValidationError) to surface to callers, not a raw
        sqlite3.IntegrityError.
        """
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_investigations (
              investigation_id TEXT PRIMARY KEY,
              title             TEXT NOT NULL,
              archived          INTEGER NOT NULL DEFAULT 0,
              created_at        TEXT,
              updated_at        TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_investigations_archived "
            "ON research_investigations(archived)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_annotations (
              annotation_id     TEXT PRIMARY KEY,
              investigation_id  TEXT NOT NULL,
              body              TEXT,
              created_at        TEXT,
              actor             TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_annotations_investigation "
            "ON research_annotations(investigation_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_comparisons (
              id                TEXT PRIMARY KEY,
              investigation_id  TEXT NOT NULL,
              title             TEXT NOT NULL,
              subject_type      TEXT NOT NULL CHECK (subject_type IN ('evidence', 'entity')),
              subjects_json     TEXT NOT NULL,
              note              TEXT,
              created_at        TEXT NOT NULL,
              updated_at        TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_comparisons_investigation "
            "ON research_comparisons(investigation_id)"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_study_artifacts (
              id                  TEXT PRIMARY KEY,
              investigation_id    TEXT NOT NULL,
              title               TEXT NOT NULL,
              source_view         TEXT NOT NULL,
              content             TEXT NOT NULL,
              source_row_ids_json TEXT,
              created_at          TEXT NOT NULL,
              updated_at          TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_study_artifacts_investigation "
            "ON research_study_artifacts(investigation_id)"
        )

    @staticmethod
    def _create_v6_schema(conn: sqlite3.Connection) -> None:
        """T3.34 (v9.13.0 Cortex UI train, `IMPL-003` HIGH remediation): Create
        (idempotent) the v6 persisted-evidence-reference table.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE) so the
        DDL batch is atomic — same convention as `_create_v5_schema`.

        v6 adds ONE table, orthogonal to every v1-v5 table (no existing table,
        column, or row is touched):

          research_evidence_refs — a named, investigation-scoped, persisted
            EvidenceSnapshot row. Fields mirror `research_comparisons.subjects_json`'s
            own evidence-snapshot shape field-for-field (`source_path`, `line_start`,
            `line_end`, `trust`, `excerpt`) rather than inventing a divergent one,
            plus `content_hash` (provenance — the same `content_refs.content_hash`
            an EvidenceItem search result already carries, so a persisted reference
            can be traced back to its origin chunk without re-querying the vector
            index). `excerpt` is a bounded (PRC-P3-1, ≤2,000 chars) FROZEN SNAPSHOT,
            not a live pointer — the governing design spec §9.2 Research Studio row
            ("does not ... duplicate selected source bodies") and `AMD1-P2-3`'s own
            extension of PRC-P3-1 to evidence-reference text both apply to THIS
            excerpt exactly the same way they already apply to a Comparison's
            evidence-typed subject excerpt (Nobara design spec §3.1's own "Why
            evidence items need a snapshot, not a bare reference" — no evidence
            get-by-id capability exists to re-resolve a live reference against).
            Source BODIES (the full indexed content, beyond this bounded excerpt)
            stay in the knowledge store (content/content_refs) — this table never
            duplicates them, only a citation-length excerpt.

        Content-size/charset bounds on `excerpt` are enforced at the write layer
        (`validate_research_excerpt`, the SAME PRC-P3-1 bound `research_comparisons`
        subjects already use), not by a SQL CHECK constraint — same rationale as
        `_create_v5_schema`'s own docstring.
        """
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_evidence_refs (
              id                TEXT PRIMARY KEY,
              investigation_id  TEXT NOT NULL,
              source_path       TEXT NOT NULL,
              line_start        INTEGER NOT NULL,
              line_end          INTEGER NOT NULL,
              trust             TEXT NOT NULL CHECK (trust IN ('trusted', 'semi', 'untrusted')),
              excerpt           TEXT NOT NULL,
              content_hash      TEXT,
              created_at        TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_evidence_refs_investigation "
            "ON research_evidence_refs(investigation_id)"
        )

    @staticmethod
    def _create_v7_schema(conn: sqlite3.Connection) -> None:
        """T3.27a (v9.13.0 Cortex UI train, P3 wave P3-I dispatch group I-B):
        Create (idempotent) the v7 theme-package-content tables.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE),
        matching `_create_v5_schema`/`_create_v6_schema`'s own convention.

        v7 adds THREE tables + ONE trigger, orthogonal to every v1-v6 table
        (no existing table, column, or row is touched):

          theme_packages — one row per DISTINCT renderable theme content
            (content-addressed by `package_content_hash`, a sha256 over the
            canonical JSON of the typed token map + sorted asset-name list —
            see `cortex.theme_content.compute_package_content_hash`, called
            from `cortex.control.themes`). `trg_theme_packages_immutable`
            below makes an in-place UPDATE a hard `sqlite3.IntegrityError`
            for ANY code path — a content change can only ever appear as a
            NEW row under a NEW hash, which is the structural mechanism
            behind Toji's "preview reads the exact bytes activation
            applies" requirement (persistence design §6.1).

          theme_package_token_values — the CLOSED, TYPED token payload
            (Megumi's threat-model ruling 10.7: option 4, a closed
            versioned vocabulary consumed via fixed `var(--theme-<key>)`
            custom properties, REQUIRED, not a preference — see
            `cortex.control.themes.TOKEN_VOCABULARY` for the single source
            of the closed key set, and `cortex.theme_content`'s own module
            docstring for why NO string-valued column exists here at all:
            every value is numeric, a closed enum member, or a boolean,
            never free text that could later be reinterpreted as CSS
            syntax). `value_kind` IS the SEC-002 grammar's own closed
            production enum.

          theme_package_assets — declared asset FILENAMES only (no binary
            bytes column at v9.13.0 — no binary upload transport exists
            anywhere in this codebase yet; `asset_content_ref` is reserved
            NULL for a future binary-upload transport, an additive-only
            follow-up, never a redesign of this table).

        Content-size/charset bounds on token values are enforced at the
        write layer (`cortex.control.themes`'s own closed grammar,
        `cortex.theme_content.write_package_content`'s defense-in-depth
        re-check), not by a SQL CHECK on every column — same rationale
        `_create_v5_schema`/`_create_v6_schema` already established, PLUS
        two SQL-level CHECKs this table set DOES carry (`risk_level`,
        `value_kind`) because those are small, genuinely fixed enums where
        a hardcoded SQL literal list is cheap and does not risk drifting
        out of sync with a larger, more-likely-to-grow vocabulary (the
        `token_key` closed-vocabulary check is deliberately Python-layer
        only, in `cortex.theme_content.write_package_content` — matching
        `cortex/control/store.py`'s own established "Python-layer
        enforcement over CHECK for a column whose valid-value set may need
        to grow" house style, cited directly in that module's DDL
        comments).
        """
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS theme_packages (
              package_content_hash   TEXT PRIMARY KEY,
              package_schema_version INTEGER NOT NULL DEFAULT 1,
              risk_level              TEXT NOT NULL CHECK (risk_level IN ('visual')),
              token_count              INTEGER NOT NULL,
              asset_count               INTEGER NOT NULL,
              content_bytes              INTEGER NOT NULL,
              created_at                  TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS theme_package_token_values (
              package_content_hash TEXT NOT NULL,
              token_key             TEXT NOT NULL,
              value_kind             TEXT NOT NULL CHECK (
                value_kind IN ('color_oklch', 'length_px', 'length_rem', 'number', 'enum', 'boolean')
              ),
              value_numeric            REAL,
              value_enum                TEXT,
              value_boolean               INTEGER,
              color_l                       REAL,
              color_c                       REAL,
              color_h                       REAL,
              PRIMARY KEY (package_content_hash, token_key)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS theme_package_assets (
              package_content_hash TEXT NOT NULL,
              asset_name            TEXT NOT NULL,
              storage_state           TEXT NOT NULL DEFAULT 'declared_only'
                CHECK (storage_state IN ('declared_only', 'stored')),
              asset_content_ref         TEXT,
              PRIMARY KEY (package_content_hash, asset_name)
            )
            """
        )
        conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_theme_packages_immutable
            BEFORE UPDATE ON theme_packages
            BEGIN
                SELECT RAISE(ABORT, 'theme_packages rows are content-addressed and immutable; insert a new row instead of updating');
            END
            """
        )

    @staticmethod
    def _create_v8_schema(conn: sqlite3.Connection) -> None:
        """AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124):
        Create (idempotent) the v8 Forget-record tombstone table.

        Must be called inside an already-begun transaction (BEGIN IMMEDIATE),
        matching `_create_v5_schema`/`_create_v6_schema`/`_create_v7_schema`'s
        own convention.

        v8 adds ONE table, orthogonal to every v1-v7 table (no existing
        table, column, or row is touched): forgotten_sources -- the D124
        tombstone. A row's PRESENCE means the discovery walk in ingest.py
        must skip that source_path unconditionally, until the row is
        explicitly removed via un_forget_source(). See Store.forget_source()/
        un_forget_source()/forgotten_sources()'s own docstrings for the full
        contract, and Todo's design record
        .protocol-state/pending-appends/2026-09-09-todo-AMD14-2-design.md §2
        for the full rationale (a table, not a flag on source_state, because
        source_state rows are DELETED by forget_source() -- a flag on a row
        that no longer exists cannot carry the fact).

        source_path is the SAME string space as content_refs.storage_key /
        source_state.source_path (ingest._storage_key()'s output) -- no
        normalization is introduced or needed. reason is nullable, free
        text, never surfaced in a SIEM event (SIEM only ever gets
        source_path + count) -- purely an optional operator/UI note. No
        index beyond the primary key -- forgotten_sources is expected to
        stay small (one row per deliberately-forgotten source) and
        forgotten_sources() reads the whole table into a Python set once
        per index walk, the same pattern list_indexed_sources() already
        uses for source_state.
        """
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forgotten_sources (
              source_path   TEXT PRIMARY KEY,
              forgotten_at  TEXT NOT NULL,
              reason        TEXT
            )
            """
        )

    # -------------------------------------------------------------------------
    # Public API — dispatches on self._active_schema
    # -------------------------------------------------------------------------

    def count(self) -> int:
        self.init_schema()
        with self.connect() as conn:
            if self._active_schema in (2, 3, 4, 5, 6, 7, 8):  # v2-v7 all use content_refs
                return int(conn.execute("SELECT COUNT(*) FROM content_refs").fetchone()[0])
            # v1 legacy path
            return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def vec_version(self) -> str:
        # SEC-CORTEX-007 (v9.3.4): funnel through the schema guard like every other
        # public method. Without this, an old engine could open a connection to a
        # too-new/mismatched DB here, falsifying the "single chokepoint" invariant.
        self.init_schema()
        if self.vector_backend != "sqlite_vec":
            return "stub"
        with self.connect() as conn:
            row = conn.execute("SELECT vec_version()").fetchone()
            return str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)", (key, value))

    def get_meta(self, key: str) -> str | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else None

    # -------------------------------------------------------------------------
    # ISS-BACKUPFRESHRACE-9.13.0-001 T1 (v9.13.0, A18-3): content_generation
    # freshness counter. See module-level read_content_generation()'s
    # docstring for the full read-side contract this pair supports.
    # -------------------------------------------------------------------------

    def _bump_content_generation(self, conn: sqlite3.Connection) -> None:
        """Centralized, single bump site (Megumi's ISS-BACKUPFRESHRACE review
        S1.3, M-cond 6) for the content_generation freshness counter. MUST be
        called exactly once, inside the SAME already-open
        `BEGIN IMMEDIATE`/`COMMIT` transaction, by every `Store` method that
        genuinely mutates `content_refs` or `content_vectors` -- NEVER for a
        `forgotten_sources`-only mutation. `un_forget_source()` does NOT call
        this (see that method's own docstring / Megumi's explicit M-cond 8
        ruling: a tombstone flip is reversible and already carried by
        whole-file backup/restore; widening the bump to cover it would only
        force more unnecessary fresh backups with no corresponding reduction
        in the asymmetric risk this counter exists to bound).

        Non-monotonic BY DESIGN, unlike `recovery.bump_high_water`'s
        deliberate max-only semantics -- moves on BOTH growth and shrinkage,
        so a genuine Forget-caused decrease is never invisible to the next
        freshness check (see `recovery.bump_high_water`'s own docstring for
        why THAT counter cannot be reused for this purpose -- it is blind to
        a legitimate decrease by construction).

        Does not open or manage its own transaction: the caller already
        holds `BEGIN IMMEDIATE` (SQLite's exclusive write lock), so a plain
        read-modify-write via SQL is safe without any separate
        application-level lock.

        `tests/brain/test_content_generation_bump_guard.py`'s AST-based
        static guard (M-cond 6) walks this module and asserts every
        transaction block that mutates `content_refs`/`content_vectors` also
        calls this SAME helper -- never a second, independently-written
        inline bump.
        """
        conn.execute(
            "INSERT INTO metadata(key, value) VALUES ('content_generation', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
        )

    @staticmethod
    def _set_restore_epoch(conn, value: str) -> None:
        """THE one write site for `metadata.restore_epoch` (Megumi condition 4, the guarded
        primitive; `tests/brain/test_content_generation_bump_guard.py` is EXTENDED, not
        weakened, to pin that this is the only place the key is written). A staticmethod so
        the restore can call it on a bare connection chosen from the staged temp's own
        header, with no `Store` and therefore no schema initialisation or install-stamp side
        effects. Deliberately does NOT touch `content_generation`: the epoch is the new
        history marker, the generation stays whatever the restored file carries. Does not
        commit; the caller owns the transaction."""
        if not is_valid_restore_epoch(value):
            raise ValueError("restore epoch must be 32 lowercase hex characters")
        # UPDATE-then-INSERT rather than an upsert, so it does not depend on a PRIMARY KEY/UNIQUE
        # constraint on `metadata.key` (a real Store has one; a minimal candidate file may not).
        cursor = conn.execute("UPDATE metadata SET value = ? WHERE key = 'restore_epoch'", (value,))
        if cursor.rowcount == 0:
            conn.execute("INSERT INTO metadata(key, value) VALUES ('restore_epoch', ?)", (value,))

    def get_content_generation(self) -> "int | None":
        """Read accessor for content_generation. Delegates to the
        module-level `read_content_generation()` helper (shared with
        `is_backup_current()`'s live-side read and `Store.backup_db()`'s
        manifest-stamping read) rather than duplicating the query.
        Deliberately does NOT call `init_schema()` first -- reading a
        possibly-absent counter must never trigger DDL or the
        `cortex_installs` ledger heartbeat as a side effect of a read.
        Returns `None` when the counter has never been bumped (see
        `read_content_generation`'s docstring for why that is a real,
        meaningful, permanent state rather than an error)."""
        return read_content_generation(self.db_path, self._encryption_key)

    def source_state(self, source_path: str) -> tuple[int, int] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT mtime_ns, size FROM source_state WHERE source_path = ?", (source_path,)).fetchone()
            return (int(row["mtime_ns"]), int(row["size"])) if row else None

    def source_states(self, wanted: Iterable[str]) -> dict[str, tuple[int, int]]:
        """`source_state()` for many sources in one read. Rows nobody asked for (another install's, in a shared
        store) are neither kept nor converted."""
        wanted = set(wanted)
        self.init_schema()
        with self.connect() as conn:
            return {
                row["source_path"]: (int(row["mtime_ns"]), int(row["size"]))
                for row in conn.execute("SELECT source_path, mtime_ns, size FROM source_state")
                if row["source_path"] in wanted
            }

    def set_source_state(self, source_path: str, *, mtime_ns: int, size: int, indexed_at: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO source_state(source_path, mtime_ns, size, indexed_at) VALUES (?, ?, ?, ?)",
                (source_path, mtime_ns, size, indexed_at),
            )

    def upsert(self, items: Iterable[tuple[Chunk, list[float]]]) -> int:
        self.init_schema()
        if self._active_schema in (2, 3, 4, 5, 6, 7, 8):  # v3/v4/v5/v6 use _upsert_v2 with BM25 gating
            return self._upsert_v2(items)
        return self._upsert_v1(items)

    def delete_by_source(self, source_path: str) -> int:
        self.init_schema()
        if self._active_schema in (2, 3, 4, 5, 6, 7, 8):
            return self._delete_by_source_v2(source_path)
        return self._delete_by_source_v1(source_path)

    def list_indexed_sources(self) -> list[str]:
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute("SELECT source_path FROM source_state WHERE source_path NOT LIKE 'memory:%'").fetchall()
            return [str(row[0]) for row in rows]

    def delete_source_state(self, source_path: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute("DELETE FROM source_state WHERE source_path = ?", (source_path,))

    # -------------------------------------------------------------------------
    # AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124): the
    # Forget-record capability. See Todo's design record
    # .protocol-state/pending-appends/2026-09-09-todo-AMD14-2-design.md §1-4
    # for the full rationale.
    # -------------------------------------------------------------------------

    def count_refs_for_source(self, source_path: str) -> int:
        """Preview-count helper (AMD14-2 §5a): the number of content_refs
        rows for source_path -- the EXACT SAME WHERE clause forget_source's
        own delete step uses below, so a preview call and the subsequent
        execute call can only disagree under a genuine concurrent write
        (disclosed race, not a security defect -- worst case is a UI
        showing a briefly stale number; the actual delete always reports
        its own real, freshly-measured count).

        Read-side: fails OPEN on a pre-v8 store (returns the real count
        computed from content_refs, which exists on every schema >= 2 --
        this method needs no schema-8 gate at all, unlike forget_source's
        own write-side preflight, because content_refs predates v8 by six
        schema generations and this call never touches forgotten_sources).
        """
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM content_refs WHERE storage_key = ?", (source_path,)
            ).fetchone()
        return int(row[0]) if row else 0

    def forgotten_sources(self) -> set[str]:
        """D124 tombstone read. Returns the full set of tombstoned
        source_path strings.

        Fail-OPEN on a pre-v8 store: an empty set (nothing is tombstoned
        yet) rather than SchemaMismatchError, so ordinary `brain index`
        runs on a not-yet-migrated install are never broken by this call --
        only forget_source()/un_forget_source() (the write side) are
        fail-closed on schema (see their own docstrings). Reads the whole
        table into a Python set once per caller, matching
        list_indexed_sources()'s own established "scan the small table into
        a set" precedent -- ingest.py's discovery walk calls this ONCE per
        index run, never per file.
        """
        self.init_schema()
        if self._active_schema < 8:
            return set()
        with self.connect() as conn:
            rows = conn.execute("SELECT source_path FROM forgotten_sources").fetchall()
        return {str(r[0]) for r in rows}

    def forget_source(
        self,
        source_path: str,
        *,
        reason: str | None = None,
        expected_content_generation: "int | None" = None,
        expected_restore_epoch: "str | None" = None,
    ) -> dict:
        """D124 tombstone write: permanently removes source_path's content
        AND writes the tombstone, inside ONE `BEGIN IMMEDIATE`/`COMMIT`
        transaction, so a crash between the two can never leave content
        gone but the source un-tombstoned (which would let the very next
        `brain index` run silently re-admit it -- a worse outcome than
        doing nothing). This inlines the SAME ref-count/dedup-aware
        row-level logic `_delete_by_source_v2` already uses (content shared
        byte-identically with another still-indexed source is correctly
        left alone) rather than composing two separately-transacted public
        calls -- see design record §1 for the full "why one transaction,
        not two calls" rationale. `delete_source_state()` is deliberately
        NOT called as a second step: `_delete_by_source_v2` already deletes
        `source_state` for the source inside its own transaction, so a
        second call would be a redundant, idempotent no-op for every
        schema v2-v7 install; this method inlines that same step 4 exactly
        once, here.

        Requires schema >= 8 (fail-closed preflight, checked BEFORE any
        BEGIN): Forget is a destructive, security-relevant capability, and
        it is safer for it to be UNAVAILABLE on an un-migrated store than
        to silently degrade -- e.g. deleting content with no tombstone
        protection at all, silently reproducing the exact resurrection bug
        D124 exists to close. Run migrate_v7_to_v8() first.

        Idempotent: calling this twice on the same source_path is safe --
        the second call finds zero content_refs rows (already deleted),
        does nothing destructive, and re-writes the tombstone (INSERT OR
        REPLACE, harmless, refreshes forgotten_at).

        Returns {"source_path": str, "removed_refs": int, "content_purged": int,
        "tombstoned": True}. removed_refs is exactly the number of
        content_refs rows deleted for source_path -- the same number
        count_refs_for_source() reports pre-delete (barring a genuine
        concurrent write). content_purged (<= removed_refs) is the number
        of orphaned content/content_vectors rows actually purged (a hash
        shared with another still-indexed source is correctly NOT counted
        here).

        Graph tables (cortex_entities/cortex_edges, v3+) are NOT touched by
        this method, matching `_delete_by_source_v2`'s own existing
        behavior -- disclosed, open question for a future task (design
        record §1).

        SEC-CORTEXFORGETBM25-9.13.0-P2-001 (v9.13.0 AMD10-41, Megumi's
        BUG-FORGETNOEFFECT-9.13.0-001 review §(4b)): `cortex_bm25` (FTS5)
        rows for every ref_id this source's content_refs carried are also
        purged here, via the same `_bm25_delete_many()` batched helper
        `_delete_by_source_v2`/`delete_stale_refs` already use -- BEFORE this
        fix, a "permanently forgotten" source's raw text stayed resident and
        human-readable in the FTS5 index (unreachable via `bm25_search()`,
        which filters stale ref_ids, but readable via a direct SQLite query,
        a backup/export, or `brain doctor`-style tooling). Interaction with
        `un_forget_source()` checked and disclosed: that method never
        restores content (content returns only on a later `brain index` run
        via the normal upsert path), so purging `cortex_bm25` here
        introduces no asymmetry -- there is nothing for un-forget to restore
        on the BM25 side either, exactly as there is nothing for it to
        restore on the content/content_vectors side today.

        `expected_content_generation` (ISS-BACKUPFRESHRACE-9.13.0-001 T2,
        v9.13.0 A18-4, Megumi's plan-review M-cond 9): when supplied (an
        `int`, never a caller-asserted bool), this method re-reads the LIVE
        `content_generation` value using the SAME connection, INSIDE the
        SAME `BEGIN IMMEDIATE` transaction, immediately after the lock is
        acquired and BEFORE any `DELETE` executes. If the live value does
        not equal `expected_content_generation`, the transaction is rolled
        back (no partial delete, no tombstone write -- structurally
        impossible, since nothing has been deleted yet at that point) and
        `ContentGenerationRaceError` is raised. This closes Variant B's
        residual TOCTOU window (a concurrent writer landing between an
        inline backup taken by the caller and this transaction's own lock
        acquisition) STRUCTURALLY, not merely by disclosure: the caller
        (`cortex_ui.service.api.forget._forget()`) passes the
        `content_generation` value ITS OWN just-taken-or-confirmed-current
        inline backup reflects; a mismatch here proves that backup no
        longer describes the live state, and this method refuses to delete
        against it. `None` (the default) skips this check entirely --
        every EXISTING caller (there is exactly one path-independent
        caller today, the CLI, which has no equivalent backup-freshness
        contract) is unaffected. Costs exactly one indexed `SELECT` inside
        a lock this method already acquires -- no second filesystem copy,
        no extended lock-hold duration (Megumi's review §1.1: "not Variant
        A's cost, not its layering violation")."""
        self.init_schema()
        if self._active_schema < 8:
            raise SchemaMismatchError(
                f"forget_source requires schema v8 (the forgotten_sources "
                f"tombstone table); this store is at schema v{self._active_schema}. "
                f"Run migrate_v7_to_v8() first."
            )
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if expected_content_generation is not None:
                    _row = conn.execute(
                        "SELECT value FROM metadata WHERE key = 'content_generation'"
                    ).fetchone()
                    try:
                        _live_generation = int(_row[0]) if _row is not None else None
                    except (TypeError, ValueError):
                        _live_generation = None
                    if _live_generation != expected_content_generation:
                        raise ContentGenerationRaceError(
                            "content_generation changed since the caller's backup was "
                            f"taken (expected {expected_content_generation!r}, live "
                            f"{_live_generation!r}) -- a concurrent writer landed between "
                            "the inline backup and this transaction's lock acquisition; "
                            "refusing to delete against a backup that may not reflect "
                            "the live state"
                        )

                if expected_restore_epoch is not None:
                    row = conn.execute("SELECT value FROM metadata WHERE key = 'restore_epoch'").fetchone()
                    live_epoch = "" if row is None else row[0]
                    if live_epoch != expected_restore_epoch:
                        raise ContentGenerationRaceError(
                            "restore_epoch changed since the caller's backup was taken; "
                            "refusing to delete against a backup for another restore epoch"
                        )

                # 1. Find all content_hashes AND ref_ids referenced by this
                #    source, in ONE pass over content_refs (mirrors
                #    _delete_by_source_v2 step 1 exactly, including its
                #    AMD15-1-R3 single-pass merge -- collecting ref_ids here
                #    is what step 3b below needs, and both lists must be
                #    resolved BEFORE the content_refs DELETE in step 2 removes
                #    the rows they're read from).
                hashes: list[str] = []
                ref_ids_for_source: list[str] = []
                for row in conn.execute(
                    "SELECT content_hash, ref_id FROM content_refs WHERE storage_key = ?",
                    (source_path,),
                ).fetchall():
                    hashes.append(row[0])
                    ref_ids_for_source.append(row[1])

                # 2. Delete all content_refs for this source.
                cur = conn.execute(
                    "DELETE FROM content_refs WHERE storage_key = ?", (source_path,)
                )
                removed_refs = int(cur.rowcount or 0)

                # 3. For each affected content_hash, delete content + vector
                #    ONLY when the ref_count hits 0 (NOT EXISTS anti-join --
                #    O(index lookup), never an N×M scan, same as
                #    _delete_by_source_v2).
                content_purged = 0
                for ch in hashes:
                    orphan = conn.execute(
                        "SELECT NOT EXISTS (SELECT 1 FROM content_refs WHERE content_hash = ?)",
                        (ch,),
                    ).fetchone()[0]
                    if orphan:
                        vector_rowid_row = conn.execute(
                            "SELECT vector_rowid FROM content WHERE content_hash = ?", (ch,)
                        ).fetchone()
                        if vector_rowid_row is not None:
                            conn.execute(
                                "DELETE FROM content_vectors WHERE rowid = ?",
                                (int(vector_rowid_row[0]),),
                            )
                        conn.execute("DELETE FROM content WHERE content_hash = ?", (ch,))
                        content_purged += 1

                # 3b. SEC-CORTEXFORGETBM25-9.13.0-P2-001: purge cortex_bm25
                #     rows for every ref_id this source's content_refs
                #     carried -- mirrors _delete_by_source_v2's own step 3b
                #     (AMD15-1-R2, P2-003) exactly, using the same batched
                #     _bm25_delete_many() helper. Runs INSIDE this method's
                #     single BEGIN IMMEDIATE/COMMIT transaction (see the
                #     docstring's "why one transaction, not two calls"
                #     rationale above), so a ContentGenerationRaceError
                #     rollback earlier in this method undoes this delete too
                #     -- there is no separate commit boundary for it to
                #     survive across. Without this, a "permanently forgotten"
                #     source's raw text stayed resident and human-readable in
                #     the FTS5 index (CWE-459, Incomplete Cleanup) -- see
                #     Megumi's BUG-FORGETNOEFFECT-9.13.0-001 review §(4b).
                if self._active_schema >= 3 and self._bm25_available:
                    self._bm25_delete_many(conn, ref_ids_for_source)

                # 4. Always clean up source_state for this source (mirrors
                #    _delete_by_source_v2 step 4 -- deliberately NOT a second
                #    call to delete_source_state(), see docstring above).
                conn.execute(
                    "DELETE FROM source_state WHERE source_path = ?", (source_path,)
                )

                # 5. The D124 tombstone write, in the SAME transaction as the
                #    delete above -- this is the whole point of inlining
                #    rather than composing two public calls (design §1).
                conn.execute(
                    "INSERT OR REPLACE INTO forgotten_sources(source_path, forgotten_at, reason) "
                    "VALUES (?, ?, ?)",
                    (source_path, now, reason),
                )

                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: bump the freshness
                # counter iff content_refs/content_vectors/content were
                # actually mutated above -- an idempotent no-op call (source
                # already forgotten, zero refs found) only re-writes the
                # tombstone and must NOT bump (M-cond 8's own reasoning
                # applies identically here: no content actually changed).
                if removed_refs or content_purged:
                    self._bump_content_generation(conn)

                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return {
            "source_path": source_path,
            "removed_refs": removed_refs,
            "content_purged": content_purged,
            "tombstoned": True,
        }

    def un_forget_source(self, source_path: str) -> bool:
        """D124 un-forget: removes the tombstone row only. Does NOT
        re-insert any content -- it only makes source_path ELIGIBLE for the
        discovery walk again (content actually returns only on the next
        `brain index` run that still finds the file on disk). Idempotent:
        un-forgetting an already-not-forgotten source is a harmless no-op
        returning False, never an error.

        Requires schema >= 8 (same preflight as forget_source, for
        consistency -- there is nothing to un-forget on a store that has
        never had the tombstone table).

        Returns True iff a tombstone row actually existed and was removed.

        ISS-BACKUPFRESHRACE-9.13.0-001 / Megumi's plan-review M-cond 8
        (DELIBERATE, do not "fix" this): this method does NOT call
        `self._bump_content_generation()`. A tombstone flip touches only
        `forgotten_sources`, never `content_refs`/`content_vectors`/
        `content` -- content does not return until a LATER `brain index`
        run, which mutates `content_refs` and correctly bumps the counter
        through the normal content-mutation path. Bumping here would widen
        the set of operations that force a fresh backup with no
        corresponding reduction in the asymmetric risk the counter exists to
        bound (a tombstone is reversible and already carried by whole-file
        backup/restore). This is Megumi's explicit ruling
        (.protocol-state/pending-appends/2026-09-15-megumi-ISS-BACKUPFRESHRACE-review.md
        S1.4), not an oversight.
        """
        self.init_schema()
        if self._active_schema < 8:
            raise SchemaMismatchError(
                f"un_forget_source requires schema v8; this store is at "
                f"schema v{self._active_schema}. Run migrate_v7_to_v8() first."
            )
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM forgotten_sources WHERE source_path = ?", (source_path,)
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def source_types_for_prefix(self, prefix: str) -> dict[str, str]:
        """FEAT-RECORDROTATION-9.13.0-001 (spec s10): {storage_key: source_type}
        for every source whose UNSCOPED relative path starts with `prefix`
        (the scope prefix '@<install>/' is stripped for matching, mirroring
        ingest._belongs_to_scope's key shape).

        SEC-RECORDROTATION-9.13.0-016 (Megumi A9.10 review, Finding 2, CWE-697):
        scope-prefix stripping is gated on the canonical _SCOPED_PREFIX_RE
        ("@<12-lowercase-hex>/", the CODE-001 v9.3.3 convention), NEVER the
        naive `key.startswith("@")`. A bare leading "@" is not proof of a
        scoped key -- a legitimate UNSCOPED repo-relative path can itself
        start with "@" (e.g. "@team/x.md"), and the naive check would
        mis-strip it, corrupting the prefix match.
        """
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT storage_key, source_type FROM content_refs").fetchall()
        out: dict[str, str] = {}
        for row in rows:
            key, st = str(row[0]), str(row[1])
            rel = key.split("/", 1)[1] if _SCOPED_PREFIX_RE.match(key) else key
            if rel.startswith(prefix):
                out[key] = st
        return out

    def reclassify_source_type(self, storage_key: str, source_type: str) -> int:
        """FEAT-RECORDROTATION-9.13.0-001 (REQ-23): re-tag ONE source's
        source_type in place (e.g. 'archive' -> 'archive_recent' or back).
        A pure metadata UPDATE -- never touches content/embeddings, so a
        demotion/promotion never re-chunks or re-embeds. Returns rows updated
        (0 or 1 for a single storage_key)."""
        self.init_schema()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE content_refs SET source_type = ? WHERE storage_key = ?",
                (source_type, storage_key),
            )
            return cur.rowcount

    def search(self, vector: list[float], *, k: int = 5, trust: list[str] | None = None) -> list[dict]:
        self.init_schema()
        trust = trust or ["trusted", "semi", "untrusted"]
        placeholders = ",".join("?" for _ in trust)

        if self._active_schema in (2, 3, 4, 5, 6, 7, 8):  # v3/v4/v5/v6 search uses the same v2 vector path
            results = self._search_v2(vector, k=k, trust=trust, placeholders=placeholders)
            # WI-S3-4 (v9.7.0): update last_recalled_at on result chunks.
            # Only when lru_eviction_enabled=True AND schema v4 (column present).
            # S3-RISK-004: disabled by default (privacy).
            if self._lru_eviction_enabled and self._active_schema >= 4 and results:
                self._update_last_recalled_at([r["id"] for r in results])
            return results

        # v1 legacy path
        # PERF (v9.3.4): replace the count() round-trip with a cheaper existence check.
        with self.connect() as conn:
            _exists = conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
        if _exists is None:
            raise QueryUnavailable("Cortex DB is empty; run index first")
        if self.vector_backend == "sqlite_vec":
            return self._search_sqlite_vec_v1(vector, k=k, trust=trust, placeholders=placeholders)
        return self._search_stub_v1(vector, k=k, trust=trust, placeholders=placeholders)

    def _update_last_recalled_at(self, ref_ids: list[str]) -> None:
        """WI-S3-4 (v9.7.0): Write last_recalled_at = now for each ref_id in ref_ids.

        Called ONLY when lru_eviction_enabled=True AND _active_schema >= 4.
        Fail-soft: any write error is logged as WARNING and silently swallowed —
        LRU tracking must never break a search call.
        S3-RISK-004: this is a new data-collection surface; opt-in only.
        """
        if not ref_ids:
            return
        # AMD10-102a1 (ISS-BACKUPADVISORYSTALL-9.13.0-001): advisory write, skipped
        # (and counted) while an in-process COPY/REPLACE hold exists -- see
        # cortex/advisory.py. The stamp is a timestamp; losing one costs nothing.
        from . import advisory as _advisory

        if _advisory.suspended():
            _advisory.note_skip("recall_stamp")
            return
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            placeholders = ",".join("?" for _ in ref_ids)
            with self.connect() as conn:
                conn.execute(
                    f"UPDATE content_refs SET last_recalled_at = ? WHERE ref_id IN ({placeholders})",
                    (now, *ref_ids),
                )
        except Exception as exc:
            _log.warning("LRU: failed to update last_recalled_at for %d chunks: %s", len(ref_ids), exc)

    # -------------------------------------------------------------------------
    # WI-S3-2/S3-3: Storage elasticity — size probe and eviction engine (v9.7.0)
    # -------------------------------------------------------------------------

    def _db_size_mb(self) -> float:
        """WI-S3-2 (Stage 3 Phase 1, v9.7.0): Return the on-disk DB size in MB.

        Used by ingest.index() to decide whether eviction should run after indexing.

        SEC-UNIFIED-005 P3: OSError is silently swallowed and returns 0.0 (accepted
        residual: caller sees 0 MB, skips eviction rather than crashing the index run).
        """
        try:
            return os.path.getsize(self.db_path) / (1024 * 1024)
        except OSError:
            return 0.0

    def _evict_to_budget(
        self,
        conn: sqlite3.Connection,
        target_mb: float,
        dry_run: bool = False,
    ) -> dict:
        """WI-S3-3 (Stage 3 Phase 1, v9.7.0): Evict content_refs to bring DB under target_mb.

        SAFETY-CRITICAL (S3-RISK-001 — NON-NEGOTIABLE, ABSOLUTE):
          NEVER evict source_type='protected' (live dev-notes/security-review/domain.record).
          NEVER evict source_type='archive_recent' (newest chain link per record --
            chain.jsonl tail, NEVER filesystem mtime -- FEAT-RECORDROTATION-9.13.0-001,
            REQ-22/23; set by ingest._reclassify_archive_recent()'s post-index re-tag pass).
          NEVER evict trust='trusted' (canonical protocol material).
          NEVER evict any chunk whose storage_key matches self._include_protected paths.
          These constraints are hard-coded and cannot be overridden by config.

        S3-RISK-002: if still over budget after exhausting all evictable tiers, log an
        advisory warning and RETURN — do NOT loop, do NOT crash, do NOT touch never-evict set.

        Priority order (oldest recorded_date ASC within each tier):
          1. source_type='archive' AND trust != 'trusted' (cold archives — evict first;
             'archive_recent' is excluded by construction, it never matches source_type='archive')
          2. trust='untrusted' AND source_type NOT IN ('protected','archive','archive_recent')
          3. trust='semi'    AND source_type NOT IN ('protected','archive','archive_recent')
          4. LRU within tiers 1-3 (ONLY if self._lru_eviction_enabled — S3-RISK-004)

        dry_run=True: count evictable chunks without deleting anything.

        Returns:
          {
            evicted_count:     int,
            evicted_mb_estimate: float,
            tiers_used:        list[str],
          }
        """
        # Build the set of protected storage_keys from self._include_protected.
        # These are stored as repo-relative paths; we match prefix-style against storage_key.
        # NOTE: conn is passed in for the read queries. _delete_by_source_v2 opens its own
        # connection (BEGIN IMMEDIATE) for actual deletes — this is intentional.

        evicted_count = 0
        evicted_mb_estimate = 0.0
        tiers_used: list[str] = []

        # Pre-compute an estimate of bytes per chunk for mb accounting.
        # This is a rough heuristic — actual VACUUM savings may differ.
        try:
            total_refs = int(conn.execute("SELECT COUNT(*) FROM content_refs").fetchone()[0])
            current_size_mb = self._db_size_mb()
            bytes_per_chunk = (current_size_mb * 1024 * 1024 / total_refs) if total_refs > 0 else 4096
        except Exception:
            bytes_per_chunk = 4096

        def _still_over_budget() -> bool:
            # WI-CR-3 (v9.7.2): Use estimate-based accounting in BOTH dry_run and live
            # modes.  SQLite does not reclaim disk pages until VACUUM, so the live
            # _db_size_mb() never decreases mid-loop — using it caused the eviction
            # loop to over-delete ALL evictable content even when only a small fraction
            # needed removal.  The estimate (current_size_mb minus accumulated
            # evicted_mb_estimate) accurately reflects how much storage will be freed
            # once compact() runs VACUUM after eviction.
            return (current_size_mb - evicted_mb_estimate) > target_mb

        def _protected_key_check(storage_key: str) -> bool:
            """Return True if storage_key is a protected path (never evict)."""
            for protected in self._include_protected:
                # Match exact or prefix (e.g. ".protocol-state/dev-notes.md")
                if storage_key == protected or storage_key.startswith(protected + "/"):
                    return True
            return False

        # SEC-ELAST-001 (v9.7.0 Phase 2): SQL-level include_protected guard.
        # Defense-in-depth on top of the Python _protected_key_check filter.
        # Build a parameterized NOT IN / NOT LIKE clause from self._include_protected.
        # When include_protected is empty (most prod cases), no extra clause is added.
        def _protected_sql_clause() -> tuple[str, list]:
            """Return (extra_where_clause, params) to exclude protected storage_keys.

            For each protected path P we exclude exact match (storage_key = P) AND
            prefix match (storage_key LIKE 'P/%').  Built as a list of NOT conditions
            joined by AND so the planner can use the storage_key index.
            Returns ('', []) when include_protected is empty (zero overhead).

            SEC-ELAST-002 (v9.7.1): escape `%`, `_`, and `\\` in the path before
            binding to prevent LIKE wildcard over-matching on protected paths that
            contain these characters.  ESCAPE '\\' is added to each NOT LIKE predicate.
            """
            if not self._include_protected:
                return "", []

            def _like_escape(s: str) -> str:
                """Escape LIKE special chars in s for use with ESCAPE '\\'."""
                return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

            conditions: list[str] = []
            params: list[str] = []
            for p in self._include_protected:
                p_esc = _like_escape(p)
                conditions.append("(storage_key != ? AND storage_key NOT LIKE ? ESCAPE '\\')")
                params.append(p)
                params.append(p_esc + "/%")
            clause = " AND " + " AND ".join(conditions)
            return clause, params

        def _get_evictable_by_tier(tier_name: str) -> list[str]:
            """Return ordered list of storage_keys to evict for the given tier.

            SEC-ELAST-001: SQL-level include_protected guard is applied at query time
            (defense-in-depth).  The Python _protected_key_check guard below is retained
            as the primary safety net (S3-RISK-001).
            """
            sql_guard, guard_params = _protected_sql_clause()
            if tier_name == "archive":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key
                    FROM content_refs
                    WHERE source_type = 'archive'
                      AND trust != 'trusted'
                      {sql_guard}
                    ORDER BY recorded_date ASC
                    """,
                    guard_params,
                ).fetchall()
            elif tier_name == "untrusted":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key
                    FROM content_refs
                    WHERE trust = 'untrusted'
                      AND source_type NOT IN ('protected', 'archive', 'archive_recent')
                      {sql_guard}
                    ORDER BY recorded_date ASC
                    """,
                    guard_params,
                ).fetchall()
            elif tier_name == "semi":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key
                    FROM content_refs
                    WHERE trust = 'semi'
                      AND source_type NOT IN ('protected', 'archive', 'archive_recent')
                      {sql_guard}
                    ORDER BY recorded_date ASC
                    """,
                    guard_params,
                ).fetchall()
            else:
                rows = []

            keys: list[str] = []
            for row in rows:
                skey = str(row[0])
                # S3-RISK-001: primary Python guard (double-check after SQL guard).
                if _protected_key_check(skey):
                    continue
                keys.append(skey)
            return keys

        def _get_evictable_lru_by_tier(tier_name: str) -> list[str]:
            """Return storage_keys ordered by LRU (last_recalled_at ASC, NULLs first).

            SEC-ELAST-001: SQL-level include_protected guard applied here too.
            """
            sql_guard, guard_params = _protected_sql_clause()
            if tier_name == "archive":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key,
                      COALESCE(last_recalled_at, '1970-01-01') AS lru_ts
                    FROM content_refs
                    WHERE source_type = 'archive'
                      AND trust != 'trusted'
                      {sql_guard}
                    ORDER BY lru_ts ASC
                    """,
                    guard_params,
                ).fetchall()
            elif tier_name == "untrusted":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key,
                      COALESCE(last_recalled_at, '1970-01-01') AS lru_ts
                    FROM content_refs
                    WHERE trust = 'untrusted'
                      AND source_type NOT IN ('protected', 'archive', 'archive_recent')
                      {sql_guard}
                    ORDER BY lru_ts ASC
                    """,
                    guard_params,
                ).fetchall()
            elif tier_name == "semi":
                rows = conn.execute(
                    f"""
                    SELECT DISTINCT storage_key,
                      COALESCE(last_recalled_at, '1970-01-01') AS lru_ts
                    FROM content_refs
                    WHERE trust = 'semi'
                      AND source_type NOT IN ('protected', 'archive', 'archive_recent')
                      {sql_guard}
                    ORDER BY lru_ts ASC
                    """,
                    guard_params,
                ).fetchall()
            else:
                rows = []

            keys: list[str] = []
            for row in rows:
                skey = str(row[0])
                # Primary Python guard retained (S3-RISK-001).
                if _protected_key_check(skey):
                    continue
                keys.append(skey)
            return keys

        # Determine ordering function: LRU (when enabled) or recorded_date (default)
        _get_evictable = (
            _get_evictable_lru_by_tier
            if self._lru_eviction_enabled and self._active_schema >= 4
            else _get_evictable_by_tier
        )

        # Priority order: archive → untrusted → semi
        for tier in ("archive", "untrusted", "semi"):
            if not _still_over_budget():
                break

            keys = _get_evictable(tier)
            if not keys:
                continue

            tier_used = False
            for skey in keys:
                if not _still_over_budget():
                    break

                # Count chunks for this source_key
                chunk_count = int(conn.execute(
                    "SELECT COUNT(*) FROM content_refs WHERE storage_key = ?", (skey,)
                ).fetchone()[0])

                if dry_run:
                    evicted_count += chunk_count
                    evicted_mb_estimate += (chunk_count * bytes_per_chunk) / (1024 * 1024)
                    tier_used = True
                else:
                    try:
                        removed = self._delete_by_source_v2(skey)
                        if removed > 0:
                            evicted_count += removed
                            evicted_mb_estimate += (removed * bytes_per_chunk) / (1024 * 1024)
                            tier_used = True
                    except Exception as exc:
                        _log.warning(
                            "eviction: failed to delete source %r — skipping (%s)", skey, exc
                        )

            if tier_used:
                tiers_used.append(tier)

        # S3-RISK-002: if still over budget after exhausting all evictable tiers,
        # log advisory and return — NEVER touch the never-evict set.
        if _still_over_budget() and not dry_run:
            _log.warning(
                "Cortex eviction: DB (%.1f MB) still exceeds budget (%.1f MB) after "
                "evicting all evictable content. Protected/trusted chunks cannot be "
                "evicted. Increase storage_budget_mb or remove data manually.",
                self._db_size_mb(),
                target_mb,
            )

        # RISK-RECOVERY-R1-003 / R1b Task 1 Step 5b: re-baseline the high-water DOWN
        # after an intentional eviction shrink so data-intact gate doesn't self-brick.
        # Only re-baseline when actual deletions occurred (non-dry_run, evicted_count > 0).
        #
        # SEC-R1B-B1-005: Open a FRESH connection for the re-baseline read.
        # The candidate-query `conn` above may be on a stale WAL snapshot and would
        # NOT see the rows committed by _delete_by_source_v2()'s own BEGIN IMMEDIATE
        # transaction, causing reset_high_water to write the PRE-eviction count and
        # wrongly blocking a later --repair-schema-marker.  A fresh connection always
        # sees the latest committed state.
        if not dry_run and evicted_count > 0:
            try:
                from . import recovery as _recovery
                with self.connect() as _rb_conn:
                    _recovery.reset_high_water(_rb_conn, self.db_path.parent)
            except Exception:
                pass  # re-baseline is advisory; never block eviction

        return {
            "evicted_count": evicted_count,
            "evicted_mb_estimate": evicted_mb_estimate,
            "tiers_used": tiers_used,
        }

    # -------------------------------------------------------------------------
    # WI-S3-6 (Stage 3 Phase 2, v9.7.0): Compaction — orphan sweep + VACUUM
    # -------------------------------------------------------------------------

    def compact(
        self,
        dry_run: bool = False,
        lock_path: "Path | None" = None,
        data_dir: "Path | None" = None,
        backup_retention_count: int = 3,
        lock_stale_seconds: int = _INDEX_LOCK_STALE_SECONDS,
    ) -> dict:
        """Sweep orphaned content rows (no surviving content_refs) and VACUUM.

        An "orphan" is a content/content_vectors row whose content_hash has zero
        entries in content_refs.  This arises after _delete_by_source_v2() removes
        refs but a concurrent or aborted ingest left content rows without refs.

        S3-RISK-003: If lock_path is provided and exists, abort immediately with
        aborted_lock_held=True and 0 deletions.  The caller (brain compact CLI)
        passes db_dir/index.lock.

        SEC-UNIFIED-004 (P2): VACUUM may raise sqlite3.OperationalError when another
        connection holds the DB (e.g. a concurrent reader on WAL mode).  This is
        caught and logged as an advisory — compact() NEVER raises due to VACUUM.

        SEC-CORTEX-ACCESS-009 (v9.7.1): when data_dir is provided and orphan rows
        will be deleted (non-dry-run, non-locked), a backup is written to
        <data_dir>/backups/ before deletion. Backup failure is fail-soft.
        After compaction, run_integrity_check() is called; the result is included
        in the return dict under "integrity_check".

        Args:
            dry_run:               Count orphans without deleting.
            lock_path:             Path to an index.lock file.  If it exists, abort.
            data_dir:              External Cortex data directory for backup + integrity-flag.
                                   When None, backup and integrity-flag write are skipped.
            backup_retention_count: Max backups to keep (default 3).

        Returns dict:
            {
              "orphan_content_rows_deleted": int,
              "freed_mb_estimate":           float,
              "before_mb":                   float,
              "after_mb":                    float,
              "dry_run":                     bool,
              "aborted_lock_held":           bool,   # True iff aborted due to lock
              "integrity_check":             dict,   # run_integrity_check() result (when data_dir set)
            }
        """
        # S3-RISK-003: abort if index.lock is held.
        # WI-CX-1 (v9.7.2): stale locks (mtime older than lock_stale_seconds, default
        # 600 s — matching session_monitor._CORTEX_LOCK_STALE_SECONDS) are reaped
        # before the abort check.  A real, in-progress indexer cannot hold a lock
        # longer than ~30 s (hook timeout), so 600 s is a safe staleness threshold.
        # The reap is best-effort: on failure we still abort to avoid data races.
        if lock_path is not None and lock_path.exists():
            import time as _time
            lock_age = 0.0  # WI-CX-1-RACE: always defined; prevents UnboundLocalError
            try:
                lock_age = _time.time() - lock_path.stat().st_mtime
                # AMD10-102a1: age AND a dead holder (a hung but live indexer is never reaped)
                lock_is_stale = _index_lock_is_stale(lock_path, lock_stale_seconds)
            except Exception:
                lock_is_stale = False

            if lock_is_stale:
                try:
                    if not _index_lock_reap(lock_path, lock_stale_seconds, None):
                        raise RuntimeError("the stale-lock reap did not remove the lock (a live or unverifiable holder, or no arbiter)")
                    _log.warning(
                        "compact: reaped stale index.lock at %s (age=%.0fs > threshold=%ds) "
                        "(WI-CX-1, S3-RISK-003)",
                        lock_path,
                        lock_age,
                        lock_stale_seconds,
                    )
                    # Lock removed — proceed with compact as if it was never held.
                except Exception as exc:
                    _log.warning(
                        "compact: stale index.lock at %s could not be reaped (%s) — "
                        "aborting compact (S3-RISK-003)", lock_path, exc
                    )
                    before_mb = self._db_size_mb()
                    return {
                        "orphan_content_rows_deleted": 0,
                        "freed_mb_estimate": 0.0,
                        "before_mb": before_mb,
                        "after_mb": before_mb,
                        "dry_run": dry_run,
                        "aborted_lock_held": True,
                    }
            else:
                _log.warning(
                    "compact: index.lock held at %s (age=%.0fs) — aborting compact "
                    "(S3-RISK-003)", lock_path, lock_age
                )
                before_mb = self._db_size_mb()
                return {
                    "orphan_content_rows_deleted": 0,
                    "freed_mb_estimate": 0.0,
                    "before_mb": before_mb,
                    "after_mb": before_mb,
                    "dry_run": dry_run,
                    "aborted_lock_held": True,
                }

        # Ensure schema exists before operating (safe on a fresh/empty DB).
        self.init_schema()

        before_mb = self._db_size_mb()
        orphan_count = 0

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            # Find all content_hash values that have no surviving content_refs.
            # NOT EXISTS is O(index lookup) — avoids N×M full scan.
            orphan_rows = conn.execute(
                """
                SELECT c.content_hash, c.vector_rowid
                FROM content c
                WHERE NOT EXISTS (
                    SELECT 1 FROM content_refs cr
                    WHERE cr.content_hash = c.content_hash
                )
                """
            ).fetchall()

            if dry_run:
                # Estimate freed MB based on current per-row average.
                try:
                    total_content = int(
                        conn.execute("SELECT COUNT(*) FROM content").fetchone()[0]
                    )
                    freed_mb_estimate = (
                        (before_mb * len(orphan_rows) / total_content)
                        if total_content > 0
                        else 0.0
                    )
                except Exception:
                    freed_mb_estimate = 0.0

                conn.execute("ROLLBACK")
                return {
                    "orphan_content_rows_deleted": len(orphan_rows),
                    "freed_mb_estimate": freed_mb_estimate,
                    "before_mb": before_mb,
                    "after_mb": before_mb,
                    "dry_run": True,
                    "aborted_lock_held": False,
                }

            # SEC-CORTEX-ACCESS-009: pre-op backup before any deletion (fail-soft).
            if data_dir is not None:
                self.backup_db(
                    self.db_path, data_dir, backup_retention_count, encryption_key=self._encryption_key
                )

            # Real deletion: remove vector rows then content rows.
            for ch, vrid in orphan_rows:
                if vrid is not None:
                    conn.execute(
                        "DELETE FROM content_vectors WHERE rowid = ?", (int(vrid),)
                    )
                conn.execute(
                    "DELETE FROM content WHERE content_hash = ?", (ch,)
                )
                orphan_count += 1

            # ISS-BACKUPFRESHRACE-9.13.0-001 T1: compact() only ever deletes
            # orphaned content_vectors/content rows (rows with ZERO surviving
            # content_refs by construction -- see the NOT EXISTS query
            # above), so it never changes WHICH content is reachable from
            # content_refs. It still changes the DB's on-disk content
            # byte-for-byte, so it bumps like every other content_vectors
            # mutation site, guarded on orphan_count so a no-op compact
            # (nothing orphaned) does not bump.
            if orphan_count:
                self._bump_content_generation(conn)

            conn.execute("COMMIT")

            # RISK-RECOVERY-R1-003 / R1b Task 1 Step 5b: re-baseline the high-water DOWN
            # after a compact() shrink so the data-intact gate doesn't self-brick.
            # Only when actual deletions occurred (orphan_count > 0).
            #
            # SEC-R1B-B1-001 (clarifying comment): The trigger here is orphan_count > 0,
            # meaning compact() deleted orphaned `content` rows.  compact() does NOT
            # directly shrink `content_refs`; the gate that data_intact checks measures
            # content_refs rows.  This re-baseline is therefore a no-op-by-design in
            # the current implementation — the content_refs count is unchanged by
            # compact().  It is retained as a defensive hook: if a future extension
            # causes compact() to also prune content_refs, the re-baseline will
            # automatically protect against a self-brick without any further changes.
            # Note: the conn here is used BEFORE the VACUUM (COMMIT already ran above),
            # so it sees the just-deleted content rows — but content_refs is unchanged,
            # making this safe to use the same conn (no stale-WAL concern for this site).
            if orphan_count > 0:
                try:
                    from .recovery import reset_high_water as _reset_hw
                    _reset_hw(conn, self.db_path.parent)
                except Exception:
                    pass  # re-baseline is advisory; never block compaction

        # VACUUM reclaims freed pages.
        # SEC-UNIFIED-004: _compact_vacuum() handles the try/except internally.
        # Outer try/except here defends against unexpected exceptions from overrides
        # (e.g. test monkeypatching) so compact() NEVER raises due to VACUUM.
        try:
            self._compact_vacuum()
        except Exception as exc:
            _log.warning(
                "compact: _compact_vacuum raised unexpectedly (fail-soft) — %s", exc
            )

        after_mb = self._db_size_mb()
        freed_mb = max(0.0, before_mb - after_mb)

        result: dict = {
            "orphan_content_rows_deleted": orphan_count,
            "freed_mb_estimate": freed_mb,
            "before_mb": before_mb,
            "after_mb": after_mb,
            "dry_run": False,
            "aborted_lock_held": False,
        }

        # SEC-CORTEX-ACCESS-009: post-compact integrity check (fail-soft).
        if data_dir is not None:
            ic_result = self.run_integrity_check(data_dir=data_dir)
            result["integrity_check"] = ic_result
        else:
            # Always include integrity_check key, even without data_dir
            ic_result = self.run_integrity_check(data_dir=None)
            result["integrity_check"] = ic_result

        return result

    def _compact_vacuum(self) -> None:
        """SEC-UNIFIED-004 (v9.7.0): Issue VACUUM to reclaim freed pages.

        Isolated as a method so tests can monkeypatch it to simulate
        OperationalError without patching sqlite3 globally.

        NEVER raises — OperationalError (e.g. DB locked by concurrent reader in
        WAL mode) is caught and logged as an advisory warning (fail-soft).
        """
        try:
            with self.connect() as vconn:
                vconn.execute("VACUUM")
        except Exception as exc:
            _log.warning(
                "compact: VACUUM failed (advisory, ignored) — %s "
                "(SEC-UNIFIED-004: VACUUM OperationalError is fail-soft)", exc
            )

    # -------------------------------------------------------------------------
    # SEC-CORTEXBM25ORPHAN-9.13.0-P3-001 (ISS-BM25ORPHANS-9.13.0-001, train row
    # AMD10-47, USER D152): one-time sweep of pre-existing cortex_bm25 orphans.
    # -------------------------------------------------------------------------

    def sweep_bm25_orphans(
        self,
        dry_run: bool = False,
        lock_path: "Path | None" = None,
        data_dir: "Path | None" = None,
        backup_retention_count: int = 3,
        lock_stale_seconds: int = _INDEX_LOCK_STALE_SECONDS,
    ) -> dict:
        """One-time cleanup of `cortex_bm25` rows that have zero matching
        `content_refs.ref_id` -- the historical leak left by the (now fixed)
        `_upsert_v2_one` edited-line-reindex path and `reset_scope_self`
        (SEC-CORTEXBM25ORPHAN-9.13.0-P2-001/-002/-003), measured at 13,329
        orphaned rows out of 30,085 on the live store before this fix. Those
        two write paths are fixed at their source above -- this sweep only
        cleans up rows ALREADY orphaned before the fix landed; it never
        creates new ones and is safe to run repeatedly (idempotent by
        construction -- a second run finds zero rows and is a no-op).

        Mirrors `compact()`'s own contract almost verbatim (Todo's design
        `.protocol-state/pending-appends/
        2026-09-15-todo-ISS-BM25ORPHANS-design.md` §2, Megumi's plan review
        `.protocol-state/pending-appends/
        2026-09-15-megumi-AMD10-47-plan-review.md` approval): the SAME
        S3-RISK-003 lock check-then-abort pattern (stale locks older than
        `lock_stale_seconds` are reaped first), the same dry-run-then-live
        shape, the same before/after size accounting, and the same FTS5
        `integrity-check` special command run after a live sweep.

        Deliberately does **NOT** bump `content_generation` (Megumi's plan
        review ruling on open question 2): the counter's own contract
        (`tests/brain/test_content_generation_bump_guard.py`'s
        `_MUTATED_TABLES`) is scoped to `content_refs`/`content_vectors`
        only. This sweep, by the very definition of "orphan" it uses (a
        `NOT EXISTS` anti-join against `content_refs`), only ever touches
        `cortex_bm25` rows that are ALREADY unreachable from `content_refs`
        -- nothing reachable from `content_refs` changes as a result.

        UNLIKE `compact()`'s own pre-op backup (fail-soft), the LIVE
        (non-dry-run) run of THIS sweep requires `backup_db(...)` to return a
        non-`None` path before any deletion proceeds -- fail-**closed**, a
        deliberate, disclosed asymmetry (Megumi's plan review, open question
        1 ruling): this is a first-time, large (13,329-row measured)
        destructive cleanup against a real production store, and CLAUDE.md's
        Backup and Rollback Requirements already make backup-before-
        destructive-op non-negotiable for exactly this class of operation.
        Raises `RuntimeError` (zero deletions, whole call aborts) if
        `data_dir` is `None` or the backup fails, on a live run with at least
        one orphan to delete. A dry-run, or a live run that finds zero
        orphans, never requires a backup (nothing is or would be deleted).

        Returns dict:
            {
              "bm25_orphan_rows_deleted": int,
              "before_mb":                float,
              "after_mb":                 float,
              "dry_run":                  bool,
              "aborted_lock_held":        bool,   # True iff aborted due to lock
              "fts5_integrity_check":     dict,   # {"ok": bool, "error": str | None}
            }
        """
        # S3-RISK-003 pattern, reused verbatim from compact() (Todo's design
        # §2.3 / Megumi's plan review approval): abort if index.lock is held,
        # reaping a stale one first.
        if lock_path is not None and lock_path.exists():
            import time as _time
            lock_age = 0.0
            try:
                lock_age = _time.time() - lock_path.stat().st_mtime
                # AMD10-102a1: age AND a dead holder (a hung but live indexer is never reaped)
                lock_is_stale = _index_lock_is_stale(lock_path, lock_stale_seconds)
            except Exception:
                lock_is_stale = False

            if lock_is_stale:
                try:
                    if not _index_lock_reap(lock_path, lock_stale_seconds, None):
                        raise RuntimeError("the stale-lock reap did not remove the lock (a live or unverifiable holder, or no arbiter)")
                    _log.warning(
                        "sweep_bm25_orphans: reaped stale index.lock at %s "
                        "(age=%.0fs > threshold=%ds) (S3-RISK-003)",
                        lock_path, lock_age, lock_stale_seconds,
                    )
                except Exception as exc:
                    _log.warning(
                        "sweep_bm25_orphans: stale index.lock at %s could not "
                        "be reaped (%s) -- aborting sweep (S3-RISK-003)",
                        lock_path, exc,
                    )
                    before_mb = self._db_size_mb()
                    return {
                        "bm25_orphan_rows_deleted": 0,
                        "before_mb": before_mb,
                        "after_mb": before_mb,
                        "dry_run": dry_run,
                        "aborted_lock_held": True,
                        "fts5_integrity_check": {"ok": True, "error": None},
                    }
            else:
                _log.warning(
                    "sweep_bm25_orphans: index.lock held at %s (age=%.0fs) -- "
                    "aborting sweep (S3-RISK-003)", lock_path, lock_age,
                )
                before_mb = self._db_size_mb()
                return {
                    "bm25_orphan_rows_deleted": 0,
                    "before_mb": before_mb,
                    "after_mb": before_mb,
                    "dry_run": dry_run,
                    "aborted_lock_held": True,
                    "fts5_integrity_check": {"ok": True, "error": None},
                }

        self.init_schema()
        before_mb = self._db_size_mb()

        if not (self._active_schema >= 3 and self._bm25_available):
            # Nothing to sweep on a pre-v3 schema or when FTS5/bm25 is
            # unavailable -- cortex_bm25 does not exist in that case.
            return {
                "bm25_orphan_rows_deleted": 0,
                "before_mb": before_mb,
                "after_mb": before_mb,
                "dry_run": dry_run,
                "aborted_lock_held": False,
                "fts5_integrity_check": {"ok": True, "error": None},
            }

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            # Same NOT EXISTS anti-join shape as compact()'s own orphan
            # detection query, adapted from content/content_hash to
            # cortex_bm25/ref_id (Todo's design §2.5).
            orphan_ids = [
                str(r[0])
                for r in conn.execute(
                    """
                    SELECT b.ref_id
                    FROM cortex_bm25 b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM content_refs cr WHERE cr.ref_id = b.ref_id
                    )
                    """
                ).fetchall()
            ]

            if dry_run:
                conn.execute("ROLLBACK")
                return {
                    "bm25_orphan_rows_deleted": len(orphan_ids),
                    "before_mb": before_mb,
                    "after_mb": before_mb,
                    "dry_run": True,
                    "aborted_lock_held": False,
                    "fts5_integrity_check": {"ok": True, "error": None},
                }

            if not orphan_ids:
                conn.execute("ROLLBACK")
                return {
                    "bm25_orphan_rows_deleted": 0,
                    "before_mb": before_mb,
                    "after_mb": before_mb,
                    "dry_run": False,
                    "aborted_lock_held": False,
                    "fts5_integrity_check": {"ok": True, "error": None},
                }

            # SEC-CORTEXBM25ORPHAN-9.13.0-P3-001: fail-closed backup
            # requirement for the live run -- asymmetric with compact()'s
            # own fail-soft choice, deliberately (Megumi plan-review ruling,
            # open question 1). Called BEFORE any deletion, exactly like
            # compact()'s own backup call -- the write lock is already held
            # (BEGIN IMMEDIATE above) but nothing has been deleted yet, so
            # the on-disk db file backup_db() copies is still byte-identical
            # to the pre-transaction committed state.
            if data_dir is None:
                conn.execute("ROLLBACK")
                raise RuntimeError(
                    "sweep_bm25_orphans: data_dir is required for a live "
                    "(non-dry-run) sweep -- a pre-op backup is mandatory "
                    "(fail-closed) before any deletion. Pass dry_run=True to "
                    "preview without a backup."
                )

            backup_path = self.backup_db(
                self.db_path, data_dir, backup_retention_count, encryption_key=self._encryption_key
            )
            if backup_path is None:
                conn.execute("ROLLBACK")
                raise RuntimeError(
                    "sweep_bm25_orphans: pre-op backup failed -- aborting the "
                    "live sweep with ZERO deletions (fail-closed). See "
                    "backup_db's log output for the underlying cause; re-run "
                    "once backups can be written."
                )

            try:
                self._bm25_delete_many(conn, orphan_ids)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        # VACUUM reclaims freed pages -- never raises (fail-soft), same
        # pattern as compact()'s own call.
        try:
            self._compact_vacuum()
        except Exception as exc:
            _log.warning(
                "sweep_bm25_orphans: VACUUM failed (advisory, ignored) — %s", exc
            )

        after_mb = self._db_size_mb()

        # FTS5's own documented built-in consistency check (Todo's design
        # §2.5) -- fail-soft/advisory, never raises out of this call, matching
        # compact()'s own run_integrity_check() posture.
        fts5_check: dict = {"ok": True, "error": None}
        try:
            with self.connect() as ic_conn:
                ic_conn.execute("INSERT INTO cortex_bm25(cortex_bm25) VALUES('integrity-check')")
        except Exception as exc:
            fts5_check = {"ok": False, "error": str(exc)}

        return {
            "bm25_orphan_rows_deleted": len(orphan_ids),
            "before_mb": before_mb,
            "after_mb": after_mb,
            "dry_run": False,
            "aborted_lock_held": False,
            "fts5_integrity_check": fts5_check,
        }

    # -------------------------------------------------------------------------
    # v2 storage methods
    # -------------------------------------------------------------------------

    def _upsert_v2(self, items: Iterable[tuple[Chunk, list[float]]]) -> int:
        """Content-addressed upsert: one content/vector row per distinct content_hash;
        one content_refs row per (storage_key, line_start) occurrence.

        SEC-001 (PLAN-DESIGN-001 §4/§6): wrap the batch in BEGIN IMMEDIATE so
        concurrent writers cannot interleave between the content existence check
        and the vector insert.

        AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 1, v9.13.0): batch
        atomicity. ONE `BEGIN IMMEDIATE`/`COMMIT` now wraps the WHOLE `items`
        batch (the size ingest.py's `_flush()` passes -- default 64 chunks,
        `index.batch_size`), replacing the prior one-BEGIN/COMMIT-PER-CHUNK
        loop, which was measured as the dominant per-chunk cost (~0.6s/commit)
        on the live 587 MB SQLCipher store. This is STILL correct under
        SEC-001 / PLAN-DESIGN-001 §4/§6: BEGIN IMMEDIATE still acquires the
        write lock before the FIRST read of the batch and holds it
        (exclusively) for the whole batch, so a concurrent writer still
        cannot interleave between any chunk's content-existence check and its
        vector insert -- the isolation guarantee is unchanged; only its
        granularity widened from "per chunk" to "per batch". Crash semantics
        are STRICTLY STRONGER than before: the old per-chunk commit meant a
        crash mid-batch left some chunks durably committed and some not, with
        no record of the boundary; per-batch commit makes a crash mid-batch
        lose AT MOST the whole in-flight batch, atomically.

        AMD15-1-R2 correction (SEC-CORTEXINDEXFAST-9.13.0-001, Megumi Finding
        1, P1): this docstring previously claimed, at this exact site, that
        "ingest.py's `index()` only calls `store.set_source_state()` for a
        file AFTER `_flush()`/`upsert()` returns for that file's full chunk
        set ... so a crash here can never leave a `source_state` row
        claiming chunks that were never durably written". Megumi's Tier-3
        review read `ingest.py`'s actual main loop and found that claim
        FALSE AS WRITTEN: `set_source_state()` was called unconditionally
        immediately after a file's chunks were added to the in-process
        `pending` list, NOT after a flush that actually contained them --
        `pending` can (and normally does) hold multiple files' chunks across
        several loop iterations before crossing `batch_size` and triggering
        `_flush()`, so a crash in that window durably marked a file
        "indexed to its new mtime/size" while its chunks were never
        committed, permanently and silently skipping that file on every
        later incremental run. This was a PRE-EXISTING gap (present before
        AMD15-1; AMD15-1 changed commit granularity INSIDE `_flush()`, not
        whether/when `_flush()` runs at all), not introduced or worsened by
        this method's own batching change -- but the claim written into this
        docstring was still false and has been fixed at its source:
        `ingest.py`'s `index()` now defers `set_source_state()` via
        `pending_source_state`/`pending_skeys`, writing it only after a
        flush that actually included that file's chunks has durably
        returned (mirrors the pre-existing `pending_stale_cleanup` deferral
        pattern in the same function). With that fix in place, THIS
        method's own contract is now accurately described: a crash here
        cannot leave `source_state` claiming chunks that were never durably
        written, because the caller no longer writes `source_state` until
        after this method (or `upsert_refs`) has already returned
        successfully for the batch containing them. Trade-off,
        disclosed for Megumi's SEC-001 §4/§6 re-review: the writer lock is
        now held for the batch's full duration (~2-3s for a 64-chunk batch of
        genuinely new content, measured) instead of a few ms per chunk; a WAL
        mode evaluation to reduce reader contention during that window is
        tracked separately under ISS-CORTEXFLAPPING (Todo/Maki consult), not
        implemented here. On any exception mid-batch the whole batch is
        rolled back (nothing partially committed) and the exception
        re-raised.

        AMD15-1 part 2: `vector` may be `None` for a chunk whose
        `content_hash` the caller has ALREADY VERIFIED is present in
        `content` -- see `upsert_refs()` below, the public entry point for
        that path. Shared per-item logic lives in `_upsert_v2_one()`.

        AMD15-1-R (in-loop profiling iteration, 2026-09-10, Mission Control
        directive): profiling a real 64-chunk batch against a copy of the
        live 593 MB SQLCipher store (never the live brain) found the ACTUAL
        dominant cost was neither BEGIN/COMMIT nor the per-item content/refs
        SELECTs (all sub-millisecond) but the BM25 maintenance DELETE --
        `DELETE FROM cortex_bm25 WHERE ref_id = ?` -- averaging ~233-247ms
        PER STATEMENT (98%+ of total wall time), because `ref_id` is declared
        `UNINDEXED` in the FTS5 table DDL (`_create_v3_schema`), so an
        equality DELETE on it is a full scan of the WHOLE cortex_bm25 table
        (measured: 29,564 rows on the live store) every single time, 64
        times per batch. Verified directly: 64 individual deletes measured
        15.44s vs 1 batched `DELETE ... WHERE ref_id IN (...)` for the same
        64 ids measured 0.28s on the same copy -- a 54.4x reduction,
        confirming the full-scan hypothesis rather than assuming it. Fix:
        `_upsert_v2_one` no longer executes the per-item BM25 DELETE/INSERT
        itself -- it returns the `(ref_id, text, trust)` tuple the batch
        needs (or `None` if BM25 is not applicable), and `_upsert_v2` /
        `upsert_refs` collect these across the WHOLE batch and call
        `_bm25_batch_reindex()` ONCE, before COMMIT -- one batched DELETE
        (chunked defensively at 500 `IN (...)` placeholders, matching
        `existing_content_hashes()`'s existing precedent) plus one
        `executemany` INSERT, replacing up to 128 individual statements
        (64 DELETE + 64 INSERT) with as few as 2. This is a batching change
        to work ALREADY inside parts 1+2's per-item body (`_upsert_v2_one`,
        touched by part 1; BM25 maintenance, touched by part 2's
        `upsert_refs` path) -- no schema change, no migration, no
        journal_mode/synchronous change (both explicitly out of scope per
        the directive; the WAL question stays with ISS-CORTEXFLAPPING).
        """
        items = list(items)
        if not items:
            return 0
        changed = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                bm25_rows_by_key: dict[tuple[str, int], tuple[str, str, str]] = {}
                old_ref_ids_by_key: dict[tuple[str, int], str] = {}
                old_hashes: list[str] = []
                for chunk, vector in items:
                    bm25_row, old_hash, old_ref_id = self._upsert_v2_one(conn, chunk, vector)
                    key = (chunk.source_path, chunk.line_start)
                    if bm25_row is not None:
                        # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: keep only the
                        # LAST bm25_row per (storage_key, line_start) -- an
                        # earlier iteration's row for the SAME key within
                        # this batch is a superseded intermediate state
                        # content_refs no longer points to by the time the
                        # batch commits, and must never reach cortex_bm25.
                        bm25_rows_by_key[key] = bm25_row
                    if old_ref_id is not None and key not in old_ref_ids_by_key:
                        # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: keep only the
                        # FIRST old_ref_id per key -- the value content_refs
                        # pointed to BEFORE this batch touched the key at
                        # all. That is the value that may already be
                        # durably present in cortex_bm25 (from a prior,
                        # separate index run) and genuinely needs purging.
                        # A LATER iteration's old_ref_id within the same
                        # batch was never durably written (see the
                        # bm25_rows_by_key filtering above), so purging it
                        # would be a harmless no-op at best.
                        old_ref_ids_by_key[key] = old_ref_id
                    if old_hash is not None:
                        old_hashes.append(old_hash)
                    changed += 1
                # BUG-CORTEXINDEXFAST-9.13.0-001: GC deferred until every ref
                # in THIS batch is written -- see _upsert_v2_one's docstring.
                self._gc_orphaned_content_hashes(conn, old_hashes)
                bm25_rows = list(bm25_rows_by_key.values())
                if self._active_schema >= 3 and self._bm25_available:
                    # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: defensive filter --
                    # if a key's content reverted to its pre-batch value
                    # within the batch (e.g. H0->H1->H0), the captured
                    # old_ref_id can equal the batch's own final new
                    # ref_id; _bm25_batch_reindex's own delete-then-insert
                    # already handles that id correctly, so excluding it
                    # here avoids a redundant purge immediately followed by
                    # a re-insert of the same row.
                    final_bm25_ref_ids = {r[0] for r in bm25_rows}
                    old_ref_ids = [
                        rid for rid in old_ref_ids_by_key.values() if rid not in final_bm25_ref_ids
                    ]
                    self._bm25_delete_many(conn, old_ref_ids)
                self._bm25_batch_reindex(conn, bm25_rows)
                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: `items` was already
                # asserted non-empty above, so this batch always mutated
                # content_refs/content_vectors at least once.
                self._bump_content_generation(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return changed

    def _bm25_delete_many(self, conn: sqlite3.Connection, ref_ids: list[str]) -> None:
        """AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-P2-002 / -P2-003, Megumi
        Finding 3): the batched-DELETE half of `_bm25_batch_reindex`,
        factored out so every deletion path that removes `content_refs` rows
        can also remove their `cortex_bm25` rows without duplicating the
        chunked `WHERE ref_id IN (...)` logic. Used by `_bm25_batch_reindex`
        itself (delete-then-insert), `delete_stale_refs` (P2-002), and
        `_delete_by_source_v2` (P2-003, the sibling retrofit). No-op on an
        empty list (no statement issued) -- callers gate on
        `self._active_schema >= 3 and self._bm25_available` themselves,
        matching the existing gating pattern in `_upsert_v2_one`; this
        method itself is unconditional on schema (it just does nothing for
        an empty `ref_ids`).
        """
        if not ref_ids:
            return
        # Defensive chunking at 500 placeholders per statement, matching
        # existing_content_hashes()'s established precedent -- batch_size
        # defaults to 64 (never triggers this), guards only against a large
        # index.batch_size override in brain.config.yaml.
        step = 500
        for i in range(0, len(ref_ids), step):
            slab = ref_ids[i : i + step]
            placeholders = ",".join("?" for _ in slab)
            conn.execute(f"DELETE FROM cortex_bm25 WHERE ref_id IN ({placeholders})", slab)

    def _bm25_batch_reindex(self, conn: sqlite3.Connection, rows: list[tuple[str, str, str]]) -> None:
        """AMD15-1-R: batched counterpart to the old per-item
        DELETE-then-INSERT BM25 maintenance (see `_upsert_v2`'s docstring for
        the measured 54.4x rationale). `rows` is a list of
        `(ref_id, text, trust)` tuples collected across an entire caller
        batch. FTS5 does not support UPSERT, so this is still DELETE-then-
        INSERT -- just ONE (chunked) DELETE covering every ref_id in the
        batch, instead of one DELETE per ref_id. No-op on an empty list (no
        statement issued). Must be called INSIDE the caller's already-open
        transaction, before COMMIT -- exactly where the old per-item calls
        ran, just batched.

        AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-P3-002, Megumi Finding 5):
        `rows` is deduped by `ref_id` (last value wins, matching `ON
        CONFLICT` semantics used elsewhere in this file) BEFORE the delete/
        insert. The old per-item DELETE-then-INSERT self-healed a duplicate
        `ref_id` within one call's items (each iteration's DELETE removed
        whatever the previous iteration had just inserted); the batched form
        -- one DELETE, then one `executemany` INSERT of the whole list --
        does not self-heal that automatically, so the invariant ("exactly
        one `cortex_bm25` row per `ref_id`") is restored explicitly here
        instead of relying on caller discipline alone.
        """
        if not rows:
            return
        deduped: dict[str, tuple[str, str, str]] = {}
        for row in rows:
            deduped[row[0]] = row
        rows = list(deduped.values())
        ref_ids = [r[0] for r in rows]
        self._bm25_delete_many(conn, ref_ids)
        conn.executemany(
            "INSERT INTO cortex_bm25(ref_id, text, trust) VALUES (?, ?, ?)",
            rows,
        )

    def _upsert_v2_one(
        self, conn: sqlite3.Connection, chunk: Chunk, vector: list[float] | None
    ) -> tuple[tuple[str, str, str] | None, str | None, str | None]:
        """One chunk's worth of the v2 upsert body, run inside a transaction the
        caller already opened (see `_upsert_v2` / `upsert_refs`). No BEGIN/COMMIT
        here -- batching those into one pair per caller batch is the entire
        point of AMD15-1 part 1. `vector=None` is the AMD15-1 part 2 path: the
        caller (`upsert_refs`) asserts `chunk.content_hash` already exists.

        Returns `(bm25_row, old_hash_candidate, old_ref_id_candidate)`:
          bm25_row: the `(ref_id, text, trust)` tuple the caller should pass to
            `_bm25_batch_reindex()` once for the whole batch (AMD15-1-R), or
            `None` when BM25 does not apply to this store (pre-v3 schema, or
            FTS5 unavailable) -- this method no longer touches `cortex_bm25`
            itself.
          old_hash_candidate: the content_hash this ref pointed to BEFORE this
            upsert, if it changed, else `None`. BUG-CORTEXINDEXFAST-9.13.0-001:
            this method no longer GCs it itself -- see `_gc_orphaned_content_hashes`,
            which the caller runs ONCE, after every content_refs row in the
            WHOLE batch has been written (not interleaved per-chunk). Doing
            the GC per-chunk, immediately, made an intra-batch ordering hazard
            possible: if chunk A's ref is reassigned away from hash H (A's
            old_hash-candidate) BEFORE chunk B (later in the SAME batch, same
            or a different transaction) writes ITS OWN ref that re-claims H,
            the orphan check for A ran too early -- it could not see B's
            not-yet-written ref -- and wrongly deleted H's content/vector
            rows out from under B. Reproduced verbatim on a copy of the live
            594 MB SQLCipher store (a file whose section was regenerated,
            moving content to a later line while a new line took its old
            position) and with a minimal RED test
            (`tests/brain/test_amd15_1_index_fast.py::
            test_flush_moved_content_survives_within_same_batch`). Deferring
            the GC to run once, after all of a batch's content_refs writes
            are durable, removes the intra-batch ordering dependency entirely
            -- by the time any candidate hash's orphan status is checked,
            every ref in the batch (including one that re-claims it) has
            already been written.
          old_ref_id_candidate: SEC-CORTEXBM25ORPHAN-9.13.0-P2-001
            (ISS-BM25ORPHANS-9.13.0-001): the `ref_id` this row carried BEFORE
            this upsert, if `content_hash` changed, else `None`. `ref_id` is a
            pure function of `(storage_key, line_start, content_hash)`
            (`_make_ref_id`), so a `content_hash` change always yields a
            different `ref_id`, and the `ON CONFLICT ... DO UPDATE SET ref_id
            = excluded.ref_id` below silently overwrites the row's `ref_id`
            column, leaving the OLD value's `cortex_bm25` row permanently
            unreachable if nothing purges it. Gated identically to `bm25_row`
            below (only meaningful when the bm25 index applies) -- the caller
            purges it via the SAME `_bm25_delete_many` helper the three
            sibling sites (`delete_stale_refs`, `_delete_by_source_v2`,
            `forget_source`) already use. Naively purging every occurrence of
            this value across a batch has a real intra-batch correctness gap
            when the SAME `(storage_key, line_start)` is edited more than once
            within one caller batch -- see `_upsert_v2`'s docstring for the
            per-key first/last-value-wins accumulation this requires
            (Megumi Tier-3 plan review, binding condition 1,
            `.protocol-state/pending-appends/
            2026-09-15-megumi-AMD10-47-plan-review.md` §2).
        """
        ref_id = _make_ref_id(chunk.source_path, chunk.line_start, chunk.content_hash)
        refs_json = json.dumps(chunk.refs or [])

        # --- Ensure exactly one content + vector row per content_hash ---
        existing_content = conn.execute(
            "SELECT vector_rowid FROM content WHERE content_hash = ?",
            (chunk.content_hash,),
        ).fetchone()

        if existing_content is None:
            if vector is None:
                # AMD15-1 part 2: upsert_refs() asserted this content_hash
                # already exists via a prior prefilter SELECT -- it does not.
                # Disclosed race (e.g. a concurrent forget_source/orphan-GC
                # ran between the prefilter read and this write) or a caller
                # precondition violation. Fail closed: a content_refs row
                # with no backing content/vector row would be silent
                # corruption -- raise so the whole batch rolls back instead.
                raise ValueError(
                    f"upsert_refs: content_hash {chunk.content_hash!r} for "
                    f"{chunk.source_path}:{chunk.line_start} was not found in "
                    "content -- prefilter/write race or missing embed"
                )
            if len(vector) != self.dim:
                raise ValueError(f"embedding dimension mismatch: expected {self.dim}, got {len(vector)}")
            # New content: allocate a vector rowid and insert content row.
            # SEC-CORTEX-014 (Phase 2): use cursor.lastrowid as the primary
            # source for the assigned rowid. lastrowid is correct for the stub
            # (a real rowid table) and self-heals on any vec0 quirk: if the
            # vec0 virtual table does not populate lastrowid reliably, the safe
            # fallback to SELECT max(rowid) is still valid because the whole
            # upsert runs inside BEGIN IMMEDIATE (exclusive writer), so no
            # concurrent insert can interleave. Applied to BOTH branches.
            if self.vector_backend == "sqlite_vec":
                import sqlite_vec
                cur = conn.execute(
                    "INSERT INTO content_vectors(embedding) VALUES (?)",
                    (sqlite_vec.serialize_float32(vector),),
                )
                vector_rowid = cur.lastrowid or conn.execute(
                    "SELECT max(rowid) FROM content_vectors"
                ).fetchone()[0]
            else:
                cur = conn.execute(
                    "INSERT INTO content_vectors(embedding) VALUES (?)",
                    (json.dumps(vector),),
                )
                vector_rowid = cur.lastrowid or conn.execute(
                    "SELECT max(rowid) FROM content_vectors"
                ).fetchone()[0]

            conn.execute(
                """
                INSERT INTO content(content_hash, vector_rowid, text, dim, model, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.content_hash,
                    vector_rowid,
                    chunk.text,
                    self.dim,
                    self.vector_backend,
                    chunk.recorded_date,
                ),
            )
        # If existing_content is not None, the vector is already stored —
        # reuse it (true whether the caller passed a fresh vector for
        # already-present content, or passed vector=None via upsert_refs --
        # both cases skip this branch identically).

        # --- Check if this ref already points to a DIFFERENT content_hash ---
        # If so, after the upsert we need to GC the old content/vector if orphaned.
        # SEC-CORTEXBM25ORPHAN-9.13.0-P2-001: also select ref_id in the SAME
        # query (no extra round trip) so the caller can purge the superseded
        # cortex_bm25 row once this UPDATE overwrites it below.
        old_hash_row = conn.execute(
            "SELECT content_hash, ref_id FROM content_refs WHERE storage_key = ? AND line_start = ?",
            (chunk.source_path, chunk.line_start),
        ).fetchone()
        old_hash = old_hash_row[0] if (old_hash_row and old_hash_row[0] != chunk.content_hash) else None
        old_ref_id = (
            old_hash_row[1]
            if (
                old_hash_row
                and old_hash_row[0] != chunk.content_hash
                and self._active_schema >= 3
                and self._bm25_available
            )
            else None
        )

        # --- Upsert the content_refs row (one per storage_key+line_start) ---
        conn.execute(
            """
            INSERT INTO content_refs(
              ref_id, content_hash, storage_key, source_type,
              line_start, line_end, trust, suspect, mem_type, agent,
              recorded_date, refs
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(storage_key, line_start) DO UPDATE SET
              ref_id       = excluded.ref_id,
              content_hash = excluded.content_hash,
              source_type  = excluded.source_type,
              line_end     = excluded.line_end,
              trust        = excluded.trust,
              suspect      = excluded.suspect,
              mem_type     = excluded.mem_type,
              agent        = excluded.agent,
              recorded_date= excluded.recorded_date,
              refs         = excluded.refs
            """,
            (
                ref_id,
                chunk.content_hash,
                chunk.source_path,
                chunk.source_type,
                chunk.line_start,
                chunk.line_end,
                chunk.trust,
                1 if chunk.suspect else 0,
                chunk.mem_type,
                chunk.agent,
                chunk.recorded_date,
                refs_json,
            ),
        )
        # --- Old-hash orphan GC is DEFERRED -- BUG-CORTEXINDEXFAST-9.13.0-001 ---
        # The caller collects `old_hash` across the WHOLE batch and runs
        # `_gc_orphaned_content_hashes()` ONCE, after every content_refs row
        # in the batch has been written. See this method's docstring for why
        # doing it here, per-chunk, was unsafe.

        # --- BM25 maintenance (schema v3+ only) ---
        # AMD15-1-R: no longer executed here -- the caller (`_upsert_v2` /
        # `upsert_refs`) batches this ref's (ref_id, text, trust) tuple with
        # the rest of the batch and calls `_bm25_batch_reindex()` ONCE (see
        # `_upsert_v2`'s docstring for the measured 54.4x rationale). Return
        # the tuple the caller needs instead of writing cortex_bm25 directly.
        bm25_row = (ref_id, chunk.text, chunk.trust) if (self._active_schema >= 3 and self._bm25_available) else None
        return bm25_row, old_hash, old_ref_id

    def _gc_orphaned_content_hashes(self, conn: sqlite3.Connection, candidate_hashes: Iterable[str]) -> None:
        """BUG-CORTEXINDEXFAST-9.13.0-001: the deferred half of the old-hash
        orphan-GC `_upsert_v2_one` used to do inline, per-chunk. Called ONCE
        by `_upsert_v2` / `upsert_refs`, after every content_refs row in
        their WHOLE batch has been written (and, across `_flush()`'s two
        calls, after `upsert_refs` for `present_chunks` has already fully
        committed -- see `ingest.py::_flush`'s docstring for why
        present-before-new call ordering is also required). Deduped so a
        hash reassigned away from by MULTIPLE refs in one batch is checked
        once, not once per occurrence. Must run INSIDE the caller's
        already-open transaction, before COMMIT -- exactly where the old
        per-chunk GC ran, just deferred and batched.
        """
        seen: set[str] = set()
        for old_hash in candidate_hashes:
            if old_hash is None or old_hash in seen:
                continue
            seen.add(old_hash)
            orphan = conn.execute(
                "SELECT NOT EXISTS (SELECT 1 FROM content_refs WHERE content_hash = ?)",
                (old_hash,),
            ).fetchone()[0]
            if orphan:
                old_vector_row = conn.execute(
                    "SELECT vector_rowid FROM content WHERE content_hash = ?",
                    (old_hash,),
                ).fetchone()
                if old_vector_row is not None:
                    conn.execute(
                        "DELETE FROM content_vectors WHERE rowid = ?",
                        (int(old_vector_row[0]),),
                    )
                conn.execute(
                    "DELETE FROM content WHERE content_hash = ?",
                    (old_hash,),
                )

    def upsert_refs(self, chunks: Iterable[Chunk]) -> int:
        """AMD15-1 part 2 (FEAT-CORTEXINDEXFAST-9.13.0-001): register
        content_refs (+ BM25 + old-hash orphan GC) for chunks whose
        `content_hash` the caller has ALREADY VERIFIED is present in
        `content` -- ingest.py's `_flush()` runs a single batch
        `SELECT content_hash FROM content WHERE content_hash IN (...)`
        prefilter (`existing_content_hashes()` below) BEFORE embedding and
        routes only the NOT-present chunks to `embedder.embed_many()`;
        already-present chunks come here instead, so their (already-indexed,
        byte-identical) text is never re-embedded.

        Runs the SAME per-item logic as `upsert()` (shared via
        `_upsert_v2_one`, with `vector=None`), inside ONE
        `BEGIN IMMEDIATE`/`COMMIT` for the whole batch -- identical
        batch-atomicity contract to `_upsert_v2` (see its docstring).
        content_refs / BM25 / old-hash orphan-GC are therefore COMPLETE for
        these chunks exactly as for freshly-embedded ones (Sukuna adversarial
        note, plan-documentation.md ~line 6800: "part 2 must NOT skip the
        content_refs upsert for present hashes, or orphan cleanup / refs
        counting breaks").

        Fails closed (raises `ValueError`, whole batch rolled back) if a
        content_hash turns out NOT to be present -- see `_upsert_v2_one`.

        Requires a content-addressed schema (v2-v8); raises
        `SchemaMismatchError` on a pre-v2 store (v1 has no content_hash dedup
        concept for this method to prefilter against).
        """
        self.init_schema()
        if self._active_schema not in (2, 3, 4, 5, 6, 7, 8):
            raise SchemaMismatchError(
                f"upsert_refs requires a content-addressed schema (v2-v8); got v{self._active_schema}"
            )
        items = list(chunks)
        if not items:
            return 0
        changed = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                bm25_rows_by_key: dict[tuple[str, int], tuple[str, str, str]] = {}
                old_ref_ids_by_key: dict[tuple[str, int], str] = {}
                old_hashes: list[str] = []
                for chunk in items:
                    bm25_row, old_hash, old_ref_id = self._upsert_v2_one(conn, chunk, None)
                    key = (chunk.source_path, chunk.line_start)
                    if bm25_row is not None:
                        # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: see _upsert_v2's
                        # identical comment -- keep only the LAST bm25_row
                        # per key.
                        bm25_rows_by_key[key] = bm25_row
                    if old_ref_id is not None and key not in old_ref_ids_by_key:
                        # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: keep only the
                        # FIRST old_ref_id per key -- see _upsert_v2's
                        # identical comment.
                        old_ref_ids_by_key[key] = old_ref_id
                    if old_hash is not None:
                        old_hashes.append(old_hash)
                    changed += 1
                # BUG-CORTEXINDEXFAST-9.13.0-001: GC deferred until every ref
                # in THIS batch is written -- see _upsert_v2_one's docstring.
                self._gc_orphaned_content_hashes(conn, old_hashes)
                bm25_rows = list(bm25_rows_by_key.values())
                if self._active_schema >= 3 and self._bm25_available:
                    # SEC-CORTEXBM25ORPHAN-9.13.0-P2-002: defensive filter --
                    # see _upsert_v2's identical comment.
                    final_bm25_ref_ids = {r[0] for r in bm25_rows}
                    old_ref_ids = [
                        rid for rid in old_ref_ids_by_key.values() if rid not in final_bm25_ref_ids
                    ]
                    self._bm25_delete_many(conn, old_ref_ids)
                self._bm25_batch_reindex(conn, bm25_rows)
                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: `items` was already
                # asserted non-empty above, so this batch always mutated
                # content_refs/content_vectors at least once.
                self._bump_content_generation(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return changed

    def existing_content_hashes(self, content_hashes: Iterable[str]) -> set[str]:
        """AMD15-1 part 2: one batch `SELECT content_hash FROM content WHERE
        content_hash IN (...)` for the whole set of candidate hashes -- the
        prefilter ingest.py's `_flush()` runs BEFORE calling the embedder, so
        only genuinely-new content pays the embedding cost. Read-only; never
        opens a write transaction. Returns the empty set on an empty input
        (no query issued) and on a pre-v2 store (there is no `content` table
        to prefilter against -- `_upsert_v1` embeds everything, its
        pre-existing behavior, unchanged).
        """
        hashes = sorted({h for h in content_hashes if h})
        if not hashes:
            return set()
        self.init_schema()
        if self._active_schema not in (2, 3, 4, 5, 6, 7, 8):
            return set()
        found: set[str] = set()
        with self.connect() as conn:
            # SQLite's default SQLITE_MAX_VARIABLE_NUMBER (999 on older
            # builds, 32766 on modern ones) bounds a single IN (...) clause;
            # chunk the query defensively at 500 so this never depends on the
            # runtime's compiled limit (ingest.py's batch_size default is 64,
            # so this never fires in normal operation -- defensive only for
            # large batch_size overrides in brain.config.yaml).
            step = 500
            for i in range(0, len(hashes), step):
                slab = hashes[i : i + step]
                placeholders = ",".join("?" for _ in slab)
                rows = conn.execute(
                    f"SELECT content_hash FROM content WHERE content_hash IN ({placeholders})",
                    slab,
                ).fetchall()
                found.update(str(r[0]) for r in rows)
        return found

    def _upsert_bm25_batch(self, rows: list[tuple[str, str, str]]) -> int:
        """Migration-only helper: bulk-populate cortex_bm25 from (ref_id, text, trust) tuples.

        Processes in batches of 500 to bound transaction size. Used by WI-7 migration
        script to backfill BM25 after upgrading a v2 DB to v3. NOT called during normal
        ingest (that goes through _upsert_v2). Requires _active_schema >= 3.
        """
        if self._active_schema < 3 or not self._bm25_available:
            return 0
        batch_size = 500
        total = 0
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            with self.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for ref_id, text, trust in batch:
                    conn.execute(
                        "DELETE FROM cortex_bm25 WHERE ref_id = ?",
                        (ref_id,),
                    )
                    conn.execute(
                        "INSERT INTO cortex_bm25(ref_id, text, trust) VALUES (?, ?, ?)",
                        (ref_id, text, trust),
                    )
                conn.execute("COMMIT")
                total += len(batch)
        return total

    def _delete_by_source_v2(self, source_path: str) -> int:
        """Ref-count-based delete: remove source's content_refs, then delete content +
        vector ONLY when the ref_count hits 0.

        Uses NOT EXISTS (not NOT IN) anti-join to avoid O(N×M) scan at scale.
        SEC-001: wrap in BEGIN IMMEDIATE to prevent TOCTOU between ref deletion
        and content orphan check.
        """
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            # 1. Find all content_hashes AND ref_ids referenced by this source,
            #    in ONE pass over content_refs.
            #
            # AMD15-1-R3 (SEC-CORTEXINDEXFAST-9.13.0-P3-003, Megumi P3
            # fold-in): the AMD15-1-R2 P2-003 retrofit below originally issued
            # a SECOND `SELECT ... WHERE storage_key = ?` for ref_id alone,
            # right after this one for content_hash alone -- two full passes
            # over the same row set. Merged into a single
            # `SELECT content_hash, ref_id FROM content_refs WHERE storage_key
            # = ?` that populates both lists together, same transaction, same
            # ordering (both still resolved BEFORE the content_refs DELETE in
            # step 2 below -- collecting the ref_ids this source's
            # content_refs rows carry is why this must run before step 2
            # deletes those very rows; see step 3b for the cortex_bm25 cleanup
            # this feeds, reusing the same _bm25_delete_many() helper as
            # delete_stale_refs' P2-002 fix, per Megumi Finding 3).
            hashes: list[str] = []
            ref_ids_for_source: list[str] = []
            for row in conn.execute(
                "SELECT content_hash, ref_id FROM content_refs WHERE storage_key = ?",
                (source_path,),
            ).fetchall():
                hashes.append(row[0])
                ref_ids_for_source.append(row[1])

            # 2. Delete all content_refs for this source.
            cur = conn.execute(
                "DELETE FROM content_refs WHERE storage_key = ?", (source_path,)
            )
            removed = int(cur.rowcount or 0)

            # 3. For each affected content_hash, delete content + vector if ref_count == 0.
            for ch in hashes:
                # NOT EXISTS is O(index lookup) — no N×M full scan.
                orphan = conn.execute(
                    "SELECT NOT EXISTS (SELECT 1 FROM content_refs WHERE content_hash = ?)",
                    (ch,),
                ).fetchone()[0]
                if orphan:
                    vector_rowid_row = conn.execute(
                        "SELECT vector_rowid FROM content WHERE content_hash = ?", (ch,)
                    ).fetchone()
                    if vector_rowid_row is not None:
                        conn.execute(
                            "DELETE FROM content_vectors WHERE rowid = ?",
                            (int(vector_rowid_row[0]),),
                        )
                    conn.execute("DELETE FROM content WHERE content_hash = ?", (ch,))

            # 3b. AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-P2-003): batched bm25
            # cleanup for every ref_id this source's content_refs carried.
            if self._active_schema >= 3 and self._bm25_available:
                self._bm25_delete_many(conn, ref_ids_for_source)

            # 4. Always clean up source_state for this source.
            conn.execute("DELETE FROM source_state WHERE source_path = ?", (source_path,))

            # ISS-BACKUPFRESHRACE-9.13.0-001 T1: bump iff content_refs (and
            # possibly content/content_vectors) were actually removed above.
            if removed:
                self._bump_content_generation(conn)

            conn.execute("COMMIT")
        return removed

    def delete_stale_refs(self, source_path: str, keep_line_starts: Iterable[int]) -> int:
        """AMD15-1 (FEAT-CORTEXINDEXFAST-9.13.0-001 part 2): the
        upsert-then-prune counterpart to `delete_by_source()`. ingest.py's
        `index()` no longer unconditionally deletes-then-reinserts a changed
        file's refs before re-chunking it -- that ordering destroyed the very
        content_hash rows the content-hash prefilter in `_flush()` depends
        on: deleting a solely-self-referenced file's refs immediately
        orphan-GCs its content rows, so an APPENDED file's unchanged head
        would already be gone by the time the prefilter ran, defeating part 2
        for exactly the case it was built for. Instead, `index()` upserts the
        file's CURRENT chunk set FIRST (`ON CONFLICT(storage_key,
        line_start) DO UPDATE` keeps existing rows alive in place for
        unchanged line_starts), then calls this method to remove only the
        STALE rows -- content_refs for `source_path` whose `line_start` is
        NOT in `keep_line_starts` (e.g. lines that no longer exist because
        the file shrank or was rewritten) -- with the SAME ref-count orphan
        GC `_delete_by_source_v2` performs for a full delete.

        Deliberately does NOT touch `source_state` (unlike `delete_by_source`):
        the file still exists and `index()`'s own `set_source_state()` call
        is the single source of truth for that row.

        `keep_line_starts` empty is legal (a file whose new chunk set is
        empty is handled by the caller via `delete_by_source` instead before
        this is ever reached, but an empty set here is still safe and simply
        deletes every existing ref for `source_path`, identical to
        `_delete_by_source_v2`'s ref-deletion behavior minus the
        `source_state` cleanup).

        AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-P2-002, Megumi Finding 3):
        also removes the `cortex_bm25` row for every stale ref this call
        deletes, inside the SAME transaction, via the shared
        `_bm25_delete_many()` helper (the batched-DELETE half of
        `_bm25_batch_reindex`, factored out rather than duplicated). Before
        this fix, a genuinely-removed line's `cortex_bm25` row was never
        cleaned up by either deletion path in this file -- not a correctness
        bug (`retrieval.py`'s `bm25_search()` already defends against a
        stale `ref_id` at query time) but an unbounded accumulation in the
        exact FTS5 table this row's own AMD15-1-R fix depends on staying
        small (`ref_id UNINDEXED` -- every operation against it scales with
        TOTAL row count).
        """
        self.init_schema()
        keep = {int(ls) for ls in keep_line_starts}
        removed = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT line_start, content_hash, ref_id FROM content_refs WHERE storage_key = ?",
                    (source_path,),
                ).fetchall()
                stale = [
                    (int(r[0]), str(r[1]), str(r[2])) for r in rows if int(r[0]) not in keep
                ]
                stale_ref_ids: list[str] = []
                for line_start, content_hash, ref_id in stale:
                    cur = conn.execute(
                        "DELETE FROM content_refs WHERE storage_key = ? AND line_start = ?",
                        (source_path, line_start),
                    )
                    removed += int(cur.rowcount or 0)
                    stale_ref_ids.append(ref_id)
                    orphan = conn.execute(
                        "SELECT NOT EXISTS (SELECT 1 FROM content_refs WHERE content_hash = ?)",
                        (content_hash,),
                    ).fetchone()[0]
                    if orphan:
                        vector_rowid_row = conn.execute(
                            "SELECT vector_rowid FROM content WHERE content_hash = ?", (content_hash,)
                        ).fetchone()
                        if vector_rowid_row is not None:
                            conn.execute(
                                "DELETE FROM content_vectors WHERE rowid = ?",
                                (int(vector_rowid_row[0]),),
                            )
                        conn.execute("DELETE FROM content WHERE content_hash = ?", (content_hash,))
                # AMD15-1-R2 (SEC-CORTEXINDEXFAST-9.13.0-P2-002): batched bm25
                # cleanup for every ref this call actually removed.
                if self._active_schema >= 3 and self._bm25_available:
                    self._bm25_delete_many(conn, stale_ref_ids)
                # ISS-BACKUPFRESHRACE-9.13.0-001 T1: bump iff any stale ref
                # (and possibly content/content_vectors) was actually removed.
                if removed:
                    self._bump_content_generation(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return removed

    def _search_v2(
        self,
        vector: list[float],
        *,
        k: int,
        trust: list[str],
        placeholders: str,
    ) -> list[dict]:
        """v2 search: kNN over content_vectors → join content → join content_refs.
        Trust filter runs in SQL BEFORE any dedup (preserves SEC-CORTEX-001 default-deny).
        """
        with self.connect() as conn:
            # Existence check: any refs in the DB?
            _exists = conn.execute("SELECT 1 FROM content_refs LIMIT 1").fetchone()
            if _exists is None:
                raise QueryUnavailable("Cortex DB is empty; run index first")

        if self.vector_backend == "sqlite_vec":
            return self._search_sqlite_vec_v2(vector, k=k, trust=trust, placeholders=placeholders)
        return self._search_stub_v2(vector, k=k, trust=trust, placeholders=placeholders)

    def _search_sqlite_vec_v2(
        self,
        vector: list[float],
        *,
        k: int,
        trust: list[str],
        placeholders: str,
    ) -> list[dict]:
        import sqlite_vec

        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                  content_refs.ref_id         AS id,
                  content.text                AS text,
                  content_refs.storage_key    AS source_path,
                  content_refs.line_start     AS line_start,
                  content_refs.line_end       AS line_end,
                  content_refs.source_type    AS source_type,
                  content.content_hash        AS content_hash,
                  content_refs.trust          AS trust,
                  content_refs.suspect        AS suspect,
                  content_refs.recorded_date  AS recorded_date,
                  distance
                FROM content_vectors
                JOIN content ON content.vector_rowid = content_vectors.rowid
                JOIN content_refs ON content_refs.content_hash = content.content_hash
                WHERE content_refs.trust IN ({placeholders})
                AND content_vectors.embedding MATCH ?
                AND k = ?
                ORDER BY distance
                """,
                (*trust, sqlite_vec.serialize_float32(vector), _overfetch_k(k)),
            ).fetchall()
        return _dedupe_by_content([_row_to_result_v2(row) for row in rows], k)

    def _search_stub_v2(
        self,
        vector: list[float],
        *,
        k: int,
        trust: list[str],
        placeholders: str,
    ) -> list[dict]:
        """Stub backend: cosine similarity over all content_vectors, trust-filtered."""
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                  content_refs.ref_id         AS id,
                  content.text                AS text,
                  content_refs.storage_key    AS source_path,
                  content_refs.line_start     AS line_start,
                  content_refs.line_end       AS line_end,
                  content_refs.source_type    AS source_type,
                  content.content_hash        AS content_hash,
                  content_refs.trust          AS trust,
                  content_refs.suspect        AS suspect,
                  content_refs.recorded_date  AS recorded_date,
                  content_vectors.embedding   AS embedding
                FROM content_vectors
                JOIN content ON content.vector_rowid = content_vectors.rowid
                JOIN content_refs ON content_refs.content_hash = content.content_hash
                WHERE content_refs.trust IN ({placeholders})
                """,
                tuple(trust),
            ).fetchall()
        results = []
        for row in rows:
            embedding = json.loads(row["embedding"])
            result = _row_to_result_v2(row)
            result["distance"] = 1.0 - _cosine(vector, embedding)
            results.append(result)
        ordered = sorted(results, key=lambda item: item["distance"])
        return _dedupe_by_content(ordered, k)

    # -------------------------------------------------------------------------
    # v1 legacy storage methods (kept intact for legacy DBs)
    # -------------------------------------------------------------------------

    def _upsert_v1(self, items: Iterable[tuple[Chunk, list[float]]]) -> int:
        changed = 0
        with self.connect() as conn:
            for chunk, vector in items:
                if len(vector) != self.dim:
                    raise ValueError(f"embedding dimension mismatch: expected {self.dim}, got {len(vector)}")
                conn.execute("INSERT OR IGNORE INTO rowmap(chunk_id) VALUES (?)", (chunk.id,))
                rowid = int(conn.execute("SELECT rowid FROM rowmap WHERE chunk_id = ?", (chunk.id,)).fetchone()[0])
                conn.execute("DELETE FROM chunk_vectors WHERE rowid = ?", (rowid,))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO chunks (
                      id, source_path, source_type, line_start, line_end, content_hash,
                      recorded_date, text, trust, suspect, mem_type, agent, refs
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk.id,
                        chunk.source_path,
                        chunk.source_type,
                        chunk.line_start,
                        chunk.line_end,
                        chunk.content_hash,
                        chunk.recorded_date,
                        chunk.text,
                        chunk.trust,
                        1 if chunk.suspect else 0,
                        chunk.mem_type,
                        chunk.agent,
                        json.dumps(chunk.refs or []),
                    ),
                )
                if self.vector_backend == "sqlite_vec":
                    import sqlite_vec

                    conn.execute("INSERT INTO chunk_vectors(rowid, embedding) VALUES (?, ?)", (rowid, sqlite_vec.serialize_float32(vector)))
                else:
                    conn.execute("INSERT INTO chunk_vectors(rowid, embedding) VALUES (?, ?)", (rowid, json.dumps(vector)))
                changed += 1
        return changed

    def _delete_by_source_v1(self, source_path: str) -> int:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT rowmap.rowid FROM rowmap JOIN chunks ON chunks.id = rowmap.chunk_id WHERE chunks.source_path = ?",
                (source_path,),
            ).fetchall()
            for row in rows:
                conn.execute("DELETE FROM chunk_vectors WHERE rowid = ?", (int(row[0]),))
            conn.execute("DELETE FROM rowmap WHERE chunk_id IN (SELECT id FROM chunks WHERE source_path = ?)", (source_path,))
            cur = conn.execute("DELETE FROM chunks WHERE source_path = ?", (source_path,))
            conn.execute("DELETE FROM source_state WHERE source_path = ?", (source_path,))
            return int(cur.rowcount or 0)

    def _search_sqlite_vec_v1(self, vector: list[float], *, k: int, trust: list[str], placeholders: str) -> list[dict]:
        import sqlite_vec

        # BUG-CORTEX-006 (v9.3.2): over-fetch, then collapse by content_hash so a
        # shared brain (same canonical text indexed once per install scope) cannot
        # fill all k slots with byte-identical duplicates. Trust filter runs in SQL
        # BEFORE dedup, so dedup can never elevate or relabel a chunk's trust.
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT chunks.*, distance
                FROM chunk_vectors
                JOIN rowmap ON rowmap.rowid = chunk_vectors.rowid
                JOIN chunks ON chunks.id = rowmap.chunk_id
                WHERE chunks.trust IN ({placeholders})
                AND chunk_vectors.embedding MATCH ?
                AND k = ?
                ORDER BY distance
                """,
                (*trust, sqlite_vec.serialize_float32(vector), _overfetch_k(k)),
            ).fetchall()
            return _dedupe_by_content([_row_to_result(row) for row in rows], k)

    def _search_stub_v1(self, vector: list[float], *, k: int, trust: list[str], placeholders: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT chunks.*, chunk_vectors.embedding
                FROM chunks
                JOIN rowmap ON rowmap.chunk_id = chunks.id
                JOIN chunk_vectors ON chunk_vectors.rowid = rowmap.rowid
                WHERE chunks.trust IN ({placeholders})
                """,
                tuple(trust),
            ).fetchall()
        results = []
        for row in rows:
            embedding = json.loads(row["embedding"])
            result = _row_to_result(row)
            result["distance"] = 1.0 - _cosine(vector, embedding)
            results.append(result)
        ordered = sorted(results, key=lambda item: item["distance"])
        return _dedupe_by_content(ordered, k)

    # -------------------------------------------------------------------------
    # Graph delegation methods (WI-4, v9.6.0)
    # -------------------------------------------------------------------------

    def graph_conn(self) -> "sqlite3.Connection":
        """Return an open connection to the Cortex DB for graph operations.

        Caller is responsible for BEGIN/COMMIT and closing. Intended for
        use by graph.py helpers that accept an explicit conn argument.
        Requires schema >= 3 (graph tables must exist).
        """
        from .errors import GraphSchemaError

        self.init_schema()
        if self._active_schema < 3:
            raise GraphSchemaError(
                "Graph tables require schema v3; run: python .protocol-state/migrate_cortex_graph_9_6.py"
                " --execute --i-have-upgraded-all-installs"
            )
        return self.connect()

    def upsert_entity(self, **kwargs) -> None:
        """Delegate to graph.upsert_entity inside a BEGIN IMMEDIATE transaction.

        Injects install_id from Store context so callers do not need to supply it.
        Requires schema >= 3.  SEC-GRAPH-NEW-003: self.init_schema() is called first
        so a direct-API caller on a fresh v3 DB does not need to call it explicitly.
        """
        from .errors import GraphSchemaError
        from .graph import upsert_entity as _upsert_entity

        self.init_schema()  # SEC-GRAPH-NEW-003: idempotent; sets _active_schema
        if self._active_schema < 3:
            raise GraphSchemaError(
                "Graph tables require schema v3; run: python .protocol-state/migrate_cortex_graph_9_6.py"
                " --execute --i-have-upgraded-all-installs"
            )
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _upsert_entity(conn, install_id=self._install_id or "local", **kwargs)
            conn.execute("COMMIT")

    def upsert_edge(self, **kwargs) -> str:
        """Delegate to graph.upsert_edge inside a BEGIN IMMEDIATE transaction.

        Returns the deterministic edge_id. Requires schema >= 3.  SEC-GRAPH-NEW-003:
        self.init_schema() is called first so a direct-API caller on a fresh v3 DB
        does not need to call it explicitly.
        """
        from .errors import GraphSchemaError
        from .graph import upsert_edge as _upsert_edge

        self.init_schema()  # SEC-GRAPH-NEW-003: idempotent; sets _active_schema
        if self._active_schema < 3:
            raise GraphSchemaError(
                "Graph tables require schema v3; run: python .protocol-state/migrate_cortex_graph_9_6.py"
                " --execute --i-have-upgraded-all-installs"
            )
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            edge_id = _upsert_edge(conn, install_id=self._install_id or "local", **kwargs)
            conn.execute("COMMIT")
        return edge_id

    def hybrid_search(
        self,
        query_text: str,
        vector: list[float],
        *,
        k: int = 5,
        trust: list[str] | None = None,
        rrf_k: int = 60,
        recency_half_life_days: float = 30.0,
        use_cache: bool = False,
        cache_ttl_seconds: int = 0,
        recency_weight: float = 0.001,
    ) -> list[dict]:
        """WI-11 (PLAN-CORTEX-GRAPH-001 Phase 2): Hybrid BM25 + dense vector retrieval.

        `recency_weight` (ISS-RECALLRECENCY-9.13.0-001, AMD10-145) is forwarded to `rrf_fuse`; the default keeps
        every existing caller's ordering.

        Pipeline (Maki F3 — single connection for the read path where possible):
          1. Cache lookup (skipped if use_cache=False or ttl=0).
          2. BM25 lexical search (gracefully skipped if _bm25_available=False, S2-RISK-002).
          3. Dense vector search (existing _search_v2 path).
          4. rrf_fuse() — TRUE RRF + trust filter (SEC-GRAPH-006/008).
          5. Optional cache write.

        SEC-GRAPH-003: secrets in text_preview are redacted before returning (enforced
        inside rrf_fuse). The single-connection constraint (Maki F3) applies to the
        read pipeline; the cache WRITE uses its own short connection (BEGIN IMMEDIATE).
        SEC-GRAPH-008: only chunks within the requested trust set are returned.
        S2-RISK-002: if _bm25_available=False, falls back to vector-only without crashing.
        """
        from .retrieval import (
            _query_cache_key, _get_index_epoch,
            lookup_cache, store_cache,
            bm25_search, rrf_fuse,
        )

        self.init_schema()
        trust = trust or ["trusted", "semi", "untrusted"]

        # 1. Cache lookup
        if use_cache and cache_ttl_seconds > 0:
            epoch = _get_index_epoch(self)
            cache_key = _query_cache_key(query_text, trust=trust, k=k, index_epoch=epoch)
            hit = lookup_cache(self, cache_key)
            if hit is not None:
                return hit
        else:
            cache_key = None

        # 2. BM25 lexical search (S2-RISK-002: no-op if BM25 unavailable)
        bm25_results: list[dict] = []
        if self._bm25_available and self._active_schema >= 3:
            bm25_results = bm25_search(self, query_text, trust=trust, k=k * 2)

        # 3. Dense vector search (existing v2 path — works for v2, v3, v4, v5, v6)
        vector_results: list[dict] = []
        if self._active_schema in (2, 3, 4, 5, 6, 7, 8):
            try:
                vector_results = self.search(vector, k=k * 2, trust=trust)
            except Exception:
                vector_results = []

        # 4. RRF fusion (SEC-GRAPH-006/008 trust filter applied inside rrf_fuse)
        fused = rrf_fuse(
            bm25_results=bm25_results,
            vector_results=vector_results,
            rrf_k=rrf_k,
            trust=trust,
            recency_half_life_days=recency_half_life_days,
            k=k,
            recency_weight=recency_weight,
        )

        # 5. Optional cache write
        # SEC-HYBRID-004: pass real trust + k for auditability in metadata columns
        if use_cache and cache_ttl_seconds > 0 and cache_key is not None:
            store_cache(self, cache_key, fused, ttl_seconds=cache_ttl_seconds,
                        trust=trust, k=k)

        # WI-S3-4 (v9.7.0): update last_recalled_at on fused result chunks (BM25+vector).
        # Note: search() (step 3) already tracks vector hits; this catches BM25-only hits.
        # Only when lru_eviction_enabled=True AND schema v4 (column present).
        if self._lru_eviction_enabled and self._active_schema >= 4 and fused:
            self._update_last_recalled_at([r["id"] for r in fused if "id" in r])

        return fused

    def go_no_go_pack(self, release_entity_id: str, *, trust: list) -> dict:
        """Delegate to graph.go_no_go_pack.

        SEC-GRAPH-002: trust must be a strict subset of {'trusted','semi'}; raises
        ValueError if 'untrusted' is present (enforced inside graph.go_no_go_pack).
        Requires schema >= 3.  SEC-GRAPH-NEW-003: self.init_schema() is called first
        so a direct-API caller on a fresh v3 DB does not need to call it explicitly.
        """
        from .errors import GraphSchemaError
        from .graph import go_no_go_pack as _pack

        self.init_schema()  # SEC-GRAPH-NEW-003: idempotent; sets _active_schema
        if self._active_schema < 3:
            raise GraphSchemaError(
                "Graph tables require schema v3; run: python .protocol-state/migrate_cortex_graph_9_6.py"
                " --execute --i-have-upgraded-all-installs"
            )
        with self.connect() as conn:
            return _pack(conn, release_entity_id, trust=trust)

    # -------------------------------------------------------------------------
    # T2.6 remediation (SEC-CORTEXSTORE-9.13.0-001, Megumi Tier-2 P2 review,
    # 2026-08-18): thin, validated write-path wrappers for the four v5
    # research_* tables. PRC-P3-1's content-size/charset bounds
    # (validate_research_* below, defined at module scope after this class)
    # existed but had zero write-path call sites — these methods close that
    # gap. Each is: validate -> INSERT -> return id. No business logic, no
    # trust decisions — that stays in the T2.14 facade layer built on top of
    # these methods.
    # -------------------------------------------------------------------------

    def create_research_investigation(
        self, title: str, *, investigation_id: str | None = None
    ) -> str:
        """Validated write path for research_investigations (PRC-P3-1).

        Validates `title` via validate_research_title before the INSERT.
        `investigation_id` is server-generated (uuid4 hex) when the caller does
        not supply one, per the design spec's "id: string // server-generated".
        Returns the investigation_id. Requires schema >= 5.
        """
        self.init_schema()
        if self._active_schema < 5:
            raise SchemaMismatchError(
                "create_research_investigation requires schema v5; run "
                "migrate_v4_to_v5() first."
            )
        title = validate_research_title(title)
        inv_id = investigation_id or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO research_investigations"
                "(investigation_id, title, archived, created_at, updated_at)"
                " VALUES (?, ?, 0, ?, ?)",
                (inv_id, title, now, now),
            )
            conn.execute("COMMIT")
        return inv_id

    def add_research_annotation(
        self,
        investigation_id: str,
        body: str | None,
        *,
        actor: str | None = None,
        annotation_id: str | None = None,
    ) -> str:
        """Validated write path for research_annotations (PRC-P3-1).

        Validates `body` via validate_research_annotation_body (the disclosed
        extension of the note bound to annotation body — see the module header
        above validate_research_annotation_body's definition). Returns the
        annotation_id. Requires schema >= 5.
        """
        self.init_schema()
        if self._active_schema < 5:
            raise SchemaMismatchError(
                "add_research_annotation requires schema v5; run "
                "migrate_v4_to_v5() first."
            )
        body = validate_research_annotation_body(body)
        ann_id = annotation_id or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO research_annotations"
                "(annotation_id, investigation_id, body, created_at, actor)"
                " VALUES (?, ?, ?, ?, ?)",
                (ann_id, investigation_id, body, now, actor),
            )
            conn.execute("COMMIT")
        return ann_id

    def create_research_comparison(
        self,
        investigation_id: str,
        title: str,
        subject_type: str,
        subjects: list,
        note: str | None = None,
        *,
        comparison_id: str | None = None,
    ) -> str:
        """Validated write path for research_comparisons (PRC-P3-1).

        Validates title (validate_research_title), subject count 2-8
        (validate_comparison_subjects), note (validate_research_note), and —
        for subject_type == "evidence" — each subject's excerpt bound
        (validate_research_excerpt), matching the EvidenceSnapshot.excerpt
        bound documented at that validator's definition. subject_type itself
        is additionally SQL-CHECK-enforced by the DDL (unchanged by this
        wrapper). Returns the comparison id. Requires schema >= 5.
        """
        self.init_schema()
        if self._active_schema < 5:
            raise SchemaMismatchError(
                "create_research_comparison requires schema v5; run "
                "migrate_v4_to_v5() first."
            )
        title = validate_research_title(title)
        subjects = validate_comparison_subjects(subjects)
        note = validate_research_note(note)
        if subject_type == "evidence":
            for subject in subjects:
                excerpt = subject.get("excerpt") if isinstance(subject, dict) else None
                if excerpt is not None:
                    validate_research_excerpt(excerpt)
        cmp_id = comparison_id or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO research_comparisons"
                "(id, investigation_id, title, subject_type, subjects_json, note,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cmp_id, investigation_id, title, subject_type,
                 json.dumps(subjects), note, now, now),
            )
            conn.execute("COMMIT")
        return cmp_id

    def create_research_study_artifact(
        self,
        investigation_id: str,
        title: str,
        source_view: str,
        content: str,
        source_row_ids: list[str] | None = None,
        *,
        artifact_id: str | None = None,
    ) -> str:
        """Validated write path for research_study_artifacts (PRC-P3-1).

        Validates title (validate_research_title) and content — required,
        non-null (research_study_artifacts.content is NOT NULL), bounded via
        validate_research_note's 20,000-char bound per that validator's own
        docstring ("Applies to ... research_study_artifacts.content"). Returns
        the artifact id. Requires schema >= 5.
        """
        self.init_schema()
        if self._active_schema < 5:
            raise SchemaMismatchError(
                "create_research_study_artifact requires schema v5; run "
                "migrate_v4_to_v5() first."
            )
        title = validate_research_title(title)
        if content is None:
            raise ResearchValidationError(
                "content must not be None (research_study_artifacts.content is NOT NULL)"
            )
        content = validate_research_note(content, field="content")
        row_ids_json = json.dumps(source_row_ids) if source_row_ids is not None else None
        art_id = artifact_id or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO research_study_artifacts"
                "(id, investigation_id, title, source_view, content,"
                " source_row_ids_json, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (art_id, investigation_id, title, source_view, content,
                 row_ids_json, now, now),
            )
            conn.execute("COMMIT")
        return art_id

    def create_research_evidence_ref(
        self,
        investigation_id: str,
        source_path: str,
        line_start: int,
        line_end: int,
        trust: str,
        excerpt: str,
        content_hash: str | None = None,
        *,
        evidence_ref_id: str | None = None,
    ) -> str:
        """Validated write path for research_evidence_refs (PRC-P3-1,
        `AMD1-P2-3` extension — T3.34, `IMPL-003` remediation).

        Validates `excerpt` via validate_research_excerpt (the SAME bound
        `research_comparisons`'s evidence-typed subjects already enforce) and
        `trust` against the closed set (also SQL-CHECK-enforced by the DDL,
        unchanged by this wrapper — checked here too so a caller gets a clean
        `ResearchValidationError` rather than a raw `sqlite3.IntegrityError`).
        Returns the evidence_ref id. Requires schema >= 6.
        """
        self.init_schema()
        if self._active_schema < 6:
            raise SchemaMismatchError(
                "create_research_evidence_ref requires schema v6; run "
                "migrate_v5_to_v6() first."
            )
        if trust not in ("trusted", "semi", "untrusted"):
            raise ResearchValidationError(
                f"trust must be one of ('trusted', 'semi', 'untrusted') (got {trust!r})"
            )
        if not isinstance(source_path, str) or not source_path:
            raise ResearchValidationError("source_path must be a non-empty string")
        if isinstance(line_start, bool) or not isinstance(line_start, int):
            raise ResearchValidationError("line_start must be an integer")
        if isinstance(line_end, bool) or not isinstance(line_end, int):
            raise ResearchValidationError("line_end must be an integer")
        if line_start < 0 or line_end < line_start:
            raise ResearchValidationError("evidence ref has an invalid line range")
        excerpt = validate_research_excerpt(excerpt)
        ref_id = evidence_ref_id or uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO research_evidence_refs"
                "(id, investigation_id, source_path, line_start, line_end, trust,"
                " excerpt, content_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ref_id, investigation_id, source_path, line_start, line_end, trust,
                 excerpt, content_hash, now),
            )
            conn.execute("COMMIT")
        return ref_id


# ---------------------------------------------------------------------------
# T2.6 (v9.13.0 Cortex UI train, D1 ruling): Research persistence — content-size/
# charset validation bounds (PRC-P3-1) and the explicit v4<->v5 migration/rollback.
# ---------------------------------------------------------------------------
#
# PRC-P3-1 (plan §"open items"): "mandated tests add content-size/charset validation
# bounds on user-supplied investigation/annotation/comparison/study-artifact text
# (SIEM field-shape-discipline precedent)." Bounds below are copied verbatim from
# Nobara's design spec §3.5 (docs/superpowers/specs/2026-08-17-nobara-cortexui-train-p1-design.md)
# where she states them explicitly, with one disclosed extension: her §3.5 does not
# separately bound `research_annotations.body`, even though PRC-P3-1's own text names
# "annotation" alongside investigation/comparison/study-artifact. Extended here to the
# same 20,000-char bound as `note`/`content` (both are owner-authored freeform body
# text of the same class) rather than left unbounded — flagged for Megumi/Nobara to
# confirm or adjust at T2.14 review, not silently assumed correct.

RESEARCH_TITLE_MAX_CHARS = 200
RESEARCH_NOTE_MAX_CHARS = 20_000
RESEARCH_EXCERPT_MAX_CHARS = 2_000
RESEARCH_COMPARISON_SUBJECTS_MIN = 2
RESEARCH_COMPARISON_SUBJECTS_MAX = 8

# Charset bound: UTF-8 (Python str is already unicode; only the encodability check
# below is meaningful — surrogate-escaped strings can fail to encode), no control
# characters outside standard whitespace (\t \n \r). Matches the SIEM field-shape
# precedent (cortex/control/store.py's siem_events envelope discipline) applied to
# research text — a closed, disclosed rule rather than an open-ended "sanitize" verb.
_RESEARCH_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ResearchValidationError(ValueError):
    """Raised when user-supplied research text/collection data violates a PRC-P3-1
    content-size/charset bound. A ValueError subclass so a generic
    `except ValueError` at the T2.14 facade layer still catches it without needing
    to import this module directly."""


def _validate_research_utf8_no_control_chars(value: str, *, field: str) -> None:
    if not isinstance(value, str):
        raise ResearchValidationError(f"{field} must be a string, got {type(value).__name__}")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ResearchValidationError(f"{field} is not valid UTF-8: {exc}") from exc
    if _RESEARCH_CONTROL_CHAR_RE.search(value):
        raise ResearchValidationError(
            f"{field} contains a disallowed control character "
            "(only standard whitespace \\t \\n \\r is permitted)"
        )


def validate_research_title(title: str, *, field: str = "title") -> str:
    """Bound: 1-200 chars, UTF-8, no control chars. Applies to
    research_investigations.title, research_comparisons.title, and
    research_study_artifacts.title (Nobara spec §3.5)."""
    _validate_research_utf8_no_control_chars(title, field=field)
    if not title.strip():
        raise ResearchValidationError(f"{field} must not be empty")
    if len(title) > RESEARCH_TITLE_MAX_CHARS:
        raise ResearchValidationError(
            f"{field} exceeds {RESEARCH_TITLE_MAX_CHARS} chars (got {len(title)})"
        )
    return title


def validate_research_note(note: str | None, *, field: str = "note") -> str | None:
    """Bound: 0-20,000 chars, UTF-8, no control chars, nullable. Applies to
    research_comparisons.note and research_study_artifacts.content (Nobara spec §3.5),
    and — as a disclosed extension (see module header above) —
    research_annotations.body."""
    if note is None:
        return None
    _validate_research_utf8_no_control_chars(note, field=field)
    if len(note) > RESEARCH_NOTE_MAX_CHARS:
        raise ResearchValidationError(
            f"{field} exceeds {RESEARCH_NOTE_MAX_CHARS} chars (got {len(note)})"
        )
    return note


def validate_research_annotation_body(body: str | None) -> str | None:
    """Thin wrapper over validate_research_note for research_annotations.body —
    see the disclosed-extension note in the module header above."""
    return validate_research_note(body, field="body")


def validate_research_excerpt(excerpt: str, *, field: str = "excerpt") -> str:
    """Bound: 0-2,000 chars, UTF-8, no control chars. Applies to
    EvidenceSnapshot.excerpt within a research_comparisons.subjects_json entry
    (Nobara spec §3.5 / §3.1)."""
    _validate_research_utf8_no_control_chars(excerpt, field=field)
    if len(excerpt) > RESEARCH_EXCERPT_MAX_CHARS:
        raise ResearchValidationError(
            f"{field} exceeds {RESEARCH_EXCERPT_MAX_CHARS} chars (got {len(excerpt)})"
        )
    return excerpt


def validate_comparison_subjects(subjects: list, *, field: str = "subjects") -> list:
    """Bound: 2-8 items (Nobara spec §3.1 / §3.5 — below 2 isn't a comparison,
    above 8 stops rendering usefully side-by-side)."""
    if not isinstance(subjects, list):
        raise ResearchValidationError(f"{field} must be a list, got {type(subjects).__name__}")
    if not (RESEARCH_COMPARISON_SUBJECTS_MIN <= len(subjects) <= RESEARCH_COMPARISON_SUBJECTS_MAX):
        raise ResearchValidationError(
            f"{field} must contain {RESEARCH_COMPARISON_SUBJECTS_MIN}-"
            f"{RESEARCH_COMPARISON_SUBJECTS_MAX} items (got {len(subjects)})"
        )
    return subjects


# Explicit, non-auto-applied migration step registry (T2.6, v9.13.0). Unlike the
# v1->v2/v2->v3/v3->v4 upgrades (each shipped as a separate top-level CLI script —
# migrate_cortex_storage_9_4.py / migrate_cortex_graph_9_6.py /
# migrate_cortex_elastic_9_7.py), this step is packaged inside store.py per T2.6's
# file-scope directive (brain-side store.py migration framework only — no new
# top-level script). _MIGRATIONS documents the step in the same shape
# cortex/control/store.py's own _MIGRATIONS dict already uses for control.db (see
# that module for the sibling convention this borrows); migrate_v4_to_v5() and
# rollback_v5() below are the actual callable entry points. init_schema() does NOT
# consult this dict — same "explicit migration only, never a silent shared-brain
# schema bump on open" posture the v3->v4 script's own docstring establishes (see
# the `elif current == 4:` branch above).
_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    5: Store._create_v5_schema,
    6: Store._create_v6_schema,
    7: Store._create_v7_schema,
    8: Store._create_v8_schema,
}

# Backup filename pattern produced by migrate_v4_to_v5() — mirrors the
# migrate_cortex_elastic_9_7.py convention (`.pre9_7.<UTC>.bak`) with this task's
# own version tag. (No `_v5_find_latest_backup`-style lookup helper is defined here:
# T2.6's rollback_v5() reverts by DROPping the research_* tables directly, it never
# restores from a backup file, so a "find the latest backup" helper would be
# untested, unreachable dead code in this task's scope — flagged in dev-notes as a
# disclosed omission, not an oversight, should a future backup-restore CLI need it.)


def _v5_backup_path(db_path: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")
    return db_path.parent / f"{db_path.name}.pre9_13.{ts}.bak"


def _open_migration_connection(path: Path, encryption_key: bytes | None) -> sqlite3.Connection:
    """AMD10-6 (SEC-CORTEXMIGRATION-9.13.0-001): open `path` through the SAME
    encryption-aware connection factory `Store.connect()` uses, instead of a bare
    `sqlite3.connect()`.

    Prior to this helper, `migrate_v4_to_v5`/`migrate_v5_to_v6` each opened their
    own bare `sqlite3.connect()` twice (once for the preflight schema check, once
    for the write transaction) — a defect INHERITED UNCHANGED from
    `migrate_v4_to_v5` into `migrate_v5_to_v6`, and exercised only against fresh
    STUB-backend temp databases, never a real SQLCipher-encrypted brain.db. A bare
    `sqlite3.connect()` cannot open a SQLCipher-encrypted file at all (there is no
    plaintext SQLite header to parse), so an encrypted brain could never actually
    reach either migration through the documented call surface.

    Routing through `Store(...).connect()` gets both migrations the exact same
    plaintext-vs-encrypted dispatch every other production caller already relies
    on (`crypto.open_encrypted_connection` when `encryption_key` is set, the plain
    `sqlite3.connect()` + `sqlite_vec` load otherwise) for free, instead of
    duplicating — and silently omitting — the encrypted branch a second time here.

    BUG-MIGRATEV7ENC-9.13.0-001: also probe that the returned connection can
    actually read `path` before handing it back. `Store.connect()`/
    `open_encrypted_connection()` both succeed at the driver level even when
    `encryption_key` is missing or wrong for an encrypted-at-rest `path` — SQLite
    does not validate file contents until the first read. Without this probe, a
    missing/wrong key would surface only when the CALLER's own next statement
    (typically `PRAGMA user_version`) raises a raw, undocumented
    `sqlite3.DatabaseError: file is not a database`. Converting that here, once,
    means every migration/rollback function that routes through this helper gets
    the same clear `MigrationKeyMismatchError` for free, instead of each needing
    its own try/except around its own preflight read.
    """
    conn = Store(path, encryption_key=encryption_key).connect()
    try:
        conn.execute("PRAGMA user_version")
    except _DATABASE_ERRORS as exc:
        conn.close()
        raise MigrationKeyMismatchError(
            f"cannot read {path}: file is not a readable SQLite/SQLCipher "
            "database with the given encryption_key. If this DB is encrypted "
            "at rest, pass the correct 32-byte encryption_key; if it is "
            "plaintext, pass encryption_key=None (the default)."
        ) from exc
    return conn


def upgrade_group_in_effect(db: Path, install_id: str, install_group: str = "") -> str:
    """The install group this upgrade runs under, or "".

    ISS-SCHEMAGROUPPEER-9.13.1-P1-001: group members share ONE `cortex_installs`
    row, so the peer check cannot see an older member. Recognised from the
    environment or the configured group (the precedence of
    `paths.resolve_install_segment()`), and, for a caller that passes neither,
    from a store directory named after a `install_id` that is not a per-repo
    hash."""
    from . import paths

    group = paths._sanitize_group(os.environ.get("DZP_CORTEX_INSTALL_GROUP") or install_group or "")
    if group:
        return group
    if install_id == Path(db).parent.name and not re.fullmatch(r"[0-9a-f]{12}", install_id):
        return install_id
    return ""


def upgrade_schema(
    db: Path,
    *,
    encryption_key: bytes | None,
    apply: bool,
    install_id: str,
    check_lock: Callable[[], None],
    install_group: str = "",
    confirmed_group: str = "",
) -> tuple[int, int]:
    """Check or atomically upgrade a v4+ store with a consistent pre-upgrade backup.

    Under an install group, applying also needs `confirmed_group` to name it
    (see `upgrade_group_in_effect()`). The same goes for any group registered in
    the store itself, which a caller reaching it through `data_dir` may not have
    configured; several are named separated by commas."""
    conn = _open_migration_connection(db, encryption_key)
    try:
        # Freeze all other SQLite writers, including CLIs that do not use index.lock.
        # The snapshot uses a separate reader of the still-unmodified database.
        conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        target = SUPPORTED_SCHEMA
        if 0 < current < 4:
            raise RuntimeError(
                f"Cannot upgrade schema v{current}: this command upgrades v4 and later. "
                "Older stores are moved up by the migration scripts described in "
                "docs/guides/DZP_CORTEX.md, section 4."
            )
        if current < 4 or current > target or Store._read_meta_schema_version(conn) != current:
            raise RuntimeError(f"Cannot upgrade schema v{current}. Check both schema markers with brain doctor.")
        if not apply or current == target:
            return current, target

        blockers = conn.execute(
            "SELECT install_id, last_seen FROM cortex_installs WHERE install_id != ? AND supported_schema < ? "
            "ORDER BY last_seen DESC, install_id LIMIT 20",
            (install_id, target),
        ).fetchall()
        if blockers:
            listing = "; ".join(f"{row[0]} (last seen {row[1]})" for row in blockers)
            raise RuntimeError(
                f"{len(blockers)} other registered installation(s) still report support below v{target}: "
                f"{listing}. Update those installations and run brain status in each before retrying."
            )

        group = upgrade_group_in_effect(db, install_id, install_group)
        groups = {group} if group else set()
        # A registered id that is not a per-repo hash is a group's shared row.
        groups.update(
            row[0] for row in conn.execute("SELECT install_id FROM cortex_installs")
            if not re.fullmatch(r"[0-9a-f]{12}", row[0])
        )
        confirmed = {name.strip().lower() for name in confirmed_group.split(",")}
        if any(name.lower() not in confirmed for name in groups):
            names = ",".join(sorted(groups))
            raise RuntimeError(
                f"This store is used by install group '{names}'. A group's members share one "
                "registration row, so an older member cannot be detected. Nothing was changed. "
                "Update every installation that uses the group, then rerun with "
                f"--i-have-upgraded-all-installs --confirm-install-group {names}"
            )

        backup = Store.backup_db(
            db, db.parent, retention_count=0, encryption_key=encryption_key,
            required_snapshot_schema=current,
        )
        if backup is None:
            raise RuntimeError("Could not create a verified backup. The schema was left unchanged.")
        print(f"Pre-upgrade backup: {backup}", flush=True)

        for version in range(current + 1, target + 1):
            _MIGRATIONS[version](conn)
        # A store written by an engine that predates the freshness counter has no
        # `content_generation` row, and a missing row reads as "backup not current" for ever
        # (read_content_generation returns None), so Forget and reset would refuse until
        # something was indexed. Start the counter here, in the same transaction, and never
        # touch one that already exists. The pre-upgrade backup above recorded "unknown", so
        # it can never read as current against this value.
        conn.execute("INSERT OR IGNORE INTO metadata(key, value) VALUES ('content_generation', '1')")
        conn.execute(f"PRAGMA user_version = {target}")
        conn.execute("UPDATE metadata SET value = ? WHERE key = 'schema_version'", (str(target),))
        check_lock()
        conn.execute("COMMIT")
        return current, target
    finally:
        # Closing rolls back an uncommitted transaction, including all schema DDL.
        conn.close()


def migrate_v4_to_v5(
    db_path: str | Path, *, create_backup: bool = True, encryption_key: bytes | None = None
) -> dict:
    """T2.6 (v9.13.0 Cortex UI train): explicit v4 -> v5 migration.

    Adds the four research-persistence tables to an existing v4 brain.db and stamps
    PRAGMA user_version = 5. Additive-only: no existing table, column, or row is
    altered or deleted — Phase A (the only phase) is a single BEGIN IMMEDIATE
    transaction, mirroring migrate_cortex_elastic_9_7.py's v3->v4 shape (backup
    before write, one atomic DDL+stamp transaction, explicit-only invocation).

    Packaged as a store.py function rather than a new top-level CLI script per
    T2.6's file-scope directive (brain-side store.py migration framework only).
    A future train task MAY promote this to a standalone --check/--execute/
    --rollback CLI script (matching the v1->v2/v2->v3/v3->v4 precedent, including
    its shared-brain cortex_installs ledger gate) if operational need arises; that
    is out of this task's scope, not overlooked.

    AMD10-6 (SEC-CORTEXMIGRATION-9.13.0-001): pass `encryption_key` (the same
    32-byte key `Store(..., encryption_key=...)` takes) to migrate an
    encrypted-at-rest brain.db. The connection is opened via the encryption-aware
    `Store.connect()` (through `_open_migration_connection`), never a bare
    `sqlite3.connect()` — see that helper's own docstring for why that distinction
    matters. `encryption_key=None` (the default) preserves the exact byte-for-byte
    plaintext behavior this function has always had.

    Returns {"from_schema": 4, "to_schema": 5, "backup_path": str | None}.
    Raises SchemaMismatchError if the DB is not currently at schema v4.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 4:
            raise SchemaMismatchError(
                f"migrate_v4_to_v5 expects schema v4; DB at {path} is v{current}. "
                "Run Store.init_schema() to bring a fresh/legacy DB up to v4 first, "
                "or this DB has already been migrated / is on an unexpected version."
            )
    finally:
        conn.close()

    backup_path: str | None = None
    if create_backup:
        bak = _v5_backup_path(path)
        # Defense-in-depth (mirrors SEC-GRAPH-NEW-004 in migrate_cortex_elastic_9_7.py):
        # the backup must stay in the same directory as the DB.
        if bak.parent.resolve() != path.parent.resolve():
            raise ValueError(
                f"migrate_v4_to_v5: backup path {bak!r} escapes the DB directory "
                f"{path.parent!r}. This should never happen with a well-formed DB path."
            )
        shutil.copy2(str(path), str(bak))
        if bak.stat().st_size != path.stat().st_size:
            bak.unlink(missing_ok=True)
            raise RuntimeError(f"migrate_v4_to_v5: backup size mismatch: {path} vs {bak}")
        backup_path = str(bak)

    conn = _open_migration_connection(path, encryption_key)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _MIGRATIONS[5](conn)
        conn.execute("PRAGMA user_version = 5")
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            ("5",),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {"from_schema": 4, "to_schema": 5, "backup_path": backup_path}


def rollback_v5(db_path: str | Path, *, encryption_key: bytes | None = None) -> dict:
    """T2.6 (v9.13.0 Cortex UI train): explicit v5 -> v4 rollback.

    Drops the four research-persistence tables and reverts PRAGMA user_version to 4,
    inside a single atomic BEGIN IMMEDIATE transaction. No v2/v3/v4 table, column, or
    row is touched.

    DESTRUCTIVE for research data specifically: any row written to research_* tables
    while the DB was at schema v5 is discarded by this call — this is a schema
    rollback, not a data-preserving downgrade. A caller who needs to preserve
    research data must export it (e.g. via dedicated export tooling, out of this
    task's scope) before calling this. All non-research content (content, content_refs,
    cortex_entities/edges, etc.) is completely unaffected, by construction (this
    function only ever DROPs the four research_* tables it created).

    BUG-MIGRATEV7ENC-9.13.0-001: pass `encryption_key` to roll back an
    encrypted-at-rest brain.db -- see `_open_migration_connection`'s docstring
    for the full rationale. `encryption_key=None` (the default) preserves the
    exact byte-for-byte plaintext behavior this function has always had.

    Raises SchemaMismatchError if the DB is not currently at schema v5.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        # Preflight check happens BEFORE any transaction is opened, so a
        # SchemaMismatchError here must propagate as-is — no BEGIN was issued yet,
        # so there is nothing to roll back (a bare ROLLBACK with no active
        # transaction raises its own sqlite3.OperationalError and would mask the
        # real error).
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 5:
            raise SchemaMismatchError(
                f"rollback_v5 expects schema v5; DB at {path} is v{current}."
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table in (
                "research_study_artifacts",
                "research_comparisons",
                "research_annotations",
                "research_investigations",
            ):
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.execute("PRAGMA user_version = 4")
            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
                ("4",),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {"from_schema": 5, "to_schema": 4}


# ---------------------------------------------------------------------------
# T3.34 (v9.13.0 Cortex UI train, `IMPL-003` remediation): persisted evidence
# references — explicit v5<->v6 migration/rollback, mirroring migrate_v4_to_v5/
# rollback_v5's own shape exactly (single BEGIN IMMEDIATE transaction, backup
# before write, explicit-only invocation, same shared-brain safety posture).
# ---------------------------------------------------------------------------


def _v6_backup_path(db_path: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")
    return db_path.parent / f"{db_path.name}.pre9_13_v6.{ts}.bak"


def migrate_v5_to_v6(
    db_path: str | Path, *, create_backup: bool = True, encryption_key: bytes | None = None
) -> dict:
    """T3.34 (v9.13.0 Cortex UI train, `IMPL-003` remediation): explicit
    v5 -> v6 migration.

    Adds the research_evidence_refs table to an existing v5 brain.db and stamps
    PRAGMA user_version = 6. Additive-only: no existing table, column, or row is
    altered or deleted. Mirrors migrate_v4_to_v5's own shape exactly (backup
    before write, one atomic DDL+stamp transaction, explicit-only invocation).

    AMD10-6 (SEC-CORTEXMIGRATION-9.13.0-001): pass `encryption_key` to migrate an
    encrypted-at-rest brain.db, exactly like `migrate_v4_to_v5` — see that
    function's own AMD10-6 docstring note and `_open_migration_connection`'s
    docstring for the full rationale. `encryption_key=None` (the default)
    preserves the exact byte-for-byte plaintext behavior this function has
    always had.

    Returns {"from_schema": 5, "to_schema": 6, "backup_path": str | None}.
    Raises SchemaMismatchError if the DB is not currently at schema v5.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 5:
            raise SchemaMismatchError(
                f"migrate_v5_to_v6 expects schema v5; DB at {path} is v{current}. "
                "Run Store.init_schema() to bring a fresh/legacy DB up to v5 first, "
                "or this DB has already been migrated / is on an unexpected version."
            )
    finally:
        conn.close()

    backup_path: str | None = None
    if create_backup:
        bak = _v6_backup_path(path)
        # Defense-in-depth (mirrors SEC-GRAPH-NEW-004 / migrate_v4_to_v5's own
        # identical check): the backup must stay in the same directory as the DB.
        if bak.parent.resolve() != path.parent.resolve():
            raise ValueError(
                f"migrate_v5_to_v6: backup path {bak!r} escapes the DB directory "
                f"{path.parent!r}. This should never happen with a well-formed DB path."
            )
        shutil.copy2(str(path), str(bak))
        if bak.stat().st_size != path.stat().st_size:
            bak.unlink(missing_ok=True)
            raise RuntimeError(f"migrate_v5_to_v6: backup size mismatch: {path} vs {bak}")
        backup_path = str(bak)

    conn = _open_migration_connection(path, encryption_key)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _MIGRATIONS[6](conn)
        conn.execute("PRAGMA user_version = 6")
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            ("6",),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {"from_schema": 5, "to_schema": 6, "backup_path": backup_path}


def rollback_v6(db_path: str | Path, *, encryption_key: bytes | None = None) -> dict:
    """T3.34 (v9.13.0 Cortex UI train, `IMPL-003` remediation): explicit
    v6 -> v5 rollback.

    Drops the research_evidence_refs table and reverts PRAGMA user_version to 5,
    inside a single atomic BEGIN IMMEDIATE transaction. No v1-v5 table, column, or
    row is touched.

    DESTRUCTIVE for evidence-reference data specifically: any row written to
    research_evidence_refs while the DB was at schema v6 is discarded by this
    call — same rollback semantics as rollback_v5's own docstring.

    BUG-MIGRATEV7ENC-9.13.0-001: pass `encryption_key` to roll back an
    encrypted-at-rest brain.db -- see `_open_migration_connection`'s docstring
    for the full rationale. `encryption_key=None` (the default) preserves the
    exact byte-for-byte plaintext behavior this function has always had.

    Raises SchemaMismatchError if the DB is not currently at schema v6.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 6:
            raise SchemaMismatchError(
                f"rollback_v6 expects schema v6; DB at {path} is v{current}."
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS research_evidence_refs")
            conn.execute("PRAGMA user_version = 5")
            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
                ("5",),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {"from_schema": 6, "to_schema": 5}


# ---------------------------------------------------------------------------
# T3.27a (v9.13.0 Cortex UI train, P3 wave P3-I dispatch group I-B): theme
# package content -- explicit v6<->v7 migration/rollback, mirroring
# migrate_v5_to_v6/rollback_v6's own shape exactly (single BEGIN IMMEDIATE
# transaction, backup before write, explicit-only invocation, same
# shared-brain safety posture).
# ---------------------------------------------------------------------------


def _v7_backup_path(db_path: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")
    return db_path.parent / f"{db_path.name}.pre9_13_v7.{ts}.bak"


def migrate_v6_to_v7(
    db_path: str | Path, *, create_backup: bool = True, encryption_key: bytes | None = None
) -> dict:
    """T3.27a (v9.13.0 Cortex UI train, P3 wave P3-I dispatch group I-B):
    explicit v6 -> v7 migration.

    Adds the three theme-package-content tables (+ one immutability
    trigger) to an existing v6 brain.db and stamps PRAGMA user_version = 7.
    Additive-only: no existing table, column, or row is altered or deleted.
    Mirrors migrate_v5_to_v6's own shape exactly (backup before write, one
    atomic DDL+stamp transaction, explicit-only invocation).

    BUG-MIGRATEV7ENC-9.13.0-001: pass `encryption_key` to migrate an
    encrypted-at-rest brain.db, exactly like `migrate_v4_to_v5`/
    `migrate_v5_to_v6` (AMD10-6, `SEC-CORTEXMIGRATION-9.13.0-001`) -- see
    `_open_migration_connection`'s docstring for the full rationale.
    `encryption_key=None` (the default) preserves the exact byte-for-byte
    plaintext behavior this function has always had.

    Returns {"from_schema": 6, "to_schema": 7, "backup_path": str | None}.
    Raises SchemaMismatchError if the DB is not currently at schema v6.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 6:
            raise SchemaMismatchError(
                f"migrate_v6_to_v7 expects schema v6; DB at {path} is v{current}. "
                "Run Store.init_schema() to bring a fresh/legacy DB up to v6 first, "
                "or this DB has already been migrated / is on an unexpected version."
            )
    finally:
        conn.close()

    backup_path: str | None = None
    if create_backup:
        bak = _v7_backup_path(path)
        if bak.parent.resolve() != path.parent.resolve():
            raise ValueError(
                f"migrate_v6_to_v7: backup path {bak!r} escapes the DB directory "
                f"{path.parent!r}. This should never happen with a well-formed DB path."
            )
        shutil.copy2(str(path), str(bak))
        if bak.stat().st_size != path.stat().st_size:
            bak.unlink(missing_ok=True)
            raise RuntimeError(f"migrate_v6_to_v7: backup size mismatch: {path} vs {bak}")
        backup_path = str(bak)

    conn = _open_migration_connection(path, encryption_key)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _MIGRATIONS[7](conn)
        conn.execute("PRAGMA user_version = 7")
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            ("7",),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {"from_schema": 6, "to_schema": 7, "backup_path": backup_path}


def rollback_v7(db_path: str | Path, *, encryption_key: bytes | None = None) -> dict:
    """T3.27a (v9.13.0 Cortex UI train, P3 wave P3-I dispatch group I-B):
    explicit v7 -> v6 rollback.

    Drops the trigger and the three theme-package-content tables and
    reverts PRAGMA user_version to 6, inside a single atomic BEGIN
    IMMEDIATE transaction. No v1-v6 table, column, or row is touched.

    DESTRUCTIVE for theme package content specifically: any row written to
    theme_packages/theme_package_token_values/theme_package_assets while
    the DB was at schema v7 is discarded by this call -- same rollback
    semantics as rollback_v5/rollback_v6's own docstrings. This is a
    schema rollback of CONTENT ONLY -- the sibling control.db
    `theme_installations` rows (identity/provenance/activation state) are
    completely unaffected by this function (a different database, never
    opened here); after this rollback those rows would have a
    `package_content_hash` pointing at content that no longer exists, the
    exact same "content_state='unavailable'" honest-degradation path
    `cortex/control/store.py`'s own `_migrate_v4_add_theme_content_pointer`
    backfill already establishes for pre-T3.27a rows.

    BUG-MIGRATEV7ENC-9.13.0-001: pass `encryption_key` to roll back an
    encrypted-at-rest brain.db -- see `_open_migration_connection`'s docstring
    for the full rationale. `encryption_key=None` (the default) preserves the
    exact byte-for-byte plaintext behavior this function has always had.

    Raises SchemaMismatchError if the DB is not currently at schema v7.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 7:
            raise SchemaMismatchError(
                f"rollback_v7 expects schema v7; DB at {path} is v{current}."
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TRIGGER IF EXISTS trg_theme_packages_immutable")
            conn.execute("DROP TABLE IF EXISTS theme_package_assets")
            conn.execute("DROP TABLE IF EXISTS theme_package_token_values")
            conn.execute("DROP TABLE IF EXISTS theme_packages")
            conn.execute("PRAGMA user_version = 6")
            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
                ("6",),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {"from_schema": 7, "to_schema": 6}


# ---------------------------------------------------------------------------
# AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124): explicit
# v7 -> v8 migration / v8 -> v7 rollback for the Forget-record tombstone
# table. Byte-for-byte mirrors of migrate_v6_to_v7/rollback_v7 immediately
# above (backup before write, one atomic DDL+stamp transaction,
# explicit-only invocation, same shared-brain safety posture).
# ---------------------------------------------------------------------------


def _v8_backup_path(db_path: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-%fZ")
    return db_path.parent / f"{db_path.name}.pre9_13_v8.{ts}.bak"


def migrate_v7_to_v8(
    db_path: str | Path, *, create_backup: bool = True, encryption_key: bytes | None = None
) -> dict:
    """AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124):
    explicit v7 -> v8 migration.

    Adds the forgotten_sources tombstone table to an existing v7 brain.db
    and stamps PRAGMA user_version = 8. Additive-only: no existing table,
    column, or row is altered or deleted. Mirrors migrate_v6_to_v7's own
    shape exactly (backup before write, one atomic DDL+stamp transaction,
    explicit-only invocation).

    Pass `encryption_key` to migrate an encrypted-at-rest brain.db, exactly
    like migrate_v4_to_v5/migrate_v5_to_v6/migrate_v6_to_v7 -- see
    `_open_migration_connection`'s docstring for the full rationale.
    `encryption_key=None` (the default) preserves the exact byte-for-byte
    plaintext behavior every sibling migration function has always had.

    Returns {"from_schema": 7, "to_schema": 8, "backup_path": str | None}.
    Raises SchemaMismatchError if the DB is not currently at schema v7.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 7:
            raise SchemaMismatchError(
                f"migrate_v7_to_v8 expects schema v7; DB at {path} is v{current}. "
                "Run Store.init_schema() to bring a fresh/legacy DB up to v7 first, "
                "or this DB has already been migrated / is on an unexpected version."
            )
    finally:
        conn.close()

    backup_path: str | None = None
    if create_backup:
        bak = _v8_backup_path(path)
        if bak.parent.resolve() != path.parent.resolve():
            raise ValueError(
                f"migrate_v7_to_v8: backup path {bak!r} escapes the DB directory "
                f"{path.parent!r}. This should never happen with a well-formed DB path."
            )
        shutil.copy2(str(path), str(bak))
        if bak.stat().st_size != path.stat().st_size:
            bak.unlink(missing_ok=True)
            raise RuntimeError(f"migrate_v7_to_v8: backup size mismatch: {path} vs {bak}")
        backup_path = str(bak)

    conn = _open_migration_connection(path, encryption_key)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _MIGRATIONS[8](conn)
        conn.execute("PRAGMA user_version = 8")
        conn.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            ("8",),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {"from_schema": 7, "to_schema": 8, "backup_path": backup_path}


def rollback_v8(db_path: str | Path, *, encryption_key: bytes | None = None) -> dict:
    """AMD14-2 (v9.13.0 Cortex UI train, USER rulings D122/D123/D124):
    explicit v8 -> v7 rollback.

    Drops the forgotten_sources table and reverts PRAGMA user_version to 7,
    inside a single atomic BEGIN IMMEDIATE transaction. No v1-v7 table,
    column, or row is touched.

    DESTRUCTIVE for the tombstone specifically: every forgotten_sources row
    is discarded by this call -- same rollback semantics as
    rollback_v5/rollback_v6/rollback_v7's own docstrings. This does NOT
    restore any content a forget_source() call already deleted -- that
    deletion is permanent and independent of this schema rollback. The
    consequence an operator must understand: after this rollback, every
    source that was tombstoned while at schema v8 becomes eligible for
    ordinary re-discovery and re-ingestion again on the next `brain index`
    run (assuming the underlying file still exists on disk) -- this is the
    exact resurrection-on-reindex scenario D124's tombstone exists to
    prevent, now reachable via schema rollback rather than ordinary
    reindex. This is a disclosed, deliberate consequence of rolling back
    the schema that stores the protection, not a bug in this function.

    Pass `encryption_key` to roll back an encrypted-at-rest brain.db -- see
    `_open_migration_connection`'s docstring for the full rationale.
    `encryption_key=None` (the default) preserves the exact byte-for-byte
    plaintext behavior every sibling rollback function has always had.

    Raises SchemaMismatchError if the DB is not currently at schema v8.
    """
    path = Path(db_path)
    conn = _open_migration_connection(path, encryption_key)
    try:
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current != 8:
            raise SchemaMismatchError(
                f"rollback_v8 expects schema v8; DB at {path} is v{current}."
            )
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS forgotten_sources")
            conn.execute("PRAGMA user_version = 7")
            conn.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
                ("7",),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    return {"from_schema": 8, "to_schema": 7}


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    an = math.sqrt(sum(x * x for x in a)) or 1.0
    bn = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (an * bn)


def _overfetch_k(k: int) -> int:
    """BUG-CORTEX-006: fetch extra candidates so dedup can still return k distinct."""
    return max(k * 8, k + 50)


def _dedupe_by_content(rows: list[dict], k: int) -> list[dict]:
    """Collapse rows sharing a content_hash, keeping the first (lowest-distance)
    occurrence, and return at most k distinct results. Order is preserved."""
    seen: set[str] = set()
    out: list[dict] = []
    for row in rows:
        digest = row.get("content_hash")
        if digest in seen:
            continue
        seen.add(digest)
        out.append(row)
        if len(out) >= k:
            break
    return out


# A scope is always a 12-hex install_id, so a scoped key is exactly `@<12-hex>/<rel>`.
# Matching this precise shape avoids stripping a legitimate repo path like "@team/x.md".
# CODE-001 (v9.3.3): canonical single definition of the scoped-key pattern. ingest.py
# imports this rather than redeclaring it, so a future scope-format change updates one
# place and both modules stay consistent (was duplicated in store.py + ingest.py).
_SCOPED_PREFIX_RE = re.compile(r"^@[0-9a-f]{12}/")


def dedup_report(store: "Store", *, redactor=None) -> dict:
    """IMPL-003 (v9.3.3) / Phase 5 (v9.4.0): READ-ONLY duplicate analysis.

    Schema-aware: returns different metric shapes for v1 and v2.

    v2 (content-addressed) returns:
      total_refs      (int):   rows in content_refs
      unique_content  (int):   rows in content (distinct content_hash values)
      shared_content  (int):   content rows with ref_count > 1 (reused across sources)
      dedup_savings   (int):   total_refs - unique_content (vectors saved vs naive storage)
      dedup_ratio     (float): dedup_savings / total_refs  (0.0 if empty)
      top_duplicates  (list):  top-10 content_hashes by ref count (desc), each entry:
                                { content_hash, occurrences, text_preview }

    v1 (legacy) returns the original shape:
      total_chunks    (int):   total rows in chunks table
      unique_hashes   (int):   distinct content_hash values
      duplicate_chunks(int):   chunks that share a content_hash with at least one other
      duplicate_ratio (float): duplicate_chunks / total_chunks  (0.0 if empty)
      top_duplicates  (list):  top-10 content_hashes by share count (desc)

    SEC-CORTEX-DIAG-003 (v9.3.3): `redactor` is an optional callable `(text) -> bool`.
    When supplied and it returns True for a chunk's text, the `text_preview` is replaced
    with a redaction marker instead of the raw snippet. Callers pass `contains_secret`
    (injected from ingest to avoid a store<-ingest import cycle) so any chunk that slipped
    past the indexing-time secret filter is not re-disclosed to stdout by this report.
    """
    store.init_schema()

    def _preview(text: str) -> str:
        if redactor is not None and redactor(text):
            return "[REDACTED — possible secret]"
        return text[:80]

    with store.connect() as conn:
        if store._active_schema in (2, 3, 4, 5, 6, 7, 8):
            # v2/v3/v4/v5/v6: content-addressed metrics (v3+ is a superset of v2; same core tables).
            # total_refs = all content_refs rows (one per source occurrence).
            # unique_content = distinct content rows (one per distinct content_hash).
            # shared_content = content rows referenced by more than one ref.
            # dedup_savings = vectors saved vs a naive per-ref storage model.
            total_refs = int(conn.execute("SELECT COUNT(*) FROM content_refs").fetchone()[0])
            unique_content = int(conn.execute("SELECT COUNT(*) FROM content").fetchone()[0])
            # Count content rows that have more than one ref pointing at them.
            shared_content = int(conn.execute(
                """
                SELECT COUNT(*) FROM (
                  SELECT content_hash
                  FROM content_refs
                  GROUP BY content_hash
                  HAVING COUNT(*) > 1
                )
                """
            ).fetchone()[0])
            dedup_savings = max(0, total_refs - unique_content)
            ratio = dedup_savings / total_refs if total_refs > 0 else 0.0
            # Top-10 content_hashes by ref count, for shared content only.
            top_rows = conn.execute(
                """
                SELECT cr.content_hash, COUNT(*) AS occurrences,
                       c.text AS text_preview
                FROM content_refs cr
                JOIN content c ON c.content_hash = cr.content_hash
                GROUP BY cr.content_hash
                HAVING COUNT(*) > 1
                ORDER BY occurrences DESC
                LIMIT 10
                """
            ).fetchall()

            top_dupes = [
                {
                    "content_hash": str(r[0]),
                    "occurrences": int(r[1]),
                    "text_preview": _preview(str(r[2])),
                }
                for r in top_rows
            ]
            return {
                "total_refs": total_refs,
                "unique_content": unique_content,
                "shared_content": shared_content,
                "dedup_savings": dedup_savings,
                "dedup_ratio": round(ratio, 4),
                "top_duplicates": top_dupes,
            }

        else:
            # v1 legacy path — shape unchanged for backward compatibility.
            total = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            unique = int(conn.execute("SELECT COUNT(DISTINCT content_hash) FROM chunks").fetchone()[0])
            duplicate_chunks = total - unique if total > unique else 0
            ratio = duplicate_chunks / total if total > 0 else 0.0
            top_rows = conn.execute(
                """
                SELECT content_hash, COUNT(*) AS occurrences,
                       MIN(text) AS text_preview
                FROM chunks
                GROUP BY content_hash
                HAVING COUNT(*) > 1
                ORDER BY occurrences DESC
                LIMIT 10
                """
            ).fetchall()

            top_dupes = [
                {
                    "content_hash": str(r[0]),
                    "occurrences": int(r[1]),
                    "text_preview": _preview(str(r[2])),
                }
                for r in top_rows
            ]
            return {
                "total_chunks": total,
                "unique_hashes": unique,
                "duplicate_chunks": duplicate_chunks,
                "duplicate_ratio": round(ratio, 4),
                "top_duplicates": top_dupes,
            }


def integrity_report(store: "Store") -> dict:
    """IMPL-003 (v9.3.3) / Phase 5 (v9.4.0): READ-ONLY integrity check for brain doctor.

    Schema-aware: returns different field shapes for v1 and v2.

    v2 (content-addressed) returns:
      schema_version     (int):         always 2 for a v2 DB
      content_count      (int):         rows in content table (one per distinct content_hash)
      vector_count       (int):         rows in content_vectors (must equal content_count)
      refs_count         (int):         rows in content_refs (one per source occurrence)
      integrity_ok       (bool):        True when content_count == vector_count
      mismatch_detail    (str | None):  description if content/vector counts disagree
      trust_distribution (dict):        {trust_level: count, ...} (from content_refs)

    v1 (legacy) returns the original shape:
      chunks_count       (int):         rows in chunks
      rowmap_count       (int):         rows in rowmap
      vectors_count      (int):         rows in chunk_vectors
      integrity_ok       (bool):        True when all three counts are equal
      mismatch_details   (str | None):  description if mismatch detected
      trust_distribution (dict):        {trust_level: count, ...}
    """
    store.init_schema()
    with store.connect() as conn:
        if store._active_schema in (2, 3, 4, 5, 6, 7, 8):
            # v2/v3/v4/v5/v6: same core tables; v3 adds graph tables, v4 adds
            # last_recalled_at, v5/v6 add the (unrelated) research_* tables.
            content_count = int(conn.execute("SELECT COUNT(*) FROM content").fetchone()[0])
            vector_count = int(conn.execute("SELECT COUNT(*) FROM content_vectors").fetchone()[0])
            refs_count = int(conn.execute("SELECT COUNT(*) FROM content_refs").fetchone()[0])
            trust_rows = conn.execute(
                "SELECT trust, COUNT(*) FROM content_refs GROUP BY trust ORDER BY trust"
            ).fetchall()
            trust_dist = {str(r[0]): int(r[1]) for r in trust_rows}
            # v2 integrity invariant: one vector per content_hash (content_count == vector_count).
            ok = (content_count == vector_count)
            mismatch = None
            if not ok:
                mismatch = f"content={content_count}, content_vectors={vector_count}"
            return {
                "schema_version": store._active_schema,
                "content_count": content_count,
                "vector_count": vector_count,
                "refs_count": refs_count,
                "integrity_ok": ok,
                "mismatch_detail": mismatch,
                "trust_distribution": trust_dist,
            }
        else:
            # v1 legacy — shape unchanged for backward compatibility.
            chunks_count = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            rowmap_count = int(conn.execute("SELECT COUNT(*) FROM rowmap").fetchone()[0])
            vectors_count = int(conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0])
            trust_rows = conn.execute(
                "SELECT trust, COUNT(*) FROM chunks GROUP BY trust ORDER BY trust"
            ).fetchall()
            trust_dist = {str(r[0]): int(r[1]) for r in trust_rows}
            ok = (chunks_count == rowmap_count == vectors_count)
            mismatch = None
            if not ok:
                mismatch = f"chunks={chunks_count}, rowmap={rowmap_count}, vectors={vectors_count}"
            return {
                "chunks_count": chunks_count,
                "rowmap_count": rowmap_count,
                "vectors_count": vectors_count,
                "integrity_ok": ok,
                "mismatch_details": mismatch,
                "trust_distribution": trust_dist,
            }


def engine_hash() -> str:
    """IMPL-003 (v9.3.3): Compute a stable SHA-256 digest of all cortex .py files.

    Returns a hex string. Callers can compare this between installs to detect
    engine drift without distributing separate checksums. READ-ONLY.
    """
    cortex_dir = Path(__file__).resolve().parent
    py_files = sorted(cortex_dir.glob("*.py"))
    h = hashlib.sha256()
    for f in py_files:
        h.update(f.name.encode("utf-8"))
        h.update(f.read_bytes())
    return h.hexdigest()


def build_compact_result(
    repo: "Path",
    cfg: dict,
    store: "Store",
    *,
    dry_run: bool = False,
    allow_unsafe: bool = False,
    lock_held_by_caller: bool = False,
) -> dict:
    """`brain compact` compute (WI-S3-6 origin, v9.7.0; relocated UI-01c, v9.13.0).

    Derives the index.lock/data-dir paths and backup-retention count from
    repo/cfg exactly as brain.py's `_compact()` CLI handler previously did
    inline, calls `store.compact()`, and shapes the result into the same
    output dict brain.py has always printed (before_mb/after_mb/freed_mb/
    orphan_content_rows_deleted/dry_run/aborted_lock_held/integrity_check).
    Zero print -- brain.py's `_compact()` wrapper renders the JSON and owns
    the exit code (always 0; S3-RISK-003's lock-held abort is a "soft"
    condition reported via `aborted_lock_held`, not a non-zero exit).

    `dry_run`/`allow_unsafe` are taken as typed keywords (not a raw `args`
    Namespace) per the compute/render ruling -- the CLI wrapper is
    responsible for unpacking `args.dry_run`.
    """
    from . import paths as _paths

    # FIX (BUG-CORTEXALLOWUNSAFE-9.13.0-001, v9.13.0): db_path and data_dir_path
    # are derived from the same repo/cfg and MUST honor the caller's
    # allow_unsafe identically. The UI-01c relocation preserved a latent
    # pre-relocation inconsistency where db_path was called WITHOUT
    # allow_unsafe (`paths.db_path(repo, cfg)`, no kwarg) while data_dir_path
    # below DID pass it -- an explicit allow_unsafe=True override still hit
    # UnsafePathError from the db_path leg alone. Deliberate behavior fix,
    # scheduled by the controller as a follow-up to the disclosed relocation
    # note; both legs now pass allow_unsafe=allow_unsafe consistently.
    db_path = _paths.db_path(repo, cfg, allow_unsafe=allow_unsafe)
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-004, Megumi change 7): a caller that ALREADY holds
    # index.lock (the UI compact route holds REPLACE and the lock) must not make compact abort on its
    # own lock. `lock_held_by_caller=True` passes no lock path; the default is unchanged.
    lock_path = None if lock_held_by_caller else db_path.parent / "index.lock"
    data_dir_path = _paths.data_dir(repo, cfg, allow_unsafe=allow_unsafe)
    retention = int(cfg.get("backup_retention_count", 3))

    result = store.compact(
        dry_run=dry_run,
        lock_path=lock_path,
        data_dir=data_dir_path,
        backup_retention_count=retention,
    )

    return {
        "before_mb": result["before_mb"],
        "after_mb": result["after_mb"],
        "freed_mb": result.get("freed_mb_estimate", max(0.0, result["before_mb"] - result["after_mb"])),
        "orphan_content_rows_deleted": result["orphan_content_rows_deleted"],
        "dry_run": result.get("dry_run", dry_run),
        "aborted_lock_held": result.get("aborted_lock_held", False),
        "integrity_check": result.get("integrity_check"),
    }


def build_bm25_sweep_result(
    repo: "Path",
    cfg: dict,
    store: "Store",
    *,
    dry_run: bool = False,
    allow_unsafe: bool = False,
    lock_held_by_caller: bool = False,
) -> dict:
    """`brain compact --sweep-bm25` compute (SEC-CORTEXBM25ORPHAN-9.13.0-P3-001,
    ISS-BM25ORPHANS-9.13.0-001, train row AMD10-47, USER D152).

    Mirrors `build_compact_result`'s own repo/cfg -> lock_path/data_dir_path
    derivation exactly (Todo's design §2.6, Megumi's plan-review approval),
    calls `store.sweep_bm25_orphans()`, and shapes the result into the output
    dict `brain.py`'s `_compact()` CLI handler prints. Zero print -- the CLI
    wrapper renders JSON and owns the exit code; a `RuntimeError` from the
    fail-closed backup requirement propagates to the caller unchanged (the
    CLI wrapper is responsible for rendering it as a non-zero exit).

    `dry_run`/`allow_unsafe` are taken as typed keywords (not a raw `args`
    Namespace), matching `build_compact_result`'s own compute/render split.
    """
    from . import paths as _paths

    db_path = _paths.db_path(repo, cfg, allow_unsafe=allow_unsafe)
    lock_path = None if lock_held_by_caller else db_path.parent / "index.lock"  # AMD10-102a1, see build_compact_result
    data_dir_path = _paths.data_dir(repo, cfg, allow_unsafe=allow_unsafe)
    retention = int(cfg.get("backup_retention_count", 3))

    result = store.sweep_bm25_orphans(
        dry_run=dry_run,
        lock_path=lock_path,
        data_dir=data_dir_path,
        backup_retention_count=retention,
    )

    return {
        "before_mb": result["before_mb"],
        "after_mb": result["after_mb"],
        "bm25_orphan_rows_deleted": result["bm25_orphan_rows_deleted"],
        "dry_run": result.get("dry_run", dry_run),
        "aborted_lock_held": result.get("aborted_lock_held", False),
        "fts5_integrity_check": result.get("fts5_integrity_check"),
    }


def _display_source(source_path: str) -> str:
    """Strip an install-scope prefix ('@<12-hex>/<rel>' -> '<rel>') for citations.

    BUG-CORTEX-005 (v9.3.0): shared-brain storage keys carry a '@<install-id>/' prefix;
    users want clean repo-relative provenance in query output, not the namespace.
    Unscoped keys (the default) and real paths that merely start with '@' are
    returned unchanged.
    """
    if _SCOPED_PREFIX_RE.match(source_path):
        return source_path.split("/", 1)[1]
    return source_path


def _scoped_storage_key(display_path: str, *, scope: str) -> str:
    """Inverse of `_display_source()`: re-apply an install-scope prefix to a
    caller-supplied DISPLAY-form path.

    SEC-CORTEXFORGETSCOPE-9.13.0-P1-001 (Megumi's design ruling, C.4): every
    query result a caller ever sees is `_display_source()`-stripped, so a
    caller (the Forget facade, in particular) that receives a `source_path`
    back from the frontend only ever has the DISPLAY form -- never the raw,
    install-scoped `content_refs.storage_key` an install that has opted into
    a shared/scoped store (`paths.index_scope()` non-empty) actually stores
    rows under. This is the missing other half of `_display_source()`'s
    one-way strip, mirroring `ingest.py`'s own private `_storage_key()`/
    `_scope_prefix()` helpers byte-for-byte (`f"@{scope}/" + rel`), so a
    source indexed under a given scope and a source looked up under that
    SAME scope always agree on the key, whichever direction the transform
    runs.

    `scope` is the caller's ALREADY-RESOLVED `paths.index_scope(repo, cfg)`
    value (a bare 12-hex install_id, e.g. `"a1b2c3d4e5f6"`, or `""` for an
    unscoped install) -- this function does no scope resolution of its own,
    matching `_display_source()`'s own "pure string transform" character.
    It is a plain function, not a `Store` method: per the design ruling,
    `Store`'s own methods (`count_refs_for_source`/`forget_source`/
    `un_forget_source`/`forgotten_sources`) stay scope-agnostic, operating on
    whatever key they are handed; re-scoping is the CALLER's job.

    Idempotent guard: a `display_path` that ALREADY carries THIS scope's own
    `@<scope>/` prefix is returned unchanged (never double-prefixed -- a
    double-prefixed key would silently create a phantom, permanently
    unreachable `storage_key`). `scope=""` (unscoped install) also returns
    the input unchanged, mirroring `_display_source()`'s own no-op on an
    unscoped key. A `display_path` that carries a DIFFERENT scope's prefix
    is likewise returned unchanged by this pure transform -- this function
    makes no policy decision about whether that is acceptable input; the
    caller (the Forget facade's `_validate_source_path()`) rejects ANY
    already-scoped-looking `source_path` before it ever reaches this
    function, so that case cannot occur through the facade in practice.
    """
    if not scope:
        return display_path
    own_prefix = f"@{scope}/"
    if display_path.startswith(own_prefix):
        return display_path
    if _SCOPED_PREFIX_RE.match(display_path):
        return display_path
    return f"{own_prefix}{display_path}"


def _row_to_result(row: sqlite3.Row) -> dict:
    """Build result dict from a v1 chunks-joined row."""
    return {
        "id": row["id"],
        "text": row["text"],
        "source_path": _display_source(row["source_path"]),
        "line_start": int(row["line_start"]),
        "line_end": int(row["line_end"]),
        "source_type": row["source_type"],
        "content_hash": row["content_hash"],
        "trust": row["trust"],
        "suspect": bool(row["suspect"]),
        "recorded_date": row["recorded_date"],
        "distance": float(row["distance"]) if "distance" in row.keys() else 0.0,
    }


def _row_to_result_v2(row: sqlite3.Row) -> dict:
    """Build result dict from a v2 content+content_refs joined row.

    The public result contract is identical to v1 — same field names, same types.
    source_path is display-stripped of any scope prefix for clean citation output.
    """
    return {
        "id": row["id"],
        "text": row["text"],
        "source_path": _display_source(row["source_path"]),
        "line_start": int(row["line_start"]),
        "line_end": int(row["line_end"]),
        "source_type": row["source_type"],
        "content_hash": row["content_hash"],
        "trust": row["trust"],
        "suspect": bool(row["suspect"]),
        "recorded_date": row["recorded_date"],
        "distance": float(row["distance"]) if "distance" in row.keys() else 0.0,
    }
