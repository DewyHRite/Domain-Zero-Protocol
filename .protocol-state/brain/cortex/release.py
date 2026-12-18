"""Cortex Graph + Release domain compute helpers.

UI-01d (v9.13.0): relocated from brain.py's CLI layer per the UI-01 domain
extraction audit (.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/
task-UI-01-report.md Sec3/Sec7 item 4: "Graph/Release"). No `cortex/release.py`
module existed prior to this task -- the report's Sec4 `_gnogo` calibration
explicitly named it as the plausible new module for the Release domain, and
the controller's task brief grouped the Graph domain's `_entity` into the same
new module rather than splitting it out. Added to
scripts/distro/publish-manifest.yaml in the same commit per the Scope-1
manifest-completeness gate.

Relocations covered here:
  _entity -> run_entity_upsert / run_entity_status / run_entity_edge /
             run_entity_query  (Graph domain). All four subcommand bodies
             were already close to argparse-free -- each already delegated to
             store.upsert_entity() / store.upsert_edge() /
             graph.set_entity_status() / graph.query_open_by_type() for the
             actual mutation/read. The extraction takes each subcommand's
             parameters as typed keyword arguments instead of a raw `args`
             Namespace and returns a typed result dict. brain.py's `_entity()`
             wrapper is unchanged in structure -- same four-branch dispatch on
             `args.entity_cmd` -- but each branch now calls one of these
             functions and renders its returned dict instead of inlining the
             store/graph calls directly.

  _gnogo  -> compute_go_no_go  (Release domain). Per the UI-01 report's Sec4
             calibration note, this one required a REAL compute/render split,
             not a mechanical move: the SEC-GRAPH-002 trust-floor rejection,
             the store.go_no_go_pack() call, and its GraphSchemaError /
             ValueError handling are all real, security-relevant business
             logic and are relocated here as pure computation. The exit-code
             decision (2 for trust-floor, 3 for schema error, 2 for the
             ValueError defense-in-depth path, 0/1 for go/no-go verdict) is
             explicitly NOT computed here -- per the controller's instruction,
             it stays a brain.py-side rendering concern, derived by the
             wrapper from this function's returned dict's `status` /
             `error_kind` / `pack["verdict"]` fields. See
             compute_go_no_go()'s own docstring for the exact return-shape
             contract.

Every function below takes zero `argparse.Namespace` / `args`, contains zero
print/sys.exit/sys.stderr calls in its own source, and preserves behavior
exactly. brain.py keeps thin CLI-side wrappers of the same name and signature
(`_entity(store, args)` / `_gnogo(store, args)`) that unpack `args`, delegate
to these functions, and render output (print/json.dumps/exit codes) --
unchanged from before this relocation.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store


# ---------------------------------------------------------------------------
# Graph domain: brain entity upsert / status / edge / query
# ---------------------------------------------------------------------------

def run_entity_upsert(
    store: "Store",
    *,
    entity_id: str,
    entity_type: str,
    label: str,
    status: str,
    trust: str,
    anchor_ref_id: "str | None",
) -> dict:
    """`brain entity upsert` compute (WI-8 origin, relocated UI-01d).

    Thin relocation of the existing store.upsert_entity() call (which already
    handles its own init_schema() + BEGIN IMMEDIATE transaction internally).
    Returns {"cmd": "upsert", "entity_id": entity_id} so brain.py's
    `_entity()` wrapper can render the confirmation message without
    re-deriving which branch ran.
    """
    store.init_schema()
    store.upsert_entity(
        entity_id=entity_id,
        entity_type=entity_type,
        label=label,
        status=status,
        trust=trust,
        anchor_ref_id=anchor_ref_id,
    )
    return {"cmd": "upsert", "entity_id": entity_id}


def run_entity_status(store: "Store", *, entity_id: str, new_status: str) -> dict:
    """`brain entity status` compute (WI-8 origin, relocated UI-01d).

    Relocates the BEGIN IMMEDIATE / graph.set_entity_status / COMMIT
    transaction (with a ROLLBACK-on-exception safety net that re-raises)
    that previously lived directly inside brain.py's `_entity()`. This was
    real logic -- not a thin store.* delegation like upsert/edge -- but was
    already free of any print/sys.exit coupling, so the relocation is
    behavior-preserving verbatim, including the bare re-raise after rollback.
    """
    from . import graph as _graph

    store.init_schema()
    conn = store.graph_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _graph.set_entity_status(conn, entity_id, new_status)
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()
    return {"cmd": "status", "entity_id": entity_id, "new_status": new_status}


def run_entity_edge(
    store: "Store",
    *,
    from_id: str,
    to_id: str,
    rel_type: str,
    trust: str,
    provenance_ref_id: "str | None",
) -> dict:
    """`brain entity edge` compute (WI-8 origin, relocated UI-01d).

    Thin relocation of the existing store.upsert_edge() call. Returns the
    generated edge_id plus the endpoint/relation fields the brain.py wrapper
    needs to render its confirmation message.
    """
    store.init_schema()
    edge_id = store.upsert_edge(
        from_entity_id=from_id,
        to_entity_id=to_id,
        rel_type=rel_type,
        trust=trust,
        provenance_ref_id=provenance_ref_id,
    )
    return {
        "cmd": "edge",
        "edge_id": edge_id,
        "from_id": from_id,
        "to_id": to_id,
        "rel_type": rel_type,
    }


def run_entity_query(
    store: "Store",
    *,
    entity_type: str,
    trust: str,
    install_id: "str | None",
    limit: int,
    show_edges: bool,
) -> dict:
    """`brain entity query` compute (WI-8 origin, relocated UI-01d).

    Queries open entities of `entity_type` via graph.query_open_by_type(),
    and -- when `show_edges` is True -- their outbound edges via a single
    batched SQL query, unchanged from the pre-relocation implementation.
    Returns {"cmd": "query", "entity_type": entity_type, "entities": [...]}
    plus an "edges" key (present ONLY when show_edges=True) so the brain.py
    wrapper can render either the --json or human-readable presentation
    without re-querying or re-deriving which fields were fetched.
    """
    from . import graph as _graph

    store.init_schema()
    trust_list = [t.strip() for t in trust.split(",") if t.strip()]
    conn = store.graph_conn()
    all_edges: list[dict] = []
    try:
        entities = _graph.query_open_by_type(
            conn,
            entity_type,
            trust=trust_list,
            install_id=install_id,
            limit=limit,
        )
        if show_edges:
            entity_ids = [e["entity_id"] for e in entities]
            trust_ph = ",".join("?" for _ in trust_list)
            if entity_ids:
                edge_id_ph = ",".join("?" for _ in entity_ids)
                rows = conn.execute(
                    f"""
                    SELECT from_entity_id, to_entity_id, rel_type, trust
                    FROM cortex_edges
                    WHERE from_entity_id IN ({edge_id_ph})
                      AND trust IN ({trust_ph})
                    ORDER BY from_entity_id, rel_type
                    """,
                    (*entity_ids, *trust_list),
                ).fetchall()
                all_edges = [
                    {"from": r[0], "to": r[1], "rel": r[2], "trust": r[3]}
                    for r in rows
                ]
    finally:
        conn.close()

    result: dict = {"cmd": "query", "entity_type": entity_type, "entities": entities}
    if show_edges:
        result["edges"] = all_edges
    return result


def run_entity_type_counts(store: "Store", *, trust: str, install_id: "str | None") -> dict:
    """`entity_type_counts` compute (ISS-WORKSPACECOLLECTIONS-9.13.0-001,
    Inumaki design record Sec3.2). Mirrors run_entity_query's own structure:
    a comma-joined trust string (same ENVELOPE DIVERGENCE convention
    run_entity_query already established), a single count_open_by_type()
    call covering ALL 8 entity types in one query, never one call per type.

    No brain.py CLI wrapper exists for this function -- it has no
    `brain entity counts` subcommand; it is consumed only by
    cortex_ui.facade.graph.entity_type_counts.
    """
    from . import graph as _graph

    store.init_schema()
    trust_list = [t.strip() for t in trust.split(",") if t.strip()]
    conn = store.graph_conn()
    try:
        counts = _graph.count_open_by_type(conn, trust=trust_list, install_id=install_id)
    finally:
        conn.close()
    return {"cmd": "counts", "counts": counts}


# ---------------------------------------------------------------------------
# Release domain: brain gnogo / brain release-check
# ---------------------------------------------------------------------------

def compute_go_no_go(store: "Store", release_id: str, *, trust: str) -> dict:
    """`brain gnogo` / `brain release-check` verdict compute (WI-8 origin;
    relocated + compute/render SPLIT, UI-01d).

    SEC-GRAPH-002: rejects the 'untrusted' trust token before any SQL runs
    (a CLI-adjacent check that was inlined directly in brain.py before this
    relocation, and is real security logic, not formatting).

    Performs zero CLI output or process-exit calls of its own, and never
    returns/embeds an exit code -- the exit code for `brain gnogo`'s CLI use
    is computed entirely by the brain.py wrapper (`_gnogo`) from this dict's
    `status` / `error_kind` / `pack["verdict"]` fields, per the controller's
    explicit instruction to keep the exit-code decision a rendering concern.

    Return shapes:
      Trust-floor rejection (SEC-GRAPH-002):
        {"status": "error", "error_kind": "trust_floor", "message": str}
      Schema error (GraphSchemaError from store.go_no_go_pack()):
        {"status": "error", "error_kind": "schema", "message": str}
      Value error (defense-in-depth duplicate of the trust-floor check inside
      store.go_no_go_pack() -> graph.go_no_go_pack()):
        {"status": "error", "error_kind": "value", "message": str}
      Success:
        {"status": "ok", "pack": dict}
          -- `pack` is store.go_no_go_pack()'s own return value verbatim
             (carries "verdict", "verdict_reason", "release", "trust_filters_applied",
             "open_sec_ids", "open_blockers", "incomplete_cascade",
             "open_work_items", "stale_sources", etc.) -- untouched, so the
             brain.py wrapper's existing --json / human-readable rendering
             of `pack` needs no changes.
    """
    from .errors import GraphSchemaError

    # SEC-GRAPH-002: trust floor -- reject 'untrusted' before any SQL runs.
    trust_tokens = [t.strip() for t in trust.split(",") if t.strip()]
    if "untrusted" in trust_tokens:
        return {
            "status": "error",
            "error_kind": "trust_floor",
            "message": (
                "SEC-GRAPH-002: 'untrusted' is not permitted for go/no-go release "
                "gate decisions. Use --trust trusted or --trust trusted,semi."
            ),
        }

    store.init_schema()

    try:
        pack = store.go_no_go_pack(release_id, trust=trust_tokens)
    except GraphSchemaError as exc:
        return {
            "status": "error",
            "error_kind": "schema",
            "message": f"graph schema error: {exc}",
        }
    except ValueError as exc:
        # Defense-in-depth: store.go_no_go_pack() also raises ValueError for
        # 'untrusted' (mirrors the trust-floor check above one layer down).
        return {"status": "error", "error_kind": "value", "message": str(exc)}

    return {"status": "ok", "pack": pack}
