"""cortex_ui.service.api.reset -- `POST /api/v1/reset/orphans` (tasks
T3.6-T3.9, v9.13.0 dzp-train train_20260817T210601Z_cortex-ui-full-ship, plan
row 89). Backs the "Reset safely" (T3.9) Guided Workflow.

Governing spec `docs/superpowers/specs/2026-08-03-cortex-browser-control-
plane-v9-12-design.md` Sec6.3, Sec10 (Reset domain: "self, all, orphan
handling, dry run, quarantine, hard delete, unrecoverable reset, and separate
factory reset").

SCOPE (disclosed, DELIBERATE "safely" vs. "unsafely" split, matching this
wave's per-workflow narrowing precedent): "Reset safely" wires
`reset_orphans` -- the ONE reset primitive `cortex_ui/facade/reset.py`'s own
docstring classifies `destructive` (one tier BELOW `break_glass`, execute=
true quarantines by default, `--hard-delete` is the exception not the rule,
and the operation only ever touches OTHER installs' orphaned data directories
-- `classify_orphans`'s own INV-3 skips the CURRENT install; the live
`brain.db` this session is using is never a candidate). The scope's own store
wipe (`wipe_store`, `break_glass` -- "unrecoverable content loss... the
scope=all wipe's actual destructive action") and the still-unwired
`factory_reset` stub are deliberately OUT of this route module -- "safely" in
the workflow's own name is precisely the `destructive`-not-`break_glass`
framing; a full/unrecoverable wipe affordance is a separate, even-more-gated
future task, not folded in here.

CAPABILITY-CLASS DETERMINATION (disclosed, verified directly against the
facade's own decorator): `reset_orphans` is `destructive`-class
(`@capability("destructive")`). Per the standing Megumi duty this task's
dispatch names, it therefore composes the shared `DestructiveConfirmModal`
on the frontend AND is enforced server-side by `authz.py`'s own four-gate
model, including a REAL `backup_status_checker` (`cortex_ui.service.api.
backup.default_backup_status_checker`).

`execute` IS ALWAYS `True` FROM THIS ROUTE, NEVER CLIENT-CONTROLLED
(disclosed judgment call): a dry-run PREVIEW of orphan classification has no
destructive-gate reason to exist behind this SAME route -- a caller wanting
to preview would need a SEPARATE `read`-class route (out of this wave's
scope, matching `indexing.py`'s own precedent of a dedicated `/dry-run`
sibling landing in a LATER task). Sending `execute` in the body has no
effect; this route always performs the real quarantine/hard-delete pass.

`hard_delete` IS client-controlled (the destructive modal's own typed-
consequence-phrase step already distinguishes "quarantine" from "permanently
delete" at the confirmation layer -- reusing that same distinction for the
underlying call, rather than a second, redundant server-side toggle, keeps
the frontend's own confirmation copy and the actual backend behavior from
silently diverging).

`current_install_id` RESOLUTION (disclosed choice): resolved server-side via
`cortex_ui.facade.reset.resolve_install_id` (wrapping `cortex.recover.
resolve_invoking_install_id`, that facade module's own docstring: "SEC-
ACCESS-008-FOLLOWUP-3-validated install-id resolution") rather than the
CLI's own simpler `paths.resolve_install_segment` (`brain.py`'s own `_reset`
command uses the latter for its `scope=orphans` branch) -- this route
prefers the MORE validated function the facade already exposes for exactly
this purpose over bypassing to the CLI's simpler literal, since a
browser-reachable surface is a strictly higher-risk caller than a local CLI
invocation. Never client-suppliable.

RESOURCE CONSTRUCTION -- INDEPENDENT, NO STORE (mirrors `backup.py`'s own
precedent): `resolve_install_id`/`reset_orphans` both need `repo_root: Path`/
`cfg: dict` (and the DERIVED `data_root = data_dir.parent`, per `brain.py`'s
own `_reset` command's identical derivation) -- no `Store`/`Embedder`
construction anywhere in this module.

AUTHORIZATION (governing Sec6.3): `orphans` is `destructive`-class -- the
full four-gate model.

D11 (governing decision): new verticals must never write the SIEM ledger
table directly -- all SIEM emission goes exclusively through `audit.py`'s
own `record_event()` entry point. This module never imports or references
that ledger table in any form -- `tests/cortex_ui/test_api_reset.py::
TestD11NoDirectSiemEventsWrite` proves this at the grep level.

TASKS T3.17-T3.20 EXTENSION (v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 91: "Vault: Encryption;
Recovery; Backup; Reset ... Reset scope selector self/all/orphan/quarantine/
hard-delete/unrecoverable/factory"): adds the FOUR remaining routes the
Operations Vault's own Reset scope selector needs -- `POST /api/v1/
reset/self`, `POST /api/v1/reset/all`, `POST /api/v1/reset/unrecoverable`,
`POST /api/v1/reset/factory` -- so every one of the seven scope selector
entries (self/all/orphan/quarantine/hard-delete/unrecoverable/factory)
resolves to a REAL backend call. `orphan`/`quarantine`/`hard-delete` are
NOT three separate backend capabilities: all three reuse the SAME, already-
real `POST /api/v1/reset/orphans` route above (`hard_delete=False` for
`orphan`/`quarantine`, `hard_delete=True` for `hard-delete`) -- a disclosed
mapping choice, since `hard_delete` is the one axis
`cortex.orphans.reset_orphans` actually exposes, and the governing spec's
own Sec10 row lists "orphan handling ... quarantine, hard delete" as one
domain-row phrase, not three distinct primitives.

SHARED-BRAIN GUARD: a browser full wipe (`all` and `unrecoverable`) requires an
unshared store with exactly the invoking install in its ledger. It is checked
BEFORE the backup, so it also covers a damaged store: a store whose ledger cannot
be read is refused (`cortex_degraded`, sub-reason `reset_needs_terminal_unreadable`),
and a store whose ledger lists another install, no install, or that is a shared
install group is refused (`operation_conflict`, sub-reason
`reset_needs_terminal_shared`). Both refusals leave the file untouched and tell the
owner to use the terminal `brain reset` command with `--scope all`, which is the
route for every case the browser cannot prove is safe.

`self` scope (NEW, `destructive`): `cortex_ui.facade.reset.reset_scope_self`
-- deletes only the invoking install's own namespaced rows. This route
constructs a `Store` itself (the ONE new exception to this module's own
"RESOURCE CONSTRUCTION -- INDEPENDENT, NO STORE" precedent above, because
`Store.reset_scope_self` is a `Store` instance method with no facade-level
equivalent that avoids one) with `vector_backend="stub"` UNCONDITIONALLY --
a deliberate, disclosed deviation from `brain.py::_store()`'s own
config-driven `"stub" if cfgmod.is_stub_model(cfg) else "sqlite_vec"`
branch: this route NEVER calls any vector-search `Store` method, so loading
the real `sqlite-vec` native extension here would be an unnecessary,
fragile runtime dependency for an operation that has no use for it. `store.
init_schema()` is called before `reset_scope_self` (idempotent, memoized
after the first successful call per `Store.init_schema`'s own docstring) --
a fresh/never-indexed DB has no `content_refs`/`source_state` tables yet,
and `reset_scope_self`'s own raw `DELETE FROM content_refs ...` would raise
`sqlite3.OperationalError` against a schema that was never created,
which this route treats as a bug to prevent, not a caller error to surface.

`all` scope (NEW, `break_glass`): reuses the EXISTING `wipe_store` facade
primitive (`cortex_ui.facade.reset.wipe_store`, already `break_glass`) --
NO new facade function. This scope and `self` require a current backup
taken under the final store hold. An unreadable ledger, an unreadable
freshness counter or a failed backup leaves the live store in place.

`unrecoverable` scope (NEW, `break_glass`): the SAME full wipe as `all` (same
shared-store guard, same refusal of a damaged store; it does NOT wipe an
unreadable store), gated by one ADDITIONAL server-side check --
`cortex_ui.facade.reset.check_unrecoverable_ack` against a REQUIRED
`acknowledge_permanent_memory_loss` body field -- mirroring the CLI's own
`--unrecoverable --acknowledge-permanent-memory-loss` pairing
(`cortex.recover.unrecoverable_reset_requires_ack`). DISCLOSED SCOPE
NARROWING: this route does NOT attempt the CLI's own PRESERVING-reset
counterpart (`cortex.recover.perform_preserving_snapshot`, the escrow
memory-snapshot orchestration `brain.py::_reset` runs for `self`/`all` when
`--unrecoverable` is ABSENT) -- no browser-reachable memory-export/escrow-
passphrase flow exists anywhere in this codebase yet (a distinct, larger
future task), so EVERY browser-initiated `all`/`self` reset today is,
in that specific sense, already unrecoverable-equivalent; `unrecoverable`
as its own scope selector entry exists so the owner explicitly acknowledges
that fact with its own dedicated typed/checkbox gate, distinct from the
plain `all` scope's copy.

`factory` scope (NEW, `break_glass`): `cortex_ui.facade.reset.
factory_reset` -- a cross-table `control.db` wipe. This route resolves a
`control.db` connection via `request.app.state.control_conn_factory`
(a NEW, additive `cortex_ui.service.app.create_app()` seam this task adds --
see that module's own extension note) and the invoking install_id via the
EXISTING `resolve_install_id` facade function (SAME resolution this
module's `orphans` route already uses). `acknowledged=True` is set
SERVER-SIDE, unconditionally, by this route -- never read from the request
body -- because reaching this handler at all already required the full
four-gate destructive/break_glass model to pass (password + step-up +
typed consequence + current-backup acknowledgement); there is no meaningful
SEPARATE client-supplied "acknowledged" signal this route could read that
isn't already subsumed by having passed those four gates.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cortex_ui.facade.reset import (
    FactoryResetRequest,
    ResetOrphansRequest,
    ResetSelfRequest,
    ResetSelfResult,
    ResolveInstallIdRequest,
    UnrecoverableAckRequest,
    WipeStoreRequest,
    WipeStoreResult,
    check_unrecoverable_ack,
    factory_reset,
    resolve_install_id,
    reset_orphans,
    reset_scope_self,
    wipe_store,
)
from cortex_ui.service.api import LazyResolvedResource, map_cortex_exception_to_error_code
from cortex_ui.service.auth import AuthService
from cortex_ui.service.authz import AuthzService, authorize, parse_destructive_confirmation
from cortex_ui.service.errors import CortexUIError, ErrorCode
from cortex_ui.service.singleflight import LANE_MUTATE, offload_blocking  # AMD10-102a1
from cortex_ui.service.store_gate import COPY, check_lock, gate_of, held_index_lock, hold_for  # AMD10-102a1

__all__ = [
    "ResetService",
    "default_reset_resource_factory",
    "reset_routes",
]

_RESET_ORPHANS_PATH = "/api/v1/reset/orphans"
_RESET_SELF_PATH = "/api/v1/reset/self"
_RESET_ALL_PATH = "/api/v1/reset/all"
_RESET_UNRECOVERABLE_PATH = "/api/v1/reset/unrecoverable"
_RESET_FACTORY_PATH = "/api/v1/reset/factory"
_DEFAULT_OLDER_THAN_DAYS = 30
_DEFAULT_BACKUP_RETENTION_COUNT = 3


def default_reset_resource_factory(
    repo_root: "str | Path", config: "dict | None"
) -> "Callable[[], tuple[Path, dict]]":
    """Builds the lazy `(repo, cfg)` closure `ResetService` wraps in a
    `LazyResolvedResource`. `cortex`/`config` are imported INSIDE the
    returned closure, matching every sibling route module's lazy-import
    discipline."""

    def _build() -> "tuple[Path, dict]":
        from cortex import config as _cfgmod

        repo = Path(repo_root)
        cfg = config if config is not None else _cfgmod.load(repo)
        return repo, cfg

    return _build


@dataclass
class ResetService:
    """Per-app configuration `create_app()` stores at `app.state.reset`,
    mirroring `BackupService`'s/`EncryptionService`'s/`RecoveryService`'s own
    `app.state.*` convention."""

    resource: "LazyResolvedResource[tuple[Path, dict]]"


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


def _regenerate_epoch(store: "object") -> None:
    """SEC-GATECOMMIT-9.13.0-P2-005: a fresh restore epoch after a reset scope that leaves the store
    file in place. Best effort (a failure here must not undo the reset); the wipe scopes delete the
    file, and a freshly created store carries its own new epoch from `init_schema`."""
    import secrets

    from cortex.store import Store

    try:
        conn = store.connect()  # type: ignore[attr-defined]
        try:
            with conn:
                Store._set_restore_epoch(conn, secrets.token_hex(16))
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def _recover_backup_live_db(*args, **kwargs):
    """`cortex.recover.backup_live_db`, imported lazily (this module imports `cortex` only inside functions)."""
    from cortex import recover as _recover

    return _recover.backup_live_db(*args, **kwargs)


def _backup_under_hold(db, data_dir, cfg, retention, encryption_key, backup_live_db, *, allow_unreadable=False):
    """Take a new backup and verify its currency while holding the store gate.

    `allow_unreadable` (used only by the `unrecoverable` scope) lets the wipe proceed when the freshness counter
    cannot be read from a store whose install ledger WAS readable (the ledger check runs first, in
    `_require_unshared_store`, and refuses a store whose ledger cannot be read). It does not make a damaged store
    wipeable from the browser; the terminal `brain reset` command does that."""
    from cortex.store import read_content_generation

    if read_content_generation(db, encryption_key) is None:
        if allow_unreadable:
            return backup_live_db(db, data_dir, retention_count=retention, encryption_key=encryption_key)
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail="the store's backup currency could not be verified; nothing was deleted",
        )
    path = backup_live_db(db, data_dir, retention_count=retention, encryption_key=encryption_key)
    if path is None:
        from cortex_ui.service.api.backup import _raise_if_backup_space_short

        _raise_if_backup_space_short(db, data_dir)  # the stable disk-space reason when that is the cause
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail="the backup taken under the reset hold failed; nothing was deleted. Free space and retry.",
        )
    from cortex_ui.service.api.backup import is_backup_current

    # the digest was computed by the call above, a moment ago, under the same hold
    if not is_backup_current(Path(db), Path(data_dir), cfg, verify_digest=False, encryption_key=encryption_key):
        raise CortexUIError(
            ErrorCode.BACKUP_REQUIRED,
            detail="the backup is not current under the reset hold (a write landed); nothing was deleted",
        )
    return path


#: AMD10-141 (ISS-RESETALLLOOPGAPUNION-9.13.0-001, Maki ruling 2026-10-22). The generation each retry of a
#: sharing-violated wipe collects, cheapest first: 1 (the young generations, microseconds regardless of heap
#: size) then 2 (a full collection, whose cost grows with the whole heap and holds the GIL). A third
#: violation is real and is raised.
_RELEASE_COLLECT_GENERATIONS: "tuple[int, ...]" = (1, 2)


def _is_sharing_violation(exc: BaseException) -> bool:
    """A Windows sharing violation on delete: an OSError carrying winerror 5, 32 or 33 (the same set
    `cortex.recover._replace_with_retries` treats as retryable; 5 stays because the file-replace call reports
    access-denied for a target another handle holds). Windows ONLY (SEC-SHARINGVIOLATIONSCOPE-9.13.0-P3-001): on
    POSIX a delete succeeds with open handles and a collection can release nothing, so a plain
    `PermissionError` there is a real refusal and is raised on the first attempt, not retried with collections."""
    return os.name == "nt" and getattr(exc, "winerror", None) in (5, 32, 33)


def _wipe_releasing_handles(db, lock_handle):
    """The wipe, with a BOUNDED, ESCALATING fallback instead of an unconditional full `gc.collect()`.

    Why this replaces the old `gc.collect()` before the wipe: on CPython 3.12 every `sqlite3.Connection` that
    is not explicitly closed sits in a reference cycle (its statement cache is an `lru_cache` wrapping the
    connection) and holds the database file open on Windows until the cyclic collector runs (measured
    2026-10-22: a plain connection, `del`'d, still blocks `os.rename` with WinError 32). A `Store` holds no
    connection of its own. Since `ISS-STORECONNCLOSE-9.13.0-001` every connection `Store.connect()` hands out
    closes at the end of its `with` block (a connection subclass whose `__exit__` closes), so a Store workload
    leaves nothing for this fallback to collect (SEC-RESETGCFALLBACK-9.13.0-P2-001:
    `tests/cortex_ui/test_store_workload_no_collection.py` pins zero collections on the first attempt). The
    fallback remains the bounded last resort for a FOREIGN leak (a connection opened outside a `with`, a
    third-party handle), and its stall is unchanged for those. A full collection costs time
    proportional to the whole heap and runs on the GIL, so calling it on every reset stalled the event loop
    (measured 0.449 s at ~960k tracked objects). The common case (no handle held) now costs nothing: try the
    wipe first, and collect only when the delete is actually refused, young generations before a full one,
    at most `len(_RELEASE_COLLECT_GENERATIONS)` times. The lock token is re-read before EVERY attempt
    (Megumi finding 2), so a retry never deletes under a lock that changed hands meanwhile."""
    import gc

    attempt = 0
    while True:
        check_lock(lock_handle)  # Megumi finding 2: the lock token is re-read right before the delete
        try:
            return wipe_store(WipeStoreRequest(db=db))
        except OSError as exc:
            if not _is_sharing_violation(exc) or attempt >= len(_RELEASE_COLLECT_GENERATIONS):
                raise
            gc.collect(_RELEASE_COLLECT_GENERATIONS[attempt])
            attempt += 1


def _require_unshared_store(repo, db, cfg, encryption_key):
    """Refuse a browser full wipe unless the ledger shows this installation as the store's only owner.

    Two different refusals, each naming the terminal `brain reset` command to the owner (a stable sub-reason,
    never a path or a number): a ledger that cannot be read at all is `cortex_degraded`
    (`reset_needs_terminal_unreadable`); a ledger that lists another install, no install, or a shared
    (`install_group`) store is `operation_conflict` (`reset_needs_terminal_shared`). The file is not touched."""
    from cortex import paths
    from cortex.store import Store

    if paths.index_scope(repo, cfg):
        raise CortexUIError(
            ErrorCode.OPERATION_CONFLICT,
            detail="browser reset cannot wipe a shared Cortex store",
            reason="reset_needs_terminal_shared",
        )
    expected = resolve_install_id(ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)).install_id
    try:
        if not Path(db).is_file():
            raise FileNotFoundError(db)
        # Read the existing ledger without calling init_schema(), which can stamp
        # an install and would turn unknown ownership into apparent ownership.
        with Store(db, vector_backend="stub", encryption_key=encryption_key).connect() as conn:
            owners = [row[0] for row in conn.execute("SELECT install_id FROM cortex_installs LIMIT 2")]
    except Exception:
        raise CortexUIError(
            ErrorCode.CORTEX_DEGRADED,
            detail="the store's install ledger could not be read; nothing was deleted",
            reason="reset_needs_terminal_unreadable",
        ) from None
    if owners != [expected]:
        raise CortexUIError(
            ErrorCode.OPERATION_CONFLICT,
            detail="browser reset can wipe only a store registered solely to this installation",
            reason="reset_needs_terminal_shared",
        )


def _wipe_under_hold(request, db, data_dir, cfg, retention, encryption_key, *, repo, label, backup_live_db,
                     allow_unreadable=False):
    """Verify scope and backup under COPY, upgrade to REPLACE, then wipe."""
    gate = gate_of(request)
    with hold_for(request, COPY, label) as token, held_index_lock(data_dir, "reset") as lock_handle:
        if not db.exists():
            return WipeStoreResult(wiped=False)
        _require_unshared_store(repo, db, cfg, encryption_key)
        _backup_under_hold(
            db, data_dir, cfg, retention, encryption_key, backup_live_db,
            allow_unreadable=allow_unreadable,
        )
        if gate is not None and token is not None:
            gate.upgrade_to_replace(token)
        # Drop every store-bearing resource, then wipe (collecting only if the delete is refused).
        invalidate = getattr(request.app.state, "invalidate_store_state", None)
        if invalidate is not None:
            invalidate()
        return _wipe_releasing_handles(db, lock_handle)


def _parse_orphans_body(body: dict) -> "tuple[int, bool]":
    older_than_days = body.get("older_than_days", _DEFAULT_OLDER_THAN_DAYS)
    if not isinstance(older_than_days, int) or isinstance(older_than_days, bool) or older_than_days < 0:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED, detail="older_than_days must be a non-negative integer"
        )
    hard_delete = body.get("hard_delete", False)
    if not isinstance(hard_delete, bool):
        raise CortexUIError(ErrorCode.VALIDATION_FAILED, detail="hard_delete must be a bool")
    return older_than_days, hard_delete


async def _reset_orphans(request: Request) -> JSONResponse:
    """`POST /api/v1/reset/orphans` (`destructive`-class). Body carries the
    three `DestructiveConfirmModal`-sourced gate fields PLUS the
    operation-specific `older_than_days`/`hard_delete` fields -- `authz.
    parse_destructive_confirmation()` reads only its own three keys and
    silently ignores the other two. `execute` is NEVER read from the body --
    see module docstring's own section on why."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ResetService = request.app.state.reset
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    # Full four-gate model (destructive-class, governing Sec6.3), including
    # the shared REAL backup_status_checker (cortex_ui/service/api/backup.py).
    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=reset_orphans,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)
    older_than_days, hard_delete = _parse_orphans_body(body)

    try:
        repo, cfg = service.resource.resolve()
        current_install_id = resolve_install_id(
            ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
        ).install_id
        from cortex import paths as _paths

        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        data_root = data_dir.parent

        def _work():
            # AMD10-102a1: ran inline on the loop before. Now a mutate-lane worker (permit first), then the
            # gate COPY, then index.lock. The orphan sweep touches PEER install directories, not this
            # brain.db, but it holds COPY like every other reset so it cannot overlap a backup or restore.
            with hold_for(request, COPY, "reset-orphans"), held_index_lock(data_dir, "reset") as lock_handle:
                # Megumi finding 6: the backup is taken (and checked) under the hold like every other scope.
                from cortex_ui.service.api.backup import _resolve_encryption_key_for_freshness

                try:
                    orphan_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
                except Exception:  # noqa: BLE001
                    orphan_key = None
                live_db = _paths.db_path(repo, cfg, allow_unsafe=False)
                # This scope never touches the live store, so an install without one has nothing to back up.
                if live_db.exists():
                    _backup_under_hold(
                        live_db, data_dir, cfg,
                        int(cfg.get("backup_retention_count", _DEFAULT_BACKUP_RETENTION_COUNT)),
                        orphan_key, _recover_backup_live_db,
                    )
                check_lock(lock_handle)
                return reset_orphans(
                    ResetOrphansRequest(
                        data_root=data_root,
                        current_install_id=current_install_id,
                        execute=True,
                        older_than_days=older_than_days,
                        hard_delete=hard_delete,
                        protected_dirs=(data_dir,),
                    )
                ).result

        result = await offload_blocking(
            request, LANE_MUTATE, "reset-orphans", _work, what="reset orphans", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse(
        {
            "orphans": [_json_safe_orphan_entry(entry) for entry in result.orphans],
            "non_orphans": [_json_safe_orphan_entry(entry) for entry in result.non_orphans],
            "total_reclaimable": result.total_reclaimable,
            "dry_run": result.dry_run,
            "hard_delete": result.hard_delete,
            "action_count": result.action_count,
            "skipped": result.skipped,
            "errors": result.errors,
        }
    )


def _json_safe_orphan_entry(entry: dict) -> dict:
    """`classify_orphans()`'s own dict shape carries a `path: Path` field
    (never JSON-serializable) -- this drops it rather than stringifying it,
    a disclosed judgment call: the full absolute filesystem path of an
    OTHER install's data directory is local-diagnostic detail with no
    legitimate use in a browser response body (matching `errors.py`'s own
    "never shown to the browser verbatim" principle for local-diagnostic
    detail generally, applied here to a success body rather than an error
    one). `name`/`is_orphan`/`reason`/`size_bytes` are the fields the
    "Reset safely" workflow's own Effects/Result stages need to summarize
    what would be/was affected."""
    return {
        "name": entry.get("name"),
        "is_orphan": entry.get("is_orphan"),
        "reason": entry.get("reason"),
        "size_bytes": entry.get("size_bytes"),
    }


# ===========================================================================
# TASKS T3.17-T3.20 EXTENSION -- self/all/unrecoverable/factory routes. See
# module docstring's own TASKS T3.17-T3.20 EXTENSION section for the full
# per-scope rationale.
# ===========================================================================


async def _reset_self(request: Request) -> JSONResponse:
    """`POST /api/v1/reset/self` (`destructive`-class). Body carries only the
    three `DestructiveConfirmModal`-sourced gate fields -- this operation
    takes no further caller-supplied payload (the invoking install_id is
    resolved server-side, never client-suppliable)."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ResetService = request.app.state.reset
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=reset_scope_self,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)

    try:
        repo, cfg = service.resource.resolve()
        install_id = resolve_install_id(
            ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
        ).install_id

        from cortex import paths as _paths
        from cortex.store import Store

        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        # SEC-CORTEXRESETENC-9.13.0-P2-001 (AMD10-36): resolve the SQLCipher
        # encryption key exactly like cortex_ui.service.api.forget._build_store()
        # does (mirrored, not merely similar) -- the same `SEC-CORTEX-ENC-007`
        # key-resolution block every other Cortex-touching route uses. Fail-
        # CLOSED, not fail-soft: this Store() construction is this route's
        # PRIMARY operation (unlike the belt-and-suspenders backup_live_db()
        # calls in _reset_all/_reset_unrecoverable below), so a key-resolution
        # failure (CortexKeyUnavailableError) is deliberately left to
        # propagate to the existing `except Exception as exc: raise
        # CortexUIError(map_cortex_exception_to_error_code(exc))` below,
        # resolving to ErrorCode.CORTEX_LOCKED with no new mapping needed.
        # Before this fix: on an encrypted install, connect() silently fell
        # through to plain sqlite3.connect() against a SQLCipher-encrypted
        # brain.db (raising an unclassified sqlite3.DatabaseError -> 500); on
        # a FRESH encrypted install, Store() would silently CREATE a
        # plaintext db, masking the declared encryption.enabled: true.
        encryption_key: "bytes | None" = None
        if cfg.get("encryption", {}).get("enabled"):
            from cortex import crypto as _crypto

            data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
            encryption_key = _crypto.resolve_key(data_dir, allow_prompt=False)
        # vector_backend="stub" UNCONDITIONALLY -- see module docstring's own
        # `self` scope section for why this route never loads the real
        # sqlite-vec extension.
        data_dir_for_lock = _paths.data_dir(repo, cfg, allow_unsafe=False)

        def _work():
            # AMD10-102a1: ran inline on the loop before. Now a mutate-lane worker: permit, gate COPY
            # (excludes writers and a rebuild job for the whole sequence), index.lock. The restore epoch is
            # regenerated afterwards (SEC-GATECOMMIT-9.13.0-P2-005: every reset scope), so a backup made
            # before this reset can never read as current, even at an equal generation.
            with hold_for(request, COPY, "reset-self"), held_index_lock(data_dir_for_lock, "reset") as lock_handle:
                if not db.exists():
                    return ResetSelfResult(report={"deleted_refs": 0, "deleted_sources": 0})
                _backup_under_hold(
                    db, data_dir_for_lock, cfg,
                    int(cfg.get("backup_retention_count", _DEFAULT_BACKUP_RETENTION_COUNT)),
                    encryption_key, _recover_backup_live_db,
                )
                check_lock(lock_handle)
                store = Store(
                    db,
                    dim=int(cfg.get("dim", 384)),
                    vector_backend="stub",
                    install_id=install_id,
                    encryption_key=encryption_key,
                )
                store.init_schema()
                outcome = reset_scope_self(ResetSelfRequest(store=store, install_id=install_id))
                _regenerate_epoch(store)
                return outcome

        result = await offload_blocking(
            request, LANE_MUTATE, "reset-self", _work, what="reset self", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"report": result.report})


async def _reset_all(request: Request) -> JSONResponse:
    """`POST /api/v1/reset/all` (`break_glass`-class). Body carries only the
    three `DestructiveConfirmModal`-sourced gate fields. Reuses the EXISTING
    `wipe_store` facade primitive -- see module docstring's own `all` scope
    section."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ResetService = request.app.state.reset
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=wipe_store,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)

    try:
        repo, cfg = service.resource.resolve()
        from cortex import paths as _paths
        from cortex import recover as _recover

        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        retention = int(cfg.get("backup_retention_count", _DEFAULT_BACKUP_RETENTION_COUNT))
        # SEC-CORTEXRESETENC-9.13.0-P2-001 amend (A18-3 review, 2026-09-15):
        # resolve the encryption key so backup_live_db()'s manifest can stamp
        # a real content_generation value on an encrypted install -- mirrors
        # cortex_ui.service.api.backup._create_backup's own established
        # fail-soft resolution (belt-and-suspenders backup, on top of Gate
        # 4's own REAL backup_status_checker requirement -- a key-resolution
        # failure here must never block the wipe; only the manifest's
        # content_generation degrades to "" (unknown), the safe, already-
        # confirmed-safe direction per the A18-3 review).
        from cortex_ui.service.api.backup import _resolve_encryption_key_for_freshness

        try:
            encryption_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
        except Exception:
            encryption_key = None

        def _work():
            return _wipe_under_hold(
                request, db, data_dir, cfg, retention, encryption_key, repo=repo,
                label="reset-all", backup_live_db=_recover.backup_live_db
            )

        result = await offload_blocking(
            request, LANE_MUTATE, "reset-all", _work, what="reset all", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"wiped": result.wiped})


def _parse_unrecoverable_body(body: dict) -> bool:
    acknowledged = body.get("acknowledge_permanent_memory_loss")
    if not isinstance(acknowledged, bool):
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="acknowledge_permanent_memory_loss (bool) is required for the unrecoverable scope",
        )
    return acknowledged


async def _reset_unrecoverable(request: Request) -> JSONResponse:
    """`POST /api/v1/reset/unrecoverable` (`break_glass`-class). Body carries
    the three `DestructiveConfirmModal`-sourced gate fields PLUS the
    operation-specific `acknowledge_permanent_memory_loss` field -- see
    module docstring's own `unrecoverable` scope section."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ResetService = request.app.state.reset
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=wipe_store,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)
    acknowledged = _parse_unrecoverable_body(body)

    # cortex.recover.unrecoverable_reset_requires_ack(acknowledged) returns
    # True when the ack was REQUIRED and NOT given -- ok=True here means
    # "refuse", matching brain.py::_reset's own identical CLI-side check.
    if check_unrecoverable_ack(UnrecoverableAckRequest(acknowledged=acknowledged)).ok:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="acknowledge_permanent_memory_loss must be true for the unrecoverable scope",
        )

    try:
        repo, cfg = service.resource.resolve()
        from cortex import paths as _paths
        from cortex import recover as _recover

        db = _paths.db_path(repo, cfg, allow_unsafe=False)
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=False)
        retention = int(cfg.get("backup_retention_count", _DEFAULT_BACKUP_RETENTION_COUNT))
        # SEC-CORTEXRESETENC-9.13.0-P2-001 amend (A18-3 review, 2026-09-15) --
        # see _reset_all's own identical block above for the full rationale.
        from cortex_ui.service.api.backup import _resolve_encryption_key_for_freshness

        try:
            encryption_key = _resolve_encryption_key_for_freshness(data_dir, cfg)
        except Exception:
            encryption_key = None

        def _work():
            return _wipe_under_hold(
                request, db, data_dir, cfg, retention, encryption_key,
                repo=repo,
                label="reset-unrecoverable", backup_live_db=_recover.backup_live_db, allow_unreadable=True,
            )

        result = await offload_blocking(
            request, LANE_MUTATE, "reset-unrecoverable", _work, what="reset unrecoverable", mutate=True
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None

    return JSONResponse({"wiped": result.wiped, "unrecoverable_acknowledged": True})


async def _reset_factory(request: Request) -> JSONResponse:
    """`POST /api/v1/reset/factory` (`break_glass`-class). Body carries only
    the three `DestructiveConfirmModal`-sourced gate fields -- see module
    docstring's own `factory` scope section for why `acknowledged` is set
    server-side rather than read from the body."""
    auth: AuthService = request.app.state.auth
    authz: AuthzService = request.app.state.authz
    service: ResetService = request.app.state.reset
    backup_status_checker: "Callable[[], bool]" = request.app.state.backup_status_checker

    await authorize(
        request,
        auth=auth,
        authz=authz,
        facade_fn=factory_reset,
        backup_status_checker=backup_status_checker,
    )

    body = await _read_json_body(request)
    parse_destructive_confirmation(body)

    control_conn_factory: "Callable[[], object]" = request.app.state.control_conn_factory
    conn = None
    try:
        repo, cfg = service.resource.resolve()
        install_id = resolve_install_id(
            ResolveInstallIdRequest(repo=repo, cfg=cfg, allow_unsafe=False)
        ).install_id
        conn = control_conn_factory()
        result = factory_reset(
            FactoryResetRequest(conn=conn, install_id=install_id, acknowledged=True)
        )
    except CortexUIError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped, never left raw
        raise CortexUIError(map_cortex_exception_to_error_code(exc)) from None
    finally:
        if conn is not None:
            conn.close()

    return JSONResponse({"report": result.report})


def reset_routes() -> "list[Route]":
    """The reset routes this module contributes to `create_app()`, matching
    every sibling `*_routes() -> list[Route]` convention."""
    return [
        Route(_RESET_ORPHANS_PATH, _reset_orphans, methods=["POST"]),
        Route(_RESET_SELF_PATH, _reset_self, methods=["POST"]),
        Route(_RESET_ALL_PATH, _reset_all, methods=["POST"]),
        Route(_RESET_UNRECOVERABLE_PATH, _reset_unrecoverable, methods=["POST"]),
        Route(_RESET_FACTORY_PATH, _reset_factory, methods=["POST"]),
    ]
