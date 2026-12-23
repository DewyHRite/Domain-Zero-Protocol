"""cortex_ui.service.api.backup -- `GET /api/v1/backup/list`, `POST
/api/v1/backup/restore` (tasks T3.6-T3.9, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 89: "Workflows: Manage
encryption; Repair Cortex; Restore safely; Reset safely ... same dir + facade
routes (`encryption.py`, `recovery.py`, `backup.py`, `reset.py`) ...
`backup_status_checker` threaded server-side"). Backs the "Restore safely"
(T3.8) Guided Workflow.

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3 (capability classes, the four-gate destructive/
break-glass model), Sec10 (Backup domain: "list, verify, restore, and
break-glass unverified restore").

SCOPE (disclosed, T3.6-T3.9's own narrower-per-workflow precedent -- see
`encryption.py`'s "Phase-3 follow-up work" note and `reset.py`'s "safely" vs.
"unsafely" split for the identical pattern): "Restore safely" wires the
VERIFIED restore path only -- `cortex_ui.facade.backup.restore_backup`
(`destructive`), preceded server-side by a REAL call to `verify_backup`
(never trusting a client-asserted "already verified" flag). The `break_glass`
UNVERIFIED restore sibling (`restore_backup_unverified`) is deliberately OUT
of this route module's scope -- "safely" in the workflow's own name is
exactly the VERIFIED-only framing; an unverified-restore affordance is a
separate, even-more-sensitive UI surface that belongs to its own dedicated
task, not silently folded in here.

CREATE-BACKUP EXTENSION (FEAT-CORTEXUIBACKUPCREATE-9.13.0-001 /
SEC-CORTEXUIBACKUPCREATE-9.13.0-001, v9.13.0, `ISS-STEPUPNOCHANNEL-9.13.0-001`
EXTENSION): the plain `create_backup` (`mutate`) -- previously noted above as
out of this module's scope -- is now wired here too, as `POST /api/v1/
backup/create` (`_create_backup`), closing the dead-end where a destructive
action refused with `BACKUP_REQUIRED` had no in-app remedy. See
`_create_backup`'s own docstring for the full Ruling 1/Ruling 2/server-
hardcoding rationale (Megumi's threat-model EXTENSION governs this route).

CAPABILITY-CLASS DETERMINATION (disclosed, verified directly against the
facade's own decorators, not assumed): `list_backups` is `read`-class
(`@capability("read")`, this SAME task flips it `wired=False -> wired=True`,
see `cortex_ui/facade/backup.py`'s own docstring). `restore_backup` is
`destructive`-class (`@capability("destructive")`, already real+wired) --
per the standing Megumi duty this task's dispatch names, every destructive
capability composes the shared `DestructiveConfirmModal` on the frontend AND
is enforced server-side by `authz.py`'s own four-gate model (fresh password,
terminal step-up, typed consequence, CURRENT backup-status acknowledgement).

BACKUP_STATUS_CHECKER (the plan row's own parenthetical, "threaded server-
side"): `is_backup_current()`/`default_backup_status_checker()` below are
this train wave's FIRST real implementation of governing Sec6.3's Gate 4
predicate ("a current backup-status acknowledgement") -- previously every
destructive/break_glass-capable route in this codebase omitted
`backup_status_checker` entirely, which `authz.py::authorize()`'s own
documented fail-closed default (`is_backup_current = backup_status_checker()
if backup_status_checker is not None else False`) turns into an
unconditional Gate-4 refusal. DEFINITION -- UPDATED (ISS-BACKUPFRESHRACE-
9.13.0-001 T1, v9.13.0 A18-3; supersedes the original mtime-ordering
definition below): "current" means the MOST RECENT `<data_dir>/backups/
brain-*.db` file's own manifest-recorded `content_generation` equals the
LIVE `brain.db`'s CURRENT `content_generation` -- i.e. no genuine
`content_refs`/`content_vectors` mutation has landed on the live DB since
the last backup was taken. The ORIGINAL definition (raw mtime-ordering,
"the most recent backup file's own mtime is at or after the live db's own
mtime") is RETIRED: it falsely reported staleness on almost every real
Forget ceremony run, because `Store.init_schema()`'s `cortex_installs`
heartbeat write moves `brain.db`'s mtime on every `Store` construction,
including a read-only Forget-preview call, with no content change at all.
See `is_backup_current()`'s own docstring for the full root-cause writeup
and the design/review records this wave produced. A missing live
`brain.db` is still treated as vacuously current (`True`) -- there is no
data yet whose loss a backup gate needs to protect against. Built ONCE here
and imported by
`encryption.py`/`recovery.py`/`reset.py` (this wave's other three destructive
routes) via the SAME single `app.state.backup_status_checker` instance
`cortex_ui.service.app.create_app()` now constructs -- avoiding four
independently-constructed, potentially-drifting copies of the identical
predicate. `PRC-P2-3 (T3.17-T3.20)` (plan row 91, forward-carried) is
expected to reuse this SAME function for its own destructive routes rather
than re-deriving it.

RESOURCE CONSTRUCTION -- INDEPENDENT (mirrors `indexing.py`'s/`storage.py`'s
own precedent): `restore_backup`/`list_backups` both need `db: Path`/
`data_dir: Path` directly, not a `Store`/`Embedder` pair -- this module
builds its OWN lazy `(db, data_dir, cfg)` triple via `cortex.paths.db_path`/
`data_dir`, never constructing a `Store` at all (unlike `indexing.py`/
`storage.py`, which both need one) -- restoring/listing backups is pure
filesystem work, no live DB connection is opened by either route.

PATH-TRAVERSAL DEFENSE (adversarial payload target, mandated test):
`backup_id` is a CLIENT-SUPPLIED string -- this route NEVER joins it onto a
filesystem path without validating it first. `_resolve_backup_candidate()`
rejects any value containing a path separator (`/`, `\\`) or a `..` segment,
requires the exact `brain-<...>.db` naming convention `list_backups`'s own
output already uses, and re-verifies containment via
`Path.resolve()`/`os.path.commonpath` (the same traversal-safe technique
`cortex_ui.service.app._build_spa_routes()`'s own header cites for
`StaticFiles.lookup_path`) before ever touching the filesystem. A
non-existent (but otherwise well-formed) candidate maps to
`RESOURCE_NOT_FOUND`, never a raw `FileNotFoundError`.

AUTHORIZATION (governing Sec6.3): `list_backups` is `read`-class -- Gate 0
only. `restore_backup` is `destructive`-class -- the full four-gate model,
including the REAL `backup_status_checker` above (never omitted -- an
omitted checker on THIS SPECIFIC route would be self-defeating: it exists to
gate backup-restore itself).

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_backup.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level for both this
module and its wrapped facade.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.backup import (
    CreateBackupRequest,
    ListBackupsRequest,
    RestoreBackupRequest,
    VerifyBackupRequest,
    create_backup,
    list_backups,
    restore_backup,
    verify_backup,
)
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.store_gate import COPY, REPLACE, check_lock, gate_of, held_index_lock, hold_for  # AMD10-102a1
from cortex_ui.service.singleflight import (  # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115)
    BACKUP_CREATE_MUTATE_LABEL,
    LANE_DIAGNOSTICS,
    LANE_MUTATE,
    RESTORE_MUTATE_LABEL,
    offload_blocking,
)

__all__ = [
    "BackupService",
    "default_backup_resource_factory",
    "default_backup_status_checker",
    "is_backup_current",
    "backup_routes",
]

_BACKUP_LIST_PATH = "/api/v1/backup/list"
_BACKUP_RESTORE_PATH = "/api/v1/backup/restore"
_BACKUP_CREATE_PATH = "/api/v1/backup/create"


# ---------------------------------------------------------------------------
# Backup-file naming convention (`cortex/store.py::Store.backup_db`'s own
# documented format: `<data_dir>/backups/brain-<UTC-ISO8601>.db`) --
# duplicated here rather than imported, per this codebase's established
# per-module self-contained-helper convention.
# ---------------------------------------------------------------------------

_BACKUP_FILENAME_PREFIX = "brain-"
_BACKUP_FILENAME_SUFFIX = ".db"


def _candidate_is_encrypted(path: Path) -> bool:
    """Duplicated from `brain.py::_candidate_is_encrypted` (per-module
    self-contained-helper convention, matching every sibling route module's
    own `_read_json_body` duplication precedent) -- True when the file does
    NOT start with the SQLite magic header."""
    try:
        with open(path, "rb") as handle:
            return handle.read(16) != b"SQLite format 3\x00"
    except OSError:
        return False


def _resolve_backup_candidate(data_dir: Path, backup_id: str) -> Path:
    """Resolves a client-supplied `backup_id` to a real path INSIDE
    `<data_dir>/backups/`, or raises `CortexUIError` -- never joins untrusted
    input onto a filesystem path without this validation. See module
    docstring's PATH-TRAVERSAL DEFENSE section."""
    if (
        not isinstance(backup_id, str)
        or not backup_id
        or "/" in backup_id
        or "\\" in backup_id
        or ".." in backup_id
        or not backup_id.startswith(_BACKUP_FILENAME_PREFIX)
        or not backup_id.endswith(_BACKUP_FILENAME_SUFFIX)
    ):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail=f"backup_id is not a well-formed backup filename: {backup_id!r}",
        )
    backups_dir = (Path(data_dir) / "backups").resolve()
    candidate = (backups_dir / backup_id).resolve()
    try:
        candidate.relative_to(backups_dir)
    except ValueError:
        # Defense in depth: the prefix/suffix/separator checks above already
        # make this unreachable for a string-shaped backup_id, but a
        # resolve()-time surprise (e.g. a filesystem-level symlink) is still
        # refused structurally, never trusted.
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="backup_id resolves outside the backups directory"
        ) from None
    if not candidate.is_file():
        raise CortexUIError(ErrorCode.RESOURCE_NOT_FOUND, detail=f"no such backup: {backup_id}")
    return candidate


# ---------------------------------------------------------------------------
# backup_status_checker (governing Sec6.3 Gate 4) -- see module docstring's
# own BACKUP_STATUS_CHECKER section for the full disclosed definition.
# ---------------------------------------------------------------------------


def _resolve_encryption_key_for_freshness(data_dir: "str | Path", cfg: "dict | None") -> "bytes | None":
    """SEC-CORTEX-ENC-007 encryption-key resolution, mirrored EXACTLY from
    `cortex_ui.service.api.forget._build_store` (Megumi's ISS-BACKUPFRESHRACE
    review S4.1 / SEC-BACKUPENCKEY-9.13.0-001, v9.13.0 A18-3) -- WITHOUT
    this, opening a connection to read `content_generation` on this repo's
    own live encrypted `brain.db` would reproduce the identical
    `sqlite3.DatabaseError: file is not a database` bug class already named
    and fixed twice (`BUG-FORGETPREVIEW-9.13.0-001`, `brain.py::_store()`).

    Returns `None` when encryption is not enabled. Raises
    `CortexKeyUnavailableError` (never caught here) when enabled but no key
    is resolvable -- every caller of this function is responsible for
    catching that and folding it into "not current" / "use no key", never
    letting it propagate as a raw error to the client.
    """
    if not cfg or not cfg.get("encryption", {}).get("enabled"):
        return None
    from cortex import crypto as _crypto

    return _crypto.resolve_key(data_dir, allow_prompt=False)


def _raise_if_backup_space_short(db: "str | Path", data_dir: "str | Path") -> None:
    """Maki finding 8 + round 1: when the volume cannot take a full second copy, refuse with the stable reason
    `insufficient_disk_space` (emitted in the response body) instead of letting `Store.backup_db` return None
    and the route report a generic degraded state."""
    from cortex.store import backup_space_shortfall

    shortfall = backup_space_shortfall(db, Path(data_dir) / "backups")
    if shortfall is not None:
        free, needed = shortfall
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"not enough free disk space for a backup: {free} bytes free, {needed} needed",
            reason="insufficient_disk_space",
        )


def _index_lock_holder_summary(data_dir: "str | Path") -> "dict | None":
    """Read-only look at `<data_dir>/index.lock` (Maki finding 9): who holds it, or None when there is no
    lock, the lock is stale (the real acquisition would reap it) or it cannot be read. Never raises and
    never takes or changes the lock."""
    try:
        from cortex import index_lock as _il

        lock = Path(data_dir) / _il.LOCK_FILE_NAME
        if not lock.exists() or _il.lock_is_stale(lock):
            return None
        return _il.holder_summary(lock)
    except Exception:  # noqa: BLE001
        return None


_RESOLVE_KEY = object()


def is_backup_current(
    db: Path,
    data_dir: Path,
    cfg: "dict | None" = None,
    *,
    verify_digest: bool = True,
    encryption_key: Any = _RESOLVE_KEY,
) -> bool:
    """True iff the most recent `brain-*.db` backup's own `content_generation`
    (recorded in its manifest at backup time) matches the LIVE `brain.db`'s
    CURRENT `content_generation` -- ISS-BACKUPFRESHRACE-9.13.0-001 T1
    (v9.13.0, A18-3) replacement for the prior raw-mtime comparison.

    WHY THE PRIOR mtime CHECK WAS WRONG (root-caused by Todo/Megumi, see
    `.protocol-state/pending-appends/2026-09-15-todo-ISS-BACKUPFRESHRACE-
    design.md` / `...-megumi-ISS-BACKUPFRESHRACE-review.md`): raw mtime moved
    on ANY `Store` construction that reached `init_schema()` --
    `Store._stamp_install_soft()`'s `cortex_installs.last_seen` heartbeat
    write -- even when NO content changed, including the Forget ceremony's
    OWN read-only preview call (`POST /api/v1/forget/preview`, called by the
    UI before the destructive confirm modal even opens). A backup taken
    moments earlier was therefore falsely reported stale on almost every
    real Forget ceremony run -- the actual bug the USER hit.

    `content_generation` only moves on a genuine `content_refs`/
    `content_vectors` mutation (see `Store._bump_content_generation`'s
    docstring), closing that false-negative WITHOUT opening the opposite
    (dangerous) false-positive direction: every new failure mode this
    replacement introduces -- no manifest, an old-format manifest (backup
    predates this field), an unopenable/locked live DB, a missing/wrong
    encryption key -- resolves to `False`, never `True`, mirroring the
    pre-existing `except OSError: return False` fail-closed discipline this
    function already had for the raw-mtime path. A missing live DB is still
    vacuously current (nothing to lose yet).

    A18-5 (SEC-BACKUPFRESH-9.13.0-P3-001) ADDITION: the above only ever
    trusted the sidecar manifest JSON, never the backup .db file's own
    bytes -- a manifest can outlive the file it describes (e.g. a
    truncated/corrupted backup file left behind by some means other than
    Store.backup_db()'s own now-cleaned-up copy-failure path, such as
    external tooling or a sync-conflict truncation after the manifest was
    already written). This function now ALSO cross-checks the manifest's
    own `integrity_digest` against the CURRENT bytes on disk before
    trusting `content_generation` at all -- key-independent (a raw byte
    digest needs no encryption key), so a truncated candidate resolves to
    `False` regardless of encryption state.

    COST DISCLOSURE (SEC-BACKUPFRESHCOST-9.13.0-P3-001, Megumi's A18-5
    review S2.1): the digest check below performs a full-file SHA-256 read
    of the latest backup candidate on EVERY call -- Gojo's own measurement
    against a real 613,675,008-byte (~613 MB) backup: 0.57s / 0.61s warm.
    This function is called up to TWICE per `_ensure_fresh_backup()`
    invocation (`cortex_ui/service/api/forget.py`) -- once to check
    staleness, once more to re-verify a freshly-created backup -- and
    `_ensure_fresh_backup()` itself runs once per Forget attempt PLUS again
    on every retry, bounded at `_MAX_FORGET_ATTEMPTS = 3`
    (`cortex_ui/service/api/forget.py`). Worst case under sustained write
    contention: up to 6 calls to this function within one Forget ceremony
    execution -- up to ~3.6s of added latency from digest reads alone
    (warm), stacked on top of the live-DB-connection + keyring cost A18-3's
    own `default_backup_status_checker()` docstring already discloses. This
    is an AVAILABILITY cost only -- bounded (finite retries, finite backup
    file size), never unbounded -- and every failure mode this digest check
    can hit still resolves to `False` (never a false "current" verdict)."""
    return not Path(db).exists() or current_backup_identity(
        db, data_dir, cfg, verify_digest=verify_digest, encryption_key=encryption_key,
    ) is not None


def current_backup_identity(
    db: Path,
    data_dir: Path,
    cfg: "dict | None" = None,
    *,
    verify_digest: bool = True,
    encryption_key: Any = _RESOLVE_KEY,
    accept: "Callable[[Path], bool] | None" = None,
) -> "tuple[int, str] | None":
    """Return the verified snapshot's generation and restore epoch if it matches the live store.
    `accept` adds the caller's own check of that same file; False or an exception means "not current"."""
    db_path = Path(db)
    if not db_path.exists():
        return None
    try:
        latest = max(
            (Path(data_dir) / "backups").glob(f"{_BACKUP_FILENAME_PREFIX}*{_BACKUP_FILENAME_SUFFIX}"),
            key=lambda candidate: candidate.stat().st_mtime,
            default=None,
        )
    except OSError:
        return None
    if latest is None:
        return None

    from cortex import recovery as _recovery

    try:
        manifest = _recovery.read_manifest(latest)
    except Exception:
        # SEC-BACKUPFRESHMANIFEST-9.13.0-P2-001 (Megumi's A18-3 review §6b):
        # _recovery.read_manifest()'s own RecoveryManifest(**json.loads(...))
        # can raise json.JSONDecodeError on malformed JSON, or TypeError on
        # syntactically valid JSON missing one of the dataclass's required
        # (no-default) positional fields. A malformed manifest (a partial
        # write outrun by a crash -- unlikely given _atomic_write's
        # fsync+os.replace discipline -- or an OneDrive conflicted-copy
        # artifact on this repo's own OneDrive-synced working tree, or
        # external tooling) must fold into "not current" exactly like every
        # OTHER failure mode this function already guards individually
        # (missing manifest, old-format manifest, corrupt generation value,
        # unresolvable key, unopenable live db) -- never propagate through
        # authorize()'s Gate 4, which every route handler using this
        # checker calls OUTSIDE its own try/except CortexUIError block.
        return None
    if manifest is None or not manifest.content_generation:
        # No manifest at all, OR the additive-field default ("") from a
        # backup taken before this field existed (or whose live read failed
        # at backup time) -- unknown, never silently trusted as current.
        return None
    if getattr(manifest, "method", "") != "snapshot":
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-004, Megumi condition 6b): a backup made by
        # the pre-102a1 byte copy may be torn under a concurrent writer, and neither the
        # digest below nor `PRAGMA integrity_check` can tell (spike T5). Only a
        # snapshot-method backup is ever "current"; after the upgrade the first Forget or
        # reset therefore asks for a fresh snapshot backup (the safe direction).
        return None

    # A18-5 (SEC-BACKUPFRESH-9.13.0-P3-001): every check above only ever
    # trusts the SIDECAR manifest JSON -- until now this function never
    # touched the backup .db file's own bytes at all. A manifest can
    # outlive the file it describes: Store.backup_db() itself now cleans
    # up a partial dest on a caught shutil.copy2 failure (closing the
    # producer-side gap), but this is a SEPARATE, defense-in-depth check
    # against any backup file that becomes truncated/corrupted by some
    # OTHER means AFTER its manifest was already written (e.g. external
    # tooling, a sync-conflict truncation, manual filesystem tampering) --
    # cross-checking the manifest's own `integrity_digest` (already
    # computed at backup time, already the SAME field
    # `cortex.recover.verify_restore_candidate()` uses at restore time)
    # against the CURRENT bytes on disk. Deliberately KEY-INDEPENDENT:
    # sha256_digest() reads raw bytes only, so this works identically on
    # an encrypted install without resolving or even needing the
    # encryption key -- unlike the content_generation comparison below,
    # which does need it.
    try:
        # AMD10-102a1 round 1 (Maki finding 1): the full-file digest is skipped ONLY by a caller that has
        # already proven the bytes (the restore's REPLACE hold, after staging hashed the candidate twice
        # and compared it with this very manifest digest; a backup this call just created and hashed).
        if verify_digest and _recovery.sha256_digest(latest) != manifest.integrity_digest:
            return None
    except OSError:
        # Vanished/unreadable between the earlier glob()/stat() and this
        # read (e.g. a concurrent retention prune) -- not current, never
        # raise through authorize()'s Gate 4.
        return None

    try:
        backup_generation = int(manifest.content_generation)
    except (TypeError, ValueError):
        return None

    try:
        if encryption_key is _RESOLVE_KEY:
            encryption_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
    except Exception:
        # CortexKeyUnavailableError (or any other resolution failure) folds
        # into "not current" -- never propagates, never silently treated as
        # "no encryption" / "current".
        return None

    from cortex.store import is_valid_restore_epoch as _is_valid_epoch
    from cortex.store import read_content_generation as _read_content_generation
    from cortex.store import read_restore_epoch as _read_restore_epoch

    live_generation = _read_content_generation(db_path, encryption_key)
    if live_generation is None:
        return None

    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-005): the generation integer alone can be REWOUND by a
    # restore to a value an older backup already carries. Require the restore epoch to match too.
    # "" on both sides (a store and a manifest that never had one) falls back to the generation-only
    # rule until the first restore or reset; anything that is not 32 hex characters is unknown and
    # never current.
    live_epoch = _read_restore_epoch(db_path, encryption_key)
    manifest_epoch = getattr(manifest, "restore_epoch", "")
    if live_epoch is None:
        return None
    for epoch_value in (live_epoch, manifest_epoch):
        if epoch_value != "" and not _is_valid_epoch(epoch_value):
            return None
    if live_epoch != manifest_epoch:
        return None
    if backup_generation != live_generation:
        return None
    try:
        if accept is not None and not accept(latest):
            return None
    except Exception:
        return None
    return backup_generation, manifest_epoch


def default_backup_status_checker(repo_root: "str | Path", config: "dict | None") -> "Callable[[], bool]":
    """Builds the lazy, per-call closure `create_app()` installs at
    `app.state.backup_status_checker` and threads into every destructive
    route in this wave's `authorize()` call. `cortex`/`paths` are imported
    INSIDE the closure, matching every sibling route module's lazy-import
    discipline -- simply calling `create_app()` never touches the real
    Cortex data directory; only an actual destructive-route request does.

    COST DISCLOSURE (ISS-BACKUPFRESHRACE-9.13.0-001 T1, Megumi's plan-review
    S1.2/S4 note 2): every call now opens a live DB connection to read
    `content_generation` and, on an encrypted install, may additionally
    touch the OS keyring via `crypto.resolve_key()` -- a real round-trip
    with its own locking/latency characteristics, not merely "one indexed
    point read". This is a genuine new AVAILABILITY cost (never an
    integrity cost: every failure mode still resolves to "not current",
    the safe direction), bounded by the existing 10s `busy_timeout`
    already applied to every Cortex connection, and now shared across all
    four destructive routes that use this SAME checker instance
    (Forget/restore/reset/encryption)."""

    def _check() -> bool:
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        return is_backup_current(db, data_dir, cfg)

    return _check


# ---------------------------------------------------------------------------
# Resource construction -- see module docstring's RESOURCE CONSTRUCTION
# section.
# ---------------------------------------------------------------------------


def default_backup_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, Path, dict]]":
    """Builds the lazy `(db, data_dir, cfg)` closure `BackupService` wraps in
    a `LazyResolvedResource`. No `Store`/`Embedder` construction at all --
    restoring/listing backups is pure filesystem work."""

    def _build() -> "tuple[Path, Path, dict]":
        from cortex import config as _cfgmod
        from cortex import paths as _paths

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        return db, data_dir, cfg

    return _build


@dataclass
class BackupService:
    """Per-app configuration `create_app()` stores at `app.state.backup`,
    mirroring `IndexingService`'s/`StorageService`'s own `app.state.*`
    convention."""

    resource: "LazyResolvedResource[tuple[Path, Path, dict]]"


async def _read_json_body(request: Request) -> dict:
    """Duplicated from every sibling route module's own identically-named
    private helper -- see this codebase's established per-module
    self-contained-helper convention."""
    try:
        data = await request.json()
    except Exception as exc:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail=f"malformed JSON body: {exc}"
        ) from None
    if not isinstance(data, dict):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="request body must be a JSON object"
        )
    return data


async def _list_backups(request: Request) -> JSONResponse:
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # Gate 0 only (read-class, governing Sec6.3).
    await authorize(request, auth=auth, authz=authz, facade_fn=list_backups)

    service: BackupService = request.app.state.backup
    try:
        _db, data_dir, _cfg = service.resource.resolve()
        # SEC-LEGACYCONSENT-9.13.0-P3-002 (AMD10-142, Megumi 131 T2 F6): the listing globs and stats the backups
        # directory and reads one manifest per listed backup (`is_legacy_backup`). That is blocking disk I/O,
        # so it runs on the slow pool (read-class lane, keyed so identical concurrent lists share one run), never
        # on the event loop. `authorize()` (Gate 0) is above.
        result = await offload_blocking(
            request,
            LANE_DIAGNOSTICS,
            "backup-list",
            lambda: list_backups(ListBackupsRequest(data_dir=data_dir)),
            what="backup list",
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"backups": result.backups})


def _quarantine_if_restore_unresolved(request: Request, data_dir: Any) -> None:
    """SEC-RESTOREFAILQUARANTINE-9.13.0-P2-001 (AMD10-159, Toji 2026-10-23 SEC-TOJI-302, HIGH).

    Called by the restore's swap hold on its way out, while it STILL holds REPLACE and `index.lock`, whatever way
    the restore ended (returned, refused, or raised anything at all). It reads the actual `restore-pending.json`
    state:

      * no marker: the restore finished (the marker is cleared LAST), or it was refused before it wrote one, or a
        failed post-swap check was rolled back cleanly (the marker is cleared before the refusal is raised). The
        live store is whole and unchanged where it matters: nothing is quarantined.
      * a marker still present: the restore did not resolve (a post-swap open failure with no usable rollback, a
        rollback failure, a failed post-swap marker write, or any unexpected exception after the replacement). The
        live store is ambiguous, so the SAME transition startup reconciliation makes
        (`app.py::_make_restore_reconcile_handler`) is made here: the gate's sticky quarantine, so every
        token-taking class is refused with the reason, and `app.state.restore_degraded`, which the health body
        publishes as `restore_pending`. Quarantine is sticky: the owner resolves the marker by hand and restarts.

    A marker that cannot be read at all is treated as present (fail closed). This function must not raise: it runs
    in a `finally` that is already unwinding a failed restore, and an exception here would mask the real one."""
    try:
        from cortex import recover as _recover_mod

        marker = _recover_mod.read_restore_marker(data_dir)
        if marker is None:
            return
        phase = str(marker.get("phase", "unreadable")) if not marker.get("_corrupt") else "unreadable"
    except Exception:  # noqa: BLE001 - fail closed: an uninspectable restore state is an unresolved one
        phase = "uninspectable"
    reason = (
        f"a live restore did not finish and left restore-pending.json unresolved (phase {phase}); "
        "resolve it by hand and restart the service"
    )
    try:
        request.app.state.restore_degraded = {"state": "degraded", "reason": reason, "phase": phase}
    except Exception:  # noqa: BLE001 - the gate quarantine below is the enforcement; this is the display
        pass
    gate = gate_of(request)
    if gate is not None:
        gate.set_quarantine(reason)


async def _restore(request: Request) -> JSONResponse:
    """`POST /api/v1/backup/restore` (`destructive`-class). Body carries the
    three `DestructiveConfirmModal`-sourced gate fields PLUS `backup_id` (the
    operation-specific payload) -- `authz.parse_destructive_confirmation()`
    reads only its own three keys and silently ignores `backup_id`, matching
    that function's own documented "any OTHER key is never read" contract.

    VERIFIED restore only (module docstring SCOPE section): verification is part
    of the staged restore itself (AMD10-102a1: digest against the manifest, schema
    gate and a full integrity check on the staged temp, all before the swap), so a
    candidate that fails it is rejected with `VALIDATION_FAILED` and the live store
    is untouched. The handler no longer calls `verify_backup` separately.
    """
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: BackupService = request.app.state.backup
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    # Full four-gate model (destructive-class, governing Sec6.3) -- see
    # module docstring's AUTHORIZATION section for why backup_status_checker
    # is never omitted here specifically.
    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=restore_backup,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    # Re-parsed here (authorize() already parsed the SAME body once for its
    # own three gate fields) purely to read the operation-specific
    # `backup_id` field -- Starlette caches the raw body, so this is a cheap
    # second JSON parse, not a second network read.
    parse_destructive_confirmation(body)
    backup_id = body.get("backup_id")
    if not isinstance(backup_id, str) or not backup_id:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="backup_id is required")
    # AMD10-102a1 (Megumi condition 6b): a backup made by the pre-102a1 byte copy (or with no
    # manifest) cannot be verified for internal consistency, because PRAGMA integrity_check does
    # not detect a torn copy. It can still be restored, but only with this EXPLICIT confirmation.
    accept_legacy = body.get("accept_legacy_backup", False)
    if not isinstance(accept_legacy, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="accept_legacy_backup must be a boolean")

    try:
        # Cheap work stays on the loop and fails fast WITHOUT taking the mutate
        # lane: a bare-Path resource resolve and the path-traversal validation.
        db, data_dir, cfg = service.resource.resolve()
        candidate = _resolve_backup_candidate(data_dir, backup_id)

        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-001 / P2-002 / P3-010): the restore is STAGED and
        # ATOMIC. Everything slow (copy with hash, digest, schema gate, restore epoch, full integrity
        # check) happens on a private temp beside the live file with NO gate held; the store gate's
        # REPLACE covers only the hot-journal check, the rollback link, ONE os.replace, a read-only
        # post-swap open check and the resource invalidation. The whole sequence runs inside ONE
        # mutate-lane worker, so the lane permit comes FIRST and the gate token is taken inside it.
        def _stage_and_swap():
            import contextlib

            import time as _time

            from cortex import recover as _recover_mod

            # SEC-GATECOMMIT-9.13.0-P3-002 (AMD10-115 round 1): Gate 4 passed BEFORE this closure
            # queued on the mutate lane, and the wait can be minutes; re-check at the moment work
            # would start, and AGAIN under the hold (a writer cannot land once REPLACE is granted).
            if not is_backup_current(db, data_dir, cfg):
                raise CortexUIError(
                    ErrorCode.BACKUP_REQUIRED,
                    detail="the backup is no longer current at the time the restore would start",
                )
            blocker = _recover_mod.restore_marker_blocks(data_dir)
            if blocker:
                raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=blocker)
            # Maki finding 9 (AMD10-102a1 round 1): refuse EARLY, before the ~10 s staging, when a live
            # holder already owns index.lock (a lifecycle indexer, a backup...): the real acquisition stays
            # inside the hold in the required total order, this is only a read-only look.
            early = _index_lock_holder_summary(data_dir)
            if early is not None:
                raise CortexUIError(
                    ErrorCode.OPERATION_CONFLICT,
                    detail=(
                        f"index.lock is held by {early['kind']} (pid {early.get('pid')}) for "
                        f"{float(early.get('age_s') or 0.0):.0f}s; retry when it finishes (nothing was staged)"
                    ),
                )
            # Maki finding 1: resolve the encryption key ONCE, outside the hold, and the full backup digest
            # check above has already run; under the hold only the cheap values (live generation and
            # restore epoch against the manifest) are compared.
            from cortex_ui.service.api.backup import _resolve_encryption_key_for_freshness as _resolve_key

            try:
                hold_key = _resolve_key(data_dir, cfg)
            except Exception:  # noqa: BLE001 - the full check above already passed with this key
                hold_key = None
            lock_ref: dict = {}
            timings: dict = {}

            @contextlib.contextmanager
            def _swap_hold():
                # the store gate's REPLACE, then index.lock (kind "restore", with a heartbeat and the
                # restore-marker refusal, `held_index_lock`), then (on the way out, swapped or not) the
                # epilogue: every store-bearing resource and the cached degraded health body are
                # dropped. The shared Embedder is not touched.
                asked = _time.monotonic()
                with hold_for(request, REPLACE, RESTORE_MUTATE_LABEL):
                    timings["drain_s"] = round(_time.monotonic() - asked, 3)
                    with held_index_lock(data_dir, "restore") as lock_handle:
                        lock_ref["handle"] = lock_handle
                        try:
                            yield
                        finally:
                            # SEC-RESTOREFAILQUARANTINE-9.13.0-P2-001 (AMD10-159, Toji 302): inspect the REAL resulting
                            # restore state BEFORE the REPLACE hold and index.lock are released (this `finally` is
                            # inside both), so there is no window in which a later request can reach an unresolved
                            # live store. Never raises (it fails closed instead); the invalidation below still runs.
                            try:
                                _quarantine_if_restore_unresolved(request, data_dir)
                            finally:
                                invalidate = getattr(request.app.state, "invalidate_store_state", None)
                                if invalidate is not None:
                                    invalidate()

            def _pre_swap() -> None:
                started = _time.monotonic()
                # Megumi finding 2: the token is re-read immediately before os.replace, as the CLI does.
                try:
                    check_lock(lock_ref["handle"])
                except CortexUIError as exc:
                    raise _recover_mod.RestoreRefused("lock_lost", exc.detail) from None
                if not is_backup_current(db, data_dir, cfg, verify_digest=False, encryption_key=hold_key):
                    raise _recover_mod.RestoreRefused(
                        "backup_not_current", "the backup is no longer current under the restore hold"
                    )
                timings["pre_swap_check_s"] = round(_time.monotonic() - started, 3)

            try:
                outcome = restore_backup(
                    RestoreBackupRequest(
                        src=candidate,
                        db=db,
                        data_dir=data_dir,
                        hold=_swap_hold,
                        pre_swap_check=_pre_swap,
                        allow_legacy=accept_legacy,
                    )
                )
                # Maki finding 14: the report carries the drain wait and the pre-swap check wall, so the
                # blackout can be read from the response and not only from an external probe.
                if isinstance(getattr(outcome, "report", None), dict):
                    outcome.report.update(timings)
                return outcome
            except _recover_mod.RestoreRefused as exc:
                raise _map_restore_refusal(exc) from None

        def _in_restore_window():
            # AMD10-102a1 round 14 (ISS-RESTOREHEALTHOUTLIER-9.13.0-001): from admission (this worker,
            # lane permit already taken) to its end, in-process advisory writes (health's install stamp)
            # are skipped, because the stage fsync stalls any durable write to the volume and the stamp
            # is discarded at the swap anyway. Lifted in a `finally`, so a refusal or crash cannot leak it.
            gate = gate_of(request)
            if gate is None:
                return _stage_and_swap()
            with gate.restore_window(RESTORE_MUTATE_LABEL):
                return _stage_and_swap()

        result = await offload_blocking(
            request, LANE_MUTATE, RESTORE_MUTATE_LABEL, _in_restore_window, what="backup restore", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"ok": bool(result.ok), "restore": dict(getattr(result, "report", None) or {})})


def _map_restore_refusal(exc: Exception) -> CortexUIError:
    """Maps a `cortex.recover.RestoreRefused` to the closed error taxonomy. `detail` is
    local-diagnostic text (never shown to the browser verbatim, `errors.py`)."""
    code = getattr(exc, "code", "")
    detail = getattr(exc, "message", str(exc))
    if code == "backup_not_current":
        return CortexUIError(ErrorCode.BACKUP_REQUIRED, detail=detail)
    if code == "key_unavailable":
        return CortexUIError(ErrorCode.CORTEX_LOCKED, detail=detail)
    if code == "legacy_backup":
        # AMD10-131 (ISS-LEGACYRESTORECONSENT-9.13.0-001): same closed error code as before, now with a stable,
        # whitelisted sub-reason (`api/__init__.py::ERROR_REASON_MESSAGE`) so the UI can tell this refusal from
        # any other bad input and say what to do. `detail` stays local; the reason key carries no environment data.
        return CortexUIError(ErrorCode.VALIDATION_FAILED, detail=detail, reason="legacy_backup_consent_required")
    if code in (
        "no_space", "journal_present", "marker_present", "swap_failed", "post_open_failed",
        "post_open_failed_no_rollback", "temp_changed", "lock_lost",
    ):
        return CortexUIError(ErrorCode.CORTEX_DEGRADED, detail=detail)
    return CortexUIError(ErrorCode.VALIDATION_FAILED, detail=detail)


async def _create_backup(request: Request) -> JSONResponse:
    """`POST /api/v1/backup/create` (`mutate`-class, Gate 0 + CSRF only).
    Wires the already-real, previously-unwired `cortex_ui.facade.backup.
    create_backup` -- the missing in-app remedy for a destructive action
    refused with `BACKUP_REQUIRED` (governing Sec6.3 Gate 4). Closes
    `ISS-STEPUPNOCHANNEL-9.13.0-001`'s EXTENSION dead-end (a Forget attempt
    refused with `BACKUP_REQUIRED` previously had no in-app remedy at all).

    FEAT-CORTEXUIBACKUPCREATE-9.13.0-001 / SEC-CORTEXUIBACKUPCREATE-9.13.0-001.
    See `docs/superpowers/specs/2026-09-11-stepup-wiring-contract.md` Part 2
    and Megumi's threat-model EXTENSION
    (`.protocol-state/pending-appends/2026-09-11-megumi-ISS-STEPUPNOCHANNEL-
    threat-model.md`) for the full rulings this handler implements:

    Ruling 1 (no step-up gating): `create_backup` stays `mutate`-class
    exactly as already decorated in the facade -- Gate 0 (login) + CSRF
    only. It is NEVER threaded with `backup_status_checker` (unlike every
    OTHER destructive/break_glass route in this module).

    Ruling 2 (circular-block impossibility, structural not conventional):
    `authorize()`'s own branch structure (`authz.py`) returns for
    `mutate`-class at the CSRF check, strictly BEFORE Gate 4
    (`backup_status_checker`) is ever evaluated -- that gate is only
    reached inside the `destructive`/`break_glass` branch. As long as this
    route is never reclassified and never manually calls
    `is_backup_current()`/`default_backup_status_checker()` as a
    precondition of its own, the dead-end this route exists to close
    cannot structurally reopen.

    Server-hardcoded destination/retention (Megumi's Section E3): this is
    a BODYLESS POST -- the request body is never read at all.
    `db`/`data_dir` are always resolved server-side via the SAME
    `BackupService.resource` seam `_list_backups`/`_restore` already use;
    `retention_count` is always the facade's own dataclass default (3),
    never accepted from the client -- a client-supplied `0` would silently
    DISABLE `Store.backup_db`'s own pruning (an unbounded-disk vector), so
    the correct fix is never accepting the input in the first place.

    Response shapes (Section 13's own table): a missing live `brain.db` is
    an honest no-op (`created: false`, never an error -- `is_backup_
    current()` already treats this as vacuously current, and the facade is
    never even called). A `None` path from the fail-soft `backup_live_db`/
    `Store.backup_db` (a genuine I/O-level failure, since the `db.exists()`
    branch above already ruled out "no live DB") maps to `CORTEX_DEGRADED`
    -- collapsing this into a 200 would repeat the AMD11-4 silent-no-op
    defect class this codebase has already named and fixed once.
    `backup_current` in the success body is recomputed via `is_backup_
    current()` immediately after creation, server-side -- never inferred
    from `created: true` alone (a vanishingly unlikely but real race is
    measured, not assumed)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    # mutate-class: Gate 0 (login) + CSRF only -- see docstring's Ruling 1/2
    # above. `backup_status_checker` is deliberately NEVER passed here.
    await authorize(request, auth=auth, authz=authz, facade_fn=create_backup)

    service: BackupService = request.app.state.backup
    try:
        db, data_dir, cfg = service.resource.resolve()
        db_path = Path(db)
        if not db_path.exists():
            # Honest no-op: nothing to back up yet is not an error, and
            # is_backup_current() already treats a missing live DB as
            # vacuously current -- the facade is never even called.
            return JSONResponse({"created": False, "path": None, "backup_current": True})
        # ISS-LOOPBLOCKPART2-9.13.0-001 (AMD10-115, Maki L3): the key resolution
        # (keyring), the `shutil.copy2` of the live brain (~613 MB class) and the
        # post-create freshness recompute (a full-file SHA-256 of that backup)
        # used to run ON the event loop. They now run together on the app's slow
        # pool as ONE mutate (uniquely keyed, LANE-LOCALLY mutually exclusive with
        # restore / export / Gate 4 -- see the singleflight.py lane header --, never
        # run later if the caller gave up while queued). While it copies the live
        # brain.db it holds COPY (and `index.lock`); the store gate refuses a rebuild
        # job in both directions, so `/indexing/rebuild` answers 503 until the copy
        # ends (AMD10-102a2: the former mutate-lane label guard on the rebuild route,
        # SEC-GATECOMMIT-9.13.0-P3-005, was replaced by the gate's JOB/COPY cells).
        def _create_and_measure() -> dict:
            # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-004): COPY is taken inside this
            # worker, after the mutate-lane permit. It excludes in-process WRITE
            # and a rebuild job for the whole create and the freshness recompute.
            with hold_for(request, COPY, BACKUP_CREATE_MUTATE_LABEL), held_index_lock(data_dir, "backup"):
                return _create_and_measure_held()

        def _create_and_measure_held() -> dict:
            # ISS-BACKUPFRESHRACE-9.13.0-001 T1 (v9.13.0, A18-3): resolve the
            # encryption key so Store.backup_db() can stamp a real
            # content_generation value into the manifest. Resolution failure is
            # DELIBERATELY fail-soft here, unlike is_backup_current()'s own
            # fold-into-False contract: backup CREATION (a plain shutil.copy2)
            # needs no key at all, so a locked keyring must never block the
            # backup itself -- only its manifest's content_generation degrades
            # to "" (unknown), which correctly makes the NEXT freshness check
            # say "not current" rather than silently "current".
            try:
                encryption_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
            except Exception:
                encryption_key = None
            _raise_if_backup_space_short(db, data_dir)
            result = create_backup(
                CreateBackupRequest(db=db, data_dir=data_dir, encryption_key=encryption_key)
            )
            if result.path is None:
                # a None can ALSO be a disk that filled up DURING the copy: say so when it did
                _raise_if_backup_space_short(db, data_dir)
                # backup_live_db()/Store.backup_db() is fail-soft (never raises) --
                # a None here (the db.exists() branch above already ruled out "no
                # live DB") is a genuine I/O-level failure. Never collapse this
                # into an unqualified 200 success claim.
                raise CortexUIError(ErrorCode.CORTEX_DEGRADED, detail="backup_live_db returned None")
            return {
                "created": True,
                "path": str(result.path),
                "backup_current": is_backup_current(db, data_dir, cfg),
            }

        payload = await offload_blocking(
            request,
            LANE_MUTATE,
            BACKUP_CREATE_MUTATE_LABEL,
            _create_and_measure,
            what="backup create",
            mutate=True,
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(payload)


def backup_routes() -> "list[Route]":
    """The backup routes this module contributes to `create_app()`, matching
    every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_BACKUP_LIST_PATH, _list_backups, methods=["GET"]),
        Route(_BACKUP_RESTORE_PATH, _restore, methods=["POST"]),
        Route(_BACKUP_CREATE_PATH, _create_backup, methods=["POST"]),
    ]
