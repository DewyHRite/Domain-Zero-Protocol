"""Facade: Graph domain (governing Sec10 row: entity query, upsert, status
change, edge creation/query, provenance and trust).

Entity/edge writes are ordinary reversible changes (`mutate`); queries are
`read`. Wired directly to the UI-01d-extracted `cortex.release` entity
runners (the Graph+Release compute extracted from the CLI's entity/gnogo
handlers lives together in cortex/release.py -- see the UI-01d manifest
entry; the go/no-go half is exposed by cortex_ui.facade.release).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cortex import release as _release

from . import capability


@dataclass(frozen=True)
class EntityUpsertRequest:
    store: Any  # cortex.store.Store
    entity_id: str
    entity_type: str
    label: str
    status: str
    trust: str
    anchor_ref_id: "str | None" = None


@dataclass(frozen=True)
class GraphOpResult:
    result: dict


@capability("mutate")
def entity_upsert(request: EntityUpsertRequest) -> GraphOpResult:
    """Create/update an entity -- cortex.release.run_entity_upsert."""
    return GraphOpResult(
        result=_release.run_entity_upsert(
            request.store,
            entity_id=request.entity_id,
            entity_type=request.entity_type,
            label=request.label,
            status=request.status,
            trust=request.trust,
            anchor_ref_id=request.anchor_ref_id,
        )
    )


@dataclass(frozen=True)
class EntityStatusRequest:
    store: Any  # cortex.store.Store
    entity_id: str
    new_status: str


@capability("mutate")
def entity_status_change(request: EntityStatusRequest) -> GraphOpResult:
    """Change an entity's status -- cortex.release.run_entity_status."""
    return GraphOpResult(
        result=_release.run_entity_status(
            request.store,
            entity_id=request.entity_id,
            new_status=request.new_status,
        )
    )


@dataclass(frozen=True)
class EntityEdgeRequest:
    store: Any  # cortex.store.Store
    from_id: str
    to_id: str
    rel_type: str
    trust: str
    provenance_ref_id: "str | None" = None


@capability("mutate")
def entity_edge_create(request: EntityEdgeRequest) -> GraphOpResult:
    """Create an edge with provenance/trust -- cortex.release.run_entity_edge."""
    return GraphOpResult(
        result=_release.run_entity_edge(
            request.store,
            from_id=request.from_id,
            to_id=request.to_id,
            rel_type=request.rel_type,
            trust=request.trust,
            provenance_ref_id=request.provenance_ref_id,
        )
    )


@dataclass(frozen=True)
class EntityQueryRequest:
    store: Any  # cortex.store.Store
    entity_type: str
    trust: str
    limit: int = 50
    install_id: "str | None" = None
    show_edges: bool = False


@capability("read")
def entity_query(request: EntityQueryRequest) -> GraphOpResult:
    """Query entities (optionally with edges) -- cortex.release.run_entity_query."""
    return GraphOpResult(
        result=_release.run_entity_query(
            request.store,
            entity_type=request.entity_type,
            trust=request.trust,
            install_id=request.install_id,
            limit=request.limit,
            show_edges=request.show_edges,
        )
    )


@dataclass(frozen=True)
class EntityTypeCountsRequest:
    store: Any  # cortex.store.Store
    trust: str
    install_id: "str | None" = None


@capability("read")
def entity_type_counts(request: EntityTypeCountsRequest) -> GraphOpResult:
    """Per-type open-entity counts in ONE store call --
    cortex.release.run_entity_type_counts (ISS-WORKSPACECOLLECTIONS-9.13.0-001)."""
    return GraphOpResult(
        result=_release.run_entity_type_counts(
            request.store,
            trust=request.trust,
            install_id=request.install_id,
        )
    )
