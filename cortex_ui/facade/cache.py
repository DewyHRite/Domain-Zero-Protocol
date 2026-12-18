"""Facade: Cache domain (governing Sec10 row: statistics and clear).

Statistics are `read`; clearing the query cache durably discards cached
rows but is ordinarily reversible (rows regenerate on next query) --
`mutate`. Both wired directly to the UI-01b/c-extracted
`cortex.retrieval.run_cache_command` dispatcher.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cortex import retrieval as _retrieval

from . import capability


@dataclass(frozen=True)
class CacheRequest:
    store: Any  # cortex.store.Store


@dataclass(frozen=True)
class CacheResult:
    report: dict


@capability("read")
def get_cache_status(request: CacheRequest) -> CacheResult:
    """Query-cache statistics -- cortex.retrieval.run_cache_command('status')."""
    return CacheResult(report=_retrieval.run_cache_command(request.store, "status"))


@capability("mutate")
def clear_cache(request: CacheRequest) -> CacheResult:
    """Clear the query cache -- cortex.retrieval.run_cache_command('clear')."""
    return CacheResult(report=_retrieval.run_cache_command(request.store, "clear"))
