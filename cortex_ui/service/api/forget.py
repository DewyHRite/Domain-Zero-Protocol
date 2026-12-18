"""cortex_ui.service.api.forget -- `POST /api/v1/forget/preview`, `POST
/api/v1/forget`, `POST /api/v1/forget/undo` (AMD14-2, v9.13.0 Cortex UI
train, USER rulings D122/D123/D124). Backs the Daily Workspace "Forget
record" evidence action (`ISS-DAILYWORKSPACEFORGET-9.13.0-001`).

Governing documents: Todo's design record
.protocol-state/pending-appends/2026-09-09-todo-AMD14-2-design.md (full
rationale), Megumi's AMD14 plan-review
.protocol-state/pending-appends/2026-09-09-megumi-AMD14-plan-review.md
(Condition 1: `destructive`-class + real Gate-4 backup checker,
`SEC-CORTEXUI-9.13.0-P1-003`; Condition 4: resurrection-on-reindex closed by
the schema-v8 tombstone, `SEC-CORTEXUI-9.13.0-P2-013`).

CAPABILITY-CLASS DETERMINATION (verified directly against the facade's own
decorators, matching every sibling route module's own disclosure
convention): `preview_forget_source` is `read`-class. `forget_source` is
`destructive`-class -- per Megumi's Condition 1, this route composes the
shared `DestructiveConfirmModal` on the frontend AND is enforced
server-side by `authz.py`'s own four-gate model. `un_forget_source` is
`mutate`-class -- Gate 0 (login) + CSRF only.

GATE 4 -- FORGET-SPECIFIC INLINE BACKUP-IF-STALE (ISS-BACKUPFRESHRACE-
9.13.0-001 T2, v9.13.0 A18-4, SUPERSEDES the paragraph this replaces):
Megumi's Condition 2 originally required `_forget()` to thread the SAME
shared `backup_status_checker` instance (`cortex_ui.service.api.backup.
default_backup_status_checker`) every other destructive/break_glass route
uses -- a PASSIVE predicate that only ever answers "is the backup current
right now". `ISS-BACKUPFRESHRACE-9.13.0-001` (the actual bug the USER hit:
`Store.init_schema()`'s own `cortex_installs` heartbeat write moved
`brain.db`'s mtime on every `Store` construction, INCLUDING the Forget
ceremony's own read-only preview call, falsely reporting the backup stale
on almost every real run) was fixed at the SIGNAL level by T1 (A18-3,
`content_generation`). T2 (this task) closes the remaining USER-FACING
dead-end: even with a correct signal, a passive checker still leaves a
genuinely-stale backup with NO in-app remedy short of a separate client
call to `POST /api/v1/backup/create` -- exactly the gap
`ISS-STEPUPNOCHANNEL-9.13.0-001`'s own `_create_backup` route was built to
close for every OTHER destructive route, but Forget's own client flow
still had to call it as a SEPARATE step.

`_forget()` therefore builds its OWN Gate-4 checker
(`_forget_backup_status_checker`, a closure over `repo`/`cfg` resolved
before `authorize()` is ever called) and passes THAT to `authorize()`'s
`backup_status_checker` parameter instead of the shared instance. Gate 4
itself (`authz.py`, untouched by this task) still runs in the SAME
position, in the SAME order, enforcing the SAME "client checkbox
necessary-but-never-sufficient" contract -- the only thing that changed is
WHAT answers the predicate: instead of merely observing whether a backup
is current, this closure ACTS -- if the existing backup is stale, it
creates a fresh one (`cortex_ui.facade.backup.create_backup`, the exact
same facade call `POST /api/v1/backup/create` already wires) and only
THEN answers truthfully. A backup-creation failure folds into `False`
(Gate 4 raises `BACKUP_REQUIRED` as it always would) BUT `_forget()`
distinguishes this specific failure via `race_state["backup_failed"]` and
remaps it to `ErrorCode.CORTEX_DEGRADED` before it reaches the client --
mirroring `_create_backup`'s own existing `CORTEX_DEGRADED` contract for
an identical class of failure (module docstring below, CREATE-BACKUP
EXTENSION section), since "you didn't tick the checkbox" and "we tried to
fix this for you and could not" are different failures that deserve
different error codes. This is a FORGET-ONLY UX layer (the USER's own
scoping, Todo's design record §6 T2): `restore`/`reset`/`encryption`
continue to share the SAME passive `app.state.backup_status_checker`
instance, completely unchanged by this task.

RESIDUAL TOCTOU WINDOW -- CLOSED STRUCTURALLY, NOT MERELY DISCLOSED
(Megumi's ISS-BACKUPFRESHRACE plan-review §1.1, M-cond 9): a window
remains between "inline backup taken" and "`forget_source()`'s own
`BEGIN IMMEDIATE` acquires its lock", during which a concurrent writer (a
second Forget request, a separate `brain index` OS process) could mutate
`brain.db`. `_forget_backup_status_checker` captures the
`content_generation` value its (now-current) backup reflects into
`race_state["content_generation"]`; `_forget()` passes this to
`Store.forget_source()`'s new `expected_content_generation` parameter,
which re-reads the LIVE value INSIDE its own already-held lock, before any
`DELETE`, and raises `ContentGenerationRaceError` on a mismatch --
`cortex.errors.ContentGenerationRaceError`'s own docstring has the full
mechanism. `_forget_with_retry` below catches this, takes a FRESH inline
backup (via the SAME `_ensure_fresh_backup` helper the Gate-4 checker
uses), and retries, bounded at `_MAX_FORGET_ATTEMPTS` attempts before
failing closed with `CORTEX_DEGRADED` -- never looping forever under
sustained contention, never silently deleting against a backup that no
longer describes the live state.

RESOURCE CONSTRUCTION: mirrors `cortex_ui/service/api/reset.py`'s own
`_reset_self` route -- this module constructs a `Store` directly. UNLIKE
`_reset_self` (whose `reset_scope_self()` never touches `content_vectors`
and therefore correctly stays on `vector_backend="stub"` unconditionally),
`_build_store()` HERE uses `brain.py::_store()`'s own config-driven branch
(`"stub" if cfgmod.is_stub_model(cfg) else "sqlite_vec"`) -- see
`_build_store()`'s own docstring, `BUG-FORGETNOEFFECT-9.13.0-001`, for why
this module cannot share `_reset_self`'s deviation: `Store.forget_source()`
directly manipulates `content_vectors` by raw SQL regardless of
"vector-search" framing. `store.init_schema()` is called before every
facade call (idempotent, memoized after the first successful
call).

SCHEMA-MISMATCH MAPPING: `Store.forget_source()`/`un_forget_source()` raise
`SchemaMismatchError` (a `cortex.errors.CortexError` subclass) when the
store has not yet been migrated to schema v8 -- this route does NOT
special-case that; `map_cortex_exception_to_error_code()`'s existing
generic `CortexError` catch-all already maps it to `ErrorCode.
CORTEX_DEGRADED`, matching Todo's design record §5b's own recommendation.

SIEM EMISSION (design record §5b, disclosed cross-database ordering): the
`crypto.index_job`/`cortex_index` type/component pair is REUSED (not a new
`TYPE_CATALOGUE` entry -- flagged for Megumi's AMD14-5 confirmation), emitted
via `cortex.control.audit.record_event()` AFTER the brain.db transaction
inside `forget_source()` has already committed. `path_scope` carries
`source_path`; the removed-chunk count is encoded into `override_reason`
(`"chunks removed: N"`) since `record_event()`'s closed 18-column envelope
has no dedicated numeric field (disclosed repurposing, Megumi's call at
AMD14-5). Best-effort: caught and logged as a WARNING, never rolls back or
fails the already-committed deletion (the SAME cross-DB, content-then-
telemetry ordering the `ISS-CORTEXINDEXSTAMP-9.13.0-001` incident already
established as accepted practice for this exact shape of operation).

`SEC-FORGETSIEMDUPE-9.13.0-P2-001` (AMD10-36-R, remediation of Megumi's
AMD10-36 review §3b): once `SEC-FORGETSINGLEFLT-9.13.0-P2-001` (below) added
SingleFlight coalescing to `_forget()`, emitting from each caller's own
post-`await` continuation meant every coalesced caller (leader AND every
joiner) independently wrote its OWN audit row for the SAME physical
deletion. Emission for `_forget()` now runs INSIDE the coalesced factory
(`_do_backup_and_delete`) itself, so it fires exactly once per physical
execution regardless of how many callers accepted the coalesced result --
never once per caller. `_forget_undo` is NOT coalesced (out of
`SEC-FORGETSINGLEFLT-9.13.0-P2-001`'s scope -- see that finding's own
disclosed narrowing) and keeps its original per-call emission shape
unchanged below.

`un_forget_source` ALSO emits, as of AMD14-2-R (remediation of Megumi's
AMD14-5 review, Finding AMD14-2-F1, P2, CWE-778/OWASP A09:2021): clearing
the D124 tombstone is itself a security-relevant state reversal, undone
protection worth auditing (Todo's design record §4 named this expectation;
the first cut of this module did not implement it). `_forget_undo` emits
the SAME `crypto.index_job`/`cortex_index` pair, unconditionally on every
call (including a no-op undo of a never-tombstoned source, mirroring
`forget_source`'s own unconditional per-call emission), with
`override_reason="tombstone removed"` distinguishing it from the delete's
own `"chunks removed: N"` text -- same best-effort, never-fails-the-request
discipline. `preview_forget_source` (`read`-class) never emits -- it
reveals only a count the owner already selected on screen, matching design
record §5a's read/write privilege split; that is the one capability SIEM
emission remains scoped away from.

D11 (governing decision): this module never imports or references the
`siem_events` ledger table directly -- all SIEM emission goes exclusively
through `audit.py`'s own `record_event()` entry point.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Final

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.forget import (
    ForgetSourceRequest,
    PreviewForgetSourceRequest,
    UnForgetSourceRequest,
    forget_source,
    preview_forget_source,
    un_forget_source,
)
from cortex_ui.facade.reset import ResolveInstallIdRequest, resolve_install_id
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import SingleFlight  # SEC-FORGETSINGLEFLT-9.13.0-P2-001
from cortex_ui.service.store_gate import COPY, WRITE, check_lock, gate_of, held_index_lock, hold_for  # AMD10-102a1

__all__ = [
    "ForgetService",
    "default_forget_resource_factory",
    "forget_routes",
    "FORGET_SINGLEFLIGHT_LIMIT",
]

_log = logging.getLogger(__name__)

_FORGET_PREVIEW_PATH = "/api/v1/forget/preview"
_FORGET_PATH = "/api/v1/forget"
_FORGET_UNDO_PATH = "/api/v1/forget/undo"

# SEC-FORGETSINGLEFLT-9.13.0-P2-001 (CWE-400), AMD10-36: `/api/v1/forget` had
# no SingleFlight request coalescing, unlike retrieval/graph/health
# (bb803e5c same-session hardening did not extend to forget.py) -- two
# concurrent Forget requests for the SAME source_path could each
# independently run the destructive backup-then-delete orchestration
# concurrently. `FORGET_SINGLEFLIGHT_LIMIT = 2` reuses retrieval.py's/
# graph.py's own reasoned bound (RETRIEVAL_SINGLEFLIGHT_LIMIT/
# GRAPH_SINGLEFLIGHT_LIMIT), a disclosed judgment call, not a measured
# number -- this is a single-owner local browser session (reset.py's own
# module docstring makes the identical observation), so more than a
# couple of genuinely-distinct concurrent source_paths in flight at once
# is not expected. `_FORGET_FAST_TIMEOUT_SECONDS` mirrors
# `_RETRIEVAL_FAST_TIMEOUT_SECONDS`/`_GRAPH_FAST_TIMEOUT_SECONDS`'s own
# 30.0s magnitude for the identical reason those constants give (no
# measured basis for a DIFFERENT number here, per ruling G3 -- "no
# timeout raised without a measured basis"); on timeout the underlying
# executor call is NOT cancelled (asyncio.shield), so it keeps running to
# completion in the background and a client retry for the SAME
# source_path simply joins it, rather than starting a second delete.
FORGET_SINGLEFLIGHT_LIMIT: Final[int] = 2
_FORGET_FAST_TIMEOUT_SECONDS: Final[float] = 30.0


def default_forget_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, dict]]":
    """Builds the lazy `(repo, cfg)` closure `ForgetService` wraps in a
    `LazyResolvedResource`, mirroring `cortex_ui.service.api.reset.
    default_reset_resource_factory`'s own identical shape exactly.
    `cortex`/`config` are imported INSIDE the returned closure, matching
    every sibling route module's lazy-import discipline."""

    def _build() -> "tuple[Path, dict]":
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return repo, cfg

    return _build


@dataclass
class ForgetService:
    """Per-app configuration `create_app()` stores at `app.state.forget`,
    mirroring `ResetService`'s own `app.state.*` convention.

    `singleflight` (SEC-FORGETSINGLEFLT-9.13.0-P2-001, AMD10-36): one
    `SingleFlight` instance, constructed per-app by `create_app()` (never
    reconstructed per-request), matching `RetrievalService.query_singleflight`/
    `GraphService.singleflight`'s own established "one `SingleFlight` per
    route" convention. `_forget()` is the ONLY route that uses it --
    `_forget_preview`/`_forget_undo` are unaffected by this task (disclosed
    scope narrowing, see `_forget()`'s own docstring)."""

    resource: "LazyResolvedResource[tuple[Path, dict]]"
    singleflight: SingleFlight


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


def _parse_source_path(body: dict) -> str:
    source_path = body.get("source_path")
    if not isinstance(source_path, str) or not source_path:
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="source_path (str) is required")
    return source_path


def _build_store(repo: Path, cfg: dict, *, install_id: "str | None" = None):
    """PLUS the SAME `SEC-CORTEX-ENC-007` encryption-key resolution
    `brain.py::_store()` already performs for every other Cortex-touching
    route (`retrieval.py`/`graph.py`, via `cortex_ui.facade.retrieval.
    build_query_store`).

    BUG-FORGETPREVIEW-9.13.0-001 (2026-09-11, USER real-browser report
    D137): this function used to construct `Store(...)` with no
    `encryption_key` at all. On an install with `encryption.enabled: true`
    (this repo's own live `.protocol-state/brain/brain.config.yaml`),
    `connect()` fell through to plain `sqlite3.connect()` against a
    SQLCipher-encrypted `brain.db`, raising `sqlite3.DatabaseError: file is
    not a database` on the very first `init_schema()` call -- a type
    `map_cortex_exception_to_error_code()` does not recognize (it is not
    `sqlite3.OperationalError`, the subclass actually checked there), so
    every Forget-preview/-forget/-undo call degraded to the generic
    `INTERNAL_FAILURE` instead of the already-correct `CORTEX_LOCKED`
    `/api/v1/health` reports for this same condition. On a FRESH install
    (no `brain.db` yet) the omission was worse: `Store(...)` would silently
    CREATE a new PLAINTEXT database, masking the declared
    `encryption.enabled: true` entirely rather than failing closed. Both
    symptoms share this one construction site and are closed by the same
    fix: resolve the key exactly like `brain.py::_store()` does
    (`allow_prompt=False` -- these are request-handling calls, never
    interactive) and pass it through; a `CortexKeyUnavailableError` now
    propagates to the caller's existing `except Exception` mapping and
    resolves to `ErrorCode.CORTEX_LOCKED`, with no change needed to
    `map_cortex_exception_to_error_code()` itself.

    BUG-FORGETNOEFFECT-9.13.0-001 (2026-09-11, USER real-browser report,
    service pid 7524 on the BUG-FORGETPREVIEW fix): this function used to
    construct `Store(...)` with `vector_backend="stub"` UNCONDITIONALLY
    (the reasoning at the time, mirrored from `reset.py::_reset_self`'s own
    disclosed deviation, was "none of these three routes ever calls a
    vector-search Store method" -- TRUE for `reset.py` (whose
    `reset_scope_self()` never touches `content_vectors` at all), but FALSE
    for `forget.py`: `Store.forget_source()` unconditionally issues raw
    `DELETE FROM content_vectors WHERE rowid = ?` for every orphaned
    content hash, which is NOT a "vector-search" call but DOES require the
    table's real schema. On any install whose configured model is non-stub
    (this repo's own live `.protocol-state/brain/brain.config.yaml`,
    `model: "BAAI/bge-small-en-v1.5"`), `brain.py::_store()` (the function
    every OTHER Cortex-touching route uses) builds `vector_backend=
    "sqlite_vec"`, so the REAL on-disk `content_vectors` table is a `vec0`
    VIRTUAL TABLE. A `Store` built with `vector_backend="stub"` never loads
    the `vec0` SQLite module on its connection (`connect()` only calls
    `_load_sqlite_vec()` when `vector_backend == "sqlite_vec"`), so that
    `DELETE FROM content_vectors` raised `sqlite3.OperationalError: no such
    module: vec0` -- inside `forget_source()`'s single `BEGIN IMMEDIATE`/
    `COMMIT` transaction, which rolled back EVERYTHING on any exception
    (by design, for crash-safety -- see that method's own docstring): the
    `content_refs` deletion, the `source_state` cleanup, AND the
    `forgotten_sources` tombstone write all reverted together. Forget
    became a transaction-safe no-op for any record whose content was not
    byte-identically shared with another still-indexed source (the common
    case) -- the record stayed fully present and fully searchable, exactly
    the USER's report. Fixed by mirroring `brain.py::_store()`'s own
    config-driven backend selection instead of a hardcoded literal, so
    every Forget-touching connection loads the module the store's real
    schema actually requires. `reset.py::_reset_self` is NOT affected by
    this same defect (`reset_scope_self()` never touches `content_vectors`)
    and is NOT touched by this fix.
    """
    from cortex import config as _cfgmod
    from cortex import paths as _paths
    from cortex.store import Store

    db = _paths.db_path(repo, cfg, allow_unsafe=False)
    encryption_key: "bytes | None" = None
    if cfg.get("encryption", {}).get("enabled"):
        from cortex import crypto as _crypto

        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        encryption_key = _crypto.resolve_key(data_dir, allow_prompt=False)
    vector_backend = "stub" if _cfgmod.is_stub_model(cfg) else "sqlite_vec"
    store = Store(
        db,
        dim=int(cfg.get("dim", 384)),
        vector_backend=vector_backend,
        install_id=install_id,
        encryption_key=encryption_key,
    )
    store.init_schema()
    return store


# ---------------------------------------------------------------------------
# ISS-BACKUPFRESHRACE-9.13.0-001 T2 (v9.13.0, A18-4): inline backup-if-stale
# for Forget's own Gate 4. See module docstring's GATE 4 -- FORGET-SPECIFIC
# INLINE BACKUP-IF-STALE section for the full rationale.
# ---------------------------------------------------------------------------

# Bounded retry count for the content_generation race (M-cond 9): a stale
# expected_content_generation can never match on retry without a FRESH
# backup, so each attempt after the first re-runs _ensure_fresh_backup.
# 3 mirrors the bounded-retry example in the governing plan row and
# Megumi's own review text ("e.g. 3 attempts, then fail closed").
_MAX_FORGET_ATTEMPTS = 3


def _ensure_fresh_backup(repo: Path, cfg: dict) -> "int | None":
    """AMD10-102a1 (Megumi change 12): this helper must run UNDER a COPY hold its CALLER took; it never
    acquires one itself, so the whole Forget sequence (the Gate 4 backup, the delete transaction and a
    retry backup after a generation race) runs under ONE hold. The two call sites below
    (`_forget_backup_status_checker`, `_forget_with_retry`) each `gate.require(token, ...)` first: a
    missing token is a hard `MissingStoreToken` raised at the call site, OUTSIDE this fail-soft body,
    so it can never be folded into `None`.

    Ensures a CURRENT backup exists and returns the `content_generation`
    value that backup reflects -- or `None` on ANY failure (encryption-key
    resolution, DB-open, `shutil.copy2` I/O), NEVER raises. Mirrors
    `cortex_ui.service.api.backup.is_backup_current()`'s own fail-closed
    discipline exactly: every failure mode folds to `None`, never a
    fabricated generation value.

    When the existing backup is ALREADY current, no new backup is created
    -- the existing one's generation (by definition of "current", equal to
    the live generation at read time) is returned directly, so a Forget
    attempt against an already-fresh backup pays no extra `shutil.copy2`
    cost, only the same live-DB read `is_backup_current()` already performs.

    Called from BOTH `_forget_backup_status_checker` (the Gate-4 check,
    first attempt) and `_forget_with_retry` (each retry after a
    `ContentGenerationRaceError`) -- a fresh call therefore always means a
    FRESH freshness determination (and, if needed, a FRESH backup), never a
    cached/stale value reused across attempts.

    COST DISCLOSURE (extends `is_backup_current()`'s own COST DISCLOSURE in
    `cortex_ui/service/api/backup.py`): a stale-backup call path here opens
    UP TO three live-DB connections and may resolve the encryption key up
    to three times (one direct resolve for `create_backup`/
    `read_content_generation`, plus one internal resolve inside EACH of the
    two `is_backup_current()` calls) -- `is_backup_current()`'s own
    signature does not accept a precomputed key (it is shared, unmodified,
    by `restore`/`reset`/`encryption`, whose call sites resolve their own
    keys independently), and widening it to avoid this duplication is
    OUT of this Forget-only task's scope. Bounded, local-only, and
    accepted at A18-3 time (Megumi's plan-review note 2: "not necessarily
    one indexed point read... a real round-trip with its own
    locking/latency characteristics").
    """
    from cortex import paths as _paths
    from cortex.store import read_content_generation as _read_content_generation
    from cortex_ui.facade.backup import CreateBackupRequest, create_backup
    from cortex_ui.service.api.backup import (
        _resolve_encryption_key_for_freshness,
        is_backup_current,
    )

    try:
        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        try:
            encryption_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
        except Exception:
            # Key resolution failure is DELIBERATELY fail-soft here, matching
            # _create_backup's own posture (backup CREATION needs no key --
            # only the manifest's content_generation degrades to "unknown",
            # which is caught by the re-verify step below).
            encryption_key = None
        if not is_backup_current(db, data_dir, cfg):
            result = create_backup(
                CreateBackupRequest(db=db, data_dir=data_dir, encryption_key=encryption_key)
            )
            if result.path is None:
                # backup_live_db()/Store.backup_db() is fail-soft -- a None
                # here is a genuine I/O-level failure. Never fabricate a
                # generation value on this path.
                return None
            if not is_backup_current(db, data_dir, cfg):
                # A concurrent writer landed between the backup we just took
                # and this re-check -- refuse rather than claim a generation
                # value for a backup we cannot prove reflects the live state.
                return None
        return _read_content_generation(db, encryption_key)
    except Exception:
        return None


async def _forget_preview(request: Request) -> JSONResponse:
    """`POST /api/v1/forget/preview` (`read`-class, Gate 0 only). Returns
    the real, pre-delete chunk_count the Forget confirmation ceremony's UI
    needs BEFORE the four-gate ceremony even starts -- see
    cortex_ui/facade/forget.py's own module docstring for why this MUST be
    a separate capability from the destructive delete."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    await authorize(request, auth=auth, authz=authz, facade_fn=preview_forget_source)

    body = await _read_json_body(request)
    source_path = _parse_source_path(body)

    service: ForgetService = request.app.state.forget
    try:
        repo, cfg = service.resource.resolve()
        # SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: `source_path` is always the
        # DISPLAY form (see cortex_ui/facade/forget.py's own module
        # docstring) -- on an install that has opted into a shared/scoped
        # store, `paths.index_scope()` returns the non-empty scope prefix
        # that actually keys `content_refs`/`forgotten_sources` rows.
        # Threading it through here is what lets the facade's
        # `_scoped_storage_key()` re-derive the REAL storage key; without
        # it, this route always looked up the unscoped (display) key and
        # silently found zero matching rows on any scoped install.
        from cortex import paths as _paths

        scope = _paths.index_scope(repo, cfg)
        store = _build_store(repo, cfg)
        result = preview_forget_source(
            PreviewForgetSourceRequest(store=store, source_path=source_path, scope=scope)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(
        {
            "source_path": result.source_path,
            "chunk_count": result.chunk_count,
            "already_tombstoned": result.already_tombstoned,
        }
    )


def _forget_with_retry(
    store, source_path: str, reason: "str | None", expected_generation: "int | None",
    repo: Path, cfg: dict, *, scope: str = "", token: "object | None" = None, gate: "object | None" = None,
):
    """Calls the `forget_source` facade, bounded-retrying on
    `ContentGenerationRaceError` (M-cond 9) -- see module docstring's
    RESIDUAL TOCTOU WINDOW section. Raises `CortexUIError(CORTEX_DEGRADED)`
    directly on exhaustion or a failed retry-backup, so `_forget()`'s own
    `except CortexUIError: raise` pass-through delivers it unchanged
    (never re-mapped by the generic `map_cortex_exception_to_error_code`
    catch-all below it).

    `scope` (SEC-CORTEXFORGETSCOPE-9.13.0-P1-001): `_forget()`'s own
    `paths.index_scope(repo, cfg)` value, threaded straight through to
    every retry attempt's `ForgetSourceRequest` -- the scope of an install
    does not change mid-request, so it is resolved once by the caller, not
    re-resolved per attempt."""
    from cortex.errors import ContentGenerationRaceError

    current_generation = expected_generation
    for attempt in range(1, _MAX_FORGET_ATTEMPTS + 1):
        try:
            return forget_source(
                ForgetSourceRequest(
                    store=store,
                    source_path=source_path,
                    reason=reason,
                    expected_content_generation=current_generation,
                    scope=scope,
                )
            )
        except ContentGenerationRaceError:
            if attempt >= _MAX_FORGET_ATTEMPTS:
                raise CortexUIError(
                    ErrorCode.CORTEX_DEGRADED,
                    detail=(
                        f"content_generation race detected across "
                        f"{_MAX_FORGET_ATTEMPTS} attempts; refusing to delete "
                        "against a backup that may not reflect the live state"
                    ),
                    reason="forget_write_race",  # ISS-FORGETDEGRADEDREASON-9.13.0-001 (AMD10-142)
                ) from None
            # AMD10-102a1: the retry backup runs under the SAME token as the first attempt, and
            # a missing token is a hard raise here, before the fail-soft helper.
            if gate is not None:
                gate.require(token, COPY)  # type: ignore[attr-defined]
            current_generation = _ensure_fresh_backup(repo, cfg)
            if current_generation is None:
                raise CortexUIError(
                    ErrorCode.CORTEX_DEGRADED,
                    detail="retry backup (after a content_generation race) failed",
                    reason="forget_retry_backup_failed",  # ISS-FORGETDEGRADEDREASON-9.13.0-001 (AMD10-142)
                ) from None
    # Unreachable: the loop above always either returns or raises.
    raise AssertionError("_forget_with_retry: loop exited without return/raise")


async def _forget(request: Request) -> JSONResponse:
    """`POST /api/v1/forget` (`destructive`-class). Body carries the three
    `DestructiveConfirmModal`-sourced gate fields PLUS `source_path`
    (required) and `reason` (optional) -- `authz.
    parse_destructive_confirmation()` reads only its own three keys and
    silently ignores the other two, matching every sibling destructive
    route's own documented contract.

    ISS-BACKUPFRESHRACE-9.13.0-001 T2 (v9.13.0, A18-4): see module
    docstring's GATE 4 -- FORGET-SPECIFIC INLINE BACKUP-IF-STALE section
    for the full rationale. `repo`/`cfg` are resolved BEFORE `authorize()`
    is called (unlike every sibling route, which resolves them only inside
    the post-authorize try block) specifically so `_forget_backup_status_
    checker` -- the closure passed as Gate 4's `backup_status_checker` --
    has them available; `LazyResolvedResource.resolve()` is safe to call
    this early (memoized, and `default_forget_resource_factory`'s own
    `_build()` does no I/O when `config` is already supplied)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ForgetService = request.app.state.forget

    try:
        repo, cfg = service.resource.resolve()
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    # SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: resolved ONCE here (repo/cfg do
    # not change for the lifetime of this request) and threaded through
    # every `_forget_with_retry` attempt below -- see that function's own
    # docstring and `cortex_ui/facade/forget.py`'s module docstring for why
    # this is a DIFFERENT value from `install_id` (resolved separately,
    # below) and why both are needed.
    from cortex import paths as _paths

    scope = _paths.index_scope(repo, cfg)

    # race_state is populated by _forget_backup_status_checker (called
    # INSIDE authorize()'s Gate 4) so this function can (a) tell a genuine
    # backup-creation failure apart from an un-ticked checkbox, both of
    # which surface from authorize() as the SAME BACKUP_REQUIRED, and
    # (b) thread the content_generation the checker's backup reflects into
    # forget_source()'s own M-cond 9 in-transaction re-verification.
    race_state: dict = {}

    def _forget_backup_status_checker() -> bool:
        """Gate 4's predicate for THIS route only -- see module docstring's
        GATE 4 section. NEVER raises: any failure folds into
        `race_state["backup_failed"] = True` and a `False` return, exactly
        matching `is_backup_current()`'s own fail-closed discipline (a raw
        exception escaping here would propagate uncaught out of
        `authorize()`, which `_forget()` cannot recover a clean error code
        from)."""
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-004, Megumi change 12): this checker runs on the mutate
        # lane (authz._evaluate_backup_status), AFTER the lane permit, so the COPY hold is taken HERE,
        # inside the worker, and released in the `with` below. It may create a backup inline, which
        # must not overlap a writer, a rebuild job or a restore. A refusal is a CortexUIError, which
        # `authorize()` propagates and `_forget()` re-raises unchanged.
        from cortex import paths as _paths_for_lock

        with hold_for(request, COPY, "forget-gate4-backup") as _token, held_index_lock(
            _paths_for_lock.data_dir(repo, cfg, allow_unsafe=False), "backup"
        ):
            _gate = gate_of(request)
            if _gate is not None:
                _gate.require(_token, COPY)
            generation = _ensure_fresh_backup(repo, cfg)
        if generation is None:
            race_state["backup_failed"] = True
            return False
        race_state["content_generation"] = generation
        return True

    try:
        await authorize(
            request,
            auth=auth,
            authz=authz,
            facade_fn=forget_source,
            backup_status_checker=_forget_backup_status_checker,
        )
    except CortexUIError as exc:
        if exc.code is ErrorCode.BACKUP_REQUIRED and race_state.get("backup_failed"):
            # authz.py's Gate 4 only ever calls backup_status_checker() AFTER
            # confirming confirmation.backup_acknowledged is True (the client
            # ticked the checkbox) -- so a BACKUP_REQUIRED co-occurring with
            # our own recorded failure can ONLY mean our inline
            # ensure-fresh-backup attempt itself failed, never "you forgot to
            # tick the box". Remap to CORTEX_DEGRADED, mirroring
            # _create_backup's own existing contract for an identical class
            # of failure (module docstring's GATE 4 section).
            raise CortexUIError(
                ErrorCode.CORTEX_DEGRADED,
                detail="inline backup-if-stale failed",
                reason="forget_backup_failed",  # ISS-FORGETDEGRADEDREASON-9.13.0-001 (AMD10-142)
            ) from None
        raise

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)
    source_path = _parse_source_path(body)
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="reason must be a string when present")

    expected_generation = race_state.get("content_generation")

    try:
        install_id = resolve_install_id(
            ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
        ).install_id
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    # SEC-FORGETSINGLEFLT-9.13.0-P2-001 (CWE-400), AMD10-36: the destructive
    # store-construction-then-backup-then-delete orchestration (`_build_store`
    # + `_forget_with_retry`, whose own retry loop re-runs `_ensure_fresh_
    # backup` -- backup, then delete -- on every attempt after the first) now
    # runs behind `service.singleflight`, keyed on `source_path` alone. Two
    # concurrent requests for the SAME source_path COALESCE onto the ONE
    # executor call the first caller starts -- the joiner never constructs
    # its own Store or touches content_refs a second time, closing the
    # uncontrolled-concurrent-destructive-operation gap this id is about.
    # Gate 4's own inline backup-if-stale (the `_forget_backup_status_checker`
    # closure, above) is UNCHANGED and still runs inside `authorize()`, still
    # only after password/step-up/consequence-confirmation pass (gates 0-3)
    # -- this SingleFlight wraps ONLY the post-authorize orchestration below,
    # never the authorization gates themselves (coalescing `authorize()`
    # itself would let a joining caller skip its OWN password/step-up
    # verification, which must run for every caller independently).
    #
    # DISCLOSED key-collision judgment call: the key is `source_path` ONLY,
    # not `(source_path, reason)` -- two concurrent Forget calls for the
    # SAME source_path are, by definition, requesting the identical
    # destructive outcome; only the free-text audit-trail `reason` field can
    # legitimately differ between them, and a joined request's own `reason`
    # is silently superseded by the leader's. Correctness (never running two
    # concurrent deletes against the same target) takes priority over which
    # caller's free-text field is preserved -- splitting the key by `reason`
    # would reopen exactly the race this fix closes for same-target,
    # different-reason callers.
    #
    # SEC-FORGETSIEMDUPE-9.13.0-P2-001 (OWASP A09:2021), AMD10-36-R: the SIEM
    # emission below used to run AFTER each caller's own `await asyncio.
    # wait_for(...)` returned -- since every coalesced caller (leader AND
    # every joiner) independently continues past that point with the SAME
    # shared `result`, every accepted caller wrote its OWN audit row for
    # what is, physically, a SINGLE deletion (Megumi's AMD10-36 review §3b).
    # Emission now lives INSIDE `_do_backup_and_delete` itself -- the ONE
    # factory `service.singleflight.run()` actually executes per coalesced
    # group -- so it fires exactly once per PHYSICAL delete, never once per
    # accepted caller, mirroring the module docstring's own SIEM EMISSION
    # cross-DB, best-effort, never-fails-the-request discipline exactly
    # (only WHERE it runs changed, not the fail-soft contract itself).
    # `control_conn_factory` is captured here (not re-read per caller) so
    # the closure needs no reference to `request` once it starts running on
    # the executor thread; each call opens a BRAND NEW connection used only
    # within that one thread, matching sqlite3's default same-thread
    # constraint. Because a STARTED factory is `asyncio.shield`ed at the
    # `SingleFlight.run()` level (AMD10-116 removed this caller's redundant
    # outer shield), it is NOT cancelled by a caller's timeout -- so
    # emission still fires even when the client-visible caller times out
    # while the shared delete keeps running in the background (see
    # `_FORGET_FAST_TIMEOUT_SECONDS` handling below).
    control_conn_factory: "Callable[[], object]" = request.app.state.control_conn_factory

    def _emit_forget_siem_event(result) -> None:
        try:
            conn = control_conn_factory()
            try:
                from cortex.control import audit as _audit

                _audit.record_event(
                    conn,
                    event_class="crypto",
                    type="crypto.index_job",
                    severity="warning",
                    source_component="cortex_index",
                    install_id=install_id,
                    outcome="allowed",
                    path_scope=result.source_path,
                    override_reason=f"chunks removed: {result.removed_refs}",
                )
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - best-effort, never fails the already-committed delete
            _log.warning(
                "Forget SIEM emission failed (fail-soft, content already deleted): %s", exc
            )

    def _do_backup_and_delete():
        # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P1-004, Megumi change 12): the COPY hold is taken HERE, inside
        # the single-flight worker (the Forget lane permit came first), and covers the WHOLE sequence:
        # the backup-if-stale, the delete transaction and a retry backup after a generation race, all
        # under the same token (the retry receives it; a missing token is a hard raise). A joiner of the
        # same source never enters this worker and coalesces as before, so it is never refused. A running
        # rebuild job refuses Forget up front ("cancel it or wait") instead of failing closed after
        # three raced attempts.
        from cortex import paths as _paths_for_lock

        with hold_for(request, COPY, "forget") as _token, held_index_lock(
            _paths_for_lock.data_dir(repo, cfg, allow_unsafe=False), "forget"
        ) as _lock_handle:
            check_lock(_lock_handle)  # Megumi finding 2: the lock token is re-read before the delete
            store = _build_store(repo, cfg, install_id=install_id)
            result = _forget_with_retry(
                store, source_path, reason, expected_generation, repo, cfg,
                scope=scope, token=_token, gate=gate_of(request),
            )
        _emit_forget_siem_event(result)
        return result

    try:
        # SEC-CORTEXUIQUEUEDWRITE-9.13.0-P3-001 (AMD10-116): no outer
        # `asyncio.shield`. A STARTED delete (and its once-per-physical-delete
        # SIEM emission) is still shielded inside `SingleFlight.run`, so it
        # completes even when this caller times out. A delete still QUEUED
        # behind the limit when its caller times out is now cancelled instead
        # of executing after the client was told `cortex_degraded`.
        result = await asyncio.wait_for(
            service.singleflight.run(source_path, _do_backup_and_delete),
            timeout=_FORGET_FAST_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail=f"forget exceeded the {_FORGET_FAST_TIMEOUT_SECONDS}s bounded wait",
            reason="forget_wait_exceeded",  # ISS-FORGETDEGRADEDREASON-9.13.0-001 (AMD10-142)
        ) from None
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(
        {
            "source_path": result.source_path,
            "removed_refs": result.removed_refs,
            "content_purged": result.content_purged,
            "tombstoned": result.tombstoned,
        }
    )


async def _forget_undo(request: Request) -> JSONResponse:
    """`POST /api/v1/forget/undo` (`mutate`-class, Gate 0 + CSRF only).
    Removes a D124 tombstone -- restores the pre-Forget discovery default.
    Does not restore any content directly (design record §4).

    SIEM emission (Megumi AMD14-5 review, Finding AMD14-2-F1, P2,
    CWE-778/OWASP A09:2021): un_forget_source is a security-relevant state
    reversal -- it clears the D124 tombstone protection, re-exposing a
    previously-protected source to the resurrection-on-reindex path the
    tombstone exists to close. This mirrors `_forget()`'s own SIEM block
    exactly (same event_class/type/source_component conventions),
    unconditionally on every call -- including a no-op undo on a source
    that was never tombstoned, matching `forget_source`'s own
    unconditional-emission behavior (a second, idempotent forget call
    still emits). Emitted AFTER the store call, best-effort: a control.db
    write failure here must never fail the already-completed un-forget
    (same fail-soft discipline as `_forget()`'s block, same disclosed
    cross-DB ordering rationale -- see module docstring's SIEM EMISSION
    section)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ForgetService = request.app.state.forget

    await authorize(request, auth=auth, authz=authz, facade_fn=un_forget_source)

    body = await _read_json_body(request)
    source_path = _parse_source_path(body)

    try:
        repo, cfg = service.resource.resolve()
        install_id = resolve_install_id(
            ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
        ).install_id
        # SEC-CORTEXFORGETSCOPE-9.13.0-P1-001: see `_forget()`'s own comment --
        # `paths.index_scope()` is the storage-key scope prefix, a DIFFERENT
        # value from the `install_id` resolved just above (the data-dir
        # segment, which may be a custom install_group label).
        from cortex import paths as _paths

        scope = _paths.index_scope(repo, cfg)
        # AMD10-102a1: a short WRITE hold, non-blocking (this runs inline on the loop). A backup, a
        # restore or a reset in progress refuses it with the holder's label and age.
        with hold_for(request, WRITE, "forget-undo", wait=False):
            store = _build_store(repo, cfg, install_id=install_id)
            result = un_forget_source(
                UnForgetSourceRequest(store=store, source_path=source_path, scope=scope)
            )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    # SIEM emission -- best-effort, AFTER the un_forget_source call above,
    # mirroring _forget()'s own block (see docstring above and module
    # docstring's SIEM EMISSION section).
    try:
        control_conn_factory: "Callable[[], object]" = request.app.state.control_conn_factory
        conn = control_conn_factory()
        try:
            from cortex.control import audit as _audit

            _audit.record_event(
                conn,
                event_class="crypto",
                type="crypto.index_job",
                severity="warning",
                source_component="cortex_index",
                install_id=install_id,
                outcome="allowed",
                path_scope=result.source_path,
                override_reason="tombstone removed",
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - best-effort, never fails the already-completed undo
        _log.warning(
            "Forget-undo SIEM emission failed (fail-soft, tombstone already cleared): %s", exc
        )

    return JSONResponse({"source_path": result.source_path, "was_tombstoned": result.was_tombstoned})


def forget_routes() -> "list[Route]":
    """The forget routes this module contributes to `create_app()`,
    matching every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_FORGET_PREVIEW_PATH, _forget_preview, methods=["POST"]),
        Route(_FORGET_PATH, _forget, methods=["POST"]),
        Route(_FORGET_UNDO_PATH, _forget_undo, methods=["POST"]),
    ]
