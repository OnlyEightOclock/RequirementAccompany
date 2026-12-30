# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Bounded project and development context queries over the managed data store."""

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from typing import Literal

from .domain.models import EntityKind, Requirement, ReviewStatus
from .domain.policy import TaskIssue, UseDecision, assess_use
from .domain.review import ISSUES
from .implementation import implementation_summary
from .management import Management, RevisionQuery, RevisionView, select_revision


def page(items: Sequence, offset: int, limit: int, project: Callable | None = None) -> dict:
    rows = items[offset:offset + limit]
    return {
        "items": [project(row) for row in rows] if project else rows,
        "total": len(items), "offset": offset, "limit": limit,
        "next_offset": offset + limit if offset + limit < len(items) else None,
    }


def text_window(value: str | None, size: int, offset: int = 0) -> dict | None:
    if value is None:
        return None
    end = min(offset + size, len(value))
    return {"text": value[offset:end], "total_chars": len(value), "offset": offset,
            "next_offset": end if end < len(value) else None}


def identity(view: RevisionView) -> dict:
    revision = view.revision
    role = {
        ReviewStatus.CONFIRMED: "current_confirmed", ReviewStatus.PENDING: "pending_candidate",
    }.get(view.status, "historical")
    return {**revision.ref.model_dump(mode="json"), "number": revision.number,
            "review_status": view.status, "revision_role": role, "is_open": view.is_open}


def candidate(view: RevisionView, size: int = 250, title_offset: int = 0) -> dict:
    revision = view.revision
    claims = revision.all_assertions()
    title = getattr(revision, "title", None)
    return {
        **identity(view), "title": text_window(title, 160, title_offset),
        "summary": text_window(claims[0].text, size), "assertion_count": len(claims),
        "analysis_run_id": revision.analysis_run_id,
        "provenance": sorted({claim.provenance for claim in claims}),
    }


def evidence_refs(view: RevisionView) -> list[dict]:
    return [{"assertion_id": claim.id, "evidence_id": link.evidence_id, "relationship": link.relationship}
            for claim in view.revision.all_assertions() for link in claim.evidence]


def usage(decision: UseDecision, offset: int, limit: int) -> dict:
    return {
        "core_decision": {
            **decision.model_dump(mode="json", exclude={"issues"}),
            "issues": page(decision.issues, offset, limit),
        },
        "agent_responsibility": "Judge relevance and impact for the specific development task. "
                                "Core evaluates stored facts and supplied impacts, without semantic task analysis.",
    }


OverviewSection = Literal["documents", "requirement_titles"]
ContextSection = Literal[
    "assertions", "branches", "business_rule", "constraint", "acceptance_criterion",
    "requirement", "question", "conflict", "evidence", "revisions", "usage_issues",
]
IssueState = Literal["open", "closed", "all"]
AnalysisSection = Literal["findings", "diagnostics"]


class ContextQueries:
    def __init__(self, management: Management) -> None:
        self.management = management

    def projects(self, offset: int, limit: int) -> dict:
        return page(self.management.projects(), offset, limit)

    def overview(self, project_id: str, section: OverviewSection | None, offset: int, limit: int) -> dict:
        with self.management.store.transaction() as repo:
            project = repo.project(project_id)
            counts = repo.stats(project_id)
            revisions = repo.document_revisions(project_id)
            latest = {revision.document_id: revision for revision in revisions}
            revision_counts = Counter(revision.document_id for revision in revisions)

            def document(item):
                revision = latest.get(item.id)
                snapshots = repo.snapshots(project_id, revision.id) if revision else ()
                return {"id": item.id, "title": text_window(item.title, 200),
                        "revision_count": revision_counts[item.id],
                        "latest_archived_revision": revision.model_dump(exclude={"original_path"}) if revision else None,
                        "latest_parse_snapshot_id": snapshots[-1].id if snapshots else None}

            current = repo.find(project_id, RevisionQuery())
            requirements = [item for item in current if item.revision.kind == EntityKind.REQUIREMENT]
            sections = {}
            if section in (None, "documents"):
                sections["documents"] = page(repo.documents(project_id), offset, limit, document)
            if section in (None, "requirement_titles"):
                sections["requirement_titles"] = page(requirements, offset, limit, lambda item: {
                    **identity(item), "title": text_window(item.revision.title, 200),
                })
        return {
            "level": "L1", "project": project, "counts": counts,
            "current_by_kind": Counter(item.revision.kind for item in current),
            "current_review_states": Counter(item.status for item in current),
            **sections, "navigation": {"search": "search_requirements", "issues": "get_open_issues",
                                       "source": "get_document_elements"},
        }

    def search(self, project_id: str, query: RevisionQuery, offset: int, limit: int) -> dict:
        def match_row(repo, view: RevisionView) -> dict:
            revision = view.revision
            claims = revision.all_assertions()
            title = getattr(revision, "title", "").casefold()
            assertion_texts = [(claim.id, claim.text.casefold()) for claim in claims]
            joined = "\n".join(claim.text for claim in claims).casefold()
            matches = []
            for keyword in query.keywords:
                folded = keyword.casefold()
                matched = [identifier for identifier, value in assertion_texts if folded in value]
                joined_match = folded in joined
                if folded in title or joined_match:
                    matches.append({"keyword": keyword, "title": folded in title,
                                    "assertions": page(matched, 0, 8),
                                    "spans_assertions": joined_match and not matched})
            row = {**candidate(view), "matches": matches}
            if isinstance(revision, Requirement):
                row["implementation_status"] = implementation_summary(repo, revision, review_status=view.status).status
            return row

        scope = query.model_dump(include={"document_id", "document_revision_id", "analysis_run_id", "revision_id"},
                                 exclude_none=True)
        with self.management.store.transaction() as repo:
            result = page(repo.find(project_id, query), offset, limit, lambda view: match_row(repo, view))
        return {"level": "L2", "project_id": project_id, "view": query.view, "match": query.match,
                "scope": scope, **result}

    def context(
        self, project_id: str, kind: EntityKind, entity_id: str, revision_id: str | None, *,
        section: ContextSection | None, offset: int, limit: int, detailed: bool, text_offset: int,
    ) -> dict:
        with self.management.store.transaction() as repo:
            selected = select_revision(repo, project_id, kind, entity_id, revision_id)
            revision = selected.revision
            entity = candidate(selected, title_offset=text_offset)
            if isinstance(revision, Requirement):
                entity["implementation_status"] = implementation_summary(
                    repo, revision, review_status=selected.status,
                ).status
            history = repo.find(project_id, RevisionQuery(kind=kind, entity_id=entity_id, view="history"))
            confirmed = next((item for item in history if item.status == ReviewStatus.CONFIRMED), None)
            latest_pending = next((item for item in reversed(history) if item.status == ReviewStatus.PENDING), None)
            neighbor_query = RevisionQuery(related_to=revision.revision_id, view="history")
            groups = defaultdict(list)
            if section is None or section in tuple(EntityKind):
                for neighbor in repo.find(project_id, neighbor_query):
                    groups[neighbor.revision.kind].append(neighbor)

            sections = {}
            size = 2000 if detailed else 500
            if section in (None, "assertions"):
                sections["assertions"] = page(revision.all_assertions(), offset, limit, lambda claim: {
                    "id": claim.id, "text": text_window(claim.text, size, text_offset),
                    "provenance": claim.provenance, "evidence_count": len(claim.evidence),
                    "role": "verification_method" if claim == getattr(revision, "verification_method", None)
                    else "conflicting_position" if claim in getattr(revision, "sides", ()) else "assertion",
                })
            if section in (None, "branches"):
                sections["branches"] = page(getattr(revision, "branches", ()), offset, limit, lambda branch: {
                    "assertion_id": branch.assertion_id, "kind": branch.kind,
                    "trigger": text_window(branch.trigger, size, text_offset),
                    "outcome": text_window(branch.outcome, size, text_offset),
                    "conditions": text_window("\n".join(branch.conditions), size, text_offset),
                    "transition": {key: text_window(value, size, text_offset)
                                   for key, value in branch.transition.model_dump().items()}
                    if branch.transition else None,
                })
            for related_kind in EntityKind:
                if section in (None, related_kind):
                    sections[related_kind.value] = page(groups[related_kind], offset, limit, candidate)
            if section in (None, "evidence"):
                sections["evidence"] = page(evidence_refs(selected), offset, limit)
            if section in (None, "revisions"):
                sections["revisions"] = page(history, offset, limit, identity)
            if section in (None, "usage_issues"):
                decision = assess_use(repo.state(project_id).domain(), revision.ref)
                sections["usage"] = usage(decision, offset, limit)

        default = confirmed or latest_pending
        return {
            "level": "L2", "entity": entity, "relation_depth": 1,
            "default_revision_id": default.revision.revision_id if default else None,
            "confirmed_revision_id": confirmed.revision.revision_id if confirmed else None,
            "latest_pending_revision_id": latest_pending.revision.revision_id if latest_pending else None,
            "scope": text_window(getattr(revision, "scope", None), size, text_offset),
            "question_reason": text_window(getattr(revision, "reason", None), size, text_offset),
            "sections": sections,
        }

    def issues(
        self, project_id: str, kind: Literal[EntityKind.QUESTION, EntityKind.CONFLICT] | None,
        state: IssueState, review_status: ReviewStatus | None, requirement_id: str | None,
        revision_id: str | None, offset: int, limit: int,
    ) -> dict:
        if revision_id and not requirement_id:
            raise ValueError("requirement_revision_id requires requirement_id")
        with self.management.store.transaction() as repo:
            target = (select_revision(repo, project_id, EntityKind.REQUIREMENT, requirement_id, revision_id)
                      if requirement_id else None)
            matches = repo.find(project_id, RevisionQuery(
                kind=kind, status=review_status, view="history", open_only=state == "open",
                related_to=target.revision.revision_id if target else None,
            ))
            rows = [item for item in matches if item.revision.kind in ISSUES and (state != "closed" or not item.is_open)]

            def issue(item):
                related = repo.find(project_id, RevisionQuery(kind=EntityKind.REQUIREMENT, view="history",
                                                              related_to=item.revision.revision_id))
                return {**candidate(item), "evidence": page(evidence_refs(item), 0, 8),
                        "related_requirements": page([link.revision.ref for link in related], 0, 8)}

            return {"level": "L2", "project_id": project_id, "state": state,
                    "requirement": target.revision.ref if target else None,
                    **page(rows, offset, limit, issue)}

    def analysis_history(
        self, project_id: str, *, run_id: str | None, document_id: str | None, document_revision_id: str | None,
        related_revision_id: str | None, section: AnalysisSection | None, offset: int, limit: int,
    ) -> dict:
        if section and not run_id:
            raise ValueError("run_id is required to page findings or diagnostics")
        result = self.management.analysis_history(
            project_id, run_id=run_id, document_id=document_id, document_revision_id=document_revision_id,
            related_revision_id=related_revision_id, offset=0 if section else offset, limit=1 if section else limit,
        )
        items = []
        for run in result["items"]:
            row = {"run_id": run.id, "label": text_window(run.label, 160), "origin": run.origin}
            details = run.ingest
            if details:
                row.update(primary_snapshot_id=details.primary_snapshot_id, review_mode=details.review.mode,
                           finding_count=len(details.findings), diagnostic_count=len(details.diagnostics))
                if section == "findings":
                    findings = [item for item in details.findings if not related_revision_id
                                or item.historical.revision_id == related_revision_id
                                or (item.current and item.current.revision_id == related_revision_id)]
                    row["findings"] = page(findings, offset, limit, lambda item: {
                        **item.model_dump(exclude={"reason", "evidence_ids"}),
                        "reason": text_window(item.reason, 500),
                        "evidence": page(item.evidence_ids, 0, 8),
                    })
                elif section == "diagnostics":
                    row["diagnostics"] = page(details.diagnostics, offset, limit, lambda item: {
                        "severity": item.severity, "target_id": item.target_id,
                        "message": text_window(item.message, 500),
                    })
            items.append(row)
        return {**result, "items": items}

    def evaluate(
        self, project_id: str, kind: EntityKind, entity_id: str, revision_id: str | None,
        assertion_ids: tuple[str, ...] | None, task_issues: tuple[TaskIssue, ...], offset: int, limit: int,
    ) -> dict:
        if any(item.issue.project_id != project_id for item in task_issues):
            raise ValueError("all task issues must belong to the selected project")
        with self.management.store.transaction() as repo:
            selected = select_revision(repo, project_id, kind, entity_id, revision_id)
            domain = repo.state(project_id).domain()
            decision = assess_use(domain, selected.revision.ref, assertion_ids=assertion_ids, task_issues=task_issues)
        return {"level": "L2", **usage(decision, offset, limit)}
