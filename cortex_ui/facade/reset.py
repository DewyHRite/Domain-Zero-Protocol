"""Facade: Reset domain (governing Sec10 row: self, all, orphan handling,
dry run, quarantine, hard delete, unrecoverable reset, and separate factory
reset).

Classification (function-level, documented judgment):
- confirmation/ack/scope/install-id resolution: `read` (pure gate checks
  and resolution -- no mutation; the checks raise/return, they don't act).
- preserving pre-reset snapshot: `mutate` (writes an escrow export).
- self-scope reset (this install's own namespaced rows only): `destructive`
  -- deletion with significant recovery cost, one tier below the full wipe
  (peer installs' data is untouched, matching `Store.reset_scope_self`'s
  own "SAFE reset path" framing, but the invoking install's own content is
  gone).
- orphan reset (quarantine or hard delete, dry-run served by its
  `execute=False` flag): `destructive`.
- store wipe (the scope=all/unrecoverable primitive): `break_glass` --
  Sec6.3 places purge/factory-reset-equivalent authority there, and this
  is the unrecoverable-content-loss primitive the CLI ack-gates.
- factory reset (control-store identity/consent/preferences wipe, Sec6.4):
  `break_glass` -- Sec6.3 names "factory-reset... authority" verbatim.

TASKS T3.17-T3.20 EXTENSION (v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 91: "Vault: Encryption;
Recovery; Backup; Reset ... Reset scope selector self/all/orphan/quarantine/
hard-delete/unrecoverable/factory ... factory reset = cross-table control.db
destructive op with own transaction discipline + break_glass SIEM event via
record_event() only, D11"): adds two REAL functions this facade module
previously lacked --

`reset_scope_self` (NEW, `destructive`): `Store.reset_scope_self()` had no
facade wrapper at all before this task (only the orphan/all/unrecoverable
primitives did) -- the browser Vault's reset scope selector needs all
listed scopes to actually resolve to a real backend call, not just the
subset "Reset safely" (T3.9) wired. Caller-constructed `Store` (DI, matching
`recovery.py::HighWaterRequest.conn`'s own "caller opens/owns the resource"
precedent) -- this facade module never constructs a `Store` itself.

`factory_reset` (REPLACES the prior typed stub, `break_glass`): a
cross-table `control.db` wipe of the mutable customization/telemetry-
adjacent tables (`mirror_outbox`, `theme_installations`,
`disclosure_receipts`, `effective_preferences`, `profile_revisions`),
run inside ONE `BEGIN IMMEDIATE`/`COMMIT` transaction so a failure partway
through leaves NOTHING deleted (mandated "factory-reset transaction test").
DELIBERATELY, DISCLOSED SCOPE NARROWING from governing Sec6.4's fuller
description ("can remove identity, preferences, consent receipts, and
Cortex data ... an explicit full-scope phrase, and a dry-run manifest"):
this implementation does NOT touch `owner_identity` (wiping the only
credential row would brick the owner's own login -- a separate, even more
severe operation with its own re-enrollment flow, not folded in here under
schedule pressure) or `schema_meta` (the DB's own version/identity
bookkeeping, never a "customization" row), does NOT touch `brain.db`/Cortex
content (that is the EXISTING `scope=all`/`wipe_store` break_glass
primitive above -- a factory reset the owner triggers from the Reset scope
selector is understood as "clear my customizations back to defaults", not a
silent second full-content wipe bundled invisibly into a different button),
and does NOT implement the "explicit full-scope phrase" or "dry-run
manifest" sub-flows (no dry-run-manifest UI/backend exists anywhere in this
codebase yet for ANY destructive operation -- inventing one here, for this
one operation only, would be new infrastructure out of this task's own
scope; the existing `DestructiveConfirmModal` typed-phrase gate already
provides an equivalent client-side "type an exact phrase" checkpoint,
matching how NONE of the four T3.6-T3.9 destructive routes independently
re-verify their own typed phrase server-side either). Flagged here
explicitly for Megumi/USER review, not silently substituted.

D11 (governing decision) SIEM emission: the ONE break_glass audit event this
function emits goes through `cortex.control.audit.record_event()` and
NOTHING else -- this module never references the SIEM ledger table by
name (see `tests/cortex_ui/test_api_reset.py::TestD11NoDirectSiemEventsWrite`
for the exact string this module's own source must never contain).
`record_event()` is called INSIDE the SAME transaction as the table
deletes (it self-detects `conn.in_transaction` and skips its own
BEGIN/COMMIT when already inside one -- see that function's own "NESTED-
TRANSACTION SUPPORT" docstring section, the SAME mechanism
`cortex.control.siem_purge.py` already relies on for its own "delete rows +
record a purge-fact event as ONE atomic unit" requirement) -- so a
mid-transaction failure rolls back the deletes AND the audit event together,
never one without the other.

TYPE/SOURCE_COMPONENT CHOICE (disclosed, deliberately does NOT extend either
closed catalogue in `cortex.control.audit`): reuses the EXISTING
`type="crypto.recovery_operation"` / `source_component="cortex_recovery"`
pair rather than adding a new `TYPE_CATALOGUE`/`SOURCE_COMPONENTS` entry.
Factory reset is a Reset-domain operation, and governing Sec10 groups
Backup/Recovery/Reset as one destructive-operations cluster -- "a
recovery-domain operation of consequence" is an honest, if imperfect,
semantic fit. Extending either catalogue would ALSO require updating
`scripts/siem_emit.py`'s own independently-declared, parity-tested copy
(`tests/brain/test_siem_purge.py::test_...`/`test_siem_emit.py::
test_..._catalogue_parity` assert `siem_emit.TYPE_CATALOGUE ==
audit.TYPE_CATALOGUE` exactly) -- two files outside this task's own
file-ownership boundary (`cortex_ui/facade/reset.py`,
`cortex_ui/service/api/reset.py`, `cortex_ui/service/app.py` only). Reusing
an existing, already-parity-safe pair keeps this task's footprint minimal;
flagged here for Megumi/a future task to reconsider if a more precise
`system.factory_reset` type is ever warranted.

Wired directly to the UI-01g-extracted `cortex.recover` functions,
`cortex.orphans.reset_orphans`, `cortex.store.Store`, and
`cortex.control.audit.record_event`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from cortex import orphans as _orphans
from cortex import recover as _recover

from cortex_ui.service.errors import CortexUIError, ErrorCode

from . import capability


@dataclass(frozen=True)
class ResetConfirmationRequest:
    yes: bool


@dataclass(frozen=True)
class GateResult:
    ok: bool


@capability("read")
def check_reset_confirmation(request: ResetConfirmationRequest) -> GateResult:
    """Top-level reset confirmation gate (raises ValueError when not
    confirmed, matching the CLI) -- cortex.recover.reset_requires_yes."""
    _recover.reset_requires_yes(request.yes)
    return GateResult(ok=True)


@dataclass(frozen=True)
class UnrecoverableAckRequest:
    acknowledged: bool


@capability("read")
def check_unrecoverable_ack(request: UnrecoverableAckRequest) -> GateResult:
    """Unrecoverable-reset acknowledgement gate --
    cortex.recover.unrecoverable_reset_requires_ack."""
    return GateResult(
        ok=_recover.unrecoverable_reset_requires_ack(request.acknowledged)
    )


@dataclass(frozen=True)
class ResolveScopeRequest:
    scope: str
    shared_ok: bool


@dataclass(frozen=True)
class ResolveScopeResult:
    effective_scope: str
    effective_shared_ok: bool


@capability("read")
def resolve_scope(request: ResolveScopeRequest) -> ResolveScopeResult:
    """Scope/shared-ok resolution -- cortex.recover.resolve_reset_scope."""
    scope, shared_ok = _recover.resolve_reset_scope(
        request.scope, request.shared_ok
    )
    return ResolveScopeResult(effective_scope=scope, effective_shared_ok=shared_ok)


@dataclass(frozen=True)
class ResolveInstallIdRequest:
    repo: Path
    cfg: dict
    allow_unsafe: bool = False


@dataclass(frozen=True)
class ResolveInstallIdResult:
    install_id: str


@capability("read")
def resolve_install_id(request: ResolveInstallIdRequest) -> ResolveInstallIdResult:
    """SEC-ACCESS-008-FOLLOWUP-3-validated install-id resolution --
    cortex.recover.resolve_invoking_install_id."""
    return ResolveInstallIdResult(
        install_id=_recover.resolve_invoking_install_id(
            request.repo, request.cfg, allow_unsafe=request.allow_unsafe
        )
    )


@dataclass(frozen=True)
class PreservingSnapshotRequest:
    escrow_passphrase_fn: Callable
    do_memory_export_fn: Callable


@dataclass(frozen=True)
class PreservingSnapshotResult:
    report: dict


@capability("mutate")
def preserving_snapshot(request: PreservingSnapshotRequest) -> PreservingSnapshotResult:
    """R1-004 preserving-reset escrow snapshot (never raises) --
    cortex.recover.perform_preserving_snapshot. The two callables are
    caller-injected infrastructure, per the UI-01e/f/g dependency-direction
    precedent."""
    return PreservingSnapshotResult(
        report=_recover.perform_preserving_snapshot(
            escrow_passphrase_fn=request.escrow_passphrase_fn,
            do_memory_export_fn=request.do_memory_export_fn,
        )
    )


@dataclass(frozen=True)
class ResetSelfRequest:
    """`store` is caller-constructed and caller-owned (DI, matching
    `recovery.py::HighWaterRequest.conn`'s own precedent) -- this facade
    module never constructs a `Store` itself."""

    store: Any  # cortex.store.Store
    install_id: str


@dataclass(frozen=True)
class ResetSelfResult:
    report: dict  # {"deleted_refs": int, "deleted_sources": int}


@capability("destructive")
def reset_scope_self(request: ResetSelfRequest) -> ResetSelfResult:
    """Delete ONLY the invoking install's own namespaced rows -- the SAFE
    reset path for a shared brain -- `cortex.store.Store.reset_scope_self`.
    Peer installs' data is left completely intact; this is still
    `destructive` (not `mutate`) because the invoking install's OWN content
    is gone with significant recovery cost."""
    return ResetSelfResult(report=request.store.reset_scope_self(request.install_id))


@dataclass(frozen=True)
class ResetOrphansRequest:
    data_root: Path
    current_install_id: str
    execute: bool  # False = dry run (observation), True = act
    older_than_days: int = 30
    hard_delete: bool = False  # False = quarantine, True = hard delete
    #: The ACTIVE data directory(ies) by real path. Never a candidate, whatever the folder is named
    #: (a data-dir override or DZP_CORTEX_INSTALL_ID can make it differ from `current_install_id`).
    protected_dirs: "tuple[Path, ...]" = ()


@dataclass(frozen=True)
class ResetOrphansFacadeResult:
    result: Any  # cortex.orphans.ResetOrphansResult


@capability("destructive")
def reset_orphans(request: ResetOrphansRequest) -> ResetOrphansFacadeResult:
    """Orphan-install quarantine/hard-delete (dry-run via execute=False) --
    cortex.orphans.reset_orphans."""
    return ResetOrphansFacadeResult(
        result=_orphans.reset_orphans(
            request.data_root,
            request.current_install_id,
            execute=request.execute,
            older_than_days=request.older_than_days,
            hard_delete=request.hard_delete,
            protected_dirs=request.protected_dirs,
        )
    )


@dataclass(frozen=True)
class WipeStoreRequest:
    db: Path


@dataclass(frozen=True)
class WipeStoreResult:
    wiped: bool


@capability("break_glass")
def wipe_store(request: WipeStoreRequest) -> WipeStoreResult:
    """The scope=all wipe's actual destructive action --
    cortex.recover.wipe_db_file. Break-glass: unrecoverable content loss;
    the CLI ack-gates this and the Phase-3 authorization layer attaches
    the four break-glass gates here."""
    return WipeStoreResult(wiped=_recover.wipe_db_file(request.db))


#: The exact, fixed table set a factory reset deletes-from -- see this
#: module's own header TASKS T3.17-T3.20 EXTENSION section for the full
#: disclosed narrowing rationale (never `owner_identity`, never
#: `schema_meta`, never any `siem_*`/`notification_*` table). Deliberately a
#: module-level constant, not inlined, so a future reviewer can see the
#: complete target set at a glance without reading the loop body.
FACTORY_RESET_TABLES: "tuple[str, ...]" = (
    "mirror_outbox",
    "theme_installations",
    "disclosure_receipts",
    "effective_preferences",
    "profile_revisions",
)


@dataclass(frozen=True)
class FactoryResetRequest:
    """`conn` is a caller-constructed, caller-owned `sqlite3.Connection` to
    `control.db` (e.g. `cortex.control.store.connect(...)`) -- DI, matching
    `ResetSelfRequest.store`'s own precedent. This facade module never opens
    `control.db` itself."""

    conn: Any  # sqlite3.Connection to control.db
    install_id: str
    acknowledged: bool = False


@dataclass(frozen=True)
class FactoryResetResult:
    report: dict  # {"deleted": {table: count, ...}, "event_id": str}


@capability("break_glass")
def factory_reset(request: FactoryResetRequest) -> FactoryResetResult:
    """Cross-table `control.db` wipe (governing Sec6.4), own transaction
    discipline: every table in `FACTORY_RESET_TABLES` is deleted-from, and
    ONE `crypto.recovery_operation` break_glass SIEM event is recorded (via
    `cortex.control.audit.record_event()` ONLY -- D11), all inside a SINGLE
    `BEGIN IMMEDIATE`/`COMMIT` -- a failure at any point rolls back every
    delete AND the audit event together, so the operation is genuinely
    all-or-nothing across every table it touches. See this module's own
    header TASKS T3.17-T3.20 EXTENSION section for the full disclosed scope
    narrowing (never `owner_identity`/`schema_meta`, never `brain.db`) and
    TYPE/SOURCE_COMPONENT CHOICE rationale.

    Raises `CortexUIError(ErrorCode.VALIDATION_FAILED)` if `acknowledged` is
    not `True` -- mirrors this module's own `check_unrecoverable_ack`/
    `check_reset_confirmation` gate-function precedent of failing loudly on
    an unacknowledged destructive request rather than silently no-op'ing.

    TAXONOMY FIX (wave P3-G-prime, 2026-08-19, `tests/cortex_ui/
    test_error_taxonomy.py`'s Sec11.2/UI-04 "no untyped exception past the
    facade boundary" contract): this raised a bare `ValueError` before this
    fix -- a pre-existing gap, committed 2026-08-18 (`2a4ffc8`) alongside
    this function's own introduction, predating wave P3-G-prime entirely
    (confirmed via `git log -p`) rather than something this wave
    introduced. Unlike `_validate_notification_preference_value()`'s
    `ProfileValidationError` (a real, reused, already-route-mapped domain
    exception that JOINED the taxonomy's documented set -- see that
    module's own docstring), a bare built-in `ValueError` here was never a
    reused, purpose-built domain type shared by any sibling caller -- it
    was this call site's own one-off invention, exactly the "ad hoc" class
    the taxonomy contract exists to close off. Extending
    `_ALLOWED_RAISE_CALLEES` to admit bare `ValueError` globally would have
    been a materially different, far weaker change (permitting ANY facade
    to raise ANY `ValueError` and pass the check) with no comparable
    justification, so the correct fix here is the opposite of
    `notifications.py`'s: WRAP at this facade boundary, using
    `CortexUIError` exactly as its own module docstring in `cortex_ui/
    service/errors.py` says it is meant for ("so facade functions can
    raise/return these typed errors from Phase 1 onward"). In production
    this call site is presently unreachable via HTTP -- `cortex_ui/service/
    api/reset.py`'s `POST /api/v1/reset/factory` handler always constructs
    `FactoryResetRequest(..., acknowledged=True)` (acknowledgement is
    enforced earlier, by the four-gate `authorize()`/
    `parse_destructive_confirmation()` chain) -- so this is a defensive
    guard for direct facade callers (tests, or a future caller) rather than
    a live route-level fix; before this change, a bare `ValueError` reaching
    that route's generic `except Exception as exc: raise CortexUIError(
    map_cortex_exception_to_error_code(exc))` fallback would ALSO have
    silently mapped to `ErrorCode.INTERNAL_FAILURE` (no bare-`ValueError`
    branch exists in that mapping) rather than the semantically-correct
    `VALIDATION_FAILED` -- fixed as a side effect of raising the correct
    type directly at the source, not fixed by editing the route's own
    mapping function. See `tests/cortex_ui/test_api_reset_scopes.py::
    TestFactoryResetTransactionDiscipline::
    test_unacknowledged_request_raises_before_any_transaction` for the
    updated regression test.
    """
    if not request.acknowledged:
        raise CortexUIError(
            ErrorCode.VALIDATION_FAILED,
            detail="factory reset requires explicit acknowledgement",
        )

    from cortex.control import audit as _audit

    conn = request.conn
    deleted: "dict[str, int]" = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table in FACTORY_RESET_TABLES:
            # FACTORY_RESET_TABLES is a fixed, module-level, never
            # caller-influenced tuple of literal table names (never
            # string-built from request input) -- safe to interpolate.
            cursor = conn.execute(f"DELETE FROM {table}")  # noqa: S608
            deleted[table] = int(cursor.rowcount) if cursor.rowcount and cursor.rowcount > 0 else 0

        event = _audit.record_event(
            conn,
            event_class="crypto",
            type="crypto.recovery_operation",
            severity="critical",
            source_component="cortex_recovery",
            install_id=request.install_id,
            outcome="allowed",
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise

    return FactoryResetResult(report={"deleted": deleted, "event_id": event["event_id"]})
