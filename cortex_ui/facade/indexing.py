"""Facade: Indexing domain (governing Sec10 row: dry run, incremental index,
full rebuild, scoped sources, progress, skips and reasons).

Dry run is observation (`read`); incremental/full rebuild durably mutate the
index (`mutate` -- plan Sec0.2 ruling 2). Wired directly to `cortex.ingest`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from cortex import ingest as _ingest

from . import capability


@dataclass(frozen=True)
class IndexRequest:
    repo_root: Path
    cfg: dict
    store: Any  # cortex.store.Store
    embedder: Any  # cortex.embedder.Embedder
    force: bool = False  # True = full rebuild; False = incremental
    progress: "Callable | None" = None
    install_scope: "str | None" = None
    # AMD10-122 (ISS-INDEXADMISSION-9.13.0-001): the admission grant (cortex.index_admission.IndexGrant)
    # issued for THIS run. `cortex.ingest.index` refuses to start real index work without a valid one.
    grant: Any = None
    # AMD10-102a2 (ISS-CORTEXINDEXBLOCKSUI-9.13.0-001): the background rebuild job's `cortex.ingest` WINDOW HOOK
    # (progress, cancel, `index.lock` heartbeat; AMD10-124's pressure control composes inside it) and the optional
    # "database is locked" back-off policy for a window (seconds, e.g. (1.0, 2.0, 4.0)). Both default to "off", and
    # are passed to the engine only when set, so every existing caller is byte-for-byte unchanged.
    window_hook: Any = None
    flush_retry_backoffs: tuple = ()


@dataclass(frozen=True)
class IndexResult:
    report: dict  # counts, skips and reasons, per cortex.ingest.index


@capability("mutate")
def run_index(request: IndexRequest) -> IndexResult:
    """Incremental index or full rebuild (force=True) -- cortex.ingest.index.

    With a `window_hook` the engine may return a PARTIAL report (`interrupted: True`, `reason`) instead of
    running to the end; the caller (the rebuild job) maps that to its own outcome."""
    extra: dict = {}
    if request.window_hook is not None:
        extra["window_hook"] = request.window_hook
    if request.flush_retry_backoffs:
        extra["flush_retry_backoffs"] = tuple(request.flush_retry_backoffs)
    return IndexResult(
        report=_ingest.index(
            request.repo_root,
            request.cfg,
            request.store,
            request.embedder,
            dry_run=False,
            force=request.force,
            progress=request.progress,
            install_scope=request.install_scope,
            grant=request.grant,
            **extra,
        )
    )


@capability("read")
def run_index_dry_run(request: IndexRequest) -> IndexResult:
    """Dry-run indexing report, no durable mutation -- cortex.ingest.index
    with dry_run=True."""
    return IndexResult(
        report=_ingest.index(
            request.repo_root,
            request.cfg,
            request.store,
            request.embedder,
            dry_run=True,
            force=request.force,
            progress=request.progress,
            install_scope=request.install_scope,
        )
    )


@dataclass(frozen=True)
class FreshnessRequest:
    repo_root: Path
    cfg: dict
    store: Any  # cortex.store.Store
    install_scope: "str | None" = None


@dataclass(frozen=True)
class FreshnessResult:
    freshness: dict


@capability("read")
def get_freshness(request: FreshnessRequest) -> FreshnessResult:
    """Index-freshness summary -- cortex.ingest.freshness_summary."""
    return FreshnessResult(
        freshness=_ingest.freshness_summary(
            request.repo_root,
            request.cfg,
            request.store,
            request.install_scope,
        )
    )
