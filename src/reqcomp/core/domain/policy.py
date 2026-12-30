# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Deterministic use policy for an already selected development context."""

from enum import StrEnum

from .models import (
    EvidenceRelation, NonEmpty, Provenance, ReviewStatus, RevisionRef, Snapshot, TargetType,
)
from .review import ISSUES, ProjectDomain


class UseDisposition(StrEnum):
    BASIS = "development_basis"
    REFERENCE = "reference_only"
    CONFIRMATION = "needs_human_confirmation"
    BLOCKED = "blocks_related_work"
    INACTIVE = "do_not_use"


class IssueImpact(StrEnum):
    MAJOR = "major"
    NEEDS_CONFIRMATION = "needs_confirmation"
    UNRELATED = "unrelated"


class TaskIssue(Snapshot):
    issue: RevisionRef
    impact: IssueImpact


class UseDecision(Snapshot):
    target: RevisionRef
    disposition: UseDisposition
    review_status: ReviewStatus
    reasons: tuple[NonEmpty, ...]
    issues: tuple[RevisionRef, ...] = ()


def assess_use(
    domain: ProjectDomain, target: RevisionRef, *,
    assertion_ids: tuple[str, ...] | None = None, task_issues: tuple[TaskIssue, ...] = (),
) -> UseDecision:
    """Evaluate a selected revision, optionally narrowed to named assertions.

    Callers decide relevance and major impact for the task. Unclassified direct
    issue links prompt a scope check. Callers can also supply issues without
    direct links when they know those issues affect the task.
    """
    revision = domain.revision(target)
    status = domain.status(target)
    claims = revision.assertions
    if assertion_ids is not None:
        claims = tuple(claim for claim in revision.all_assertions() if claim.id in assertion_ids)
        if not claims or len(claims) != len(assertion_ids):
            raise ValueError("select existing, distinct assertion IDs")

    def result(disposition: UseDisposition, *reasons: str, issues=()) -> UseDecision:
        return UseDecision(target=target, disposition=disposition, review_status=status,
                           reasons=reasons, issues=tuple(issues))

    supplied = {}
    for row in task_issues:
        if row.issue.kind not in ISSUES or row.issue in supplied:
            raise ValueError("task scope needs distinct question or conflict revisions")
        domain.revision(row.issue)
        supplied[row.issue] = row.impact
    if status in (ReviewStatus.REJECTED, ReviewStatus.SUPERSEDED):
        return result(UseDisposition.INACTIVE, status.value)
    if target.kind in ISSUES:
        if not domain.is_open(target):
            return result(UseDisposition.REFERENCE, "resolved_issue")
        impact = supplied.get(target)
        if impact == IssueImpact.MAJOR:
            return result(UseDisposition.BLOCKED, "open_major_issue", issues=(target,))
        if impact == IssueImpact.UNRELATED:
            return result(UseDisposition.REFERENCE, "issue_outside_task")
        return result(UseDisposition.CONFIRMATION, "open_issue", issues=(target,))

    scope = {ref: IssueImpact.NEEDS_CONFIRMATION for ref in domain.open_issues(target)}
    for issue, impact in supplied.items():
        if domain.is_open(issue):
            scope[issue] = impact
    blockers = [ref for ref, impact in scope.items() if impact == IssueImpact.MAJOR]
    if blockers:
        return result(UseDisposition.BLOCKED, "open_major_issue", issues=blockers)
    undecided = [ref for ref, impact in scope.items() if impact == IssueImpact.NEEDS_CONFIRMATION]
    if undecided:
        return result(UseDisposition.CONFIRMATION, "open_issue_needs_task_decision", issues=undecided)

    missing_support, contradictory, human_draft, advisory = False, False, False, False
    for claim in claims:
        has_support = False
        for link in claim.evidence:
            try:
                evidence = domain.sources.evidence(link.evidence_id)
                domain.sources.check_reference(evidence)
            except (KeyError, ValueError):
                return result(UseDisposition.CONFIRMATION, "invalid_evidence_reference")
            if link.relationship == EvidenceRelation.CONTRADICTS:
                contradictory = True
            if link.relationship == EvidenceRelation.SUPPORTS and (
                evidence.target_type == TargetType.ELEMENT or evidence.image_region is not None
            ):
                has_support = True
        missing_support |= claim.provenance == Provenance.EXPLICIT and not has_support
        human_draft |= claim.provenance == Provenance.HUMAN_SUPPLIED
        advisory |= claim.provenance in (Provenance.INFERRED, Provenance.PROPOSED)

    if status == ReviewStatus.CONFIRMED:
        return result(UseDisposition.BASIS, "human_confirmed")
    if domain.has_reviewed_baseline(target):
        return result(UseDisposition.CONFIRMATION, "candidate_for_reviewed_identity")
    if missing_support or contradictory or human_draft:
        reasons = []
        if missing_support:
            reasons.append("explicit_assertion_lacks_located_support")
        if contradictory:
            reasons.append("contradictory_evidence")
        if human_draft:
            reasons.append("human_supplied_awaiting_review")
        return result(UseDisposition.CONFIRMATION, *reasons)
    if advisory:
        return result(UseDisposition.REFERENCE, "unconfirmed_inference_or_proposal")
    return result(UseDisposition.BASIS, "explicit_with_located_support")
