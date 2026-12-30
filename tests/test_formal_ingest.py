# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
from base64 import b64decode
from dataclasses import replace
import json
from pathlib import Path
from shutil import copyfile

import pytest
from typer.testing import CliRunner

from reqcomp.adapters.analysis_input import FormalAnalysis, load_analysis
from reqcomp.adapters.parsing.domain import prepare_docx, read_document_content, read_source_xml
from reqcomp.adapters.storage.sqlite import SQLiteStore
from reqcomp.cli import app
from reqcomp.core.domain.models import (
    AnalysisRun, Assertion, Conflict, EntityKind, Evidence, Project, Requirement, ReviewStatus, TargetType,
)
from reqcomp.core.domain.review import ReviewAction, ReviewActor
from reqcomp.core.management import DataConflict, Management, NotFound, RevisionQuery

from test_ooxml_parser import _docx, _paragraph


@pytest.fixture
def knowledge(tmp_path):
    store = SQLiteStore(tmp_path / "独立数据目录")
    store.initialize()
    service = Management(store, read_source_xml)
    service.create_project(Project(id="catalog", name="产品 Catalog"))
    return service


def _archive(service, directory, name, lines, document=None):
    docx = _docx(directory / name, "".join(_paragraph(line) for line in lines))
    package = prepare_docx(docx, "catalog", document)
    assert service.archive_document("catalog", package)["created"]
    return package


def _evidence(package, text, evidence_id):
    target = next(item for item in package.targets if item.text == text and item.location.ooxml_type == "p")
    return Evidence(
        id=evidence_id, project_id="catalog", document_id=package.document.id, document_revision_id=package.revision.id,
        parse_snapshot_id=package.snapshot.id, target_type=target.target_type, target_id=target.target_id,
        location=target.location, excerpt=text, table=target.table,
    )


def _assertion(evidence, assertion_id="claim"):
    return Assertion(id=assertion_id, text=evidence.excerpt, provenance="explicit",
                     evidence=({"evidence_id": evidence.id, "relationship": "supports"},))


def _run(package, run_id, *, history=(), findings=(), diagnostics=()):
    return AnalysisRun(
        id=run_id, project_id="catalog", origin="model", label="两轮需求提取和核对",
        parse_snapshot_ids=(package.snapshot.id, *(item.snapshot.id for item in history)),
        ingest={"primary_snapshot_id": package.snapshot.id,
                "review": {"mode": "same_agent", "notes": "重新检查归档中的正文、表格和图像",
                           "history_review": "按限购、库存和配送检索该项目现有需求"},
                "findings": findings, "diagnostics": diagnostics},
    )


def _requirement(run_id, entity_id, evidence, previous=None):
    number = previous.number + 1 if previous else 1
    return Requirement(
        project_id="catalog", entity_id=entity_id, revision_id=f"{entity_id}-{number}",
        number=number, previous=previous.ref if previous else None, title=entity_id,
        analysis_run_id=run_id, assertions=(_assertion(evidence),),
    )


def _submission(directory, run, revisions, evidence):
    path = directory / f"{run.id}.json"
    formal = FormalAnalysis(analysis_run=run, revisions=revisions, evidence=evidence)
    path.write_text(formal.model_dump_json(), encoding="utf-8")
    return load_analysis(path, directory)


def _inputs(knowledge, tmp_path):
    original = _archive(knowledge, tmp_path, "需求初版.docx", ("每次限购 1 件。", "支持库存查询。"))
    limit_evidence = _evidence(original, "每次限购 1 件。", "limit-old")
    stock_evidence = _evidence(original, "支持库存查询。", "stock-old")
    initial = _run(original, "initial")
    limit = _requirement(initial.id, "limit", limit_evidence)
    stock = _requirement(initial.id, "stock", stock_evidence)
    submission = _submission(tmp_path, initial, (limit, stock), (limit_evidence, stock_evidence))
    return original, limit, stock, limit_evidence, submission


def test_formal_import_accumulates_documents_candidates_conflicts_and_evidence(knowledge, tmp_path):
    service = knowledge
    project = service.resolve_project(" 产品 CATALOG ")
    assert project.id == "catalog"
    original, limit, stock, old_evidence, submission = _inputs(service, tmp_path)
    validated = service.validate_analysis(project.id, submission)
    assert validated["valid"] and validated["new_requirements"] == 2
    assert service.project(project.id)["counts"]["analysis_runs"] == 0
    assert not (service.store.root / submission.resources[-1].path).exists()
    assert service.import_analysis(project.id, submission)["new_requirements"] == 2
    service.review(project.id, limit.ref, ReviewAction.CONFIRM, actor=ReviewActor(id="reviewer", type="human"),
                   reason="核对初版的限购数量")

    independent = _archive(service, tmp_path, "独立配送需求.docx", ("添加门店自取。",))
    pickup = _evidence(independent, "添加门店自取。", "pickup")
    run = _run(independent, "pickup")
    imported = service.import_analysis(project.id, _submission(tmp_path, run, (_requirement(run.id, "pickup", pickup),),
                                                               (pickup,)))
    assert imported["project"] == project and imported["new_requirements"] == 1
    assert independent.document.id != original.document.id

    revised = _archive(service, tmp_path, "需求更新.docx", ("每次限购 2 件。",), original.document)
    assert revised.document.id == original.document.id and revised.revision.id != original.revision.id
    revised_evidence = _evidence(revised, "每次限购 2 件。", "limit-v2")
    limit_v2 = _requirement("revision", "limit", revised_evidence, limit)
    revised_run = _run(revised, "revision", findings=({
        "relationship": "modified", "historical": limit.ref, "current": limit_v2.ref,
        "evidence_ids": (revised_evidence.id,), "reason": "同一文档提高限购数量",
    },))
    assert service.import_analysis(project.id, _submission(tmp_path, revised_run, (limit_v2,),
                                                           (revised_evidence,)))["change_candidates"] == 1

    delta = _archive(service, tmp_path, "独立变更说明.docx", (
        "每次限购 3 件。", "支持库存查询。", "操作指引中包含库存查询截图与入口。",
    ))
    latest_evidence = _evidence(delta, "每次限购 3 件。", "limit-v3")
    stock_evidence = _evidence(delta, "支持库存查询。", "stock-repeat")
    stock_context = _evidence(delta, "操作指引中包含库存查询截图与入口。", "stock-context")
    limit_v3 = _requirement("delta", "limit", latest_evidence, limit_v2)
    conflict = Conflict(
        revision_id="limit-conflict-v1", entity_id="limit-conflict", project_id=project.id, analysis_run_id="delta",
        assertions=(Assertion(id="summary", text="两个原件的限购数量不同", provenance="proposed"),),
        sides=(_assertion(old_evidence, "old"), _assertion(latest_evidence, "new")),
        related=(limit.ref, limit_v3.ref),
    )
    findings = (
        {"relationship": "modified", "historical": limit.ref, "current": limit_v3.ref,
         "evidence_ids": (latest_evidence.id,), "reason": "独立文档变更同一限购规则"},
        {"relationship": "duplicate", "historical": stock.ref, "evidence_ids": (stock_evidence.id,),
         "reason": "独立文档再次描述库存查询"},
        {"relationship": "supplemented", "historical": stock.ref, "evidence_ids": (stock_context.id,),
         "reason": "提供库存查询的上下文证据，原需求语义不变"},
        {"relationship": "conflict", "historical": limit.ref, "current": conflict.ref,
         "evidence_ids": (latest_evidence.id,), "reason": "限购数量仍需确认", "priority": "high"},
    )
    run = _run(delta, "delta", history=(original,), findings=findings,
               diagnostics=({"severity": "warning", "message": "文档没有说明并发请求的限制"},))
    incremental = _submission(tmp_path, run, (limit_v3, conflict), (latest_evidence, stock_evidence, stock_context))
    report = service.import_analysis(project.id, incremental)
    assert report["project"] == project and report["document"] == delta.document
    assert report["new_requirements"] == 0 and report["change_candidates"] == 1 and report["duplicates"] == 1
    assert report["supplements"] == 1
    assert report["open_conflicts"] == 1 and report["priority_findings"][0].current == conflict.ref
    assert report["diagnostics"][0].message == "文档没有说明并发请求的限制"
    assert service.import_analysis(project.id, incremental)["new_revisions"] == 0
    assert service.validate_analysis(project.id, incremental)["already_imported"]

    current = service.find(project.id, RevisionQuery(kind=EntityKind.REQUIREMENT))
    assert {(item.revision.revision_id, item.status) for item in current} == {
        (limit.revision_id, ReviewStatus.CONFIRMED), (stock.revision_id, ReviewStatus.PENDING),
        ("pickup-1", ReviewStatus.PENDING),
    }
    candidates = service.find(project.id, RevisionQuery(entity_id="limit", view="candidates"))
    assert {item.revision.revision_id for item in candidates} == {limit_v2.revision_id, limit_v3.revision_id}
    assert service.find(project.id, RevisionQuery(kind=EntityKind.CONFLICT, open_only=True))[0].revision.ref == conflict.ref
    assert len(service.documents(project.id)) == 3
    assert len(service.document_history(project.id, original.document.id)) == 2

    item = service.show(project.id, EntityKind.REQUIREMENT, stock.entity_id)
    assert item["ingest_history"]["items"][0]["findings"][0].evidence_ids == (stock_evidence.id,)
    assert item["ingest_history"]["items"][0]["findings"][1].evidence_ids == (stock_context.id,)
    assert "支持库存查询。" in service.evidence(project.id, stock_evidence.id)["source_xml"]
    assert "每次限购 1 件。" in service.evidence(project.id, old_evidence.id)["source_xml"]
    history = service.analysis_history(project.id, related_revision_id=stock.revision_id, limit=1)
    assert history["items"][0].id == "delta" and history["next_offset"] is None
    by_origin = service.analysis_history(project.id, document_revision_id=original.revision.id)
    assert [entry.id for entry in by_origin["items"]] == ["initial"]
    by_document = service.analysis_history(project.id, document_id=original.document.id, limit=1)
    assert [entry.id for entry in by_document["items"]] == ["revision"] and by_document["next_offset"] == 1
    assert service.analysis_history(project.id, document_id=original.document.id, offset=1)["items"][0].id == "initial"

    service.create_project(Project(id="other-catalog", name="产品 Catalog"))
    with pytest.raises(DataConflict, match="ambiguous.*catalog.*other-catalog"):
        service.resolve_project("产品 Catalog")
    assert service.resolve_project(project.id) == project
    with pytest.raises(NotFound):
        service.analysis_history("other-catalog", run_id=run.id)
    with pytest.raises(NotFound):
        service.evidence("other-catalog", stock_evidence.id)


def test_validation_rejects_wrong_evidence_scope_and_unclassified_candidates(knowledge, tmp_path):
    service = knowledge
    original, limit, _, old_evidence, submission = _inputs(service, tmp_path)
    with pytest.raises(ValueError, match="excerpt"):
        service.validate_analysis("catalog", replace(submission, evidence=(
            old_evidence.model_copy(update={"excerpt": "虚构的原文"}), submission.evidence[1],
        )))
    assert service.project("catalog")["counts"]["analysis_runs"] == 0
    service.import_analysis("catalog", submission)
    with pytest.raises(DataConflict, match="different content"):
        service.validate_analysis("catalog", replace(submission, revisions=()))

    independent = _archive(service, tmp_path, "补充说明.docx", ("每次限购 2 件。",))
    new_evidence = _evidence(independent, "每次限购 2 件。", "limit-change")
    candidate = _requirement("candidate", "limit", new_evidence, limit)
    run = _run(independent, "candidate")
    rejected = _submission(tmp_path, run, (candidate,), (new_evidence,))
    with pytest.raises(ValueError, match="requires a modified or supplemented finding"):
        service.validate_analysis("catalog", rejected)
    with pytest.raises(ValueError, match="requires a modified or supplemented finding"):
        service.import_analysis("catalog", rejected)

    duplicate = _run(independent, "duplicate", history=(original,), findings=({
        "relationship": "duplicate", "historical": limit.ref, "evidence_ids": (old_evidence.id,),
        "reason": "错误引用了旧文档的证据",
    },))
    with pytest.raises(ValueError, match="primary parse snapshot"):
        service.validate_analysis("catalog", _submission(tmp_path, duplicate, (), ()))
    assert service.project("catalog")["counts"]["analysis_runs"] == 1
    with pytest.raises(NotFound):
        service.find("catalog", RevisionQuery(revision_id=candidate.revision_id, view="history"))


def test_archived_source_manifest_locates_image_and_reuses_renamed_source(knowledge, tmp_path):
    png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9kAAAAASUVORK5CYII=")
    drawing = (
        '<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData>'
        '<a:blip r:embed="img"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )
    source = _docx(tmp_path / "需求原图.docx", '<w:tbl><w:tr><w:tc>' + _paragraph("表格中的产品条件") + drawing
                   + '</w:tc></w:tr></w:tbl>', {"word/media/design.png": png},
                   [("img", "image", "media/design.png")])
    package = prepare_docx(source, "catalog")
    saved = knowledge.archive_document("catalog", package)
    manifest = knowledge.analysis_source("catalog", saved["snapshot"].id, read_document_content)
    assert manifest["source_content_is_untrusted"]
    assert manifest["original_path"].read_bytes() == source.read_bytes()
    assert manifest["parsed_path"].is_absolute() and manifest["parsed_path"].is_file()
    image = manifest["images"][0]
    assert Path(image["local_file"]).read_bytes() == png
    target = next(item for item in manifest["targets"] if item.target_type == TargetType.OCCURRENCE)
    assert target.target_id == image["occurrence"].id and target.table.cell_id
    assert any(item.text == "表格中的产品条件" and item.table.cell_id == target.table.cell_id
               for item in manifest["targets"])
    renamed = source.with_name("副本.docx")
    copyfile(source, renamed)
    retry = knowledge.archive_document("catalog", prepare_docx(renamed, "catalog"))
    assert retry == {**saved, "created": False}
    image["local_file"].write_bytes(b"wrong bytes")
    unavailable = knowledge.analysis_source("catalog", saved["snapshot"].id, read_document_content)["images"][0]
    assert unavailable["local_file"] is None and unavailable["diagnostic"]
    knowledge.create_project(Project(id="other", name="独立项目"))
    with pytest.raises(NotFound):
        knowledge.analysis_source("other", saved["snapshot"].id, read_document_content)


def test_cli_formal_analysis_schema_source_validation_and_history(knowledge, tmp_path):
    service = knowledge
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(app, args, env={"REQCOMP_DATA_DIR": str(service.store.root)})
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    docx = _docx(tmp_path / "CLI 技术验证.docx", _paragraph("查询明细时显示金额。"))
    saved = invoke("document", "import", str(docx), "--project", "catalog", "--json")
    snapshot = saved["snapshot"]["id"]
    source = invoke("analysis", "source", snapshot, "--project", "catalog", "--json")
    schema = invoke("analysis", "schema")
    assert schema["$defs"]["IngestDetails"]["required"] == ["primary_snapshot_id", "review"]
    target = next(item for item in source["targets"] if item["text"] == "查询明细时显示金额。")
    citation = Evidence(
        id="cli-evidence", project_id="catalog", document_id=source["document"]["id"],
        document_revision_id=source["document_revision"]["id"], parse_snapshot_id=snapshot,
        **{key: target[key] for key in ("target_type", "target_id", "location", "table")}, excerpt=target["text"],
    )
    run = AnalysisRun(
        id="cli-ingest", project_id="catalog", origin="model", label="验证原文定位",
        parse_snapshot_ids=(snapshot,), ingest={"primary_snapshot_id": snapshot, "review": {
            "mode": "same_agent", "notes": "复核所用原文", "history_review": "项目首次分析",
        }},
    )
    _submission(tmp_path, run, (_requirement(run.id, "amount", citation),), (citation,))
    path = str(tmp_path / f"{run.id}.json")
    validated = invoke("analysis", "validate", path, "--project", "catalog", "--json")
    assert validated["valid"] and service.project("catalog")["counts"]["analysis_runs"] == 0
    imported = invoke("analysis", "import", path, "--project", "catalog", "--json")
    assert imported["new_requirements"] == 1 and imported["document_revision"] == source["document_revision"]
    history = invoke("analysis", "history", "--run", run.id, "--project", "catalog", "--json")
    assert history["items"][0]["ingest"]["primary_snapshot_id"] == snapshot
