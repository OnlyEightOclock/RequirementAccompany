# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

import pytest

from reqcomp.adapters.parsing.domain import prepare_docx, read_source_xml
from reqcomp.adapters.storage import schema, sqlite
from reqcomp.adapters.storage.backup import copy_data_directory
from reqcomp.adapters.storage.repository import SQLiteRepository
from reqcomp.adapters.storage.sqlite import SQLiteStore, connect
from reqcomp.core.domain.models import AcceptanceCriterion, AnalysisRun, Assertion, Project, Requirement
from reqcomp.core.implementation import (
    ImplementationRecord, ImplementationTracking, StatusUpdate, TestEvidence as EvidenceRecord, TrackingActor,
)
from reqcomp.core.management import DataConflict, Management, NotFound

from test_ooxml_parser import _docx, _paragraph
from test_sqlite_management import HUMAN, make_analysis, make_package


AGENT = TrackingActor.AGENT
MANUAL = TrackingActor.HUMAN


def claim(identifier, text):
    return Assertion(id=identifier, text=text, provenance="human_supplied")


def requirement(project_id="alpha", entity_id="coupons", revision_id="coupon-v1", previous=None):
    return Requirement(
        project_id=project_id, entity_id=entity_id, revision_id=revision_id, title="优惠券",
        assertions=(claim("claim-api", "展示优惠券"), claim("claim-redeem", "支持核销")),
        previous=previous.ref if previous else None, number=2 if previous else 1,
    )


def criterion(target, name, previous=None):
    return AcceptanceCriterion(
        project_id=target.project_id, entity_id=name, revision_id=f"{target.revision_id}:{name}",
        related=(target.ref,), assertions=(claim("criterion", name),),
        verification_method=claim("method", "执行接口回归测试"),
        previous=previous.ref if previous else None, number=2 if previous else 1,
    )


def target_fields(target, identifier):
    return {"id": identifier, "project_id": target.project_id, "requirement_id": target.entity_id,
            "revision_id": target.revision_id}


def record(target, identifier, criteria=(), assertions=(), **kwargs):
    return ImplementationRecord(
        **target_fields(target, identifier), task="实现优惠券接口", implemented="已实现接口和必要校验",
        acceptance_revision_ids=tuple(item.revision_id for item in criteria),
        covered_assertion_ids=assertions, code_paths=("src/coupons.py",), symbols=("get_coupon",), **kwargs,
    )


def evidence_record(target, identifier, result, criteria=(), **kwargs):
    return EvidenceRecord(
        **target_fields(target, identifier), test_type="接口测试", result=result,
        acceptance_revision_ids=tuple(item.revision_id for item in criteria), **kwargs,
    )


@pytest.fixture
def tracking_data(tmp_path):
    store = SQLiteStore(tmp_path / "追溯数据")
    store.initialize()
    management = Management(store, read_source_xml)
    management.create_project(Project(id="alpha", name="Alpha"))
    management.create_project(Project(id="beta", name="Beta"))
    target = requirement()
    management.append("alpha", target)
    management.review("alpha", target.ref, "confirm", actor=HUMAN, reason="已复核需求")
    criteria = (criterion(target, "展示"), criterion(target, "核销"))
    for item in criteria:
        management.append("alpha", item)
        management.review("alpha", item.ref, "confirm", actor=HUMAN, reason="已复核验收条件")
    return store, management, ImplementationTracking(store), target, criteria


def test_progress_regression_reassessment_and_history(tracking_data):
    _, _, tracking, target, criteria = tracking_data

    def summary():
        return tracking.get_status("alpha", target.entity_id)

    assert summary()["status"] == "unknown"
    initial = StatusUpdate(**target_fields(target, "known"), reason="代码中尚无该接口", status="not_implemented")
    assert tracking.update_status(initial, actor=MANUAL)["implementation"].status == "not_implemented"
    unexecuted = evidence_record(target, "planned", "not_run", criteria)
    assert tracking.record_test_evidence(unexecuted, actor=AGENT)["implementation"].status == "not_implemented"
    first = record(target, "api", criteria[:1], ("claim-api",), remaining=("核销接口",))
    assert tracking.record_implementation(first, actor=AGENT)["implementation"].status == "partially_implemented"
    assert not tracking.record_implementation(first, actor=AGENT)["recorded"]
    with pytest.raises(DataConflict, match="different content"):
        tracking.record_implementation(first.model_copy(update={"task": "改写同一记录"}), actor=AGENT)

    unexecuted = evidence_record(target, "not-run", "not_run", criteria)
    assert tracking.record_test_evidence(unexecuted, actor=AGENT)["implementation"].status == "partially_implemented"
    second = record(target, "redeem", criteria[1:], ("claim-redeem",), resolves_remaining=("核销接口",))
    assert tracking.record_implementation(second, actor=AGENT)["implementation"].status == "implemented"
    passed = evidence_record(target, "pass-api", "passed", criteria[:1], command="pytest tests/test_api.py")
    assert tracking.record_test_evidence(passed, actor=AGENT)["implementation"].status == "implemented"
    passed = evidence_record(target, "pass-redeem", "passed", criteria[1:], command="pytest tests/test_redeem.py")
    assert tracking.record_test_evidence(passed, actor=AGENT)["implementation"].status == "verified"
    assert not tracking.record_test_evidence(passed, actor=AGENT)["recorded"]
    failed = passed.model_copy(update={"id": "regression", "result": "failed"})
    assert tracking.record_test_evidence(failed, actor=AGENT)["implementation"].status == "implemented"
    assert summary()["failed_tests"] == 1
    unrelated_pass = passed.model_copy(update={"id": "different-suite", "command": "pytest tests/test_other.py"})
    assert tracking.record_test_evidence(unrelated_pass, actor=AGENT)["implementation"].status == "implemented"
    rerun = passed.model_copy(update={"id": "rerun"})
    assert tracking.record_test_evidence(rerun, actor=AGENT)["implementation"].status == "verified"

    reassess = StatusUpdate(
        **target_fields(target, "code-reverted"), reason="展示接口已删除", invalidated_record_ids=(first.id,),
    )
    result = tracking.update_status(reassess, actor=AGENT)
    assert result["record"].before == "verified" and result["record"].after == "partially_implemented"
    page = tracking.get_status("alpha", target.entity_id, include_history=True, limit=2)
    assert page["has_more"] and [event.record.id for event in page["history"]] == ["code-reverted", "rerun"]
    full = tracking.get_status("alpha", target.entity_id, include_history=True, limit=20)
    assert {first.id, initial.id, failed.id} <= {event.record.id for event in full["history"]}
    assert tracking.list_statuses("alpha", status="verified")["items"] == ()
    assert tracking.list_statuses("alpha", status="partially_implemented")["items"][0].revision_id == target.revision_id


def test_incomplete_scope_revision_history_and_project_isolation(tracking_data):
    _, management, tracking, target, criteria = tracking_data
    assert tracking.record_implementation(record(target, "file-only"), actor=AGENT)[
        "implementation"
    ].status == "partially_implemented"
    nearly = record(target, "claims-missing", criteria, ("claim-api",))
    assert tracking.record_implementation(nearly, actor=AGENT)["implementation"].status == "partially_implemented"
    enough = record(target, "complete", criteria, ("claim-api", "claim-redeem"))
    assert tracking.record_implementation(enough, actor=AGENT)["implementation"].status == "implemented"
    passed = evidence_record(target, "main-suite", "passed", criteria, command="pytest tests/test_coupons.py")
    assert tracking.record_test_evidence(passed, actor=AGENT)["implementation"].status == "verified"

    other = requirement(entity_id="other-coupons", revision_id="other-v1")
    management.append("alpha", other)
    other_record = record(other, "same-api")
    assert other_record.code_paths == enough.code_paths
    assert tracking.record_implementation(other_record, actor=AGENT)["implementation"].status == "partially_implemented"
    newer = requirement(revision_id="coupon-v2", previous=target)
    management.append("alpha", newer)
    assert tracking.get_status("alpha", target.entity_id)["revision_id"] == target.revision_id
    assert tracking.get_status("alpha", newer.entity_id, newer.revision_id)["status"] == "unknown"
    management.review("alpha", newer.ref, "confirm", actor=HUMAN, reason="使用新需求版本")
    assert tracking.get_status("alpha", target.entity_id)["status"] == "unknown"
    item = criterion(newer, "展示", previous=criteria[0])
    management.append("alpha", item)
    management.review("alpha", item.ref, "confirm", actor=HUMAN, reason="使用新验收条件")
    historical = tracking.get_status("alpha", target.entity_id, target.revision_id, include_history=True)
    assert historical["status"] == "verified" and len(historical["history"]) == 4
    with pytest.raises(NotFound, match="outside this requirement revision"):
        tracking.record_implementation(record(newer, "stale", criteria), actor=AGENT)

    management.append("beta", requirement(project_id="beta"))
    assert tracking.get_status("beta", target.entity_id)["status"] == "unknown"
    with pytest.raises(NotFound, match="outside this requirement revision"):
        tracking.record_implementation(record(requirement(project_id="beta"), "cross", criteria), actor=AGENT)
    with pytest.raises(NotFound, match="unknown revision"):
        tracking.get_status("beta", target.entity_id, newer.revision_id)
    page = tracking.list_statuses("alpha", limit=1)
    assert page["has_more"] and page["items"][0].revision_id == newer.revision_id
    assert not tracking.list_statuses("alpha", limit=1, offset=1)["has_more"]


def test_source_boundaries_and_real_run_requirements(tracking_data):
    _, _, tracking, target, criteria = tracking_data
    with pytest.raises(ValueError, match="agent_report"):
        tracking.record_implementation(record(target, "faked", source="code_inspection"), actor=AGENT)
    with pytest.raises(ValueError, match="actually executed"):
        evidence_record(target, "fake-test", "passed", criteria)
    with pytest.raises(ValueError, match="relative path"):
        record(target, "absolute").model_validate(
            {**record(target, "absolute").model_dump(), "code_paths": ("C:/work/file.py",)},
        )
    manual_evidence = evidence_record(target, "manual", "manual_acceptance", criteria, source="human_acceptance")
    with pytest.raises(ValueError, match="manual entry"):
        tracking.record_test_evidence(manual_evidence, actor=AGENT)
    manual_status = StatusUpdate(**target_fields(target, "verified"), status="verified", reason="人工回查通过")
    with pytest.raises(ValueError, match="manual entry"):
        tracking.update_status(manual_status, actor=AGENT)
    with pytest.raises(ValueError, match="recorded human acceptance"):
        tracking.update_status(manual_status, actor=MANUAL)
    tracking.record_test_evidence(manual_evidence, actor=MANUAL)
    assert tracking.update_status(manual_status, actor=MANUAL)["implementation"].status == "verified"
    agent_evaluation = StatusUpdate(**target_fields(target, "evaluation"), reason="已复查现有记录")
    evaluated = tracking.update_status(agent_evaluation, actor=AGENT)
    assert evaluated["implementation"].status == "verified"
    assert evaluated["implementation"].source == "manual"
    assert evaluated["record"].derived_after == "unknown"
    reassess = StatusUpdate(
        **target_fields(target, "invalid-manual"), reason="人工验收证据失效", invalidated_record_ids=("manual",),
    )
    with pytest.raises(ValueError, match="manual entry"):
        tracking.update_status(reassess, actor=AGENT)
    assert tracking.update_status(reassess, actor=MANUAL)["implementation"].status == "unknown"


def test_tracking_writes_rollback_together(tracking_data, monkeypatch):
    _, _, tracking, target, criteria = tracking_data
    original = SQLiteRepository.save_tracking_event

    def fail_after_writes(repo, event):
        original(repo, event)
        raise RuntimeError("simulated commit failure")

    first = record(target, "first", criteria, ("claim-api", "claim-redeem"))
    passed = evidence_record(target, "test", "passed", criteria, command="pytest tests/test_coupons.py")
    with monkeypatch.context() as stage:
        stage.setattr(SQLiteRepository, "save_tracking_event", fail_after_writes)
        for operation, item in (
            (tracking.record_implementation, first),
            (tracking.record_test_evidence, passed),
        ):
            with pytest.raises(RuntimeError, match="simulated commit failure"):
                operation(item, actor=AGENT)
    assert tracking.get_status("alpha", target.entity_id, include_history=True)["history"] == ()
    assert tracking.record_implementation(first, actor=AGENT)["recorded"]
    assert tracking.record_test_evidence(passed, actor=AGENT)["implementation"].status == "verified"


def test_stale_tests_and_backfilled_test_execution_times(tracking_data):
    _, _, tracking, target, criteria = tracking_data
    now = datetime.now(UTC)
    first = record(
        target, "implementation", criteria, ("claim-api", "claim-redeem"),
        implemented_at=now - timedelta(minutes=2), commit_id="b2",
    )
    assert tracking.record_implementation(first, actor=AGENT)["implementation"].status == "implemented"
    old = evidence_record(
        target, "old-execution", "passed", criteria, executed_at=now - timedelta(minutes=3),
        command="pytest tests/test_coupons.py",
    )
    assert tracking.record_test_evidence(old, actor=AGENT)["implementation"].status == "implemented"
    wrong_commit = old.model_copy(update={"id": "old-commit", "commit_id": "a1", "executed_at": now})
    assert tracking.record_test_evidence(wrong_commit, actor=AGENT)["implementation"].status == "implemented"
    backfilled = old.model_copy(update={"id": "matching-execution", "executed_at": now - timedelta(minutes=1)})
    with pytest.raises(ValueError, match="cannot be in the future"):
        tracking.record_test_evidence(
            backfilled.model_copy(update={"executed_at": now + timedelta(days=1)}), actor=AGENT,
        )
    assert tracking.record_test_evidence(backfilled, actor=AGENT)["implementation"].status == "verified"


def test_status_document_scopes_distinguish_primary_and_supporting_sources(tracking_data, tmp_path):
    store, management, tracking, _, _ = tracking_data
    primary = prepare_docx(_docx(tmp_path / "本次.docx", _paragraph("新增优惠券说明")), "alpha")
    historical = prepare_docx(_docx(tmp_path / "历史.docx", _paragraph("历史优惠券约束")), "alpha")
    for package in (primary, historical):
        management.archive_document("alpha", package)
    snapshots = (primary.snapshot.id, historical.snapshot.id)
    formal = AnalysisRun(
        project_id="alpha", id="formal-run", origin="model", label="正式导入", parse_snapshot_ids=snapshots,
        ingest={"primary_snapshot_id": primary.snapshot.id, "review": {
            "mode": "same_agent", "notes": "已对照原文", "history_review": "同项目历史文档交叉检查",
        }},
    )
    legacy = AnalysisRun(
        project_id="alpha", id="legacy-run", origin="archived_model", label="旧版导入", parse_snapshot_ids=snapshots,
    )
    with store.transaction(write=True) as repo:
        for run in (formal, legacy):
            repo.put_run(run, run.id)
            entry = Requirement(
                project_id="alpha", revision_id=f"{run.id}-revision", title=run.label, entity_id=run.id,
                analysis_run_id=run.id, assertions=(Assertion(id="claim", text="附加约束", provenance="proposed"),),
            )
            repo.save_candidates((entry,))

    for scope in ({"document_id": historical.document.id}, {"document_revision_id": historical.revision.id}):
        assert [entry.requirement_id for entry in tracking.list_statuses("alpha", **scope)["items"]] == ["legacy-run"]
        assert tracking.list_statuses("alpha", analysis_run_id=formal.id, **scope)["items"] == ()
    assert [entry.requirement_id for entry in tracking.list_statuses(
        "alpha", document_id=primary.document.id, analysis_run_id=formal.id,
    )["items"]] == ["formal-run"]


@pytest.fixture
def populated_v1(tmp_path, monkeypatch):
    store = SQLiteStore(tmp_path / "迁移前的旧库")
    management = Management(store, read_source_xml)
    with monkeypatch.context() as old:
        old.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:1])
        old.setattr(schema, "SCHEMA_VERSION", 1)
        old.setattr(sqlite, "SCHEMA_VERSION", 1)
        store.initialize()
        submission = make_analysis(make_package(tmp_path))
        management.import_analysis("alpha", submission, create_project=True)
        management.review("alpha", submission.revisions[0].ref, "confirm", actor=HUMAN, reason="已核对原文")
    return store, management, submission


def test_migrate_v1_preserves_data_and_restorable_backup(populated_v1, tmp_path):
    store, management, submission = populated_v1
    assert store.status()["migration_required"]
    status = store.initialize()
    assert status["schema_version"] == schema.SCHEMA_VERSION
    backup = Path(status["migration_backup"])
    assert SQLiteStore(backup).status()["schema_version"] == 1
    assert management.verify_evidence() == 1
    target = submission.revisions[0]
    tracking = ImplementationTracking(store)
    assert tracking.get_status("alpha", target.entity_id)["status"] == "unknown"
    tracking.record_implementation(record(target, "legacy"), actor=AGENT)
    relocated = tmp_path / "另一个中文目录" / "追溯恢复副本"
    copy_data_directory(store.root, relocated, read_source_xml, writable=True)
    assert ImplementationTracking(SQLiteStore(relocated)).get_status(
        "alpha", target.entity_id, include_history=True,
    )["history"][0].record.id == "legacy"
    assert Management(SQLiteStore(relocated), read_source_xml).verify_evidence() == 1
    restored_v1 = tmp_path / "旧版恢复"
    assert copy_data_directory(backup, restored_v1, read_source_xml, writable=True)["schema_version"] == 1
    restored = SQLiteStore(restored_v1)
    assert restored.status()["migration_required"]
    assert restored.initialize()["schema_version"] == schema.SCHEMA_VERSION
    assert Management(restored, read_source_xml).verify_evidence() == 1


def test_failed_v1_migration_rolls_back_and_keeps_intact_backup(populated_v1, monkeypatch):
    store, management, _ = populated_v1
    broken = schema.MIGRATIONS[1] + "\nCREATE TABLE projects (id TEXT);\n"
    with monkeypatch.context() as damage:
        damage.setattr(schema, "MIGRATIONS", (schema.MIGRATIONS[0], broken, *schema.MIGRATIONS[2:]))
        with pytest.raises(sqlite3.OperationalError, match="already exists"):
            store.initialize()
    assert store.status()["schema_version"] == 1
    with closing(connect(store.database, "ro")) as db:
        assert db.execute("SELECT name FROM sqlite_schema WHERE name = 'implementation_events'").fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM review_events").fetchone() == (1,)
    backups = list((store.root / "backups").iterdir())
    assert len(backups) == 1 and SQLiteStore(backups[0]).status()["schema_version"] == 1
    assert store.initialize()["schema_version"] == schema.SCHEMA_VERSION
    assert management.verify_evidence() == 1
