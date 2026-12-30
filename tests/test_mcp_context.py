# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
import asyncio
from base64 import b64decode
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from hashlib import sha256
import json
import shutil
from struct import pack
from zlib import crc32

from mcp import Client, StdioServerParameters
import pytest

from reqcomp.adapters.analysis_input import load_analysis
from reqcomp.adapters.parsing.domain import prepare_docx, read_source_xml
from reqcomp.adapters.storage.sqlite import SQLiteStore, connect
from reqcomp.core.domain.models import (
    AcceptanceCriterion, Assertion, BusinessRule, Constraint, EntityKind, Evidence, ImageRegion, PixelSize,
    Project, Requirement, TargetType,
)
from reqcomp.core.domain.review import ReviewAction
from reqcomp.core.management import Management

from test_ooxml_parser import _docx, _paragraph
from test_sqlite_management import FORMAL, HUMAN, WORKSPACE, make_analysis, make_package, run_cli


@asynccontextmanager
async def session(root, cwd, *, write=False):
    command = shutil.which("reqcomp-mcp")
    assert command, "Run with uv run --locked pytest"
    cwd.mkdir(exist_ok=True)
    parameters = StdioServerParameters(command=command, cwd=cwd, env={
        "REQCOMP_DATA_DIR": str(root), "REQCOMP_MCP_WRITE": "1" if write else "0",
    })
    async with asyncio.timeout(45), Client(parameters) as client:
        yield client


async def call(client, tool, **args):
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    assert result.structured_content == json.loads(result.content[0].text)
    return result.structured_content, result


async def error(client, tool, message, **args):
    result = await client.call_tool(tool, args)
    assert result.is_error, result
    assert message in result.content[0].text


def stored_bytes(root):
    return {path.relative_to(root): sha256(path.read_bytes()).hexdigest() for path in root.rglob("*")
            if path.is_file() and path.suffix not in {".sqlite3-wal", ".sqlite3-shm"}}


def test_discovery_start_stop_and_missing_database(tmp_path):
    root = tmp_path / "尚未初始化"

    async def check():
        for _ in range(2):
            async with session(root, tmp_path / "另一个项目") as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                assert set(tools) == {"health", "list_projects", "get_project_overview", "search_requirements",
                                      "get_requirement_context", "get_evidence", "get_document_elements",
                                      "get_open_issues", "evaluate_requirement_usage", "get_analysis_history",
                                      "get_implementation_status", "list_implementation_statuses"}
                assert all(tool.annotations.read_only_hint for tool in tools.values())
                assert tools["get_evidence"].input_schema["required"] == ["project_id", "evidence_id"]
                assert (await call(client, "health"))[0]["data_dir"] == str(root)
                await error(client, "list_projects", "run reqcomp db init")
                await error(client, "review_confirm", "review_confirm", project_id="alpha")
    asyncio.run(check())
    assert not root.exists()


def test_tracking_over_stdio_round_trips_through_cli(tmp_path):
    root = tmp_path / "正式配置之外"
    store = SQLiteStore(root)
    store.initialize()
    service = Management(store, read_source_xml)
    submission = make_analysis(make_package(tmp_path))
    service.import_analysis("alpha", submission, create_project=True)
    requirement = submission.revisions[0]
    identifiers = {"project_id": "alpha", "requirement_id": requirement.entity_id,
                   "revision_id": requirement.revision_id}
    record = dict(identifiers, id="record-1", task="接入发券接口", implemented="记录领券动作",
                  code_paths=["src/coupons.py"], symbols=["claim_coupon"])
    test = dict(identifiers, id="test-1", test_type="integration", result="not_run")

    async def check():
        async with session(root, tmp_path / "另一个项目", write=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for name in ("record_implementation", "record_test_evidence", "update_implementation_status"):
                assert not tools[name].annotations.read_only_hint
                assert tools[name].annotations.idempotent_hint
            result, _ = await call(client, "get_implementation_status", **identifiers)
            assert result["status"] == "unknown"
            await error(client, "record_implementation", "agent_report", record=dict(record, source="code_inspection"))
            await error(client, "record_test_evidence", "manual entry",
                        record=dict(test, result="manual_acceptance", source="human_acceptance"))
            await error(client, "record_implementation", "not_found", record=dict(record, project_id="missing"))
            await error(client, "record_implementation", "not_found", record=dict(record, revision_id="missing"))
            await error(client, "record_implementation", "no matching", record=dict(record, requirement_id="missing"))
            await error(client, "record_implementation", "relative path", record=dict(record, code_paths=["../other"]))
            result, _ = await call(client, "record_implementation", record=record)
            assert result["recorded"] and result["implementation"]["status"] == "partially_implemented"
            result, _ = await call(client, "record_implementation", record=record)
            assert not result["recorded"]
            await error(client, "record_implementation", "conflict", record=dict(record, task="不同内容"))
            result, _ = await call(client, "record_test_evidence", record=test)
            assert result["recorded"]
            await error(client, "update_implementation_status", "manual entry", update=dict(
                identifiers, id="update-1", status="verified", reason="人工声明",
            ))
            result, _ = await call(client, "update_implementation_status", update=dict(
                identifiers, id="update-1", invalidated_record_ids=[record["id"]], reason="代码已变更",
            ))
            assert result["recorded"] and result["implementation"]["status"] == "unknown"
            result, _ = await call(client, "search_requirements", project_id="alpha",
                                   analysis_run_id=submission.run.id, view="history", kind="requirement")
            assert result["items"][0]["implementation_status"] == "unknown"
            await error(client, "search_requirements", "not_found", project_id="alpha", analysis_run_id="missing")
            result, _ = await call(client, "get_analysis_history", project_id="alpha", run_id=submission.run.id)
            assert [row["run_id"] for row in result["items"]] == [submission.run.id]
            await error(client, "get_analysis_history", "run_id is required", project_id="alpha", section="findings")

        async with session(root, tmp_path / "只读项目") as client:
            await error(client, "record_implementation", "record_implementation", record=record)
            result, _ = await call(client, "list_implementation_statuses", project_id="alpha", status="unknown")
            assert len(result["items"]) == 1

    asyncio.run(check())
    result = run_cli(root, "implementation", "show", requirement.entity_id, "--project", "alpha",
                     "--revision", requirement.revision_id, "--history")
    assert {entry["record"]["id"] for entry in result["history"]} == {"record-1", "test-1", "update-1"}


def test_l2_policy_pagination_revision_and_cycle_over_stdio(tmp_path):
    store = SQLiteStore(tmp_path / "需求 数据")
    service = Management(store, read_source_xml)
    store.initialize()
    submission = make_analysis(make_package(tmp_path))
    requirement, issue = submission.revisions
    claim = Assertion(id="rule", text="优惠券规则：" + "中" * 650, provenance="proposed")
    rule = BusinessRule(project_id="alpha", entity_id="rule", revision_id="rule-v1", analysis_run_id=submission.run.id,
                        assertions=(claim,), related=(requirement.ref,), scope="发券",
                        branches=({"assertion_id": claim.id, "kind": "normal", "trigger": "领取", "outcome": "发券"},))
    constraint = Constraint(project_id="alpha", entity_id="constraint", revision_id="constraint-v1", analysis_run_id=submission.run.id,
                            assertions=(claim,), related=(requirement.ref,))
    criterion = AcceptanceCriterion(project_id="alpha", entity_id="test", revision_id="test-v1", analysis_run_id=submission.run.id,
                                    assertions=(claim,), related=(requirement.ref,),
                                    verification_method=claim.model_copy(update={"id": "method", "text": "验证到期"}))
    requirement = requirement.model_copy(update={"related": (rule.ref,)})
    service.import_analysis("alpha", replace(submission, revisions=(requirement, issue, rule, constraint, criterion)),
                            create_project=True)
    other = make_analysis(make_package(tmp_path, project="beta", text="领取优惠券后 30 天内可用"))
    other_req = other.revisions[0].model_copy(update={"entity_id": "other", "revision_id": "other-v1"})
    other_issue = other.revisions[1].model_copy(update={"entity_id": "beta-only", "revision_id": "beta-v1",
                                                       "related": (other_req.ref,)})
    service.import_analysis("beta", replace(other, revisions=(other_req, other_issue)), create_project=True)
    before = stored_bytes(store.root)

    async def pending():
        async with session(store.root, tmp_path / "另一个项目") as client:
            overview, _ = await call(client, "get_project_overview", project_id="alpha")
            assert overview["counts"]["open_questions"] == 1
            assert overview["current_by_kind"]["requirement"] == 1

            for match, total in (("all", 1), ("any", 4)):
                search, _ = await call(client, "search_requirements", project_id="alpha", keywords=["优惠券", "7 天"],
                                       provenance="explicit" if match == "all" else None, match=match, limit=1)
                assert search["total"] == total
                assert search["next_offset"] == (1 if match == "any" else None)
            search, _ = await call(client, "search_requirements", project_id="alpha", keywords=["优惠券"], limit=1, offset=3)
            assert search["items"][0]["entity_id"] == "coupon"
            assert search["items"][0]["matches"][0]["title"]

            context, _ = await call(client, "get_requirement_context", project_id="alpha", requirement_id="coupon")
            assert context["entity"]["revision_role"] == "pending_candidate"
            assert context["confirmed_revision_id"] is None and context["default_revision_id"] == "coupon-v1"
            assert context["relation_depth"] == 1
            for kind in ("business_rule", "constraint", "acceptance_criterion", "question"):
                assert context["sections"][kind]["total"] == 1
            assert context["sections"]["business_rule"]["items"][0]["summary"]["next_offset"] == 250
            assert context["sections"]["usage"]["core_decision"]["disposition"] == "needs_human_confirmation"
            assert context["sections"]["evidence"]["items"][0]["relationship"] == "supports"

            details, _ = await call(client, "get_requirement_context", project_id="alpha", requirement_id="rule",
                                    kind="business_rule", revision_id="rule-v1", detailed=True)
            assert details["sections"]["assertions"]["items"][0]["text"]["text"] == claim.text
            assert details["sections"]["requirement"]["items"][0]["entity_id"] == "coupon"
            assert details["sections"]["branches"]["items"][0]["outcome"]["text"] == "发券"
            issues, _ = await call(client, "get_open_issues", project_id="alpha", requirement_id="coupon",
                                   kind="question", review_status="pending_review")
            assert issues["items"][0]["related_requirements"]["items"][0]["revision_id"] == "coupon-v1"
            for impact, disposition in (("unrelated", "development_basis"), ("major", "blocks_related_work")):
                decision, _ = await call(client, "evaluate_requirement_usage", project_id="alpha", requirement_id="coupon",
                                         assertion_ids=["validity"], task_issues=[{
                                             "kind": "question", "entity_id": "cutoff", "revision_id": "cutoff-v1", "impact": impact,
                                         }])
                assert decision["core_decision"]["disposition"] == disposition
            await error(client, "evaluate_requirement_usage", "assertion IDs", project_id="alpha",
                        requirement_id="coupon", assertion_ids=["unknown"])
            await error(client, "evaluate_requirement_usage", "unknown revision", project_id="alpha",
                        requirement_id="coupon", task_issues=[{"kind": "question", "entity_id": "beta-only",
                                                              "revision_id": "beta-v1", "impact": "major"}])
            for bad_args in ({"limit": 41}, {"offset": -1}, {"keywords": "优惠券"}, {"keywords": [" "]}):
                await error(client, "search_requirements", "validation", project_id="alpha", **bad_args)
            await error(client, "get_open_issues", "requires requirement_id", project_id="alpha", requirement_revision_id="not-a-requirement")
            await error(client, "get_requirement_context", "not_found", project_id="alpha", requirement_id="other")
            await error(client, "get_requirement_context", "not_found", project_id="beta", requirement_id="coupon")
            await error(client, "get_open_issues", "not_found", project_id="alpha", requirement_id="other",
                        requirement_revision_id="other-v1")
            original, _ = await call(client, "get_evidence", project_id="beta", evidence_id="e-1")
            assert "30 天" in original["element"]["text"]["text"]
    asyncio.run(pending())
    assert stored_bytes(store.root) == before

    service.review("alpha", requirement.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="核查原件")
    newer = requirement.model_copy(update={"number": 2, "previous": requirement.ref, "revision_id": "coupon-v2",
                                           "title": "新版优惠券", "related": (), "analysis_run_id": None})
    service.append("alpha", newer)
    service.review("alpha", issue.ref, ReviewAction.RESOLVE, actor=HUMAN, reason="固定使用业务时区", resolution="按业务时区")

    async def revisions():
        async with session(store.root, tmp_path / "另一个项目") as client:
            current, _ = await call(client, "get_requirement_context", project_id="alpha", requirement_id="coupon")
            assert current["entity"]["revision_role"] == "current_confirmed"
            assert current["default_revision_id"] == "coupon-v1"
            assert {row["revision_id"] for row in current["sections"]["revisions"]["items"]} == {"coupon-v1", "coupon-v2"}
            candidate, _ = await call(client, "get_requirement_context", project_id="alpha", requirement_id="coupon",
                                      revision_id="coupon-v2")
            assert candidate["entity"]["revision_role"] == "pending_candidate"
            assert candidate["sections"]["question"]["items"] == []
            assert candidate["sections"]["usage"]["core_decision"]["reasons"] == ["candidate_for_reviewed_identity"]
            for state, total in (("open", 0), ("closed", 1)):
                issues, _ = await call(client, "get_open_issues", project_id="alpha", state=state)
                assert issues["total"] == total
            await error(client, "get_requirement_context", "not_found", project_id="alpha", requirement_id="rule",
                        kind="business_rule", revision_id="coupon-v1")
            service.review("alpha", newer.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="核查新版")
            past, _ = await call(client, "get_requirement_context", project_id="alpha", requirement_id="coupon",
                                 revision_id="coupon-v1")
            assert past["entity"]["revision_role"] == "historical" and past["confirmed_revision_id"] == "coupon-v2"
            assert past["sections"]["usage"]["core_decision"]["disposition"] == "do_not_use"
    asyncio.run(revisions())


def test_l3_table_region_native_image_and_path_isolation(tmp_path):
    store = SQLiteStore(tmp_path / "数据目录")
    store.initialize()
    service = Management(store, read_source_xml)
    png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9kAAAAASUVORK5CYII=")
    comment = b"tEXtComment\0" + b"x" * (512 * 1024)
    large_png = png[:33] + pack(">I", len(comment) - 4) + comment + pack(">I", crc32(comment)) + png[33:]
    drawing = (
        '<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData>'
        '<a:blip r:embed="img"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'
    )
    table = '<w:tbl><w:tr><w:tc>' + _paragraph("优惠券天数") + '</w:tc><w:tc>' + drawing + '</w:tc></w:tr></w:tbl>'
    source = _docx(tmp_path / "产品需求.docx", _paragraph("原始说明") + table + drawing.replace('"img"', '"large"'),
                   {"word/media/p.png": png, "word/media/large.png": large_png},
                   [("img", "image", "media/p.png"), ("large", "image", "media/large.png")])
    package = prepare_docx(source, "alpha")
    image_target, large_target = [item for item in package.targets if item.target_type == TargetType.OCCURRENCE]
    pixel_size = PixelSize(width=1, height=1)
    package = replace(package, targets=tuple(item.model_copy(update={"image_size": pixel_size})
                                             if item == image_target else item for item in package.targets))
    region = ImageRegion(pixel_size=pixel_size, left=0, top=0, right=1, bottom=1)
    image_evidence = Evidence(
        id="e-region", project_id="alpha", document_id=package.document.id, document_revision_id=package.revision.id,
        parse_snapshot_id=package.snapshot.id, target_type=image_target.target_type, target_id=image_target.target_id,
        location=image_target.location, image_region=region, table=image_target.table,
    )
    submission = make_analysis(package)
    text_evidence = submission.evidence[0]
    text_target = next(item for item in package.targets if item.target_id == text_evidence.target_id)
    text_evidence = text_evidence.model_copy(update={"table": text_target.table})
    large_evidence = image_evidence.model_copy(update={"id": "e-large", "target_id": large_target.target_id,
                                                       "location": large_target.location, "image_region": None, "table": None})
    image_requirement = Requirement(
        project_id="alpha", entity_id="image-rule", revision_id="image-rule-v1", title="图示规则",
        analysis_run_id=submission.run.id, assertions=(Assertion(
            id="visual", text="图示业务条件", provenance="explicit",
            evidence=({"evidence_id": large_evidence.id, "relationship": "supports"},),
        ),),
    )
    service.import_analysis("alpha", replace(submission, evidence=(text_evidence, image_evidence, large_evidence),
                                             revisions=(*submission.revisions, image_requirement)), create_project=True)
    service.create_project(Project(id="beta", name="隔离项目"))
    next_doc = make_package(tmp_path, document=package.document, text="新原件")
    service.import_document("alpha", next_doc)

    async def check():
        async with session(store.root, tmp_path / "另一个项目") as client:
            proof, result = await call(client, "get_evidence", project_id="alpha", evidence_id="e-region")
            assert proof["evidence"]["image_region"] == region.model_dump(mode="json")
            assert proof["image"]["delivery"] == "native_image"
            assert proof["validity"] == {"locator_verified": True, "original_verified": True, "snapshot_verified": True}
            assert result.content[1].type == "image" and result.content[1].mime_type == "image/png"
            assert b64decode(result.content[1].data) == png
            image, result = await call(client, "get_evidence", project_id="alpha", evidence_id="e-region", include_image=False)
            assert image["image"]["delivery"] == "metadata_only" and len(result.content) == 1
            assert (store.root / image["image"]["local_file"]["path"]).read_bytes() == png
            large, result = await call(client, "get_evidence", project_id="alpha", evidence_id="e-large")
            assert large["image"]["delivery"] == "local_file" and len(result.content) == 1
            assert "size limits" in large["image"]["diagnostic"]
            assert (store.root / large["image"]["local_file"]["path"]).read_bytes() == large_png
            usage, _ = await call(client, "evaluate_requirement_usage", project_id="alpha", requirement_id="image-rule")
            assert usage["core_decision"]["reasons"] == ["explicit_assertion_lacks_located_support"]

            text, _ = await call(client, "get_evidence", project_id="alpha", evidence_id="e-1", text_limit=3)
            assert text["element"]["text"] == {"text": "优惠券", "total_chars": 5, "offset": 0, "next_offset": 3}
            assert text["evidence"]["table"] == text_evidence.table.model_dump(mode="json")
            args = {"project_id": "alpha", "document_revision_id": package.revision.id,
                    "snapshot_id": package.snapshot.id, "element_ids": [text["element"]["id"]]}
            result, _ = await call(client, "get_document_elements", **args, before=1, after=1, limit=1)
            assert result["sections"]["elements"]["total"] == 3 and result["sections"]["elements"]["next_offset"] == 1
            cells, _ = await call(client, "get_document_elements", **args, section="table_cells")
            assert "优惠券天数" in [row["text"]["text"] for row in cells["sections"]["table_cells"]["items"]]
            pictures, _ = await call(client, "get_document_elements", **{
                **args, "element_ids": [proof["image"]["occurrence"]["element_id"]],
            })
            assert pictures["sections"]["images"]["items"][0]["evidence_ids"]["items"] == ["e-region"]
            for override in ({"project_id": "beta"}, {"document_revision_id": next_doc.revision.id},
                             {"snapshot_id": "../snapshot.json"}, {"element_ids": ["../secret"]}):
                await error(client, "get_document_elements", "not_found", **{**args, **override})
            await error(client, "get_document_elements", "validation", before=6, **args)
            await error(client, "get_evidence", "not_found", project_id="beta", evidence_id="e-region")
            await error(client, "get_evidence", "not_found", project_id="alpha", evidence_id="../outside.docx")

            outside = tmp_path / "outside.txt"
            outside.write_text("outside-marker", encoding="utf-8")
            with closing(connect(store.database, "rw")) as db:
                db.execute("PRAGMA foreign_keys = OFF")
                db.execute("UPDATE snapshot_assets SET resource_path = '../outside.txt' WHERE project_id = 'alpha'")
            await error(client, "get_evidence", "invalid_data", project_id="alpha", evidence_id="e-region")
    asyncio.run(check())


def test_real_task06_samples_via_stdio_and_cli(private_samples, tmp_path):
    expected = {private_samples["first"]: (62, 184, 42, 68, 17, 4), private_samples["second"]: (73, 310, 56, 122, 18, 1)}
    if not all((FORMAL / f"{code}.json").is_file() for code in expected):
        pytest.skip("local task 05 exports are unavailable")
    root = tmp_path / "真实样本 数据"
    run_cli(root, "db", "init")
    samples = {}
    for code in expected:
        path = FORMAL / f"{code}.json"
        sample = load_analysis(path, WORKSPACE)
        run_cli(root, "analysis", "import", str(path), "--workspace", str(WORKSPACE), "--create-project",
                "--project", sample.run.project_id)
        samples[code] = sample
    before = stored_bytes(root)

    async def check():
        async with session(root, tmp_path / "业务 项目") as client:
            async def measure(tool, **args):
                data, result = await call(client, tool, **args)
                body = result.content[0].text
                images = sum(len(b64decode(block.data)) for block in result.content if block.type == "image")
                print(f"{tool}: {len(body)} chars / {len(body.encode('utf-8'))} bytes, image {images} bytes")
                return data, result

            projects, _ = await measure("list_projects")
            assert projects["items"] == run_cli(root, "project", "list")
            for code, sample in samples.items():
                print(code)
                project_id = sample.run.project_id
                other_id = next(item.run.project_id for item in samples.values() if item is not sample)
                cli_project = run_cli(root, "project", "show", "--project", project_id)
                overview, _ = await measure("get_project_overview", project_id=project_id)
                assert overview["project"] == cli_project["project"] and overview["counts"] == cli_project["counts"]
                assert tuple(overview["counts"][name] for name in (
                    "revisions", "evidence_links", "evidence", "entity_links", "open_questions", "open_conflicts",
                )) == expected[code]
                assert overview["counts"]["reviews"] == 0

                keyword = private_samples["keywords"][code]
                matches, _ = await measure("search_requirements", project_id=project_id, keywords=[keyword])
                cli_matches = run_cli(root, "requirement", "search", keyword, "--project", project_id)
                assert matches["total"] == len(cli_matches)
                print(f"keyword candidates: {len(cli_matches)}")
                assert [row["revision_id"] for row in matches["items"]] == [row["revision"]["revision_id"] for row in cli_matches[:10]]
                requirement = next(item for item in sample.revisions if item.kind == EntityKind.REQUIREMENT)
                cli_context = run_cli(root, "requirement", "show", requirement.entity_id, "--project", project_id)
                args = {"project_id": project_id, "requirement_id": requirement.entity_id}
                context, _ = await measure("get_requirement_context", **args)
                assert context["entity"]["revision_id"] == cli_context["entry"]["revision"]["revision_id"]
                for kind in EntityKind:
                    linked = [item["revision"]["revision_id"] for item in cli_context["related"] if item["revision"]["kind"] == kind]
                    assert context["sections"][kind]["total"] == len(linked)
                    assert [row["revision_id"] for row in context["sections"][kind]["items"]] == linked[:4]
                assert {row["evidence_id"] for row in context["sections"]["evidence"]["items"]} <= {
                    row["evidence"]["id"] for row in cli_context["evidence"]}
                await error(client, "get_requirement_context", "not_found", **{**args, "project_id": other_id})

                proof = next(item for item in sample.evidence if item.target_type == TargetType.ELEMENT and item.excerpt)
                text, _ = await measure("get_evidence", project_id=project_id, evidence_id=proof.id,
                                        include_source_xml=True, text_limit=3000)
                cli_text = run_cli(root, "evidence", "show", proof.id, "--project", project_id)
                assert text["source_xml"]["text"] == cli_text["source_xml"][:3000]
                assert text["evidence"]["excerpt"]["text"] == cli_text["source"]["evidence"]["excerpt"][:3000]
                await error(client, "get_evidence", "not_found", project_id=other_id, evidence_id=proof.id)
                await measure("get_document_elements", project_id=project_id, document_revision_id=proof.document_revision_id,
                              snapshot_id=proof.parse_snapshot_id, element_ids=[proof.target_id], before=1, after=1)

                supported = {asset.id for asset in sample.source.assets if len(asset.resource.data) <= 512 * 1024
                             and asset.source_path.endswith((".png", ".jpeg", ".jpg"))}
                picture = next(item for item in sample.evidence if item.target_type == TargetType.OCCURRENCE
                               and sample.source.occurrence_assets.get(item.target_id) in supported)
                data, result = await measure("get_evidence", project_id=project_id, evidence_id=picture.id)
                original = run_cli(root, "evidence", "show", picture.id, "--project", project_id)
                assert data["image"]["delivery"] == "native_image" and result.content[1].type == "image"
                assert b64decode(result.content[1].data) == (root / original["source"]["asset_path"]).read_bytes()

                issues, _ = await measure("get_open_issues", **args)
                cli_issues = [item["revision"]["revision_id"] for item in cli_context["related"] if item["is_open"]]
                assert issues["total"] == len(cli_issues)
                assert [row["revision_id"] for row in issues["items"]] == cli_issues[:8]
                usage, _ = await measure("evaluate_requirement_usage", **args, limit=4)
                assert usage["core_decision"] == context["sections"]["usage"]["core_decision"]
                print(f"related open issues: {issues['total']}, use: {usage['core_decision']['disposition']}")
    asyncio.run(check())
    assert stored_bytes(root) == before
