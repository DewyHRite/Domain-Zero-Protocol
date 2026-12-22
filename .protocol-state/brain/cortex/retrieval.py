"""DZP Cortex — Hybrid Retrieval (Phase 2, v9.6.0).

WI-9..15 (PLAN-CORTEX-GRAPH-001 Phase 2):
  WI-9  : _bm25_available flag at Store.__init__ (implemented in store.py Phase 1a).
  WI-10 : _query_cache_key, _bump_index_epoch, _get_index_epoch, _evict_expired_cache,
           lookup_cache, store_cache, _sanitize_fts5_query, bm25_search,
           _recency_bias, _trust_boost, rrf_fuse.
  WI-11 : hybrid_search integrated into Store (Store.hybrid_search delegates here).
  WI-12 : --hybrid / --no-cache flags wired in brain.py (see brain.py).
  WI-13/15: brain cache status/clear subcommands (brain.py + this module).
  WI-14 : Config additions in config.py (query_cache_ttl_seconds=0, rrf_k=60, etc.).

SEC resolutions (non-negotiable):
  SEC-GRAPH-003: bm25_search runs contains_secret(snippet) on every FTS5 snippet;
                 rrf_fuse and hybrid_search run contains_secret(text_preview) before
                 returning to any caller.
  SEC-GRAPH-005: _sanitize_fts5_query uses phrase-only literal policy — strip ALL
                 double-quotes from input, then wrap in double-quotes:
                   '"' + query_text.replace('"', '') + '"'
                 This neutralizes all FTS5 operators (NEAR, AND, OR, NOT, column filters,
                 wildcard prefix) into a harmless literal phrase search. Documented here
                 and tested with adversarial inputs in test_hybrid_retrieval.py.
  SEC-GRAPH-006: rrf_fuse applies trust filter BEFORE dedup (not after) so a
                 trusted+untrusted ref_id collision cannot expose untrusted content.
  SEC-GRAPH-007: store_cache redacts results containing secrets before persisting to
                 cortex_query_cache (equivalent to export-boundary SEC-CORTEX-010).
  SEC-GRAPH-008: trust filter applied inside hybrid_search — only chunks within the
                 requested trust set are returned.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store
    from .embedder import Embedder

_REDACTION_MARKER = "[REDACTED — possible secret]"


# ---------------------------------------------------------------------------
# Secret detection import (shared with ingest; import lazily to avoid cycles)
# ---------------------------------------------------------------------------

def _contains_secret(text: str) -> bool:
    """Lazy import of ingest.contains_secret to avoid import cycles."""
    from .ingest import contains_secret
    return contains_secret(text)


# ---------------------------------------------------------------------------
# SEC-GRAPH-005: FTS5 MATCH injection sanitizer
# ---------------------------------------------------------------------------

_FTS5_QUERY_MAX_BYTES = 4096  # SEC-HYBRID-003: max input length before truncation


def _sanitize_fts5_query(query_text: str) -> str:
    """SEC-GRAPH-005 (v9.6.0): Phrase-only literal policy for FTS5 MATCH queries.

    Strips ALL double-quotes from the input, then wraps the result in double-quotes.
    This transforms any FTS5 operator (NEAR, AND, OR, NOT, col:filter, *, prefix)
    into a harmless literal phrase that FTS5 treats as an exact phrase match.

    SEC-HYBRID-003 (v9.6.0): Over-long inputs are truncated to _FTS5_QUERY_MAX_BYTES
    bytes before stripping/wrapping, so the FTS5 engine never receives a runaway query.

    Policy:
        sanitized = '"' + query_text[:_FTS5_QUERY_MAX_BYTES].replace('"', '') + '"'

    Examples of adversarial inputs and their neutralization:
        'a" OR "b'    -> '"a OR b"'       (injection attempt neutralized)
        '*'           -> '"*"'            (wildcard neutralized)
        'NEAR(x y)'   -> '"NEAR(x y)"'   (NEAR operator neutralized)
        'col:val'     -> '"col:val"'      (column filter neutralized)
        '"NOT x"'     -> '"NOT x"'        (quotes stripped, NOT treated as literal)
        'a' * 5000    -> capped at 4096 bytes, then wrapped

    FTS5 phrase search is always appropriate for Cortex hybrid retrieval — we are
    doing semantic recall, not FTS5 boolean query construction.
    """
    # SEC-HYBRID-003: truncate over-long input (byte-level cap)
    encoded = query_text.encode("utf-8", errors="replace")
    if len(encoded) > _FTS5_QUERY_MAX_BYTES:
        truncated = encoded[:_FTS5_QUERY_MAX_BYTES].decode("utf-8", errors="ignore")
    else:
        truncated = query_text
    stripped = truncated.replace('"', '')
    return '"' + stripped + '"'


# ---------------------------------------------------------------------------
# Index epoch helpers (Maki F2: cache invalidation on re-index)
# ---------------------------------------------------------------------------

_EPOCH_META_KEY = "last_index_epoch"


def _get_index_epoch(store: "Store") -> int:
    """Read the current index epoch from the metadata table. Returns 0 if unset."""
    store.init_schema()
    val = store.get_meta(_EPOCH_META_KEY)
    if val is None:
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _bump_index_epoch(store: "Store") -> int:
    """Increment the index epoch counter. Called at the end of ingest.index().

    Maki F2: including epoch in cache keys ensures cached results are invalidated
    automatically after a re-index run.
    """
    epoch = _get_index_epoch(store) + 1
    store.set_meta(_EPOCH_META_KEY, str(epoch))
    return epoch


# ---------------------------------------------------------------------------
# Cache key construction (Maki F2: must include index_epoch)
# ---------------------------------------------------------------------------

def _query_cache_key(query_text: str, *, trust: list[str], k: int, index_epoch: int) -> str:
    """Deterministic cache key for a hybrid query.

    Includes index_epoch so cache misses on any re-index run (Maki F2).
    trust list is sorted for canonical ordering (order must not matter).
    """
    trust_sorted = ",".join(sorted(trust))
    raw = f"{index_epoch}:{k}:{trust_sorted}:{query_text}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Cache eviction helper
# ---------------------------------------------------------------------------

def _evict_expired_cache(store: "Store") -> int:
    """Delete expired cache entries from cortex_query_cache. Returns rows deleted."""
    store.init_schema()
    if store._active_schema < 3:
        return 0
    now_str = datetime.now(timezone.utc).isoformat()
    with store.connect() as conn:
        cur = conn.execute(
            "DELETE FROM cortex_query_cache WHERE expires_at <= ?",
            (now_str,),
        )
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# Cache lookup
# ---------------------------------------------------------------------------

def lookup_cache(store: "Store", cache_key: str) -> list[dict] | None:
    """Look up a cached query result by key. Returns None on miss or expiry.

    Expired entries are treated as misses (lazy eviction — they will be
    cleaned up by _evict_expired_cache on the next cycle).

    SEC-HYBRID-001 (v9.6.0): After deserialising the cached JSON, each result's
    text field is re-scanned for secrets. Any result whose text contains a secret
    has its text replaced with _REDACTION_MARKER before being returned to the caller.
    This makes cache reads unconditionally safe even if a row was written before the
    store_cache redaction guard existed or if the secret check heuristic changed.
    """
    store.init_schema()
    if store._active_schema < 3:
        return None
    now_str = datetime.now(timezone.utc).isoformat()
    with store.connect() as conn:
        row = conn.execute(
            "SELECT result_json, expires_at FROM cortex_query_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    if row is None:
        return None
    expires_at = row[1]
    if expires_at <= now_str:
        return None  # expired
    try:
        results = json.loads(row[0])
    except (json.JSONDecodeError, TypeError):
        return None

    # SEC-HYBRID-001: post-read secret redaction (unconditional safe-read)
    safe_results = []
    for r in results:
        safe = dict(r)
        text = safe.get("text", "")
        if _contains_secret(text):
            safe["text"] = _REDACTION_MARKER
        safe_results.append(safe)
    return safe_results


# ---------------------------------------------------------------------------
# Cache store (SEC-GRAPH-007: redact secrets before persisting)
# ---------------------------------------------------------------------------

def store_cache(
    store: "Store",
    cache_key: str,
    results: list[dict],
    *,
    ttl_seconds: int,
    trust: list[str] | None = None,
    k: int = 0,
) -> None:
    """Persist a query result to cortex_query_cache with TTL.

    SEC-GRAPH-007: Each result's text field is scanned for secrets before writing.
    Any result containing a secret has its text replaced with the redaction marker.
    This mirrors SEC-CORTEX-010 at the export boundary.

    SEC-HYBRID-004 (v9.6.0): The ACTUAL trust_filter string (sorted trust list joined
    by comma) and k int are now stored in the corresponding metadata columns for
    auditability. Previously these were always written as "" and 0 literals.

    Maki F5: when ttl_seconds=0, this is a no-op (cache disabled by default).
    """
    if ttl_seconds <= 0:
        return  # cache disabled
    # AMD10-102a1 (ISS-BACKUPADVISORYSTALL-9.13.0-001): the cache is advisory. While
    # a snapshot backup or a restore holds the store (in-process gate), this insert
    # would wait out the 10 s busy timeout behind the backup's shared lock and then
    # fail inside a query. Skip it, count it, and let the next query refill the cache.
    from . import advisory as _advisory

    if _advisory.suspended():
        _advisory.note_skip("query_cache")
        return
    store.init_schema()
    if store._active_schema < 3:
        return

    # SEC-GRAPH-007: redact secrets before persisting
    safe_results = []
    for r in results:
        safe = dict(r)
        text = safe.get("text", "")
        if _contains_secret(text):
            safe["text"] = _REDACTION_MARKER
        safe_results.append(safe)

    now = datetime.now(timezone.utc)
    created_str = now.isoformat()
    expires_str = (now + timedelta(seconds=ttl_seconds)).isoformat()

    # SEC-HYBRID-004: store real trust_filter and k values for auditability
    trust_filter_str = ",".join(sorted(trust)) if trust else ""

    result_json = json.dumps(safe_results)
    with store.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO cortex_query_cache
              (cache_key, query_hash, trust_filter, k, created_at, expires_at, result_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (cache_key, cache_key, trust_filter_str, k, created_str, expires_str, result_json),
        )


# ---------------------------------------------------------------------------
# BM25 lexical search (SEC-GRAPH-003 snippet redaction, SEC-GRAPH-005 sanitize)
# ---------------------------------------------------------------------------

def _bm25_score_to_distance_proxy(bm25_score: float) -> float:
    """ISS-HYBRIDRECALL-9.13.0-001 remediation: derive a bounded, monotonic
    `distance`-shaped proxy from a raw SQLite FTS5 `bm25()` score.

    ROOT CAUSE this closes: `bm25_search()` previously returned rows with NO
    `distance` key at all (only `bm25_score`) -- but the wire contract every
    consumer of `run_query(hybrid=True)` depends on
    (`cortex_ui/service/api/retrieval.py`'s own module docstring: "each dict
    shaped exactly like `_row_to_result_v2()`'s output") requires `distance`
    on EVERY row, unconditionally. `rrf_fuse()` picks `best_result[rid]` from
    whichever source list (BM25 or vector) first produced a given `ref_id` --
    the BM25 loop runs first, so any chunk BM25 finds surfaces using BM25's
    own (previously distance-less) row shape. Measured against the real
    encrypted brain (Yuuji, 2026-09-09): 2 of 10 real `hybrid=True` result
    rows were missing `distance` entirely. The frontend's
    `parseEvidenceRow()` (`dailyWorkspaceTransport.ts`) throws
    `DailyWorkspacePayloadShapeError` on the first row missing a numeric
    `distance`, which `dailyWorkspaceState.ts` maps to the terminal
    "This cannot be retried automatically" banner -- the exact USER-reported
    "hybrid recall does not work" symptom.

    DISCLOSED JUDGMENT CALL (flagged for Megumi review, matching this
    codebase's established convention for a non-obvious mapping): BM25 has
    no genuine vector cosine distance to report -- this is NEVER claimed to
    be one. SQLite's `bm25()` ranking function returns a value where MORE
    NEGATIVE means a BETTER (more relevant) match, unbounded below;
    `EvidenceCard.tsx::derivedRelevancePercent()` already assumes the
    opposite convention client-side ("smaller = closer", `1 - distance`
    clamped to [0, 1]). This proxy therefore maps a strong BM25 match (very
    negative score) to a SMALL value near 0 and a weak match (score near
    zero) to a value approaching 1, preserving that same "smaller = closer"
    convention without inventing a new one:

        distance_proxy = 1.0 / (1.0 + max(0.0, -bm25_score))

    Bounded in (0.0, 1.0], monotonic in `bm25_score`, no extra I/O (pure
    arithmetic on a value already computed by the SQL query). A `bm25_score`
    of 0 or positive (SQLite's `bm25()` is designed to be non-positive, but
    this is defensive, not assumed) yields exactly 1.0 (least relevant end
    of the same bounded range), never a negative or unbounded value that
    could break the frontend's own [0, 1] clamp.
    """
    return 1.0 / (1.0 + max(0.0, -bm25_score))


def bm25_search(
    store: "Store",
    query_text: str,
    *,
    trust: list[str],
    k: int = 10,
) -> list[dict]:
    """BM25 lexical search over cortex_bm25 FTS5 table.

    Returns at most k results ranked by BM25 score.
    SEC-GRAPH-003: each FTS5 snippet is scanned for secrets; positives replaced
    with _REDACTION_MARKER before returning.
    SEC-GRAPH-005: query_text is sanitized via _sanitize_fts5_query (phrase-only
    literal policy) before being passed to FTS5 MATCH.
    SEC-GRAPH-008: trust filter applied in SQL (only chunks in `trust` set returned).
    S2-RISK-002: if _bm25_available is False or schema < 3, returns [] without raising.

    Maki F6: over-fetches k*2 (symmetric with vector path) before trust filtering,
    so trust carve-out does not starve the result set.

    ISS-HYBRIDRECALL-9.13.0-001: every returned row also carries a numeric
    `distance` field (see `_bm25_score_to_distance_proxy()`'s own docstring
    for the full rationale) -- required so a BM25-sourced row surviving
    `rrf_fuse()`'s dedup still satisfies the wire contract every consumer of
    `hybrid=True` results depends on.
    """
    store.init_schema()

    # S2-RISK-002: graceful degradation
    if not store._bm25_available or store._active_schema < 3:
        return []

    sanitized = _sanitize_fts5_query(query_text)
    placeholders = ",".join("?" for _ in trust)
    overfetch = max(k * 2, k + 20)

    try:
        with store.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT ref_id, text, trust,
                       bm25(cortex_bm25) AS score
                FROM cortex_bm25
                WHERE cortex_bm25 MATCH ?
                  AND trust IN ({placeholders})
                ORDER BY score
                LIMIT ?
                """,
                (sanitized, *trust, overfetch),
            ).fetchall()
    except Exception:
        # FTS5 error (e.g., empty index) — return gracefully
        return []

    # BUG-BM25SCOPELEAK-9.13.0-001: local import (mirrors ingest.py's own
    # local-import pattern for this exact symbol, e.g. `top_sources_by_
    # chunks()`) rather than a module-level import, avoiding a
    # store<->retrieval circular-import risk at module load time.
    from .store import _display_source

    # SEC-HYBRID-002 (v9.6.0): batch content_refs enrichment — one round-trip for
    # ALL FTS5 result ref_ids instead of one connection/query per row (N+1 eliminated).
    ref_ids_ordered = [row[0] for row in rows]
    bm25_by_ref: dict[str, tuple] = {}
    for row in rows:
        ref_id = row[0]
        text = row[1] or ""
        # SEC-GRAPH-003: scan snippet for secrets before storing
        if _contains_secret(text):
            text = _REDACTION_MARKER
        bm25_by_ref[ref_id] = (text, row[2], float(row[3]) if row[3] is not None else 0.0)

    # Single batched lookup for all ref_ids
    if ref_ids_ordered:
        placeholders_refs = ",".join("?" for _ in ref_ids_ordered)
        with store.connect() as conn:
            ref_rows = conn.execute(
                f"""
                SELECT cr.ref_id, cr.storage_key, cr.line_start, cr.line_end,
                       cr.source_type, cr.content_hash, cr.suspect, cr.recorded_date
                FROM content_refs cr
                WHERE cr.ref_id IN ({placeholders_refs})
                """,
                ref_ids_ordered,
            ).fetchall()
        ref_map: dict[str, tuple] = {r[0]: r for r in ref_rows}
    else:
        ref_map = {}

    results = []
    for ref_id in ref_ids_ordered:
        if ref_id not in ref_map:
            # ref_id not found in content_refs (stale BM25 entry) — skip
            continue
        ref_row = ref_map[ref_id]
        text, trust_val, bm25_score = bm25_by_ref[ref_id]
        results.append({
            "id": ref_id,
            "text": text,
            "trust": trust_val,
            # BUG-BM25SCOPELEAK-9.13.0-001: strip the install-scope prefix
            # (`@<12-hex>/`) before this reaches any caller, mirroring
            # `store.py::_row_to_result()`/`_row_to_result_v2()`'s own
            # established convention for the vector-search path. Prior to
            # this fix, `ref_row[1]` (== `content_refs.storage_key`) was
            # returned RAW, leaking the internal install-scope hash into
            # every BM25-sourced hybrid-search result's `source_path` for
            # any scoped install (`DZP_CORTEX_INSTALL_GROUP` set) --
            # breaking the Daily Workspace "Jump to origin" feature for
            # that class of result. See
            # `tests/brain/test_hybrid_retrieval.py::TestBm25Search::
            # test_bm25_search_strips_install_scope_prefix_from_source_path`.
            "source_path": _display_source(ref_row[1]),
            "line_start": int(ref_row[2]),
            "line_end": int(ref_row[3]),
            "source_type": ref_row[4],
            "content_hash": ref_row[5],
            "suspect": bool(ref_row[6]),
            "recorded_date": ref_row[7],
            "bm25_score": bm25_score,
            # ISS-HYBRIDRECALL-9.13.0-001: see _bm25_score_to_distance_proxy()'s
            # own docstring -- required so this row satisfies the wire
            # contract's "every row has a numeric distance" invariant even
            # when it survives rrf_fuse()'s dedup as the BM25-sourced row.
            "distance": _bm25_score_to_distance_proxy(bm25_score),
        })

    return results[:k]


# ---------------------------------------------------------------------------
# Recency bias and trust boost (additive, applied after RRF)
# ---------------------------------------------------------------------------

def _recency_bias(recorded_date: str, *, half_life_days: float = 30.0) -> float:
    """Small additive recency boost: decays exponentially with age.

    boost = 0.5^(age_days / half_life_days)

    Returns a value in [0.0, 1.0]. A chunk recorded today scores 1.0;
    one recorded 30 days ago (default half-life) scores 0.5.
    Applied AFTER RRF, so it cannot flip the rank order dramatically.
    """
    if not recorded_date:
        return 0.0
    try:
        dt = datetime.fromisoformat(recorded_date.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0
        if age_days < 0:
            age_days = 0.0
        return math.pow(0.5, age_days / max(half_life_days, 1.0))
    except (ValueError, TypeError):
        return 0.0


def _trust_boost(trust: str) -> float:
    """Small additive trust boost to break ties in same-score clusters.

    trusted → 0.01, semi → 0.005, untrusted → 0.0
    Applied AFTER RRF; not enough to reverse a meaningful rank difference.
    """
    return {"trusted": 0.01, "semi": 0.005}.get(trust, 0.0)


# ---------------------------------------------------------------------------
# RRF fusion (Maki F1: TRUE Reciprocal Rank Fusion)
# ---------------------------------------------------------------------------

def _order_recency_within_trust_tiers(fused: list[dict], tier_scores: list[float]) -> list[dict]:
    """ISS-RECENCYVSTRUST-9.13.0-P3-001: order `fused` so recency reorders only within a trust tier.

    `tier_scores[i]` is `fused[i]`'s relevance plus trust boost WITHOUT recency. Sorting by it fixes the SEQUENCE OF
    TIERS (which tier owns rank 1, 2, 3, ...); each tier's members are then ordered by their full score
    (`rrf_score`, recency included) and dealt, best first, into that tier's places. A tier's places never move, so
    recency cannot carry a chunk across a tier boundary. Stable: equal scores keep first-seen order."""
    order = sorted(range(len(fused)), key=lambda i: tier_scores[i], reverse=True)
    members: dict[str, list[dict]] = {}
    for i in order:
        members.setdefault(fused[i].get("trust", ""), []).append(fused[i])
    for tier in members.values():
        tier.sort(key=lambda x: x["rrf_score"], reverse=True)
    cursor = {tier: 0 for tier in members}
    result: list[dict] = []
    for i in order:
        tier = fused[i].get("trust", "")
        result.append(members[tier][cursor[tier]])
        cursor[tier] += 1
    return result


def rrf_fuse(
    bm25_results: list[dict],
    vector_results: list[dict],
    *,
    rrf_k: int = 60,
    trust: list[str],
    recency_half_life_days: float = 30.0,
    k: int | None = None,
    recency_weight: float = 0.001,
) -> list[dict]:
    """Fuse BM25 and vector results using TRUE Reciprocal Rank Fusion.

    ISS-RECALLRECENCY-9.13.0-001 (AMD10-145): `recency_weight` scales the recency bias. The default (0.001)
    keeps ad hoc queries in full-history relevance order; the session-start recall passes a larger weight so
    recency can change rank (it is the only caller that does).

    ISS-RECENCYVSTRUST-9.13.0-P3-001 (AMD10-145 round 2, Gojo ruling): recency may reorder results only WITHIN a
    trust tier. At equal relevance the trust order (trusted, then semi, then untrusted) holds whatever the ages: the
    order of the tiers across the list is fixed by relevance plus the trust boost alone, and recency then decides
    which of a tier's members takes each of that tier's places. Without this a recent semi chunk beat an older
    trusted one, because a recall-sized recency weight (0.05) outweighs the trust boost (0.01).

    Maki F1: TRUE RRF formula (not min-max normalization):
        rrf_score(id) = sum over lists L of: 1 / (rrf_k + rank_in_L(id))
    where ranks are 1-indexed.

    Steps:
      1. Apply trust filter to BOTH input lists (SEC-GRAPH-006: filter BEFORE dedup).
      2. Compute RRF score for each ref_id across both ranked lists.
      3. Apply small additive recency bias and trust boost AFTER RRF.
      4. Dedup by ref_id (keeping highest-scored entry after trust filter).
      5. Sort descending by final score.
      6. SEC-GRAPH-003: scan text_preview for secrets; replace with redaction marker.

    SEC-GRAPH-006: trust filter is applied BEFORE deduplication to prevent a
    scenario where an untrusted chunk and a trusted chunk sharing the same ref_id
    could result in the untrusted chunk surviving dedup.
    """
    trust_set = set(trust)

    def _apply_trust(results: list[dict]) -> list[dict]:
        return [r for r in results if r.get("trust") in trust_set]

    # SEC-GRAPH-006: filter BEFORE dedup
    filtered_bm25 = _apply_trust(bm25_results)
    filtered_vector = _apply_trust(vector_results)

    # Compute RRF scores
    scores: dict[str, float] = {}
    best_result: dict[str, dict] = {}  # id → best (first-seen) result dict

    for rank_0, result in enumerate(filtered_bm25):
        rid = result["id"]
        rank = rank_0 + 1  # 1-indexed
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (rrf_k + rank)
        if rid not in best_result:
            best_result[rid] = result

    for rank_0, result in enumerate(filtered_vector):
        rid = result["id"]
        rank = rank_0 + 1
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (rrf_k + rank)
        if rid not in best_result:
            best_result[rid] = result

    # Compose final results with additive boosts
    fused: list[dict] = []
    tier_scores: list[float] = []  # relevance + trust boost, NO recency: fixes the order of the tiers
    for rid, base_score in scores.items():
        result = dict(best_result[rid])
        recency = _recency_bias(result.get("recorded_date", ""), half_life_days=recency_half_life_days)
        t_boost = _trust_boost(result.get("trust", ""))
        final_score = base_score + recency * recency_weight + t_boost  # default weight: tiny, rarely flips ranks
        result["rrf_score"] = final_score
        tier_scores.append(base_score + t_boost)

        # SEC-GRAPH-003: scan text_preview for secrets
        text = result.get("text", "")
        if _contains_secret(text):
            result["text"] = _REDACTION_MARKER

        fused.append(result)

    fused = _order_recency_within_trust_tiers(fused, tier_scores)

    if k is not None:
        fused = fused[:k]

    return fused


# ---------------------------------------------------------------------------
# Cache subcommand helpers (brain cache status / clear)
# ---------------------------------------------------------------------------

def cache_status(store: "Store") -> dict:
    """Return cache statistics from cortex_query_cache.

    Returns: { "total_entries": int, "expired_entries": int, "active_entries": int }
    """
    store.init_schema()
    if store._active_schema < 3:
        return {"total_entries": 0, "expired_entries": 0, "active_entries": 0}
    now_str = datetime.now(timezone.utc).isoformat()
    with store.connect() as conn:
        total = int(conn.execute("SELECT COUNT(*) FROM cortex_query_cache").fetchone()[0])
        expired = int(conn.execute(
            "SELECT COUNT(*) FROM cortex_query_cache WHERE expires_at <= ?",
            (now_str,),
        ).fetchone()[0])
    return {
        "total_entries": total,
        "expired_entries": expired,
        "active_entries": total - expired,
    }


def cache_clear(store: "Store") -> int:
    """Delete ALL entries from cortex_query_cache. Returns rows deleted."""
    store.init_schema()
    if store._active_schema < 3:
        return 0
    with store.connect() as conn:
        cur = conn.execute("DELETE FROM cortex_query_cache")
        return int(cur.rowcount or 0)


def run_cache_command(store: "Store", cache_cmd: str) -> dict:
    """`brain cache status|clear` compute (WI-13/WI-15 origin, v9.6.0; relocated
    UI-01c, v9.13.0).

    store.init_schema() + status/clear dispatch over the already-clean
    cache_status()/cache_clear() above. `cache_cmd` is taken as a typed string
    (not a raw `args` Namespace) per the compute/render ruling. Returns a
    typed dict tagged with `"cmd"` so brain.py's `_cache()` wrapper can
    dispatch its presentation without re-deriving which branch ran:
      status -> {"cmd": "status", "total_entries": int, "active_entries": int,
                 "expired_entries": int}
      clear  -> {"cmd": "clear", "deleted": int}
    Raises AssertionError for any other `cache_cmd` value -- an internal
    invariant violation (the real CLI's subcommand parser already constrains
    the allowed values), not a user-facing error, so it is not caught or
    rendered here; it was a bare `raise AssertionError(...)` in brain.py
    before relocation too.
    """
    store.init_schema()

    if cache_cmd == "status":
        stats = cache_status(store)
        return {"cmd": "status", **stats}

    if cache_cmd == "clear":
        deleted = cache_clear(store)
        return {"cmd": "clear", "deleted": deleted}

    raise AssertionError(f"Unknown cache_cmd: {cache_cmd!r}")


# ---------------------------------------------------------------------------
# UI-01b (v9.13.0): brain.py `_query` / `_query_state_notices` / `_build_query_store`
# compute relocation
# ---------------------------------------------------------------------------

def run_query(
    store: "Store",
    embedder: "Embedder",
    *,
    text: str,
    k: int,
    trust: list[str],
    hybrid: bool = False,
    no_cache: bool = False,
    rrf_k: int = 60,
    recency_half_life_days: float = 30.0,
    cache_ttl_seconds: int = 0,
) -> list[dict]:
    """UI-01b (v9.13.0): relocated compute half of brain.py's `_query()` CLI
    handler.

    Embeds `text` and returns the ranked result list -- vector search
    (`store.search`) or hybrid BM25+vector search (`store.hybrid_search`) per
    `hybrid`. Pure computation: no print/json.dumps calls, no CLI-argument
    Namespace coupling, no process-exit calls in this function's own source.
    The CLI wrapper (brain.py `_query()`) renders these results to
    stdout/JSON and appends post-result state notices (see
    `query_state_notices` below).
    """
    # An explicitly empty trust filter permits no matches. The store's
    # legacy default treats empty and unspecified filters alike.
    if trust == []:
        return []
    vector = embedder.embed(text)
    if hybrid:
        use_cache = (not no_cache) and (cache_ttl_seconds > 0)
        return store.hybrid_search(
            query_text=text,
            vector=vector,
            k=k,
            trust=trust,
            rrf_k=rrf_k,
            recency_half_life_days=recency_half_life_days,
            use_cache=use_cache,
            cache_ttl_seconds=cache_ttl_seconds,
        )
    return store.search(vector, k=k, trust=trust)


def query_state_notices(data_dir, results: list[dict], k: int, *, model_was_absent: bool) -> list[str]:
    """UI-01b (v9.13.0); relocated from brain.py's `_query_state_notices()`
    (already free of CLI-argument coupling -- direct relocation, no
    compute/render split needed).

    Return human-readable state notices for a completed query.

    Pure function -- never raises; each notice is a single descriptive string.
    Notices:
      model-download  -- embedding model was downloaded on first use (one-time cost).
      stale-index     -- index.lock present: index in-progress or interrupted.
      no-results      -- query returned no results.
      partial-result  -- query returned fewer results than requested.
    """
    notices: list[str] = []
    if model_was_absent:
        notices.append(
            "model-download: the embedding model was downloaded on first use (one-time)."
        )
    try:
        if (Path(data_dir) / "index.lock").exists():
            notices.append(
                "stale-index: an index operation is in progress or was interrupted; "
                "results may be stale."
            )
    except Exception:
        pass
    if not results:
        notices.append("no-results: nothing matched the query.")
    elif len(results) < (k or 0):
        notices.append(f"partial-result: returned {len(results)} of {k} requested.")
    return notices


def build_query_store(
    repo: Path,
    cfg: dict,
    *,
    allow_unsafe: bool = False,
    embedder_factory,
    store_factory,
) -> "tuple[Store, Embedder]":
    """UI-01b (v9.13.0); relocated from brain.py's `_build_query_store()`.

    Build and return (Store, Embedder) for query commands, hoisting the
    encryption-key resolution check (P3-ENC-3) BEFORE constructing the
    embedder so that a locked brain on a data command gets the clean
    exit-8 path without paying model-weight download / embedder init cost.
    Raises CortexKeyUnavailableError / OperationalError when the brain is
    inaccessible (propagated from `embedder_factory`/`store_factory` or the
    key-resolution call below).

    Destination note (brief's "or store.py if delegation clearly points
    there" escape hatch, documented per that instruction): the actual object
    construction -- reading `cfg["model"]`, resolving the model cache dir,
    deriving the vector dimension, wiring the encryption key into Store --
    lives in brain.py's `_embedder()`/`_store()`. Those are shared CLI-layer
    infrastructure used by roughly a dozen other brain.py commands (index,
    status, reset, export, ...), not just this one; relocating THEM is out of
    this tranche's 5-function scope and would be the drive-by refactor the
    brief explicitly forbids. Duplicating their construction logic here would
    violate DRY, and having this cortex/*.py module import brain.py (the
    top-level CLI entry point) would invert the intended brain.py -> cortex/*
    dependency direction. Instead, this function takes `embedder_factory` /
    `store_factory` as typed callables -- the CLI wrapper (brain.py
    `_build_query_store()`) supplies the concrete `_embedder`/`_store`
    functions, and what's actually relocated here is the real, testable
    business rule: the encryption-key-before-embedder ordering.
    """
    enc_cfg = cfg.get("encryption", {})
    if enc_cfg.get("enabled"):
        from . import crypto as _crypto
        from . import paths as _paths
        data_dir = _paths.data_dir(repo, cfg, allow_unsafe=allow_unsafe)
        _crypto.resolve_key(data_dir, allow_prompt=False)
    emb = embedder_factory(repo, cfg, allow_unsafe=allow_unsafe)
    store = store_factory(repo, cfg, emb, allow_unsafe=allow_unsafe)
    return store, emb
