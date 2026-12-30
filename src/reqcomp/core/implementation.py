# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Implementation and test tracking scoped to an immutable requirement revision."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, ContextManager, Protocol

from pydantic import AwareDatetime, Field, model_validator

from .domain.models import (
    EntityKind, ImplementationStatus, NonEmpty, RelativePath, Requirement, ReviewStatus, Snapshot,
)
from .management import DataConflict, NotFound, Repository, RevisionQuery, RevisionView, select_revision


class TrackingActor(StrEnum):
    HUMAN = "human"
    AGENT = "agent"


class ImplementationSource(StrEnum):
    AGENT_REPORT = "agent_report"
    CODE_INSPECTION = "code_inspection"
    HUMAN_CONFIRMATION = "human_confirmation"


class EvidenceSource(StrEnum):
    AGENT_EXECUTION = "agent_execution"
    HUMAN_EXECUTION = "human_execution"
    HUMAN_ACCEPTANCE = "human_acceptance"


class TestResult(StrEnum):
    NOT_RUN = "not_run"
    PASSED = "passed"
    FAILED = "failed"
    MANUAL_ACCEPTANCE = "manual_acceptance"
    UNVERIFIABLE = "unverifiable"


TrackingId = Annotated[NonEmpty, Field(max_length=256)]
TrackingText = Annotated[NonEmpty, Field(max_length=4000)]
TrackingRefs = Annotated[tuple[TrackingId, ...], Field(max_length=100)]
TrackingTexts = Annotated[tuple[TrackingText, ...], Field(max_length=100)]
TrackingPaths = Annotated[tuple[RelativePath, ...], Field(max_length=100)]


class TrackingTarget(Snapshot):
    id: TrackingId
    project_id: TrackingId
    requirement_id: TrackingId
    revision_id: TrackingId


class ImplementationRecord(TrackingTarget):
    task: TrackingText
    task_id: TrackingId | None = None
    implemented: TrackingText
    acceptance_revision_ids: TrackingRefs = ()
    covered_assertion_ids: TrackingRefs = ()
    code_paths: TrackingPaths = ()
    symbols: TrackingTexts = ()
    implemented_at: AwareDatetime | None = None
    commit_id: TrackingId | None = None
    repository_id: TrackingId | None = None
    remaining: TrackingTexts = ()
    resolves_remaining: TrackingTexts = ()
    source: ImplementationSource = ImplementationSource.AGENT_REPORT

    @model_validator(mode="after")
    def check_remaining(self):
        if set(self.remaining) & set(self.resolves_remaining):
            raise ValueError("an implementation cannot open and resolve the same gap")
        return self


class TestEvidence(TrackingTarget):
    test_type: TrackingText
    result: TestResult
    acceptance_revision_ids: TrackingRefs = ()
    test_paths: TrackingPaths = ()
    command: TrackingText | None = None
    executed_at: AwareDatetime | None = None
    commit_id: TrackingId | None = None
    log_reference: TrackingText | None = None
    source: EvidenceSource = EvidenceSource.AGENT_EXECUTION

    @model_validator(mode="after")
    def check_execution(self):
        if self.result in (TestResult.PASSED, TestResult.FAILED) and self.command is None:
            raise ValueError("a passed or failed test requires the command that was actually executed")
        if (self.result == TestResult.MANUAL_ACCEPTANCE) != (self.source == EvidenceSource.HUMAN_ACCEPTANCE):
            raise ValueError("manual acceptance requires the human_acceptance source")
        if self.result == TestResult.MANUAL_ACCEPTANCE and self.command is not None:
            raise ValueError("manual acceptance cannot report a test command")
        if self.result == TestResult.NOT_RUN and (self.command is not None or self.executed_at is not None):
            raise ValueError("a test that did not run has no executed command or execution time")
        return self


class StatusUpdate(TrackingTarget):
    reason: TrackingText
    status: ImplementationStatus | None = None
    invalidated_record_ids: TrackingRefs = ()


TrackingRecord = ImplementationRecord | TestEvidence | StatusUpdate


class TrackingEvent(Snapshot):
    record: TrackingRecord
    actor: TrackingActor
    at: AwareDatetime
    before: ImplementationStatus
    after: ImplementationStatus
    derived_after: ImplementationStatus | None = None
    manual_status: ImplementationStatus | None = None


class ImplementationSummary(Snapshot):
    project_id: str
    requirement_id: str
    revision_id: str
    status: ImplementationStatus
    derived_status: ImplementationStatus
    source: str
    criteria: int
    pending_criteria: int
    implemented_criteria: int
    verified_criteria: int
    assertions: int
    covered_assertions: int
    failed_tests: int
    remaining: int
    last_record_id: str | None


class TrackingRepository(Repository, Protocol):
    def tracking_event(self, project_id: str, record_id: str) -> TrackingEvent | None: ...
    def active_tracking_events(self, project_id: str, revision_id: str) -> tuple[TrackingEvent, ...]: ...
    def tracking_history(
        self, project_id: str, revision_id: str, *, limit: int, offset: int = 0,
    ) -> tuple[TrackingEvent, ...]: ...
    def save_tracking_event(self, event: TrackingEvent) -> None: ...
    def find(
        self, project_id: str, query: RevisionQuery, *, limit: int | None = None, offset: int = 0,
    ) -> tuple[RevisionView, ...]: ...


class TrackingStore(Protocol):
    def transaction(self, *, write: bool = False) -> ContextManager[TrackingRepository]: ...


def _criteria(repo: TrackingRepository, revision: Requirement) -> tuple[RevisionView, ...]:
    return tuple(
        item for item in repo.find(revision.project_id, RevisionQuery(
            kind=EntityKind.ACCEPTANCE, related_to=revision.revision_id, view="history",
        ))
        if revision.ref in item.revision.related
    )


def _summary(
    revision: Requirement, review_status: ReviewStatus, criteria: tuple[RevisionView, ...],
    facts: tuple[TrackingEvent, ...], latest: TrackingEvent | None, *,
    manual_status: ImplementationStatus | None,
) -> ImplementationSummary:
    active_by_entity = {}
    pending_criteria = set()
    for item in criteria:
        if item.status == ReviewStatus.PENDING:
            pending_criteria.add(item.revision.revision_id)
        if item.status == ReviewStatus.CONFIRMED or (
            review_status == ReviewStatus.SUPERSEDED and item.status == ReviewStatus.SUPERSEDED
        ):
            active_by_entity[item.revision.entity_id] = item.revision.revision_id
    expected_criteria = set(active_by_entity.values())
    relevant_test_criteria = expected_criteria | pending_criteria
    expected_assertions = {claim.id for claim in revision.assertions}
    covered_assertions: set[str] = set()
    remaining: set[str] = set()
    implementations: dict[str, tuple[datetime, int, str | None]] = {}
    changes: list[tuple[datetime, int, ImplementationRecord]] = []
    tests: list[tuple[datetime, int, TestEvidence]] = []
    for sequence, event in enumerate(facts):
        record = event.record
        if isinstance(record, ImplementationRecord):
            changes.append((record.implemented_at or event.at, sequence, record))
        elif isinstance(record, TestEvidence) and record.result in (
            TestResult.PASSED, TestResult.FAILED, TestResult.MANUAL_ACCEPTANCE,
        ):
            tests.append((record.executed_at or event.at, sequence, record))

    last_unscoped_change = None
    for implemented_at, sequence, record in sorted(changes, key=lambda change: change[:2]):
        covered_assertions.update(record.covered_assertion_ids)
        remaining.difference_update(record.resolves_remaining)
        remaining.update(record.remaining)
        change = (implemented_at, sequence, record.commit_id)
        if not record.acceptance_revision_ids:
            last_unscoped_change = change
        for criterion in record.acceptance_revision_ids:
            implementations[criterion] = change

    implemented = expected_criteria & implementations.keys()
    outcomes = {}
    for executed_at, sequence, record in sorted(tests, key=lambda run: run[:2]):
        key = (record.test_type, record.test_paths, record.command, frozenset(record.acceptance_revision_ids),
               record.result == TestResult.MANUAL_ACCEPTANCE)
        targets = relevant_test_criteria.intersection(record.acceptance_revision_ids)
        if not record.acceptance_revision_ids:
            targets = {None}
        for criterion in targets:
            change = implementations.get(criterion)
            if last_unscoped_change and (change is None or last_unscoped_change[:2] > change[:2]):
                change = last_unscoped_change
            if change is not None:
                implemented_at, implementation_sequence, commit = change
                if commit and record.commit_id and commit != record.commit_id:
                    continue
                if record.result != TestResult.FAILED and not (commit and commit == record.commit_id):
                    if executed_at < implemented_at or (
                        record.executed_at is None and sequence <= implementation_sequence
                    ):
                        continue
            outcomes[key, criterion] = record.result

    failing_tests = {key for (key, _), result in outcomes.items() if result == TestResult.FAILED}
    failing_criteria = {criterion for (_, criterion), result in outcomes.items() if result == TestResult.FAILED}
    verified = {
        criterion for (_, criterion), result in outcomes.items()
        if criterion in implemented and result in (TestResult.PASSED, TestResult.MANUAL_ACCEPTANCE)
    } - failing_criteria

    status = ImplementationStatus.UNKNOWN
    if changes:
        status = ImplementationStatus.PARTIALLY_IMPLEMENTED
        if (expected_criteria and expected_criteria == implemented and expected_assertions == covered_assertions
                and not pending_criteria and not remaining):
            status = ImplementationStatus.IMPLEMENTED
            if verified == expected_criteria and not failing_tests:
                status = ImplementationStatus.VERIFIED
    source = "manual" if manual_status else "none"
    if not manual_status and facts:
        source = "derived"
    return ImplementationSummary(
        project_id=revision.project_id, requirement_id=revision.entity_id, revision_id=revision.revision_id,
        status=manual_status or status, derived_status=status, source=source,
        criteria=len(expected_criteria), pending_criteria=len(pending_criteria),
        implemented_criteria=len(implemented), verified_criteria=len(verified),
        assertions=len(expected_assertions), covered_assertions=len(covered_assertions), failed_tests=len(failing_tests),
        remaining=len(remaining), last_record_id=latest.record.id if latest else None,
    )


def implementation_summary(
    repo: TrackingRepository, revision: Requirement, *, review_status: ReviewStatus | None = None,
) -> ImplementationSummary:
    project_id, revision_id = revision.project_id, revision.revision_id
    latest = next(iter(repo.tracking_history(project_id, revision_id, limit=1)), None)
    if review_status is None:
        review_status = select_revision(repo, project_id, EntityKind.REQUIREMENT, revision.entity_id, revision_id).status
    return _summary(revision, review_status, _criteria(repo, revision),
                    repo.active_tracking_events(project_id, revision_id), latest,
                    manual_status=latest.manual_status if latest else None)


def _page(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100 or not 0 <= offset <= 2**63 - 1:
        raise ValueError("limit must be between 1 and 100 and offset must be a nonnegative SQLite integer")


class ImplementationTracking:
    def __init__(self, store: TrackingStore) -> None:
        self.store = store

    def record_implementation(self, record: ImplementationRecord, *, actor: TrackingActor) -> dict:
        if actor == TrackingActor.AGENT and record.source != ImplementationSource.AGENT_REPORT:
            raise ValueError("an agent may only submit an agent_report")
        return self._record(record, actor=actor)

    def record_test_evidence(self, record: TestEvidence, *, actor: TrackingActor) -> dict:
        if actor == TrackingActor.AGENT and record.source != EvidenceSource.AGENT_EXECUTION:
            raise ValueError("human test and acceptance sources require manual entry")
        return self._record(record, actor=actor)

    def update_status(self, update: StatusUpdate, *, actor: TrackingActor) -> dict:
        if actor == TrackingActor.AGENT and update.status is not None:
            raise ValueError("an explicit status requires manual entry")
        return self._record(update, actor=actor)

    def _record(self, record: TrackingRecord, *, actor: TrackingActor) -> dict:
        if actor not in (TrackingActor.AGENT, TrackingActor.HUMAN):
            raise ValueError("invalid tracking actor")
        with self.store.transaction(write=True) as repo:
            view = select_revision(
                repo, record.project_id, EntityKind.REQUIREMENT, record.requirement_id, record.revision_id,
            )
            target = view.revision
            previous = repo.tracking_event(record.project_id, record.id)
            if previous is not None:
                if previous.record != record or previous.actor != actor:
                    raise DataConflict(f"tracking record ID has different content: {record.id}")
                return {"recorded": False, "record": previous,
                        "implementation": implementation_summary(repo, target, review_status=view.status)}

            criteria = _criteria(repo, target)
            facts = repo.active_tracking_events(record.project_id, record.revision_id)
            last = next(iter(repo.tracking_history(record.project_id, record.revision_id, limit=1)), None)
            manual_status = last.manual_status if last else None
            before = _summary(target, view.status, criteria, facts, last, manual_status=manual_status)
            now = datetime.now(UTC)
            if isinstance(record, StatusUpdate):
                invalidated = set(record.invalidated_record_ids)
                if len(invalidated) != len(record.invalidated_record_ids):
                    raise ValueError("duplicate invalidated record ID")
                for record_id in invalidated:
                    existing = repo.tracking_event(record.project_id, record_id)
                    if (existing is None or existing.record.revision_id != record.revision_id
                            or isinstance(existing.record, StatusUpdate)):
                        raise NotFound(f"implementation or test record is outside this requirement revision: {record_id}")
                    if actor == TrackingActor.AGENT and existing.actor == TrackingActor.HUMAN:
                        raise ValueError("invalidating a human record requires manual entry")
                if record.status is not None or actor == TrackingActor.HUMAN or invalidated:
                    manual_status = record.status
                facts = tuple(fact for fact in facts if fact.record.id not in invalidated)
                if record.status == ImplementationStatus.VERIFIED:
                    acceptance = any(
                        isinstance(fact.record, TestEvidence) and fact.record.result == TestResult.MANUAL_ACCEPTANCE
                        for fact in facts
                    )
                    derived = _summary(target, view.status, criteria, facts, last, manual_status=None)
                    if not acceptance and derived.status != ImplementationStatus.VERIFIED:
                        raise ValueError("manual verified status requires sufficient testing or recorded human acceptance")
            else:
                acceptance_ids = set(record.acceptance_revision_ids)
                if len(acceptance_ids) != len(record.acceptance_revision_ids):
                    raise ValueError("duplicate acceptance criterion revision ID")
                if acceptance_ids - {item.revision.revision_id for item in criteria}:
                    raise NotFound("acceptance criterion revision is outside this requirement revision")
                if isinstance(record, ImplementationRecord):
                    assertion_ids = set(record.covered_assertion_ids)
                    if len(assertion_ids) != len(record.covered_assertion_ids):
                        raise ValueError("duplicate covered requirement assertion ID")
                    if assertion_ids - {claim.id for claim in target.assertions}:
                        raise NotFound("covered assertion is outside this requirement revision")
                    if record.implemented_at and record.implemented_at > now:
                        raise ValueError("implementation time cannot be in the future")
                    manual_status = None
                elif record.executed_at and record.executed_at > now:
                    raise ValueError("test execution time cannot be in the future")
            event = TrackingEvent(
                record=record, actor=actor, at=now, before=before.status, after=before.status,
                manual_status=manual_status,
            )
            if not isinstance(record, StatusUpdate):
                facts = (*facts, event)
            after = _summary(target, view.status, criteria, facts, event, manual_status=manual_status)
            if (isinstance(record, TestEvidence) and record.result == TestResult.FAILED
                    and manual_status == ImplementationStatus.VERIFIED and after.failed_tests > before.failed_tests):
                manual_status = None
                after = after.model_copy(update={"status": after.derived_status, "source": "derived"})
            event = event.model_copy(update={
                "after": after.status, "derived_after": after.derived_status, "manual_status": manual_status,
            })
            repo.save_tracking_event(event)
            return {"recorded": True, "record": event, "implementation": after}

    def get_status(
        self, project_id: str, requirement_id: str, revision_id: str | None = None, *,
        include_history: bool = False, limit: int = 20, offset: int = 0,
    ) -> dict:
        _page(limit, offset)
        with self.store.transaction() as repo:
            view = select_revision(repo, project_id, EntityKind.REQUIREMENT, requirement_id, revision_id)
            summary = implementation_summary(repo, view.revision, review_status=view.status)
            result = summary.model_dump()
            if include_history:
                history = repo.tracking_history(project_id, view.revision.revision_id, limit=limit + 1, offset=offset)
                result.update(history=history[:limit], limit=limit, offset=offset, has_more=len(history) > limit)
            return result

    def list_statuses(
        self, project_id: str, *, document_id: str | None = None, document_revision_id: str | None = None,
        analysis_run_id: str | None = None, revision_id: str | None = None, status: ImplementationStatus | None = None,
        limit: int = 20, offset: int = 0,
    ) -> dict:
        _page(limit, offset)
        with self.store.transaction() as repo:
            query = RevisionQuery(
                kind=EntityKind.REQUIREMENT, document_id=document_id, document_revision_id=document_revision_id,
                analysis_run_id=analysis_run_id, revision_id=revision_id, view="history" if revision_id else "current",
            )
            if status is None:
                entries = repo.find(project_id, query, limit=limit + 1, offset=offset)
                summaries = [implementation_summary(repo, entry.revision, review_status=entry.status)
                             for entry in entries[:limit]]
                has_more = len(entries) > limit
            else:
                summaries = []
                seen_matches = 0
                scan_offset = 0
                has_more = False
                while not has_more:
                    entries = repo.find(project_id, query, limit=100, offset=scan_offset)
                    for entry in entries:
                        summary = implementation_summary(repo, entry.revision, review_status=entry.status)
                        if summary.status != status:
                            continue
                        seen_matches += 1
                        if seen_matches <= offset:
                            continue
                        if len(summaries) == limit:
                            has_more = True
                            break
                        summaries.append(summary)
                    if len(entries) < 100:
                        break
                    scan_offset += len(entries)
            return {"items": tuple(summaries), "limit": limit, "offset": offset, "has_more": has_more}
