# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
from datetime import datetime

import pytest
from pydantic import ValidationError

from reqcomp.core.domain.models import (
    AnalysisRun, Assertion, BehaviorBranch, BusinessRule, Conflict, DocumentRevision,
    EntityKind, Evidence, EvidenceLink, EvidenceTarget, ImageRegion, Lineage, ParseSnapshot,
    PixelSize, Project, Provenance, Question, Requirement, ReviewStatus, SourceDocument,
    SourceLocation, StateTransition, TablePosition,
)
from reqcomp.core.domain.policy import IssueImpact, TaskIssue, UseDisposition, assess_use
from reqcomp.core.domain.review import ProjectDomain, ReviewAction, ReviewActor

HUMAN = ReviewActor(type="human", id="product-owner")
MODEL = ReviewActor(type="model", id="agent")


def source(domain, revision_id, snapshot_id, *, text="领取后 7 天内可用", position=3):
    revision = DocumentRevision(id=revision_id, document_id="doc", filename="需求.docx",
                                sha256="a" * 64, size_bytes=1)
    domain.sources.add_revision(revision)
    location = SourceLocation(revision_id=revision_id, part="word/document.xml",
                              path=(0, 0, position), ooxml_type="p")
    table = TablePosition(table_id="t1", row_index=0, cell_id="c1", grid_start=1, grid_span=2)
    targets = (
        EvidenceTarget(target_type="DocumentElement", target_id="paragraph", location=location,
                       text=text, table=table),
        EvidenceTarget(target_type="AssetOccurrence", target_id="image-use", location=location,
                       image_size=PixelSize(width=1200, height=800)),
    )
    domain.sources.add_snapshot(ParseSnapshot(
        id=snapshot_id, document_revision_id=revision_id, adapter="ooxml",
    ), targets)
    return location, table


@pytest.fixture
def domain():
    project = Project(id="p1", name="示例")
    domain = ProjectDomain(project)
    domain.sources.add_document(SourceDocument(id="doc", project_id=project.id, title="变更单"))
    location, table = source(domain, "doc-v1", "parse-v1")
    domain.sources.add_evidence(Evidence(
        id="e1", project_id=project.id, document_id="doc", document_revision_id="doc-v1",
        parse_snapshot_id="parse-v1", target_type="DocumentElement", target_id="paragraph",
        location=location, excerpt="7 天", text_span={"start": 4, "end": 7}, table=table,
    ))
    for evidence_id, box in [
        ("image-whole", None),
        ("image-region", ImageRegion(pixel_size=PixelSize(width=1200, height=800),
                                    left=0.15, top=0.2, right=0.45, bottom=0.6)),
    ]:
        domain.sources.add_evidence(Evidence(
            id=evidence_id, project_id=project.id, document_id="doc", document_revision_id="doc-v1",
            parse_snapshot_id="parse-v1", target_type="AssetOccurrence", target_id="image-use",
            location=location, image_region=box,
        ))
    return domain


def claim(provenance=Provenance.EXPLICIT, evidence_id="e1", *, claim_id="c1", relationship="supports"):
    links = () if evidence_id is None else (EvidenceLink(evidence_id=evidence_id, relationship=relationship),)
    return Assertion(id=claim_id, text="有效期和使用条件", provenance=provenance, evidence=links)


def requirement(revision_id="r1", *, previous=None, entity_id="req", assertions=None, **kwargs):
    return Requirement(
        project_id="p1", entity_id=entity_id, revision_id=revision_id,
        number=1 if previous is None else previous.number + 1,
        previous=None if previous is None else previous.ref,
        title="领取优惠券", assertions=assertions if assertions is not None else (claim(),), **kwargs,
    )


def test_schema_validates_each_assertion_and_structured_behavior():
    with pytest.raises(ValidationError, match="requires evidence"):
        claim(evidence_id=None)
    with pytest.raises(ValidationError, match="assertion IDs"):
        requirement(assertions=(claim(), claim()))
    with pytest.raises(ValidationError, match="cannot supply human"):
        requirement(analysis_run_id="run", assertions=(claim(Provenance.HUMAN_SUPPLIED, None),))
    with pytest.raises(ValidationError, match="positive area"):
        ImageRegion(pixel_size={"width": 100, "height": 100}, left=0.4, right=0.2, top=0.1, bottom=1)

    supported = (claim(), claim(Provenance.INFERRED, "image-region", claim_id="c2"))
    normal = BehaviorBranch(assertion_id="c1", kind="normal", trigger="成功扣费",
                            conditions=("有余额",), outcome="标记已完成",
                            transition=StateTransition(subject="任务", from_state="运行中", to_state="已完成"))
    exception = BehaviorBranch(assertion_id="c2", kind="exception", trigger="扣费失败",
                               outcome="提示重试")
    rule = BusinessRule(project_id="p1", entity_id="rule", revision_id="rule-1",
                        assertions=supported, branches=(normal, exception))
    assert rule.branches[0].transition.to_state == "已完成"
    assert rule.branches[1].kind == "exception"
    with pytest.raises(ValidationError, match="requires an assertion"):
        BusinessRule(project_id="p1", entity_id="b", revision_id="b1",
                     assertions=(supported[0],), branches=(exception,))


def test_evidence_checks_snapshot_location_text_table_and_region(domain):
    existing = domain.sources.evidence("e1")
    for changes, error in [
        ({"target_id": "missing"}, "coordinates"),
        ({"location": existing.location.model_copy(update={"path": (2,)})}, "coordinates"),
        ({"excerpt": "9 天"}, "span"),
        ({"text_span": {"start": 4, "end": 30}}, "span"),
        ({"table": existing.table.model_copy(update={"grid_start": 2})}, "table"),
        ({"project_id": "outside"}, "another project"),
    ]:
        invalid = Evidence.model_validate({**existing.model_dump(), **changes})
        with pytest.raises(ValueError, match=error):
            domain.sources.check_reference(invalid)
    image = domain.sources.evidence("image-region")
    invalid_size = image.image_region.model_copy(update={"pixel_size": PixelSize(width=400, height=250)})
    with pytest.raises(ValueError, match="dimensions"):
        domain.sources.check_reference(image.model_copy(update={"image_region": invalid_size}))
    with pytest.raises(KeyError):
        domain.add_candidates((requirement(assertions=(claim(evidence_id="invalid"),)),))


def test_document_revision_and_parse_batch_are_isolated(domain):
    original = domain.sources.evidence("e1")
    new_location, _ = source(domain, "doc-v2", "parse-v2", text="领取后 14 天内可用", position=4)
    with pytest.raises(ValidationError, match="different document revision"):
        Evidence.model_validate({**original.model_dump(), "document_revision_id": "doc-v2"})
    with pytest.raises(ValueError, match="mismatched parse snapshot"):
        domain.sources.check_reference(original.model_copy(update={
            "location": new_location, "document_revision_id": "doc-v2",
        }))
    domain.sources.add_snapshot(ParseSnapshot(
        id="reparse-v1", document_revision_id="doc-v1", adapter="ooxml",
    ), ())
    with pytest.raises(ValueError, match="coordinates"):
        domain.sources.check_reference(original.model_copy(update={"parse_snapshot_id": "reparse-v1"}))
    with pytest.raises(ValueError, match="immutable document revision"):
        source(domain, "doc-v1", "attempted-overwrite")
    domain.sources.check_reference(original)


def test_candidate_review_history_and_atomic_switch(domain):
    first = requirement()
    domain.add_candidates((first,))
    with pytest.raises(ValidationError, match="human actor"):
        domain.review(first.ref, ReviewAction.CONFIRM, actor=MODEL, reason="自报确认")
    with pytest.raises(ValidationError):
        domain.review(first.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="测试", at=datetime(2026, 1, 1))
    assert domain.status(first.ref) == ReviewStatus.PENDING
    confirmed, = domain.review(first.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="核对产品文档")
    assert (confirmed.before, confirmed.after) == (ReviewStatus.PENDING, ReviewStatus.CONFIRMED)
    assert confirmed.at.utcoffset().total_seconds() == 0

    domain.add_run(AnalysisRun(id="run", project_id="p1", origin="model", label="新版分析",
                              parse_snapshot_ids=("parse-v1",)))
    model_candidate = requirement("r2", previous=first, analysis_run_id="run",
                                  assertions=(claim(Provenance.INFERRED),))
    with pytest.raises(ValueError, match="already exists"):
        domain.add_candidates((requirement(),))
    domain.add_candidates((model_candidate,))
    assert domain.confirmed(EntityKind.REQUIREMENT, "req") == first.ref
    assert assess_use(domain, model_candidate.ref).disposition == UseDisposition.CONFIRMATION
    assert len(domain.reviews) == 1

    correction = requirement("r3", previous=model_candidate,
                             assertions=(claim(Provenance.HUMAN_SUPPLIED, None),))
    record, = domain.review(first.ref, ReviewAction.CORRECT, actor=HUMAN, reason="按产品补充修正",
                            correction=correction)
    assert record.replacements == (correction.ref,)
    assert domain.status(first.ref) == ReviewStatus.CONFIRMED
    assert domain.status(correction.ref) == ReviewStatus.PENDING
    superseded, approved = domain.review(correction.ref, ReviewAction.CONFIRM, actor=HUMAN,
                                         reason="确认修正版")
    assert superseded.target == first.ref and superseded.replacements == (correction.ref,)
    assert approved.target == correction.ref
    assert domain.history(EntityKind.REQUIREMENT, "req") == (first, model_candidate, correction)
    assert assess_use(domain, first.ref).disposition == UseDisposition.INACTIVE
    assert domain.revision(first.ref).assertions[0].evidence[0].evidence_id == "e1"
    with pytest.raises(ValidationError, match="illegal"):
        domain.review(first.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="禁止恢复旧版")
    with pytest.raises(ValidationError, match="illegal"):
        domain.review(correction.ref, ReviewAction.REJECT, actor=HUMAN, reason="已确认")
    rejected, = domain.review(model_candidate.ref, ReviewAction.REJECT, actor=HUMAN, reason="推断不成立")
    assert rejected.after == ReviewStatus.REJECTED
    assert assess_use(domain, model_candidate.ref).disposition == UseDisposition.INACTIVE


def test_analysis_run_cannot_cite_another_snapshot_or_leave_partial_batch(domain):
    source(domain, "doc-v2", "parse-v2")
    domain.add_run(AnalysisRun(id="run2", project_id="p1", origin="model", label="第二版",
                              parse_snapshot_ids=("parse-v2",)))
    with pytest.raises(ValueError, match="outside the analysis run"):
        domain.add_candidates((requirement(), requirement("r2", entity_id="new", analysis_run_id="run2")))
    assert domain.history(EntityKind.REQUIREMENT, "req") == ()


def test_split_merge_and_retirement_retain_old_revisions(domain):
    original = requirement()
    domain.add_candidates((original,))
    domain.review(original.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="确认旧范围")
    left, right = (
        requirement(name, entity_id=name, lineage=(Lineage(relation="split_from", source=original.ref),))
        for name in ("left", "right")
    )
    domain.add_candidates((left, right))
    with pytest.raises(ValueError, match="must be confirmed"):
        domain.review(original.ref, ReviewAction.SUPERSEDE, actor=HUMAN, reason="拆分",
                      replacements=(left.ref, right.ref))
    for item in (left, right):
        domain.review(item.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="确认拆分")
    record, = domain.review(original.ref, ReviewAction.SUPERSEDE, actor=HUMAN, reason="拆分",
                            replacements=(left.ref, right.ref))
    assert record.replacements == (left.ref, right.ref)
    merged = requirement("merged", entity_id="merged", lineage=tuple(
        Lineage(relation="merged_from", source=entry.ref) for entry in (left, right)
    ))
    domain.add_candidates((merged,))
    domain.review(merged.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="确认合并")
    for item in (left, right):
        domain.review(item.ref, ReviewAction.SUPERSEDE, actor=HUMAN, reason="合并",
                      replacements=(merged.ref,))
    retired, = domain.review(merged.ref, ReviewAction.RETIRE, actor=HUMAN, reason="功能下线")
    assert retired.after == ReviewStatus.SUPERSEDED
    assert domain.history(EntityKind.REQUIREMENT, "req") == (original,)


@pytest.mark.parametrize(("assertion", "expected"), [
    (claim(), UseDisposition.BASIS),
    (claim(evidence_id="image-whole"), UseDisposition.CONFIRMATION),
    (claim(evidence_id="image-region"), UseDisposition.BASIS),
    (claim(relationship="context"), UseDisposition.CONFIRMATION),
    (claim(relationship="contradicts"), UseDisposition.CONFIRMATION),
    (claim(Provenance.INFERRED), UseDisposition.REFERENCE),
    (claim(Provenance.PROPOSED, None), UseDisposition.REFERENCE),
    (claim(Provenance.HUMAN_SUPPLIED, None), UseDisposition.CONFIRMATION),
])
def test_usage_varies_by_provenance_and_citation_kind(domain, assertion, expected):
    entry = requirement(assertions=(assertion,))
    domain.add_candidates((entry,))
    decision = assess_use(domain, entry.ref)
    assert decision.review_status == ReviewStatus.PENDING
    assert decision.disposition == expected
    domain.review(entry.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="采纳断言")
    assert assess_use(domain, entry.ref).disposition == UseDisposition.BASIS


def test_task_scope_uses_resolutions_without_editing_requirement(domain):
    entry = requirement(assertions=(claim(), claim(Provenance.INFERRED, claim_id="c2")))
    question = Question(project_id="p1", entity_id="q", revision_id="q1", reason="跨时区尚待确认",
                        assertions=(claim(Provenance.PROPOSED, None),), related=(entry.ref,))
    conflict = Conflict(
        project_id="p1", entity_id="conflict", revision_id="conflict1",
        assertions=(claim(Provenance.INFERRED),), related=(entry.ref,),
        sides=(claim(claim_id="side-a"), claim(evidence_id="image-region", claim_id="side-b")),
    )
    other = requirement("other1", entity_id="other")
    domain.add_candidates((question, conflict, entry, other))
    major = TaskIssue(issue=conflict.ref, impact=IssueImpact.MAJOR)
    irrelevant = TaskIssue(issue=question.ref, impact=IssueImpact.UNRELATED)
    assert assess_use(domain, entry.ref).disposition == UseDisposition.CONFIRMATION
    assert assess_use(domain, entry.ref, task_issues=(major, irrelevant)).disposition == UseDisposition.BLOCKED
    assert assess_use(domain, other.ref).disposition == UseDisposition.BASIS
    domain.review(conflict.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="确认原文确有冲突")
    assert domain.is_open(conflict.ref)
    domain.review(conflict.ref, ReviewAction.RESOLVE, actor=HUMAN, reason="产品决定",
                  resolution="按正文规格", resolution_evidence_ids=("e1",))
    assert domain.resolution(conflict.ref).resolution == "按正文规格"
    assert assess_use(domain, entry.ref, task_issues=(major, irrelevant)).disposition == UseDisposition.REFERENCE
    assert assess_use(domain, entry.ref, assertion_ids=("c1",), task_issues=(irrelevant,)).disposition == UseDisposition.BASIS
    domain.review(question.ref, ReviewAction.RESOLVE, actor=HUMAN, reason="确认口径", resolution="以北京时间截止")
    with pytest.raises(ValueError, match="already resolved"):
        domain.review(question.ref, ReviewAction.RESOLVE, actor=HUMAN, reason="重复操作", resolution="重复")
    assert domain.revision(entry.ref) == entry
