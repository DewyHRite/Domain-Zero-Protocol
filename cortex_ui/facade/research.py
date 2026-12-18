"""Facade: Research domain (governing Sec10 row: saved investigations CRUD,
evidence references, annotations, comparisons, study artifacts, conflict/gap
identification, notes/citation export).

T2.7-T2.10 (v9.13.0, `train_20260817T210601Z_cortex-ui-full-ship`, plan row
"Research CRUD wired real: list/create/archive/rename (D4)/annotate +
annotation-history read (reload-persistent)"): flips the T2.5-era typed
stubs below (`wired=False`, raising `stub_error`) to real, calling the NEW
`cortex.research` domain module this same task builds -- see that module's
own docstring for why it is new rather than reusing an extracted `cortex.*`
function (there was none to extract; the Research backend was genuinely
net-new, not merely un-wired, per this module's own prior T2.5-era
docstring: "no UI-01-extracted `cortex.*` function exists for this row").

TWO NEW CAPABILITIES beyond the four T2.5-era stubs:

  - `rename_investigation` -- D4 (governing plan row, verbatim): "research.
    rename is BUILT (not disabled+explained): small CRUD op on the new
    table." No T2.5-era stub existed for this verb at all;
    `frontend/cortex-ui/src/screens/research-studio/researchTransport.ts`'s
    own header (written before this task) explicitly disclosed inventing no
    `rename()` method for exactly that reason ("DISCLOSED GAP" section) --
    superseded by this task.
  - `list_annotations` -- the plan row's own mandated-test column names
    "annotation-history read (reload-persistent)" as real; `research
    Transport.ts`'s own header disclosed annotation history was "never
    returned by the server today" -- also superseded by this task.

CAPABILITY CLASSES (plan Sec0.2 ruling 1: investigation CRUD is ordinary
reversible `mutate`; listing/reading is `read`): `create_investigation`/
`archive_investigation`/`rename_investigation`/`annotate` are `mutate`;
`list_investigations`/`list_annotations` are `read`.

T2.14 EXTENSION (v9.13.0, same train, plan row "Comparisons + study-artifacts
facade fns + routes per T1.5 contracts (read+mutate classes)"): adds thin
wiring for the ten `cortex.research` comparisons/study-artifacts functions
this same task builds (see that module's own updated docstring for the real
domain logic, including the homogeneity-shape-check gap it closes).
`list_*`/`get_*` are `read`; `create_*`/`update_*`/`delete_*` are `mutate`
(same Sec6.3 ruling the investigation-CRUD functions above already apply --
these are ordinary reversible mutations, not `destructive`/`break_glass`,
matching Nobara design spec Sec3.4's own reasoning: "this is the owner's own
research data, deletion is low-stakes and recoverable-by-recreation").
`delete_comparison`/`delete_study_artifact` share one `DeleteResult`
envelope (`{"deleted": bool}`) rather than two near-identical dataclasses.

T3.34 EXTENSION (v9.13.0, same train, `IMPL-003` HIGH remediation --
"Investigation evidence references remain session-only"): adds thin wiring
for `add_evidence_ref`/`remove_evidence_ref`/`list_evidence_refs`, the three
`cortex.research` functions this same task builds against the NEW schema v6
`research_evidence_refs` table (see `store.py::_create_v6_schema`'s and
`cortex.research`'s own docstrings for the full schema/authorization
reasoning -- `AMD1-P1-1` binding: this table lives in `brain.db`, NOT
`control.db`, same D1 reasoning as every other research table).
`add_evidence_ref` is `mutate` (a new, reversible, owner-authored record);
`remove_evidence_ref` is `mutate` (permanent delete, matching `delete_
comparison`'s own `mutate`, not `destructive`, classification -- Nobara
design spec Sec3.4's "this is the owner's own research data ... low-stakes
and recoverable-by-recreation" reasoning applies identically here);
`list_evidence_refs` is `read`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cortex import research as _research
from cortex.research import ResearchNotFoundError as ResearchNotFoundError  # re-export, see below
from cortex.store import ResearchValidationError as ResearchValidationError  # re-export, see below

from . import capability, stub_error

_PHASE = "Phase 4 (Research Studio backend, plan Sec2 Phase 4)"

# ResearchNotFoundError/ResearchValidationError are re-exported here
# (imported with an explicit `as` alias so linters do not flag them as
# unused) so `cortex_ui/service/api/research.py` can import BOTH the facade
# request/result dataclasses AND these two domain-error types from this ONE
# module, mirroring `cortex_ui.facade.retrieval.InputAuthorizationError`'s
# own established precedent (that route module imports the exception
# straight from the facade module it is raised inside, never reaching into
# `cortex.repl`/`cortex.store` directly).


@dataclass(frozen=True)
class ListInvestigationsRequest:
    store: Any  # cortex.store.Store
    include_archived: bool = False


@dataclass(frozen=True)
class InvestigationListResult:
    investigations: list[dict]


@capability("read")
def list_investigations(request: ListInvestigationsRequest) -> InvestigationListResult:
    return InvestigationListResult(
        investigations=_research.list_investigations(
            request.store, include_archived=request.include_archived
        )
    )


@dataclass(frozen=True)
class CreateInvestigationRequest:
    store: Any  # cortex.store.Store
    title: str


@dataclass(frozen=True)
class InvestigationResult:
    investigation: dict


@capability("mutate")
def create_investigation(request: CreateInvestigationRequest) -> InvestigationResult:
    return InvestigationResult(
        investigation=_research.create_investigation(request.store, request.title)
    )


@dataclass(frozen=True)
class ArchiveInvestigationRequest:
    store: Any  # cortex.store.Store
    investigation_id: str


@capability("mutate")
def archive_investigation(request: ArchiveInvestigationRequest) -> InvestigationResult:
    return InvestigationResult(
        investigation=_research.archive_investigation(request.store, request.investigation_id)
    )


@dataclass(frozen=True)
class RenameInvestigationRequest:
    """T2.7-T2.10 NEW -- D4. See module docstring."""

    store: Any  # cortex.store.Store
    investigation_id: str
    title: str


@capability("mutate")
def rename_investigation(request: RenameInvestigationRequest) -> InvestigationResult:
    return InvestigationResult(
        investigation=_research.rename_investigation(
            request.store, request.investigation_id, request.title
        )
    )


@dataclass(frozen=True)
class AnnotateRequest:
    store: Any  # cortex.store.Store
    investigation_id: str
    annotation: str
    actor: "str | None" = None


@capability("mutate")
def annotate(request: AnnotateRequest) -> InvestigationResult:
    """Writes the annotation (`cortex.research.annotate`, 404s on an unknown
    `investigation_id` before writing anything) then re-fetches the
    investigation for this function's own `InvestigationResult` envelope --
    the annotation body/history itself is surfaced separately via `list_
    annotations` below, matching the T2.5-era `AnnotateRequest ->
    InvestigationResult` shape unchanged (no `researchTransport.ts` client
    contract is broken by this task)."""
    _research.annotate(request.store, request.investigation_id, request.annotation, actor=request.actor)
    return InvestigationResult(
        investigation=_research.get_investigation(request.store, request.investigation_id)
    )


@dataclass(frozen=True)
class ListAnnotationsRequest:
    """T2.7-T2.10 NEW -- the read side of "annotate + annotation-history
    read (reload-persistent)". See module docstring."""

    store: Any  # cortex.store.Store
    investigation_id: str


@dataclass(frozen=True)
class AnnotationListResult:
    annotations: list[dict]


@capability("read")
def list_annotations(request: ListAnnotationsRequest) -> AnnotationListResult:
    return AnnotationListResult(
        annotations=_research.list_annotations(request.store, request.investigation_id)
    )


# ---------------------------------------------------------------------------
# T2.14: Comparisons (Nobara design spec Sec3.1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ListComparisonsRequest:
    store: Any  # cortex.store.Store
    investigation_id: str


@dataclass(frozen=True)
class ComparisonListResult:
    comparisons: list[dict]


@capability("read")
def list_comparisons(request: ListComparisonsRequest) -> ComparisonListResult:
    return ComparisonListResult(
        comparisons=_research.list_comparisons(request.store, request.investigation_id)
    )


@dataclass(frozen=True)
class GetComparisonRequest:
    store: Any  # cortex.store.Store
    comparison_id: str


@dataclass(frozen=True)
class ComparisonResult:
    comparison: dict


@capability("read")
def get_comparison(request: GetComparisonRequest) -> ComparisonResult:
    return ComparisonResult(comparison=_research.get_comparison(request.store, request.comparison_id))


@dataclass(frozen=True)
class CreateComparisonRequest:
    store: Any  # cortex.store.Store
    investigation_id: str
    title: str
    subject_type: str
    subjects: list
    note: "str | None" = None


@capability("mutate")
def create_comparison(request: CreateComparisonRequest) -> ComparisonResult:
    return ComparisonResult(
        comparison=_research.create_comparison(
            request.store,
            request.investigation_id,
            request.title,
            request.subject_type,
            request.subjects,
            note=request.note,
        )
    )


@dataclass(frozen=True)
class UpdateComparisonRequest:
    """No `subject_type` field -- Sec3.1: "fixed per comparison, never
    mixed." See `cortex.research.update_comparison`'s own docstring."""

    store: Any  # cortex.store.Store
    comparison_id: str
    title: "str | None" = None
    note: "str | None" = None
    subjects: "list | None" = None


@capability("mutate")
def update_comparison(request: UpdateComparisonRequest) -> ComparisonResult:
    return ComparisonResult(
        comparison=_research.update_comparison(
            request.store,
            request.comparison_id,
            title=request.title,
            note=request.note,
            subjects=request.subjects,
        )
    )


@dataclass(frozen=True)
class DeleteComparisonRequest:
    store: Any  # cortex.store.Store
    comparison_id: str


@dataclass(frozen=True)
class DeleteResult:
    """Shared envelope for `delete_comparison`/`delete_study_artifact` --
    both entities delete permanently (Sec3.4), so both return the same
    trivial shape rather than two near-identical dataclasses."""

    deleted: bool


@capability("mutate")
def delete_comparison(request: DeleteComparisonRequest) -> DeleteResult:
    _research.delete_comparison(request.store, request.comparison_id)
    return DeleteResult(deleted=True)


# ---------------------------------------------------------------------------
# T2.14: Study Artifacts (Nobara design spec Sec3.2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ListStudyArtifactsRequest:
    store: Any  # cortex.store.Store
    investigation_id: str


@dataclass(frozen=True)
class StudyArtifactListResult:
    study_artifacts: list[dict]


@capability("read")
def list_study_artifacts(request: ListStudyArtifactsRequest) -> StudyArtifactListResult:
    return StudyArtifactListResult(
        study_artifacts=_research.list_study_artifacts(request.store, request.investigation_id)
    )


@dataclass(frozen=True)
class GetStudyArtifactRequest:
    store: Any  # cortex.store.Store
    study_artifact_id: str


@dataclass(frozen=True)
class StudyArtifactResult:
    study_artifact: dict


@capability("read")
def get_study_artifact(request: GetStudyArtifactRequest) -> StudyArtifactResult:
    return StudyArtifactResult(
        study_artifact=_research.get_study_artifact(request.store, request.study_artifact_id)
    )


@dataclass(frozen=True)
class CreateStudyArtifactRequest:
    store: Any  # cortex.store.Store
    investigation_id: str
    title: str
    source_view: str
    content: str
    source_row_ids: "list[str] | None" = None


@capability("mutate")
def create_study_artifact(request: CreateStudyArtifactRequest) -> StudyArtifactResult:
    return StudyArtifactResult(
        study_artifact=_research.create_study_artifact(
            request.store,
            request.investigation_id,
            request.title,
            request.source_view,
            request.content,
            source_row_ids=request.source_row_ids,
        )
    )


@dataclass(frozen=True)
class UpdateStudyArtifactRequest:
    """No `source_view`/`source_row_ids` fields -- Sec3.2's own CRUD
    contract only allows `title?`/`content?` on update. See `cortex.
    research.update_study_artifact`'s own docstring."""

    store: Any  # cortex.store.Store
    study_artifact_id: str
    title: "str | None" = None
    content: "str | None" = None


@capability("mutate")
def update_study_artifact(request: UpdateStudyArtifactRequest) -> StudyArtifactResult:
    return StudyArtifactResult(
        study_artifact=_research.update_study_artifact(
            request.store,
            request.study_artifact_id,
            title=request.title,
            content=request.content,
        )
    )


@dataclass(frozen=True)
class DeleteStudyArtifactRequest:
    store: Any  # cortex.store.Store
    study_artifact_id: str


@capability("mutate")
def delete_study_artifact(request: DeleteStudyArtifactRequest) -> DeleteResult:
    _research.delete_study_artifact(request.store, request.study_artifact_id)
    return DeleteResult(deleted=True)


# ---------------------------------------------------------------------------
# T3.34: Persisted Evidence References (`IMPL-003` HIGH remediation)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AddEvidenceRefRequest:
    """T3.34 NEW -- see module docstring."""

    store: Any  # cortex.store.Store
    investigation_id: str
    source_path: str
    line_start: int
    line_end: int
    trust: str
    excerpt: str
    content_hash: "str | None" = None


@dataclass(frozen=True)
class EvidenceRefResult:
    evidence_ref: dict


@capability("mutate")
def add_evidence_ref(request: AddEvidenceRefRequest) -> EvidenceRefResult:
    return EvidenceRefResult(
        evidence_ref=_research.add_evidence_ref(
            request.store,
            request.investigation_id,
            request.source_path,
            request.line_start,
            request.line_end,
            request.trust,
            request.excerpt,
            request.content_hash,
        )
    )


@dataclass(frozen=True)
class RemoveEvidenceRefRequest:
    """T3.34 NEW. `investigation_id` is REQUIRED (not merely `evidence_ref_
    id`) -- see `cortex.research.remove_evidence_ref`'s own docstring for why
    this two-argument shape is load-bearing for the cross-investigation
    authorization guarantee, not incidental."""

    store: Any  # cortex.store.Store
    investigation_id: str
    evidence_ref_id: str


@capability("mutate")
def remove_evidence_ref(request: RemoveEvidenceRefRequest) -> DeleteResult:
    _research.remove_evidence_ref(request.store, request.investigation_id, request.evidence_ref_id)
    return DeleteResult(deleted=True)


@dataclass(frozen=True)
class ListEvidenceRefsRequest:
    store: Any  # cortex.store.Store
    investigation_id: str


@dataclass(frozen=True)
class EvidenceRefListResult:
    evidence_refs: list[dict]


@capability("read")
def list_evidence_refs(request: ListEvidenceRefsRequest) -> EvidenceRefListResult:
    return EvidenceRefListResult(
        evidence_refs=_research.list_evidence_refs(request.store, request.investigation_id)
    )
