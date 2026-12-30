# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Immutable snapshots shared by the domain and its adapters."""

from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt,
    StringConstraints, model_serializer, model_validator,
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
UnitInterval = Annotated[float, Field(ge=0, le=1)]


def _relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or "\\" in value or ":" in value or path.as_posix() != value):
        raise ValueError("expected a normalized relative path")
    return value


RelativePath = Annotated[NonEmpty, AfterValidator(_relative_path)]


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")


class Project(Snapshot):
    id: NonEmpty
    name: NonEmpty


class SourceDocument(Snapshot):
    id: NonEmpty
    project_id: NonEmpty
    title: NonEmpty


class DocumentRevision(Snapshot):
    id: NonEmpty
    document_id: NonEmpty
    filename: NonEmpty
    sha256: Digest
    size_bytes: PositiveInt
    original_path: RelativePath | None = None


class ParseSnapshot(Snapshot):
    id: NonEmpty
    document_revision_id: NonEmpty
    adapter: NonEmpty
    artifact_path: RelativePath | None = None
    artifact_sha256: Digest | None = None


class SourceLocation(Snapshot):
    revision_id: NonEmpty
    part: NonEmpty
    path: tuple[NonNegativeInt, ...]
    ooxml_type: NonEmpty
    qualified_name: NonEmpty | None = None
    native_id: NonEmpty | None = None


class TablePosition(Snapshot):
    table_id: NonEmpty
    row_index: NonNegativeInt | None = None
    cell_id: NonEmpty | None = None
    grid_start: NonNegativeInt | None = None
    grid_span: PositiveInt | None = None

    @model_validator(mode="after")
    def check_cell(self):
        if self.cell_id is None:
            if self.grid_start is not None or self.grid_span is not None:
                raise ValueError("grid coordinates require a cell")
        elif None in (self.row_index, self.grid_start, self.grid_span):
            raise ValueError("a cell requires its row and grid coordinates")
        return self


class PixelSize(Snapshot):
    width: PositiveInt
    height: PositiveInt


class ImageRegion(Snapshot):
    frame: Literal["original_raster_top_left"] = "original_raster_top_left"
    pixel_size: PixelSize
    left: UnitInterval
    top: UnitInterval
    right: UnitInterval
    bottom: UnitInterval

    @model_validator(mode="after")
    def check_area(self):
        if self.left >= self.right or self.top >= self.bottom:
            raise ValueError("image region must have positive area")
        return self


class TextSpan(Snapshot):
    start: NonNegativeInt
    end: PositiveInt

    @model_validator(mode="after")
    def check_range(self):
        if self.start >= self.end:
            raise ValueError("text span must be nonempty")
        return self


class TargetType(StrEnum):
    ELEMENT = "DocumentElement"
    OCCURRENCE = "AssetOccurrence"


class EvidenceTarget(Snapshot):
    """Lookup data projected from an immutable parse snapshot."""

    target_type: TargetType
    target_id: NonEmpty
    location: SourceLocation
    text: str | None = None
    table: TablePosition | None = None
    image_size: PixelSize | None = None

    @model_validator(mode="after")
    def check_target(self):
        if self.target_type == TargetType.OCCURRENCE and self.text is not None:
            raise ValueError("an image occurrence does not carry element text")
        if self.target_type == TargetType.ELEMENT and self.image_size is not None:
            raise ValueError("image dimensions require an image occurrence")
        return self


class Evidence(Snapshot):
    id: NonEmpty
    project_id: NonEmpty
    document_id: NonEmpty
    document_revision_id: NonEmpty
    parse_snapshot_id: NonEmpty
    target_type: TargetType
    target_id: NonEmpty
    location: SourceLocation
    excerpt: Annotated[str, Field(min_length=1)] | None = None
    text_span: TextSpan | None = None
    table: TablePosition | None = None
    image_region: ImageRegion | None = None

    @model_validator(mode="after")
    def check_selector(self):
        if self.location.revision_id != self.document_revision_id:
            raise ValueError("source coordinates belong to a different document revision")
        if self.target_type == TargetType.OCCURRENCE:
            if self.excerpt is not None or self.text_span is not None:
                raise ValueError("an image occurrence does not support a text selector")
        elif self.image_region is not None:
            raise ValueError("image region requires an image occurrence")
        return self


class EvidenceRelation(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    CONTEXT = "context"


class EvidenceLink(Snapshot):
    evidence_id: NonEmpty
    relationship: EvidenceRelation
    note: NonEmpty | None = None
    source_alias: NonEmpty | None = None


class Provenance(StrEnum):
    EXPLICIT = "explicit"
    INFERRED = "inferred"
    PROPOSED = "proposed"
    HUMAN_SUPPLIED = "human_supplied"


class Assertion(Snapshot):
    id: NonEmpty
    text: NonEmpty
    provenance: Provenance
    evidence: tuple[EvidenceLink, ...] = ()

    @model_validator(mode="after")
    def check_evidence(self):
        if self.provenance in (Provenance.EXPLICIT, Provenance.INFERRED) and not self.evidence:
            raise ValueError("an explicit or inferred assertion requires evidence")
        return self


class EntityKind(StrEnum):
    REQUIREMENT = "requirement"
    RULE = "business_rule"
    CONSTRAINT = "constraint"
    ACCEPTANCE = "acceptance_criterion"
    QUESTION = "question"
    CONFLICT = "conflict"


class RevisionRef(Snapshot):
    project_id: NonEmpty
    kind: EntityKind
    entity_id: NonEmpty
    revision_id: NonEmpty


class Lineage(Snapshot):
    relation: Literal["merged_from", "split_from"]
    source: RevisionRef


class AnalysisArtifact(Snapshot):
    path: RelativePath
    sha256: Digest


class HistoryRelationship(StrEnum):
    MODIFIED = "modified"
    SUPPLEMENTED = "supplemented"
    DUPLICATE = "duplicate"
    RETIREMENT_PROPOSED = "retirement_proposed"
    CONFLICT = "conflict"
    UNCERTAIN = "uncertain"


class HistoryFinding(Snapshot):
    relationship: HistoryRelationship
    historical: RevisionRef
    current: RevisionRef | None = None
    evidence_ids: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    reason: NonEmpty
    priority: Literal["normal", "high"] = "normal"


class AnalysisDiagnostic(Snapshot):
    message: NonEmpty
    severity: Literal["info", "warning", "error"]
    target_id: NonEmpty | None = None


class IngestReview(Snapshot):
    mode: Literal["independent_agent", "same_agent"]
    notes: NonEmpty
    history_review: NonEmpty


class IngestDetails(Snapshot):
    primary_snapshot_id: NonEmpty
    review: IngestReview
    findings: tuple[HistoryFinding, ...] = ()
    diagnostics: tuple[AnalysisDiagnostic, ...] = ()


class AnalysisRun(Snapshot):
    id: NonEmpty
    project_id: NonEmpty
    origin: Literal["model", "archived_model"]
    parse_snapshot_ids: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    artifacts: tuple[AnalysisArtifact, ...] = ()
    label: NonEmpty
    ingest: IngestDetails | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_ingest(self, serialize):
        body = serialize(self)
        if body.get("ingest") is None:
            body.pop("ingest", None)
        return body


class EntityRevision(Snapshot):
    """Subclasses carry the contents of one candidate or reviewed revision."""

    project_id: NonEmpty
    entity_id: NonEmpty
    revision_id: NonEmpty
    number: PositiveInt = 1
    previous: RevisionRef | None = None
    analysis_run_id: NonEmpty | None = None
    assertions: Annotated[tuple[Assertion, ...], Field(min_length=1)]
    related: tuple[RevisionRef, ...] = ()
    lineage: tuple[Lineage, ...] = ()
    kind: EntityKind

    @property
    def ref(self) -> RevisionRef:
        return RevisionRef(project_id=self.project_id, kind=self.kind,
                           entity_id=self.entity_id, revision_id=self.revision_id)

    def all_assertions(self) -> tuple[Assertion, ...]:
        return self.assertions

    @model_validator(mode="after")
    def check_revision(self):
        if (self.number == 1) != (self.previous is None):
            raise ValueError("exactly the first revision has no predecessor")
        claims = self.all_assertions()
        if len({claim.id for claim in claims}) != len(claims):
            raise ValueError("assertion IDs must be unique within the revision")
        if self.analysis_run_id and any(
            claim.provenance == Provenance.HUMAN_SUPPLIED for claim in claims
        ):
            raise ValueError("a model analysis cannot supply human assertions")
        refs = (*self.related, *(link.source for link in self.lineage))
        if any(ref.project_id != self.project_id or ref == self.ref for ref in refs):
            raise ValueError("related revisions must be distinct and in the same project")
        return self


class Requirement(EntityRevision):
    kind: Literal[EntityKind.REQUIREMENT] = EntityKind.REQUIREMENT
    title: NonEmpty


class StateTransition(Snapshot):
    subject: NonEmpty
    from_state: NonEmpty
    to_state: NonEmpty


class BehaviorBranch(Snapshot):
    assertion_id: NonEmpty
    kind: Literal["normal", "exception"]
    trigger: NonEmpty
    conditions: tuple[NonEmpty, ...] = ()
    outcome: NonEmpty
    transition: StateTransition | None = None


class BusinessRule(EntityRevision):
    kind: Literal[EntityKind.RULE] = EntityKind.RULE
    scope: NonEmpty | None = None
    branches: tuple[BehaviorBranch, ...] = ()

    @model_validator(mode="after")
    def check_branches(self):
        if {branch.assertion_id for branch in self.branches} - {claim.id for claim in self.assertions}:
            raise ValueError("each behavior branch requires an assertion in this rule")
        return self


class Constraint(EntityRevision):
    kind: Literal[EntityKind.CONSTRAINT] = EntityKind.CONSTRAINT
    scope: NonEmpty | None = None


class AcceptanceCriterion(EntityRevision):
    kind: Literal[EntityKind.ACCEPTANCE] = EntityKind.ACCEPTANCE
    verification_method: Assertion

    def all_assertions(self) -> tuple[Assertion, ...]:
        return (*self.assertions, self.verification_method)

    @model_validator(mode="after")
    def check_subject(self):
        if not any(ref.kind == EntityKind.REQUIREMENT for ref in self.related):
            raise ValueError("an acceptance criterion requires a related requirement revision")
        return self


class Question(EntityRevision):
    kind: Literal[EntityKind.QUESTION] = EntityKind.QUESTION
    reason: NonEmpty


class Conflict(EntityRevision):
    kind: Literal[EntityKind.CONFLICT] = EntityKind.CONFLICT
    # One assertion per documented position. A legacy summary can retain unassigned citations.
    sides: tuple[Assertion, ...] = ()

    def all_assertions(self) -> tuple[Assertion, ...]:
        return (*self.assertions, *self.sides)

    @model_validator(mode="after")
    def check_positions(self):
        if self.sides:
            if len(self.sides) < 2 or any(not side.evidence for side in self.sides):
                raise ValueError("a conflict requires at least two cited positions")
        if len({link.evidence_id for claim in self.all_assertions() for link in claim.evidence}) < 2:
            raise ValueError("a conflict requires at least two distinct evidence references")
        return self


Revision = Annotated[
    Requirement | BusinessRule | Constraint | AcceptanceCriterion | Question | Conflict,
    Field(discriminator="kind"),
]


class ReviewStatus(StrEnum):
    PENDING = "pending_review"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class ImplementationStatus(StrEnum):
    """Implementation coverage for one specific requirement revision."""

    UNKNOWN = "unknown"
    NOT_IMPLEMENTED = "not_implemented"
    PARTIALLY_IMPLEMENTED = "partially_implemented"
    IMPLEMENTED = "implemented"
    VERIFIED = "verified"
