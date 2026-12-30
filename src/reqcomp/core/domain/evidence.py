# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Structural validation of evidence against project-scoped parse snapshots."""

from collections.abc import Iterable

from .models import (
    DocumentRevision, Evidence, EvidenceTarget, ParseSnapshot, Project, SourceDocument,
)


class EvidenceCatalog:
    def __init__(self, project: Project) -> None:
        self.project = project
        self._documents: dict[str, SourceDocument] = {}
        self._revisions: dict[str, DocumentRevision] = {}
        self._snapshots: dict[str, ParseSnapshot] = {}
        self._targets: dict[str, dict[tuple[str, str], EvidenceTarget]] = {}
        self._evidence: dict[str, Evidence] = {}

    def add_document(self, document: SourceDocument) -> None:
        if document.project_id != self.project.id or document.id in self._documents:
            raise ValueError("document is outside the project or already registered")
        self._documents[document.id] = document

    def add_revision(self, revision: DocumentRevision) -> None:
        if revision.document_id not in self._documents or revision.id in self._revisions:
            raise ValueError("unknown document or existing immutable document revision")
        self._revisions[revision.id] = revision

    def add_snapshot(self, snapshot: ParseSnapshot, targets: Iterable[EvidenceTarget]) -> None:
        if snapshot.document_revision_id not in self._revisions or snapshot.id in self._snapshots:
            raise ValueError("unknown document revision or existing immutable parse snapshot")
        indexed = {}
        for target in targets:
            key = (target.target_type, target.target_id)
            if target.location.revision_id != snapshot.document_revision_id or key in indexed:
                raise ValueError("target belongs to another revision or is duplicated")
            indexed[key] = target
        self._snapshots[snapshot.id] = snapshot
        self._targets[snapshot.id] = indexed

    def snapshot(self, snapshot_id: str) -> ParseSnapshot:
        return self._snapshots[snapshot_id]

    def evidence(self, evidence_id: str) -> Evidence:
        return self._evidence[evidence_id]

    def check_reference(self, evidence: Evidence) -> None:
        if evidence.project_id != self.project.id:
            raise ValueError("evidence belongs to another project")
        revision = self._revisions.get(evidence.document_revision_id)
        snapshot = self._snapshots.get(evidence.parse_snapshot_id)
        if revision is None or revision.document_id != evidence.document_id:
            raise ValueError("evidence has an unknown or mismatched document revision")
        if snapshot is None or snapshot.document_revision_id != revision.id:
            raise ValueError("evidence has an unknown or mismatched parse snapshot")
        target = self._targets[snapshot.id].get((evidence.target_type, evidence.target_id))
        if target is None or target.location != evidence.location:
            raise ValueError("evidence target or source coordinates do not match the snapshot")
        if evidence.table is not None and evidence.table != target.table:
            raise ValueError("table coordinates do not match the target")
        if evidence.image_region and evidence.image_region.pixel_size != target.image_size:
            raise ValueError("image dimensions do not match the occurrence in the snapshot")
        text = target.text or ""
        if evidence.text_span:
            start, end = evidence.text_span.start, evidence.text_span.end
            if end > len(text) or (evidence.excerpt is not None and text[start:end] != evidence.excerpt):
                raise ValueError("excerpt or text span does not match the source text")
        elif evidence.excerpt is not None and evidence.excerpt not in text:
            raise ValueError("excerpt is missing from the source text")

    def add_evidence(self, evidence: Evidence) -> None:
        if evidence.id in self._evidence:
            raise ValueError("evidence ID already exists")
        self.check_reference(evidence)
        self._evidence[evidence.id] = evidence
