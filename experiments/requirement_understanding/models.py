# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Pydantic output contract for the requirement-understanding experiment."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from reqcomp.adapters.parsing.models import SourceLocation

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Provenance = Literal["Explicit", "Inferred", "Proposed", "Unresolved"]
Status = Literal["pending_review", "confirmed", "rejected", "resolved"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceRef(StrictModel):
    target_type: Literal["DocumentElement", "AssetOccurrence"]
    target_id: NonEmpty
    document_id: NonEmpty
    revision_id: NonEmpty
    source_location: SourceLocation
    alias: NonEmpty
    medium: Literal["table", "text", "image"]
    excerpt: str | None = None
    observation: NonEmpty | None = None


class Entry(StrictModel):
    id: NonEmpty
    key: NonEmpty
    provenance: Provenance
    related_requirements: list[str] = Field(default_factory=list)


class SourcedEntry(Entry):
    source_evidence: list[EvidenceRef] = Field(min_length=1)
    status: Status = "pending_review"


class Requirement(SourcedEntry):
    title: NonEmpty
    description: NonEmpty
    confidence: float = Field(ge=0, le=1)


class BusinessRule(SourcedEntry):
    description: NonEmpty


class Constraint(SourcedEntry):
    description: NonEmpty


class AcceptanceCriterion(SourcedEntry):
    description: NonEmpty
    verification_method: NonEmpty


class Question(SourcedEntry):
    provenance: Literal["Unresolved"]
    question: NonEmpty
    reason: NonEmpty


class Conflict(Entry):
    description: NonEmpty
    conflicting_evidence: list[EvidenceRef] = Field(min_length=2)
    resolution_status: Status = "pending_review"


class ImageReview(StrictModel):
    evidence: EvidenceRef
    observation: NonEmpty
    role: NonEmpty


class SourceFinding(StrictModel):
    key: NonEmpty
    kind: NonEmpty
    description: NonEmpty
    provenance: Provenance
    source_evidence: list[EvidenceRef] = Field(min_length=1)
    related_hint: str | None = None


class ReviewDecision(StrictModel):
    key: NonEmpty
    kind: Literal[
        "omission", "clarification", "cross_section", "conflict",
        "scope_correction", "visual_limit",
    ]
    description: NonEmpty
    source_evidence: list[EvidenceRef] = Field(min_length=1)
    affected_entries: list[str] = Field(default_factory=list)


class RequirementAnalysis(StrictModel):
    requirements: list[Requirement]
    business_rules: list[BusinessRule]
    constraints: list[Constraint]
    acceptance_criteria: list[AcceptanceCriterion]
    questions: list[Question]
    conflicts: list[Conflict]
