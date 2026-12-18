"""Facade: Storage domain (governing Sec10 row: budgets, eviction
preview/result, compact).

`compact` durably reorganizes storage (ordinarily reversible -- `mutate`);
wired to the UI-01c-extracted `cortex.store.build_compact_result`, whose own
`dry_run` flag serves the preview case through the same domain function.

`get_budgets`/`preview_eviction` WIRED (tasks T3.11-T3.14, v9.13.0 dzp-train
train_20260817T210601Z_cortex-ui-full-ship, plan row 91: "Storage & budgets
(budgets via `effective_preferences` keys, no new table) ... wire the 2
unwired storage reads or disclose"):

WIRING DETERMINATION (disclosed): the plan row's parenthetical asks for
budgets to be sourced "via `effective_preferences` keys". This module does
NOT add a new key to `cortex/control/profile.py::PREFERENCE_ALLOWLIST` for
that -- that shared allowlist dict is the concurrently-dispatched T3.21
(Appearance/Identity)'s own scoped surface this same wave (it is the task
literally wiring `cortex_ui/facade/profile.py::update_preference`, the ONLY
consumer of that allowlist anywhere in this codebase today), and no
mutate/set-budget capability exists anywhere in THIS facade module for an
owner-level override to even apply to (only the two `read`-class stubs named
above were ever unwired here -- no `set_budgets` sibling is named by this
plan row or exists in `vaultCategories.ts`'s own "budgets / eviction /
compaction" detail string). Adding an allowlist key nothing in this wave's
scope ever writes would be inventing unused persistence surface, contrary to
this package's own "typed stub... no backend logic is invented" discipline
(see `cortex_ui/facade/__init__.py`'s module docstring), and risks a live
collision with T3.21's own concurrent edits to that shared file.

Instead, `get_budgets` is wired to the REAL, currently EFFECTIVE budget
configuration -- the EXACT `cfg` dict `cortex.ingest._run_post_index_
eviction` already treats as the single source of truth for
`storage_budget_mb`/`lru_eviction_enabled`/`compaction_threshold_mb`/
`compaction_budget_fraction`/`group_storage_budget_mb` (verified directly by
reading that function and `cortex.config.DEFAULT_CONFIG`), plus the real
live DB size via `cortex.store.Store._db_size_mb()`. `preview_eviction`
wires to `cortex.store.Store._evict_to_budget(conn, target_mb=...,
dry_run=True)`, mirroring `_run_post_index_eviction`'s own real production
call shape exactly (same `store.connect()` acquisition, same `target_mb`
derivation from `cfg["storage_budget_mb"]`) -- this module additionally
closes the connection after use (`_run_post_index_eviction`'s own one-shot
CLI-process caller never needed to; a long-running ASGI service does). Both
remain `read`-class (observation only, matching this module's pre-existing
docstring) -- `dry_run` is hard-coded `True`, never client/cfg-controlled,
so `preview_eviction` can never durably mutate anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cortex import config as _config
from cortex import store as _store

from . import capability, stub_error

_PHASE = "Phase 5 (Vault mutating/destructive workflows, plan Sec2 Phase 5)"

# Defaults mirrored from `cortex.config.DEFAULT_CONFIG` -- read once here,
# from the SAME dict `cortex.config.load()` merges caller cfg onto, never
# re-declared as independently-typed literals that could drift. Importing
# `cortex.config` at module level matches this file's own pre-existing
# top-level `from cortex import store as _store` precedent (a pure-Python
# module with no filesystem/model-weight side effect at import time -- the
# "cortex/brain imported INSIDE the lazy closure" discipline documented in
# `cortex_ui/service/api/indexing.py` applies to repo_root-dependent
# Store/Embedder CONSTRUCTION in the route layer, not to importing a plain
# config-defaults dict in the facade layer).
_DEFAULT_COMPACTION_THRESHOLD_MB = _config.DEFAULT_CONFIG["compaction_threshold_mb"]
_DEFAULT_COMPACTION_BUDGET_FRACTION = _config.DEFAULT_CONFIG["compaction_budget_fraction"]
_DEFAULT_LRU_EVICTION_ENABLED = _config.DEFAULT_CONFIG["lru_eviction_enabled"]
_DEFAULT_GROUP_STORAGE_BUDGET_MB = _config.DEFAULT_CONFIG["group_storage_budget_mb"]


@dataclass(frozen=True)
class CompactRequest:
    repo: Path
    cfg: dict
    store: Any  # cortex.store.Store
    dry_run: bool = False
    allow_unsafe: bool = False
    # AMD10-102a1 (SEC-GATECOMMIT-9.13.0-P2-004): True when the CALLER already holds index.lock (the
    # UI route holds the store gate's REPLACE and the lock), so compact does not abort on its own lock.
    lock_held_by_caller: bool = False


@dataclass(frozen=True)
class CompactResult:
    report: dict


@capability("mutate")
def compact(request: CompactRequest) -> CompactResult:
    """Compact the store (dry_run=True previews without mutation) --
    cortex.store.build_compact_result."""
    return CompactResult(
        report=_store.build_compact_result(
            request.repo,
            request.cfg,
            request.store,
            dry_run=request.dry_run,
            allow_unsafe=request.allow_unsafe,
            lock_held_by_caller=request.lock_held_by_caller,
        )
    )


@dataclass(frozen=True)
class BudgetsRequest:
    store: Any  # cortex.store.Store
    cfg: dict


@dataclass(frozen=True)
class BudgetsResult:
    budgets: dict


@capability("read")
def get_budgets(request: BudgetsRequest) -> BudgetsResult:
    """The REAL, currently-effective storage budget configuration + live
    usage -- see this module's own docstring WIRING DETERMINATION section
    for why this is sourced from `cfg` (the same source
    `cortex.ingest._run_post_index_eviction` already treats as
    authoritative) rather than a new `effective_preferences` allowlist key.
    Never mutates -- `Store._db_size_mb()` is a pure filesystem stat, and no
    write path is touched."""
    current_mb = request.store._db_size_mb()
    budget_mb = request.cfg.get("storage_budget_mb")
    over_budget = budget_mb is not None and current_mb > budget_mb
    return BudgetsResult(
        budgets={
            "storage_budget_mb": budget_mb,
            "compaction_threshold_mb": request.cfg.get(
                "compaction_threshold_mb", _DEFAULT_COMPACTION_THRESHOLD_MB
            ),
            "compaction_budget_fraction": request.cfg.get(
                "compaction_budget_fraction", _DEFAULT_COMPACTION_BUDGET_FRACTION
            ),
            "lru_eviction_enabled": bool(
                request.cfg.get("lru_eviction_enabled", _DEFAULT_LRU_EVICTION_ENABLED)
            ),
            "group_storage_budget_mb": request.cfg.get(
                "group_storage_budget_mb", _DEFAULT_GROUP_STORAGE_BUDGET_MB
            ),
            "current_size_mb": current_mb,
            "over_budget": over_budget,
        }
    )


@dataclass(frozen=True)
class EvictionPreviewRequest:
    store: Any  # cortex.store.Store
    cfg: dict


@dataclass(frozen=True)
class EvictionPreviewResult:
    preview: dict


@capability("read")
def preview_eviction(request: EvictionPreviewRequest) -> EvictionPreviewResult:
    """Dry-run eviction preview -- `cortex.store.Store._evict_to_budget(conn,
    target_mb=cfg['storage_budget_mb'], dry_run=True)`, mirroring
    `cortex.ingest._run_post_index_eviction`'s own real production call
    shape (same connection-acquisition pattern, same `target_mb` derivation).
    `dry_run` is hard-coded `True` -- never client/cfg-controlled -- so this
    function can never durably mutate anything (governing `read` capability
    class). When no budget is configured (`storage_budget_mb` is `None` or
    absent), there is nothing to preview against -- returns a `skipped`
    envelope rather than opening a connection for no reason, matching
    `_run_post_index_eviction`'s own "budget None = unlimited = skip
    eviction entirely" early return.
    """
    budget_mb = request.cfg.get("storage_budget_mb")
    if budget_mb is None:
        return EvictionPreviewResult(preview={"skipped": True, "reason": "no_budget_configured"})

    conn = request.store.connect()
    try:
        result = request.store._evict_to_budget(conn, target_mb=float(budget_mb), dry_run=True)
    finally:
        # `Store.connect()` is a plain `sqlite3.Connection`, not a
        # context-manager wrapper that closes on exit (verified directly by
        # reading `Store.connect()`) -- this is a long-running ASGI service,
        # not `_run_post_index_eviction`'s one-shot CLI process, so the
        # connection is explicitly closed here rather than left to the
        # process exit.
        conn.close()
    return EvictionPreviewResult(preview={"skipped": False, **result})
