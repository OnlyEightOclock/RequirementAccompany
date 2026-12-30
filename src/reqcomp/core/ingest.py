# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Validate and summarize the historical relationships found during analysis."""

from .domain.models import (
    AnalysisRun, EntityKind, HistoryFinding, HistoryRelationship, Revision, RevisionRef,
)
from .domain.review import ProjectDomain


def _citations(revision: Revision) -> set[str]:
    return {link.evidence_id for claim in revision.all_assertions() for link in claim.evidence}


def _validate_finding(
    domain: ProjectDomain, run_id: str, primary_snapshot_id: str, finding: HistoryFinding,
    submitted: dict[RevisionRef, Revision],
) -> None:
    historical = domain.revision(finding.historical)
    if historical.analysis_run_id == run_id or historical.ref in submitted:
        raise ValueError("historical finding must reference a revision from before this analysis")
    if len(set(finding.evidence_ids)) != len(finding.evidence_ids):
        raise ValueError("historical finding repeats an evidence ID")
    for evidence_id in finding.evidence_ids:
        try:
            evidence = domain.sources.evidence(evidence_id)
        except KeyError as error:
            raise ValueError(f"historical finding refers to unknown evidence: {evidence_id}") from error
        if evidence.parse_snapshot_id != primary_snapshot_id:
            raise ValueError("historical finding evidence must come from the primary parse snapshot")

    relationship = finding.relationship
    if finding.current is None:
        if relationship not in (HistoryRelationship.DUPLICATE, HistoryRelationship.SUPPLEMENTED):
            raise ValueError(f"{relationship} requires a current revision")
        return
    current = submitted.get(finding.current)
    if current is None:
        raise ValueError("historical finding must reference a revision submitted in this analysis")
    same_identity = (current.kind, current.entity_id) == (historical.kind, historical.entity_id)
    if relationship == HistoryRelationship.DUPLICATE:
        raise ValueError("duplicate findings attach evidence directly to the historical revision")
    if relationship == HistoryRelationship.MODIFIED:
        if not same_identity or current.previous is None:
            raise ValueError("modified findings require a candidate revision of the same logical entity")
    elif not same_identity and historical.ref not in current.related:
        raise ValueError("the current revision must link to the historical revision")

    if relationship in (HistoryRelationship.RETIREMENT_PROPOSED, HistoryRelationship.UNCERTAIN):
        if current.kind != EntityKind.QUESTION or historical.ref not in current.related:
            raise ValueError(f"{relationship} requires an open question linked to the historical revision")
    if relationship == HistoryRelationship.CONFLICT:
        if current.kind != EntityKind.CONFLICT or historical.ref not in current.related:
            raise ValueError("conflict findings require an open conflict linked to the historical revision")
        previous_evidence = _citations(historical)
        new_evidence = set(finding.evidence_ids)
        side_evidence = [{link.evidence_id for link in side.evidence} for side in current.sides]
        if not any(new_side & new_evidence and old_side & previous_evidence
                   for index, new_side in enumerate(side_evidence)
                   for old_index, old_side in enumerate(side_evidence) if index != old_index):
            raise ValueError("historical conflict requires separate sides for the new and historical evidence")


def validate_ingest(
    domain: ProjectDomain, run: AnalysisRun, revisions: tuple[Revision, ...], primary_target_ids: set[str],
) -> None:
    details = run.ingest
    if details is None:
        return
    if run.origin != "model" or details.primary_snapshot_id not in run.parse_snapshot_ids:
        raise ValueError("formal ingest requires a primary parse snapshot from this model analysis")
    if any(item.target_id is not None and item.target_id not in primary_target_ids for item in details.diagnostics):
        raise ValueError("analysis diagnostic references an unknown target in the primary parse snapshot")
    submitted = {item.ref: item for item in revisions}
    seen = set()
    updated = set()
    for finding in details.findings:
        key = (finding.relationship, finding.historical, finding.current)
        if key in seen:
            raise ValueError("analysis repeats a relationship to the same historical revision")
        seen.add(key)
        _validate_finding(domain, run.id, details.primary_snapshot_id, finding, submitted)
        if finding.current and finding.relationship in (HistoryRelationship.MODIFIED, HistoryRelationship.SUPPLEMENTED):
            historical = finding.historical
            if (historical.kind, historical.entity_id) == (finding.current.kind, finding.current.entity_id):
                updated.add(finding.current)
    if any(item.previous and item.ref not in updated for item in revisions):
        raise ValueError("each candidate for an existing identity requires a modified or supplemented finding")


def ingest_summary(domain: ProjectDomain, run: AnalysisRun, revisions: tuple[Revision, ...]) -> dict:
    details = run.ingest
    findings = details.findings if details else ()
    requirements = [item for item in revisions if item.kind == EntityKind.REQUIREMENT]
    additions = {finding.current for finding in findings if finding.relationship == HistoryRelationship.SUPPLEMENTED}
    issues = [{"revision": item.ref, "text": item.assertions[0].text} for item in revisions if domain.is_open(item.ref)]
    return {
        "new_requirements": sum(item.number == 1 and item.ref not in additions for item in requirements),
        "change_candidates": sum(item.number > 1 for item in requirements),
        "supplements": sum(item.relationship == HistoryRelationship.SUPPLEMENTED for item in findings),
        "duplicates": sum(item.relationship == HistoryRelationship.DUPLICATE for item in findings),
        "open_questions": sum(item["revision"].kind == EntityKind.QUESTION for item in issues),
        "open_conflicts": sum(item["revision"].kind == EntityKind.CONFLICT for item in issues),
        "issues": issues,
        "priority_findings": tuple(item for item in findings if item.priority == "high" and (
            item.current is None or item.current.kind not in (EntityKind.QUESTION, EntityKind.CONFLICT)
            or domain.is_open(item.current)
        )),
        "diagnostics": details.diagnostics if details else (),
    }
