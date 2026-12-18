"""Facade: Memory domain (governing Sec10 row: remember with allowed types
and references, distill, seed).

`remember`/`seed` durably write memory records -- `mutate` (ordinary
reversible change, plan Sec0.2 ruling 1). `distill` only proposes
candidates -- `read`. Wired directly to `cortex.memory`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cortex import memory as _memory

from . import capability


@dataclass(frozen=True)
class RememberRequest:
    repo_root: Path
    text: str
    mem_type: str
    agent: str
    store: Any  # cortex.store.Store
    embedder: Any  # cortex.embedder.Embedder
    memories_dir: Path
    refs: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RememberResult:
    record: dict
    response: dict  # CLI/JSON-shaped response (trust is always "untrusted")


@capability("mutate")
def remember(request: RememberRequest) -> RememberResult:
    """Durably capture a memory -- cortex.memory.remember, response shaped
    by cortex.memory.build_remember_response."""
    record = _memory.remember(
        request.repo_root,
        request.text,
        mem_type=request.mem_type,
        refs=request.refs,
        agent=request.agent,
        store=request.store,
        embedder=request.embedder,
        memories_dir=request.memories_dir,
    )
    return RememberResult(
        record=record, response=_memory.build_remember_response(record)
    )


@dataclass(frozen=True)
class DistillRequest:
    store: Any  # cortex.store.Store
    window_hours: float = 8.0
    max_proposals: int = 5


@dataclass(frozen=True)
class DistillResult:
    proposals: list[dict]


@capability("read")
def distill(request: DistillRequest) -> DistillResult:
    """Propose distilled-memory candidates (no write) -- cortex.memory.distill."""
    return DistillResult(
        proposals=_memory.distill(
            store=request.store,
            window_hours=request.window_hours,
            max_proposals=request.max_proposals,
        )
    )


@dataclass(frozen=True)
class SeedRequest:
    store: Any  # cortex.store.Store
    threshold: int = 50
    install_id: str = "default"


@dataclass(frozen=True)
class SeedResult:
    seeded: int


@capability("mutate")
def seed(request: SeedRequest) -> SeedResult:
    """Seed baseline memories when the store is thin -- cortex.memory.seed."""
    return SeedResult(
        seeded=_memory.seed(
            store=request.store,
            threshold=request.threshold,
            install_id=request.install_id,
        )
    )
