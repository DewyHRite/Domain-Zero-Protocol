"""Cortex diagnostics computation helpers (Diagnostics domain).

UI-01c (v9.13.0): relocated from brain.py's CLI layer per the UI-01 domain
extraction audit (.superpowers/sdd/2026-08-09-cortex-ui-engineering-plan/
task-UI-01-report.md Sec3/Sec7 item 3). No dedicated Diagnostics module existed
prior to this (checked cortex/health.py and cortex/store.py first -- Health is
a distinct domain per the governing spec's Sec10 capability table, and
store.py's own dedup_report()/integrity_report()/engine_hash() are already the
real compute underneath these two brain.py handlers, so a new thin
Diagnostics-domain module is the correct home rather than folding into either).
Added to scripts/distro/publish-manifest.yaml in the same commit per the
Scope-1 manifest-completeness gate.

Both functions here are pure computation: zero print/sys.exit/argparse/
sys.argv. brain.py's `_dedup()` / `_doctor()` CLI wrappers (`brain dedup
--report` / `brain doctor`) call these and render the returned dicts to
stdout, preserving the exact schema-aware (v1/v2) presentation that existed
before this relocation.

Unlike UI-01b's `_status` (where compute and print were genuinely
interleaved), `_dedup` and `_doctor` were ALREADY thin brain.py-side glue over
cortex.store's own dedup_report()/integrity_report()/engine_hash() and
cortex.ingest's top_sources_by_chunks() -- the real computation already lived
in cortex/*.py. This relocation is a near-mechanical regrouping of those
existing calls into one typed dict per handler, matching the UI-01 report's
Sec4 `_gnogo` calibration note ("the actual computation already lives in
cortex/store.py; what remains in brain.py is mostly formatting").
"""
from __future__ import annotations

from .ingest import contains_secret, top_sources_by_chunks
from .store import Store, dedup_report, engine_hash, integrity_report


def build_dedup_report(store: Store) -> dict:
    """`brain dedup --report` compute (IMPL-003 / Phase 5 origin, relocated UI-01c).

    Thin relocation of the existing cortex.store.dedup_report() call with
    SEC-CORTEX-DIAG-003's secret-redactor (cortex.ingest.contains_secret)
    applied -- both already lived in cortex/*.py; only the glue moved here.
    Returns dedup_report()'s own schema-aware shape unchanged: v2
    (content-addressed) dicts carry `total_refs`; v1 (legacy) dicts carry
    `total_chunks` instead. brain.py's `_dedup()` wrapper dispatches on
    `"total_refs" in report` to render the correct presentation, exactly as
    it did when the dispatch and the report call lived in the same function.
    """
    return dedup_report(store, redactor=contains_secret)


def build_doctor_report(store: Store) -> dict:
    """`brain doctor` compute (IMPL-003 / Phase 5 origin, relocated UI-01c).

    Assembles the READ-ONLY health-check data -- schema-aware integrity
    report, trust distribution (nested inside `integrity`), top 5 indexed
    sources by chunk count, and the drift-detection engine hash -- into one
    typed dict. Zero print. brain.py's `_doctor()` wrapper renders the exact
    same presentation as before (schema-aware v1/v2 labels, the
    drift-detection disclaimer line), now reading from this dict instead of
    three separate inline calls.
    """
    return {
        "integrity": integrity_report(store),
        "top_sources": top_sources_by_chunks(store, n=5),
        "engine_hash": engine_hash(),
    }
