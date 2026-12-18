"""cortex.research -- brain-side domain functions for the Research
investigations/annotations vertical (v5 schema; T2.6 built the schema plus
validated write wrappers for two of the five operations this module wires;
T2.7-T2.10, `train_20260817T210601Z_cortex-ui-full-ship`, builds THIS module
-- the first `cortex.*` domain module for this vertical. `cortex_ui.facade.
research`'s own T2.5-era docstring stated the reason none existed yet
verbatim: "no UI-01-extracted `cortex.*` function exists for this row ...
Backends land with the Research Studio work in Phase 4." This task IS that
backend.

T2.14 EXTENSION (v9.13.0, same train, plan row "Comparisons + study-artifacts
facade fns + routes per T1.5 contracts (read+mutate classes)"): adds
comparisons + study-artifacts CRUD (`list_comparisons`/`get_comparison`/
`create_comparison`/`update_comparison`/`delete_comparison` and the mirrored
five for study artifacts), built against Nobara's design spec Sec3
(`docs/superpowers/specs/2026-08-17-nobara-cortexui-train-p1-design.md`) and
T2.6's committed schema-v5 migration + validated write wrappers
(`Store.create_research_comparison`/`create_research_study_artifact`).
`create_*` follow `annotate`'s own established pattern: check the parent
`investigation_id` exists FIRST (`get_investigation`, raising
`ResearchNotFoundError` BEFORE any write) -- research_comparisons/research_
study_artifacts are app-level-FK'd to research_investigations the SAME way
research_annotations already is (no SQL FOREIGN KEY constraint anywhere in
this schema, per `store.py`'s own v5 docstring). `list_*` follow `list_
annotations`'s own pattern identically (404 on an unknown investigation_id,
never a silent empty list). `get_*`/`update_*`/`delete_*` operate on the
comparison/artifact's OWN id (no investigation_id needed) -- there is no
dedicated `Store` method for list/get/update/delete of either entity (T2.6
only wrapped the two `create_*` writes), so this module reads/writes the v5
`research_comparisons`/`research_study_artifacts` tables directly via
`store.connect()`, extending the SAME "no dedicated wrapper -> read/write
directly" pattern this module's own T2.7-T2.10 section above already
established for `rename_investigation`/`archive_investigation`/`list_
investigations`.

HOMOGENEITY GAP (disclosed, flagged for Megumi review): `store.py`'s T2.6
`create_research_comparison` wrapper validates title/note/subject-COUNT
(2-8, PRC-P3-1) and, ONLY for `subject_type == "evidence"`, each subject's
`excerpt` bound -- but it never checks that every subject's KEY SHAPE
actually matches the declared `subject_type`. A caller could pass
`subject_type="evidence"` with an `entity`-shaped subject (`{"entity_id":
...}`, no `excerpt` key) and the store wrapper's own excerpt check would
simply never fire for that item -- the row would be written with a silently
mixed `subjects_json`, violating Nobara spec Sec3.1's own "never mixed"
invariant. `_validate_comparison_subject_shapes()` below closes this gap: an
EXACT key-set match against `_EVIDENCE_SNAPSHOT_FIELDS`/`_ENTITY_REF_FIELDS`
per subject_type, checked BEFORE `create_comparison`/`update_comparison`
call the store wrapper (which then re-validates count/title/note/excerpt
redundantly but harmlessly -- the SAME bound, not a second one).

STUDY-VIEW-ID MIRROR (disclosed judgment call, flagged for Megumi/Nobara
review): `StudyArtifact.source_view` (Nobara spec Sec3.2) must be one of the
seven `StudyViewId`s or `"freeform"` -- that closed set is defined in
TypeScript (`frontend/cortex-ui/src/screens/research-studio/studyViews.ts::
STUDY_VIEW_IDS`), which a Python backend module cannot import. `_STUDY_
VIEW_IDS` below is a hand-mirrored, hardcoded copy of that exact 7-value
list (verified against the live file at the time this task was written) --
a real drift risk if a future frontend task adds/renames a study view
without updating this constant. No existing cross-language single-source-of-
truth mechanism exists in this codebase to prevent that; flagged here rather
than silently assumed safe.

SHAPE -- mirrors `cortex.memory`'s/`cortex.retrieval`'s own established
convention: plain functions taking a `Store` (never a bare `Path`/db-file
argument) as their first positional argument, never importing `brain.py`
(Sec5.1 boundary, same as every other `cortex.*` domain module).

WRITE PATH -- two different sources, both validated, neither ad hoc:

  - `create_investigation`/`annotate` delegate to `store.py`'s own T2.6
    VALIDATED write wrappers (`create_research_investigation`/`add_research_
    annotation`), which themselves call the PRC-P3-1 `validate_research_*`
    bound helpers before every INSERT. This module adds no second validation
    path for those two fields -- `store.py`'s wrapper is the single source
    of truth for them.
  - `rename_investigation`/`archive_investigation`/`list_investigations`/
    `list_annotations`/`get_investigation` have NO dedicated `Store` method
    (T2.6 only wrapped create/annotate). Rather than leave these four
    operations unbuildable, this module reads/writes the v5 `research_
    investigations`/`research_annotations` tables directly via `store.
    connect()` -- the SAME established pattern `cortex.memory.propose_
    memories`/`cortex.memory.seed` and `cortex.retrieval`'s own cache
    helpers (`cortex/retrieval.py::_evict_expired_cache` et al.) already use
    for operations with no dedicated wrapper method. `rename_investigation`
    validates `title` directly via `store.py`'s own `validate_research_
    title` (the SAME bound `create_research_investigation` enforces) before
    its UPDATE, so title validation is identical regardless of which of the
    two write paths a caller reaches it through.

DISCLOSED JUDGMENT CALL (flagged for Megumi review): T2.7-T2.10's own
file-ownership boundary explicitly forbids editing `cortex/store.py` or its
migration framework. Since `store.py` has no dedicated wrapper method for
list/archive/rename, this module is a NEW file (not an edit to `store.py`)
that extends the SAME "read/write research_* tables via `store.connect()`
directly" pattern already established elsewhere in this package, rather than
inventing a parallel convention.

DOES NOT MODIFY brain.db's SQL FOREIGN KEY posture: `research_annotations.
investigation_id` is an APP-LEVEL reference only (brain.db has no SQL
FOREIGN KEY constraints anywhere in its schema -- `store.py`'s own v5 schema
docstring states this explicitly). `annotate`/`list_annotations` therefore
each check the investigation exists FIRST (`get_investigation`, raising
`ResearchNotFoundError` for an unknown id) before touching `research_
annotations` at all -- nothing at the database layer would otherwise reject
an annotation/annotation-history-read against a nonexistent investigation
id.

T3.34 EXTENSION (v9.13.0, same train, `IMPL-003` HIGH remediation --
"Investigation evidence references remain session-only"): adds
`add_evidence_ref`/`remove_evidence_ref`/`list_evidence_refs`, the domain
functions behind schema v6's new `research_evidence_refs` table (see
`store.py::_create_v6_schema`'s own docstring for the schema). A persisted
evidence reference is a named, investigation-scoped EvidenceSnapshot row --
the durable form of what `InvestigationWorkspace.tsx`'s `pinnedEvidence`
prop previously held only in React state (Toji 2026-08-19 delta-audit
finding `IMPL-003`, `frontend/cortex-ui/src/screens/research-studio/
InvestigationWorkspace.tsx:19-25,124-155`; `ResearchStudioScreen.tsx:64-72,
126-134`).

PROVENANCE AND AUTHORIZATION (Megumi Station-3 review requirement, OWASP
A01/IDOR-class risk flagged for T3.34): this module is a single-owner-app
domain layer -- there is no per-record ownership column anywhere in this
schema (matches `research_investigations`/`research_comparisons`, neither of
which has one either) because Gate 0 (owner login, `cortex_ui.service.authz`)
is the ENTIRE authorization boundary for this whole Cortex UI install, not a
per-row check. The IDOR-shaped risk this module actually closes is
CROSS-INVESTIGATION reference leakage, not cross-owner leakage (there is only
one owner): `add_evidence_ref`/`remove_evidence_ref`/`list_evidence_refs` all
route through `get_investigation` (raising `ResearchNotFoundError` for an
unknown/wrong investigation_id) BEFORE touching `research_evidence_refs`,
and every SELECT/UPDATE/DELETE is scoped by `WHERE investigation_id = ?`
(list) or by the evidence_ref's own primary key (remove) with an explicit
existence check via `rowcount` -- an evidence_ref_id from investigation A can
never be listed under investigation B's id, and a caller can never probe for
the existence of an evidence_ref belonging to a DIFFERENT investigation by
supplying an arbitrary id (the removal path 404s identically whether the id
never existed or belongs elsewhere). The HTTP-layer half of "cannot reference
or read evidence they are not entitled to" (Gate 0 authentication + CSRF for
the mutate-class add/remove operations) is `cortex_ui/service/api/research.py`
's job, proven by `tests/cortex_ui/test_api_research.py`'s own
`TestAuthorizationGating`-pattern route tests -- this module proves the
DOMAIN-layer half (cross-investigation scoping), proven by `tests/cortex_ui/
test_facade_research.py`.

SOURCE BODIES STAY IN THE KNOWLEDGE STORE (governing design spec Sec9.2:
"[the profile/control store] does not ... duplicate selected source
bodies"; `AMD1` dispatch brief, verbatim): `excerpt` is a BOUNDED
(`validate_research_excerpt`, PRC-P3-1, `AMD1-P2-3` extension, <=2,000 chars)
citation-length snapshot captured at pin time -- the SAME EvidenceSnapshot
pattern `research_comparisons`'s evidence-typed subjects already use (Nobara
design spec Sec3.1's own "no evidence get-by-id capability today" rationale
applies here identically). The FULL indexed body (beyond this bounded
excerpt) is never copied into `research_evidence_refs` -- it stays exactly
where it already lives, `content`/`content_refs`, addressable via
`content_hash` (provenance) for a future re-query if ever needed.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .errors import SchemaMismatchError
from .store import (
    ResearchValidationError,
    validate_comparison_subjects,
    validate_research_excerpt,
    validate_research_note,
    validate_research_title,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .store import Store

__all__ = [
    "ResearchNotFoundError",
    "list_investigations",
    "get_investigation",
    "create_investigation",
    "archive_investigation",
    "rename_investigation",
    "annotate",
    "get_annotation",
    "list_annotations",
    "list_comparisons",
    "get_comparison",
    "create_comparison",
    "update_comparison",
    "delete_comparison",
    "list_study_artifacts",
    "get_study_artifact",
    "create_study_artifact",
    "update_study_artifact",
    "delete_study_artifact",
    "add_evidence_ref",
    "get_evidence_ref",
    "remove_evidence_ref",
    "list_evidence_refs",
]

# T2.14 -- Sec3.1 (Comparison): the two closed subject shapes, discriminated
# by `subject_type`. EXACT key-set match (see module docstring's HOMOGENEITY
# GAP section) -- a subject dict with extra or missing keys for its
# comparison's declared subject_type is rejected outright, never coerced.
_EVIDENCE_SNAPSHOT_FIELDS = frozenset({"source_path", "line_start", "line_end", "trust", "excerpt"})
_ENTITY_REF_FIELDS = frozenset({"entity_id"})
_COMPARISON_SUBJECT_TYPES = ("evidence", "entity")

# Mirrors `store.py`'s own canonical trust-label set (its v1 schema CHECK
# constraint, `store.py` lines ~1011/1306/2430: "CHECK(trust IN ('trusted',
# 'semi', 'untrusted'))") -- hardcoded here rather than imported, since
# `store.py` exposes no public `TRUST_LEVELS` constant of its own to import.
_TRUST_LEVELS = ("trusted", "semi", "untrusted")

# T2.14 -- Sec3.2 (Study Artifact): mirrored from `studyViews.ts::STUDY_
# VIEW_IDS` (see module docstring's STUDY-VIEW-ID MIRROR section -- a
# disclosed, hand-maintained cross-language copy, not a shared source).
_STUDY_VIEW_IDS = (
    "timeline",
    "entity-map",
    "provenance-chain",
    "concept-cluster",
    "conflict-comparison",
    "unanswered-questions",
    "knowledge-gap",
)
_STUDY_ARTIFACT_SOURCE_VIEWS = _STUDY_VIEW_IDS + ("freeform",)


class ResearchNotFoundError(Exception):
    """Raised when an operation targets an `investigation_id` (or, for
    `get_annotation`, an `annotation_id`) with no corresponding row.
    `get_investigation`/`archive_investigation`/`rename_investigation`/
    `annotate`/`get_annotation`/`list_annotations` all raise this for an
    unknown id.

    Deliberately a plain `Exception` subclass, NOT a `cortex.errors.
    CortexError` (this package's CLI-exit-code family) -- matching
    `cortex_ui.facade.retrieval.InputAuthorizationError`'s own established
    precedent for a domain-specific condition whose HTTP mapping belongs to
    the SERVICE layer, not the CLI exit-code registry: `cortex_ui/service/
    api/research.py` catches this directly and maps it to `ErrorCode.
    RESOURCE_NOT_FOUND`, the same way that module's sibling `retrieval.py::
    _input` catches `InputAuthorizationError` and maps it to
    `CAPABILITY_DENIED`, BEFORE the generic `map_cortex_exception_to_error_
    code()` catch-all ever sees it (which has no `RESOURCE_NOT_FOUND` branch
    and would otherwise misclassify this as `INTERNAL_FAILURE`)."""

    def __init__(self, entity_id: str) -> None:
        super().__init__(f"no research row with id {entity_id!r}")
        self.entity_id = entity_id


def _row_to_investigation(row) -> dict:
    return {
        "id": row["investigation_id"],
        "title": row["title"],
        "archived": bool(row["archived"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_annotation(row) -> dict:
    return {
        "id": row["annotation_id"],
        "investigation_id": row["investigation_id"],
        "body": row["body"],
        "created_at": row["created_at"],
        "actor": row["actor"],
    }


def _require_schema_v5(store: "Store", *, operation: str) -> None:
    """Same fail-closed guard `store.py`'s own T2.6 wrapper methods already
    enforce for create/annotate (`if self._active_schema < 5: raise
    SchemaMismatchError(...)`), applied here to the four operations this
    module implements without a dedicated `Store` method. Reads `store.
    _active_schema` -- the SAME established external-read precedent `cortex/
    retrieval.py`'s own cache helpers (`_evict_expired_cache` et al.)
    already use for a domain module reading this attribute post-`init_
    schema()`."""
    store.init_schema()
    if store._active_schema < 5:
        raise SchemaMismatchError(
            f"{operation} requires schema v5; run migrate_v4_to_v5() first."
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Investigations
# ---------------------------------------------------------------------------


def list_investigations(store: "Store", *, include_archived: bool = False) -> list[dict]:
    """List investigations, most-recently-updated first. `include_archived
    =False` (default) hides archived investigations -- matches `cortex_ui.
    facade.research.ListInvestigationsRequest.include_archived`'s own
    default."""
    _require_schema_v5(store, operation="list_investigations")
    with store.connect() as conn:
        if include_archived:
            rows = conn.execute(
                "SELECT investigation_id, title, archived, created_at, updated_at "
                "FROM research_investigations ORDER BY updated_at DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT investigation_id, title, archived, created_at, updated_at "
                "FROM research_investigations WHERE archived = 0 ORDER BY updated_at DESC"
            ).fetchall()
    return [_row_to_investigation(row) for row in rows]


def get_investigation(store: "Store", investigation_id: str) -> dict:
    """Fetch one investigation by id -- the single existence-check
    `archive_investigation`/`rename_investigation`/`annotate`/`list_
    annotations` all reuse (directly or via their own UPDATE's `rowcount`).
    Raises `ResearchNotFoundError` for an unknown id."""
    _require_schema_v5(store, operation="get_investigation")
    with store.connect() as conn:
        row = conn.execute(
            "SELECT investigation_id, title, archived, created_at, updated_at "
            "FROM research_investigations WHERE investigation_id = ?",
            (investigation_id,),
        ).fetchone()
    if row is None:
        raise ResearchNotFoundError(investigation_id)
    return _row_to_investigation(row)


def create_investigation(store: "Store", title: str) -> dict:
    """Create a new investigation -- delegates to `store.py`'s T2.6
    VALIDATED write wrapper (`create_research_investigation`, which itself
    calls `validate_research_title` and raises `SchemaMismatchError` on a
    pre-v5 DB -- this function adds no second guard for either)."""
    inv_id = store.create_research_investigation(title)
    return get_investigation(store, inv_id)


def archive_investigation(store: "Store", investigation_id: str) -> dict:
    """Archive (soft-delete) an investigation: `archived = 1`. Existence is
    checked via the UPDATE's own `rowcount` (a single round-trip) rather
    than a separate existence SELECT followed by an UPDATE -- raises
    `ResearchNotFoundError` for an unknown id."""
    _require_schema_v5(store, operation="archive_investigation")
    now = _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE research_investigations SET archived = 1, updated_at = ? "
            "WHERE investigation_id = ?",
            (now, investigation_id),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(investigation_id)
        conn.execute("COMMIT")
    return get_investigation(store, investigation_id)


def rename_investigation(store: "Store", investigation_id: str, title: str) -> dict:
    """Rename an investigation -- D4 (governing plan row, verbatim):
    "research.rename is BUILT (not disabled+explained): small CRUD op on the
    new table." A plain `title` UPDATE against `research_investigations`, no
    separate rename table/column, matching `store.py`'s own v5 schema
    docstring: "D4: rename is the `title` UPDATE path; no separate rename
    table/column needed." `title` is validated via `validate_research_
    title` -- the SAME PRC-P3-1 bound `store.py`'s `create_research_
    investigation` wrapper already enforces at creation -- BEFORE the
    UPDATE. Raises `ResearchNotFoundError` for an unknown id (checked via
    the UPDATE's own `rowcount`, same pattern as `archive_investigation`)."""
    _require_schema_v5(store, operation="rename_investigation")
    title = validate_research_title(title)
    now = _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE research_investigations SET title = ?, updated_at = ? "
            "WHERE investigation_id = ?",
            (title, now, investigation_id),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(investigation_id)
        conn.execute("COMMIT")
    return get_investigation(store, investigation_id)


# ---------------------------------------------------------------------------
# Annotations
# ---------------------------------------------------------------------------


def get_annotation(store: "Store", annotation_id: str) -> dict:
    _require_schema_v5(store, operation="get_annotation")
    with store.connect() as conn:
        row = conn.execute(
            "SELECT annotation_id, investigation_id, body, created_at, actor "
            "FROM research_annotations WHERE annotation_id = ?",
            (annotation_id,),
        ).fetchone()
    if row is None:
        raise ResearchNotFoundError(annotation_id)
    return _row_to_annotation(row)


def annotate(
    store: "Store", investigation_id: str, body: "str | None", *, actor: "str | None" = None
) -> dict:
    """Append an owner annotation to an investigation -- delegates to
    `store.py`'s T2.6 VALIDATED write wrapper (`add_research_annotation`,
    which itself calls `validate_research_annotation_body`). Existence of
    `investigation_id` is checked FIRST (`get_investigation`, raising
    `ResearchNotFoundError` BEFORE any write) -- see module docstring's
    "DOES NOT MODIFY brain.db's SQL FOREIGN KEY posture" section for why
    this module, not the database, owns that check. Returns the newly
    created annotation (not the investigation -- `cortex_ui.facade.research.
    annotate` re-fetches the investigation separately for its own envelope,
    keeping this function's return value unambiguous)."""
    get_investigation(store, investigation_id)  # raises ResearchNotFoundError first
    ann_id = store.add_research_annotation(investigation_id, body, actor=actor)
    return get_annotation(store, ann_id)


def list_annotations(store: "Store", investigation_id: str) -> list[dict]:
    """Annotation history for one investigation, oldest first (a
    chronological "history" reading order). This is the read side of the
    plan row's mandated "annotation-history read (reload-persistent)" test:
    a fresh `Store`/facade resolution against the SAME `db_path` must return
    every annotation a prior write committed (annotations are written via a
    real, committed SQL transaction -- see `annotate` above -- so they
    outlive the writing `Store` instance/process by construction, not by any
    special-cased caching this function would need to bypass).

    Raises `ResearchNotFoundError` if `investigation_id` itself does not
    exist -- never silently returns an empty list for a typo'd id, which
    would be indistinguishable from the correct "investigation exists, has
    zero annotations" case."""
    get_investigation(store, investigation_id)  # 404s on an unknown investigation
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT annotation_id, investigation_id, body, created_at, actor "
            "FROM research_annotations WHERE investigation_id = ? ORDER BY created_at ASC",
            (investigation_id,),
        ).fetchall()
    return [_row_to_annotation(row) for row in rows]


# ---------------------------------------------------------------------------
# T2.14: Comparisons (Nobara design spec Sec3.1) -- see module docstring's
# T2.14 EXTENSION / HOMOGENEITY GAP sections.
# ---------------------------------------------------------------------------


def _row_to_comparison(row) -> dict:
    return {
        "id": row["id"],
        "investigation_id": row["investigation_id"],
        "title": row["title"],
        "subject_type": row["subject_type"],
        "subjects": json.loads(row["subjects_json"]),
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _validate_subject_type(subject_type: str) -> str:
    if subject_type not in _COMPARISON_SUBJECT_TYPES:
        raise ResearchValidationError(
            f"subject_type must be one of {_COMPARISON_SUBJECT_TYPES!r} (got {subject_type!r})"
        )
    return subject_type


def _validate_comparison_subject_shapes(subject_type: str, subjects: list) -> list:
    """Closes the HOMOGENEITY GAP documented in this module's own docstring:
    `store.py`'s T2.6 wrapper never checks that every subject's key shape
    matches the comparison's declared `subject_type`. Each subject's key set
    must EXACTLY match the expected shape for `subject_type` -- an item with
    extra, missing, or swapped keys (e.g. an entity ref smuggled into an
    evidence-typed comparison) is rejected, never silently coerced or
    dropped. Value-level checks are also done here (not left to the SQL
    layer, which has no way to express them): `source_path` non-empty,
    `line_start`/`line_end` integers with a sane range, `trust` one of the
    closed set, `excerpt`/`entity_id` the right primitive type. `excerpt`'s
    own length/charset bound is still `store.py`'s `validate_research_
    excerpt`'s job (called from `create_comparison`/`update_comparison`
    below, matching `store.py`'s own `create_research_comparison`'s
    per-subject excerpt validation, so the bound is enforced identically
    regardless of which of the two call paths reaches it)."""
    expected_fields = _EVIDENCE_SNAPSHOT_FIELDS if subject_type == "evidence" else _ENTITY_REF_FIELDS
    for idx, subject in enumerate(subjects):
        if not isinstance(subject, dict):
            raise ResearchValidationError(f"subjects[{idx}] must be an object, got {type(subject).__name__}")
        actual_fields = frozenset(subject.keys())
        if actual_fields != expected_fields:
            raise ResearchValidationError(
                f"subjects[{idx}] has the wrong shape for subject_type={subject_type!r}: "
                f"expected exactly the keys {sorted(expected_fields)}, got {sorted(actual_fields)} "
                "(homogeneity invariant -- a comparison holds either evidence snapshots or entity "
                "refs, never a mix; Nobara design spec Sec3.1)"
            )
        if subject_type == "evidence":
            if not isinstance(subject["source_path"], str) or not subject["source_path"]:
                raise ResearchValidationError(f"subjects[{idx}].source_path must be a non-empty string")
            line_start, line_end = subject["line_start"], subject["line_end"]
            if isinstance(line_start, bool) or not isinstance(line_start, int):
                raise ResearchValidationError(f"subjects[{idx}].line_start must be an integer")
            if isinstance(line_end, bool) or not isinstance(line_end, int):
                raise ResearchValidationError(f"subjects[{idx}].line_end must be an integer")
            if line_start < 0 or line_end < line_start:
                raise ResearchValidationError(f"subjects[{idx}] has an invalid line range")
            if subject["trust"] not in _TRUST_LEVELS:
                raise ResearchValidationError(f"subjects[{idx}].trust must be one of {_TRUST_LEVELS!r}")
            if not isinstance(subject["excerpt"], str):
                raise ResearchValidationError(f"subjects[{idx}].excerpt must be a string")
            validate_research_excerpt(subject["excerpt"], field=f"subjects[{idx}].excerpt")
        else:  # entity
            if not isinstance(subject["entity_id"], str) or not subject["entity_id"]:
                raise ResearchValidationError(f"subjects[{idx}].entity_id must be a non-empty string")
    return subjects


def list_comparisons(store: "Store", investigation_id: str) -> list[dict]:
    """Comparisons for one investigation, most-recently-updated first.
    Raises `ResearchNotFoundError` if `investigation_id` itself does not
    exist -- matches `list_annotations`'s own established pattern (never a
    silent empty list for a typo'd id)."""
    get_investigation(store, investigation_id)  # 404s on an unknown investigation
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, investigation_id, title, subject_type, subjects_json, note,"
            " created_at, updated_at FROM research_comparisons"
            " WHERE investigation_id = ? ORDER BY updated_at DESC",
            (investigation_id,),
        ).fetchall()
    return [_row_to_comparison(row) for row in rows]


def get_comparison(store: "Store", comparison_id: str) -> dict:
    _require_schema_v5(store, operation="get_comparison")
    with store.connect() as conn:
        row = conn.execute(
            "SELECT id, investigation_id, title, subject_type, subjects_json, note,"
            " created_at, updated_at FROM research_comparisons WHERE id = ?",
            (comparison_id,),
        ).fetchone()
    if row is None:
        raise ResearchNotFoundError(comparison_id)
    return _row_to_comparison(row)


def create_comparison(
    store: "Store",
    investigation_id: str,
    title: str,
    subject_type: str,
    subjects: list,
    note: "str | None" = None,
) -> dict:
    """Create a Comparison -- checks `investigation_id` exists FIRST
    (`get_investigation`, raising `ResearchNotFoundError` BEFORE any write,
    matching `annotate`'s own established pattern), then validates
    `subject_type` and the homogeneity/shape invariant (this module's own
    job, see HOMOGENEITY GAP), then delegates the actual INSERT to `store.
    py`'s T2.6 VALIDATED write wrapper (`create_research_comparison`, which
    re-validates title/note/count/excerpt -- the SAME bounds, not a second
    set)."""
    get_investigation(store, investigation_id)  # raises ResearchNotFoundError first
    subject_type = _validate_subject_type(subject_type)
    subjects = validate_comparison_subjects(subjects)
    subjects = _validate_comparison_subject_shapes(subject_type, subjects)
    cmp_id = store.create_research_comparison(investigation_id, title, subject_type, subjects, note)
    return get_comparison(store, cmp_id)


def update_comparison(
    store: "Store",
    comparison_id: str,
    *,
    title: "str | None" = None,
    note: "str | None" = None,
    subjects: "list | None" = None,
) -> dict:
    """Partial update -- `title`/`note`/`subjects` are each independently
    optional (`None` means "leave unchanged", per Sec3.1's own CRUD
    contract: "update(id, {title?, note?, subjects?})"). `subject_type` is
    NOT a field on this operation at all (Sec3.1: "fixed per comparison,
    never mixed") -- a replacement `subjects` list, if given, is shape-
    checked against the EXISTING comparison's own `subject_type` (fetched
    via `get_comparison` below), so a caller can never smuggle a type change
    through a `subjects` replacement."""
    existing = get_comparison(store, comparison_id)  # raises ResearchNotFoundError first
    new_title = existing["title"] if title is None else validate_research_title(title)
    new_note = existing["note"] if note is None else validate_research_note(note)
    if subjects is None:
        new_subjects = existing["subjects"]
    else:
        new_subjects = validate_comparison_subjects(subjects)
        new_subjects = _validate_comparison_subject_shapes(existing["subject_type"], new_subjects)
    now = _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE research_comparisons SET title = ?, note = ?, subjects_json = ?, updated_at = ?"
            " WHERE id = ?",
            (new_title, new_note, json.dumps(new_subjects), now, comparison_id),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(comparison_id)
        conn.execute("COMMIT")
    return get_comparison(store, comparison_id)


def delete_comparison(store: "Store", comparison_id: str) -> None:
    """A real, permanent delete -- Sec3.4: "Delete (both entities): a
    lightweight inline popover confirm ... This cannot be undone," not a
    soft-delete/archive flag (that pattern is `research_investigations`'s
    own, unrelated `archived` column)."""
    _require_schema_v5(store, operation="delete_comparison")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM research_comparisons WHERE id = ?", (comparison_id,))
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(comparison_id)
        conn.execute("COMMIT")


# ---------------------------------------------------------------------------
# T2.14: Study Artifacts (Nobara design spec Sec3.2)
# ---------------------------------------------------------------------------


def _row_to_study_artifact(row) -> dict:
    row_ids_json = row["source_row_ids_json"]
    return {
        "id": row["id"],
        "investigation_id": row["investigation_id"],
        "title": row["title"],
        "source_view": row["source_view"],
        "content": row["content"],
        "source_row_ids": json.loads(row_ids_json) if row_ids_json is not None else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _validate_source_view(source_view: str) -> str:
    if source_view not in _STUDY_ARTIFACT_SOURCE_VIEWS:
        raise ResearchValidationError(
            f"source_view must be one of {_STUDY_ARTIFACT_SOURCE_VIEWS!r} (got {source_view!r})"
        )
    return source_view


def list_study_artifacts(store: "Store", investigation_id: str) -> list[dict]:
    """Study artifacts for one investigation, most-recently-updated first.
    Raises `ResearchNotFoundError` if `investigation_id` itself does not
    exist (matches `list_comparisons`'s/`list_annotations`'s own pattern)."""
    get_investigation(store, investigation_id)  # 404s on an unknown investigation
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, investigation_id, title, source_view, content, source_row_ids_json,"
            " created_at, updated_at FROM research_study_artifacts"
            " WHERE investigation_id = ? ORDER BY updated_at DESC",
            (investigation_id,),
        ).fetchall()
    return [_row_to_study_artifact(row) for row in rows]


def get_study_artifact(store: "Store", study_artifact_id: str) -> dict:
    _require_schema_v5(store, operation="get_study_artifact")
    with store.connect() as conn:
        row = conn.execute(
            "SELECT id, investigation_id, title, source_view, content, source_row_ids_json,"
            " created_at, updated_at FROM research_study_artifacts WHERE id = ?",
            (study_artifact_id,),
        ).fetchone()
    if row is None:
        raise ResearchNotFoundError(study_artifact_id)
    return _row_to_study_artifact(row)


def create_study_artifact(
    store: "Store",
    investigation_id: str,
    title: str,
    source_view: str,
    content: str,
    source_row_ids: "list[str] | None" = None,
) -> dict:
    """Create a Study Artifact -- checks `investigation_id` exists FIRST
    (matching `create_comparison`'s/`annotate`'s own established pattern),
    validates `source_view` against the closed set (this module's own job,
    see STUDY-VIEW-ID MIRROR), then delegates the INSERT to `store.py`'s T2.6
    VALIDATED write wrapper (`create_research_study_artifact`, which
    re-validates title/content -- the SAME bounds)."""
    get_investigation(store, investigation_id)  # raises ResearchNotFoundError first
    source_view = _validate_source_view(source_view)
    art_id = store.create_research_study_artifact(
        investigation_id, title, source_view, content, source_row_ids
    )
    return get_study_artifact(store, art_id)


def update_study_artifact(
    store: "Store",
    study_artifact_id: str,
    *,
    title: "str | None" = None,
    content: "str | None" = None,
) -> dict:
    """Partial update -- Sec3.2's own CRUD contract: "update(id, {title?,
    content?})". `source_view`/`source_row_ids` are NOT updatable (Sec3.2:
    `source_row_ids` is provenance captured once at save time, "not
    re-resolved or re-validated against live data on read" -- there is no
    contract-defined way to change it after creation either)."""
    existing = get_study_artifact(store, study_artifact_id)  # raises ResearchNotFoundError first
    new_title = existing["title"] if title is None else validate_research_title(title)
    new_content = (
        existing["content"] if content is None else validate_research_note(content, field="content")
    )
    now = _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE research_study_artifacts SET title = ?, content = ?, updated_at = ? WHERE id = ?",
            (new_title, new_content, now, study_artifact_id),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(study_artifact_id)
        conn.execute("COMMIT")
    return get_study_artifact(store, study_artifact_id)


def delete_study_artifact(store: "Store", study_artifact_id: str) -> None:
    """A real, permanent delete (Sec3.4) -- see `delete_comparison`'s own
    identical docstring rationale."""
    _require_schema_v5(store, operation="delete_study_artifact")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute("DELETE FROM research_study_artifacts WHERE id = ?", (study_artifact_id,))
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(study_artifact_id)
        conn.execute("COMMIT")


# ---------------------------------------------------------------------------
# T3.34: Persisted Evidence References (`IMPL-003` HIGH remediation) -- see
# module docstring's T3.34 EXTENSION / PROVENANCE AND AUTHORIZATION /
# SOURCE BODIES STAY IN THE KNOWLEDGE STORE sections.
# ---------------------------------------------------------------------------


def _require_schema_v6(store: "Store", *, operation: str) -> None:
    """Same fail-closed guard `_require_schema_v5` already provides for the
    v5 operations above, gating on schema v6 instead (`research_evidence_
    refs` did not exist before T3.34)."""
    store.init_schema()
    if store._active_schema < 6:
        raise SchemaMismatchError(
            f"{operation} requires schema v6; run migrate_v5_to_v6() first."
        )


def _row_to_evidence_ref(row) -> dict:
    return {
        "id": row["id"],
        "investigation_id": row["investigation_id"],
        "source_path": row["source_path"],
        "line_start": row["line_start"],
        "line_end": row["line_end"],
        "trust": row["trust"],
        "excerpt": row["excerpt"],
        "content_hash": row["content_hash"],
        "created_at": row["created_at"],
    }


def add_evidence_ref(
    store: "Store",
    investigation_id: str,
    source_path: str,
    line_start: int,
    line_end: int,
    trust: str,
    excerpt: str,
    content_hash: "str | None" = None,
) -> dict:
    """Persist an evidence reference (pin) against an investigation --
    checks `investigation_id` exists FIRST (`get_investigation`, raising
    `ResearchNotFoundError` BEFORE any write, matching `annotate`'s/`create_
    comparison`'s own established pattern -- see module docstring's
    PROVENANCE AND AUTHORIZATION section for why this is the cross-
    investigation half of this task's IDOR-class requirement), then
    delegates the actual INSERT to `store.py`'s T3.34 VALIDATED write
    wrapper (`create_research_evidence_ref`, which re-validates `trust`/
    `source_path`/line range/`excerpt` -- the SAME bounds, not a second
    set). Returns the newly created evidence reference."""
    get_investigation(store, investigation_id)  # raises ResearchNotFoundError first
    ref_id = store.create_research_evidence_ref(
        investigation_id, source_path, line_start, line_end, trust, excerpt, content_hash
    )
    return get_evidence_ref(store, ref_id)


def get_evidence_ref(store: "Store", evidence_ref_id: str) -> dict:
    """Fetch one evidence reference by id -- the single existence-check
    `add_evidence_ref`/`remove_evidence_ref` reuse. Raises
    `ResearchNotFoundError` for an unknown id."""
    _require_schema_v6(store, operation="get_evidence_ref")
    with store.connect() as conn:
        row = conn.execute(
            "SELECT id, investigation_id, source_path, line_start, line_end, trust,"
            " excerpt, content_hash, created_at FROM research_evidence_refs WHERE id = ?",
            (evidence_ref_id,),
        ).fetchone()
    if row is None:
        raise ResearchNotFoundError(evidence_ref_id)
    return _row_to_evidence_ref(row)


def remove_evidence_ref(store: "Store", investigation_id: str, evidence_ref_id: str) -> None:
    """A real, permanent delete (unpin) -- Sec3.4's own "this cannot be
    undone" precedent, matching `delete_comparison`'s/`delete_study_
    artifact`'s established shape.

    CROSS-INVESTIGATION SCOPING (module docstring's PROVENANCE AND
    AUTHORIZATION section): the DELETE is scoped by BOTH `id = ?` AND
    `investigation_id = ?` -- an `evidence_ref_id` that exists but belongs to
    a DIFFERENT investigation matches zero rows (`rowcount == 0`) and raises
    `ResearchNotFoundError` identically to an id that never existed at all.
    This is a deliberate, load-bearing choice: a two-argument signature
    (`investigation_id` required, not merely `evidence_ref_id`) makes it
    IMPOSSIBLE for a caller to unpin a reference by id alone without also
    proving which investigation they believe it belongs to -- the same
    "prove entitlement, don't just prove existence" shape `list_evidence_
    refs` below already establishes for reads."""
    _require_schema_v6(store, operation="remove_evidence_ref")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM research_evidence_refs WHERE id = ? AND investigation_id = ?",
            (evidence_ref_id, investigation_id),
        )
        if cur.rowcount == 0:
            conn.execute("ROLLBACK")
            raise ResearchNotFoundError(evidence_ref_id)
        conn.execute("COMMIT")


def list_evidence_refs(store: "Store", investigation_id: str) -> list[dict]:
    """Persisted evidence references for one investigation, oldest-pinned
    first (matches `list_annotations`'s own chronological "history" reading
    order). This is the read side of T3.34's own mandated "reload
    persistence" test: a fresh `Store`/facade resolution against the SAME
    `db_path` must return every evidence reference a prior write committed.

    Raises `ResearchNotFoundError` if `investigation_id` itself does not
    exist -- never silently returns an empty list for a typo'd id (matches
    `list_annotations`'s/`list_comparisons`'s own established pattern, and is
    itself part of this module's cross-investigation IDOR-class defense: a
    caller cannot distinguish "investigation exists, zero references" from
    "investigation doesn't exist" by probing this read path, because the
    latter is a 404, never an empty 200)."""
    # ISS-EVIDENCEREFSGUARD-9.13.0-001: `research_evidence_refs` exists only from schema v6, but
    # `get_investigation`'s own guard is a v5 check, so on a v5 brain the SELECT below used to leak a raw
    # `sqlite3.OperationalError: no such table`. Fail closed first, like every sibling evidence-ref operation.
    _require_schema_v6(store, operation="list_evidence_refs")
    get_investigation(store, investigation_id)  # 404s on an unknown investigation
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, investigation_id, source_path, line_start, line_end, trust,"
            " excerpt, content_hash, created_at FROM research_evidence_refs"
            " WHERE investigation_id = ? ORDER BY created_at ASC",
            (investigation_id,),
        ).fetchall()
    return [_row_to_evidence_ref(row) for row in rows]
