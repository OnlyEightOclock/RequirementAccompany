# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Append-only candidate and human review operations within one project."""

from collections.abc import Iterable
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from pydantic import AwareDatetime, TypeAdapter, model_validator

from .evidence import EvidenceCatalog
from .models import (
    AnalysisRun, EntityKind, NonEmpty, Project, ReviewStatus, Revision, RevisionRef, Snapshot,
)

ISSUES = frozenset({EntityKind.QUESTION, EntityKind.CONFLICT})
_revision_type = TypeAdapter(Revision)


def issue_is_open(kind: EntityKind, status: ReviewStatus, resolved: bool) -> bool:
    return kind in ISSUES and status in (ReviewStatus.PENDING, ReviewStatus.CONFIRMED) and not resolved


class ReviewAction(StrEnum):
    CONFIRM = "confirm"
    REJECT = "reject"
    CORRECT = "correct"
    RESOLVE = "resolve"
    SUPERSEDE = "supersede"
    RETIRE = "retire"


class ActorType(StrEnum):
    HUMAN = "human"
    MODEL = "model"
    SYSTEM = "system"


class ReviewActor(Snapshot):
    type: ActorType
    id: NonEmpty


class ReviewRecord(Snapshot):
    id: NonEmpty
    target: RevisionRef
    action: ReviewAction
    before: ReviewStatus
    after: ReviewStatus
    actor: ReviewActor
    at: AwareDatetime
    reason: NonEmpty
    replacements: tuple[RevisionRef, ...] = ()
    resolution: NonEmpty | None = None
    resolution_evidence_ids: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def check_transition(self):
        if self.actor.type != ActorType.HUMAN:
            raise ValueError("review actions require a human actor")
        allowed = {
            ReviewAction.CONFIRM: {(ReviewStatus.PENDING, ReviewStatus.CONFIRMED)},
            ReviewAction.REJECT: {(ReviewStatus.PENDING, ReviewStatus.REJECTED)},
            ReviewAction.CORRECT: {
                (ReviewStatus.PENDING, ReviewStatus.PENDING),
                (ReviewStatus.CONFIRMED, ReviewStatus.CONFIRMED),
            },
            ReviewAction.RESOLVE: {
                (ReviewStatus.PENDING, ReviewStatus.CONFIRMED),
                (ReviewStatus.CONFIRMED, ReviewStatus.CONFIRMED),
            },
            ReviewAction.SUPERSEDE: {(ReviewStatus.CONFIRMED, ReviewStatus.SUPERSEDED)},
            ReviewAction.RETIRE: {(ReviewStatus.CONFIRMED, ReviewStatus.SUPERSEDED)},
        }
        if (self.before, self.after) not in allowed[self.action]:
            raise ValueError("illegal review state transition")
        if self.action == ReviewAction.RESOLVE:
            if self.target.kind not in ISSUES or self.resolution is None:
                raise ValueError("resolution requires a question or conflict and a decision")
        elif self.resolution is not None or self.resolution_evidence_ids:
            raise ValueError("resolution data is only allowed when resolving an issue")
        if self.action == ReviewAction.CORRECT:
            if len(self.replacements) != 1 or self.replacements[0].entity_id != self.target.entity_id:
                raise ValueError("correction requires one new candidate of the same identity")
        elif (self.action == ReviewAction.SUPERSEDE) != bool(self.replacements):
            raise ValueError("superseding requires replacement revisions")
        if len(set(self.replacements)) != len(self.replacements) or any(
            ref == self.target or ref.project_id != self.target.project_id
            or ref.kind != self.target.kind for ref in self.replacements
        ):
            raise ValueError("replacements must be distinct revisions of the same kind in the project")
        return self


class ProjectDomain:
    """In-memory write boundary. The caller commits each operation atomically."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.sources = EvidenceCatalog(project)
        self._runs: dict[str, AnalysisRun] = {}
        self._revisions: dict[str, Revision] = {}
        self._latest: dict[tuple[EntityKind, str], Revision] = {}
        self._records: list[ReviewRecord] = []
        self._statuses: dict[RevisionRef, ReviewStatus] = {}
        self._confirmed: dict[tuple[EntityKind, str], RevisionRef] = {}
        self._previously_confirmed: set[tuple[EntityKind, str]] = set()
        self._resolutions: dict[RevisionRef, ReviewRecord] = {}

    @property
    def reviews(self) -> tuple[ReviewRecord, ...]:
        return tuple(self._records)

    def add_run(self, run: AnalysisRun) -> None:
        if run.project_id != self.project.id or run.id in self._runs:
            raise ValueError("analysis run is outside the project or already exists")
        for snapshot_id in run.parse_snapshot_ids:
            self.sources.snapshot(snapshot_id)
        self._runs[run.id] = run

    def revision(self, ref: RevisionRef) -> Revision:
        revision = self._revisions.get(ref.revision_id)
        if revision is None or revision.ref != ref:
            raise ValueError(f"unknown revision: {ref.revision_id}")
        return revision

    def status(self, ref: RevisionRef) -> ReviewStatus:
        self.revision(ref)
        return self._statuses.get(ref, ReviewStatus.PENDING)

    def history(self, kind: EntityKind, entity_id: str) -> tuple[Revision, ...]:
        return tuple(item for item in self._revisions.values()
                     if item.kind == kind and item.entity_id == entity_id)

    def confirmed(self, kind: EntityKind, entity_id: str) -> RevisionRef | None:
        return self._confirmed.get((kind, entity_id))

    def has_reviewed_baseline(self, ref: RevisionRef) -> bool:
        return (ref.kind, ref.entity_id) in self._previously_confirmed

    def open_issues(self, target: RevisionRef) -> tuple[RevisionRef, ...]:
        return tuple(issue.ref for issue in self._revisions.values()
                     if issue.kind in ISSUES and target in issue.related and self.is_open(issue.ref))

    def is_open(self, ref: RevisionRef) -> bool:
        return issue_is_open(ref.kind, self.status(ref), ref in self._resolutions)

    def resolution(self, ref: RevisionRef) -> ReviewRecord | None:
        self.revision(ref)
        return self._resolutions.get(ref)

    def add_candidates(self, candidates: Iterable[Revision]) -> None:
        """Add candidate snapshots in revision order, permitting forward related links."""
        latest = self._latest.copy()
        added: dict[str, Revision] = {}
        for item in candidates:
            item = _revision_type.validate_python(item)
            if item.project_id != self.project.id or item.revision_id in self._revisions or item.revision_id in added:
                raise ValueError("candidate is outside the project or revision ID already exists")
            key = (item.kind, item.entity_id)
            previous = latest.get(key)
            expected = (1, None) if previous is None else (previous.number + 1, previous.ref)
            if (item.number, item.previous) != expected:
                raise ValueError("candidate must append to the latest revision")
            if item.analysis_run_id is not None and item.analysis_run_id not in self._runs:
                raise ValueError("unknown analysis run")
            for claim in item.all_assertions():
                for link in claim.evidence:
                    evidence = self.sources.evidence(link.evidence_id)
                    if item.analysis_run_id:
                        run = self._runs[item.analysis_run_id]
                        if evidence.parse_snapshot_id not in run.parse_snapshot_ids:
                            raise ValueError("evidence snapshot is outside the analysis run inputs")
            for relation in item.lineage:
                source = added.get(relation.source.revision_id) or self.revision(relation.source)
                if source.ref != relation.source:
                    raise ValueError("unknown lineage revision")
                if source.kind != item.kind or source.entity_id == item.entity_id:
                    raise ValueError("merge and split must reference another identity of the same kind")
            latest[key] = item
            added[item.revision_id] = item
        for item in added.values():
            for ref in item.related:
                related = added.get(ref.revision_id) or self._revisions.get(ref.revision_id)
                if related is None or related.ref != ref:
                    raise ValueError(f"unknown related revision: {ref.revision_id}")
        self._latest = latest
        self._revisions.update(added)

    def review(
        self, target: RevisionRef, action: ReviewAction, *, actor: ReviewActor, reason: str,
        correction: Revision | None = None, replacements: tuple[RevisionRef, ...] = (),
        resolution: str | None = None, resolution_evidence_ids: tuple[str, ...] = (),
        at: datetime | None = None,
    ) -> tuple[ReviewRecord, ...]:
        action = ReviewAction(action)
        before = self.status(target)
        if (action == ReviewAction.CORRECT) != (correction is not None):
            raise ValueError("correction content must accompany a correct action")
        if correction is not None:
            if (correction.kind, correction.entity_id) != (target.kind, target.entity_id):
                raise ValueError("a correction must preserve the logical identity")
            if correction.analysis_run_id or replacements:
                raise ValueError("correction requires one human-authored candidate")
            replacements = (correction.ref,)
        if action == ReviewAction.RESOLVE and not self.is_open(target):
            raise ValueError("issue is already resolved or inactive")
        for evidence_id in resolution_evidence_ids:
            self.sources.evidence(evidence_id)
        if action == ReviewAction.SUPERSEDE:
            for ref in replacements:
                replacement = self.revision(ref)
                if self.status(ref) != ReviewStatus.CONFIRMED or (
                    ref.entity_id == target.entity_id
                    or not any(link.source == target for link in replacement.lineage)
                ):
                    raise ValueError("cross-identity replacement must be confirmed and record its lineage")

        after = {
            ReviewAction.CONFIRM: ReviewStatus.CONFIRMED,
            ReviewAction.REJECT: ReviewStatus.REJECTED,
            ReviewAction.CORRECT: before,
            ReviewAction.RESOLVE: ReviewStatus.CONFIRMED,
            ReviewAction.SUPERSEDE: ReviewStatus.SUPERSEDED,
            ReviewAction.RETIRE: ReviewStatus.SUPERSEDED,
        }[action]
        timestamp = at if at is not None else datetime.now(UTC)
        record = ReviewRecord(
            id=str(uuid4()), target=target, action=action, before=before, after=after,
            actor=actor, reason=reason, at=timestamp, replacements=replacements,
            resolution=resolution, resolution_evidence_ids=resolution_evidence_ids,
        )
        key = (target.kind, target.entity_id)
        old = self._confirmed.get(key)
        records = []
        if after == ReviewStatus.CONFIRMED and old is not None and old != target:
            records.append(ReviewRecord(
                id=str(uuid4()), target=old, action=ReviewAction.SUPERSEDE,
                before=ReviewStatus.CONFIRMED, after=ReviewStatus.SUPERSEDED, actor=actor,
                reason=reason, at=timestamp, replacements=(target,),
            ))
        records.append(record)
        if correction is not None:
            self.add_candidates((correction,))
        self._apply_records(records)
        return tuple(records)

    def restore_reviews(self, records: Iterable[ReviewRecord]) -> None:
        """Rebuild projections from persisted events in commit order."""
        for event in records:
            if self.status(event.target) != event.before:
                raise ValueError("stored review does not follow the preceding state")
            for replacement in event.replacements:
                self.revision(replacement)
            for evidence_id in event.resolution_evidence_ids:
                self.sources.evidence(evidence_id)
            key = (event.target.kind, event.target.entity_id)
            if event.after == ReviewStatus.CONFIRMED and self._confirmed.get(key) not in (None, event.target):
                raise ValueError("stored review would leave multiple confirmed revisions")
            if event.action == ReviewAction.RESOLVE and not self.is_open(event.target):
                raise ValueError("stored review would resolve an inactive issue")
            self._apply_records((event,))

    def _apply_records(self, records: Iterable[ReviewRecord]) -> None:
        for event in records:
            key = (event.target.kind, event.target.entity_id)
            self._statuses[event.target] = event.after
            if event.after == ReviewStatus.CONFIRMED:
                self._confirmed[key] = event.target
                self._previously_confirmed.add(key)
            elif self._confirmed.get(key) == event.target:
                del self._confirmed[key]
            if event.action == ReviewAction.RESOLVE:
                self._resolutions[event.target] = event
            self._records.append(event)
