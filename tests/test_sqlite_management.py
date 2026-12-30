# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
from shutil import copytree
import sqlite3

import pytest
from typer.testing import CliRunner

from reqcomp.adapters.analysis_input import FormalAnalysis, load_analysis
from reqcomp.adapters.parsing.domain import prepare_docx, read_source_xml
from reqcomp.adapters.storage.backup import copy_data_directory
from reqcomp.adapters.storage.files import FileBatch, contained_path
from reqcomp.adapters.storage.schema import DATABASE_NAME, SCHEMA_VERSION
from reqcomp.adapters.storage.sqlite import SQLiteStore, connect
from reqcomp.cli import app
from reqcomp.core.domain.models import (
    AnalysisRun, Assertion, Conflict, EntityKind, Evidence, Project, Question, Requirement, ReviewStatus,
)
from reqcomp.core.domain.review import ReviewAction, ReviewActor
from reqcomp.core.management import AnalysisSubmission, DataConflict, Management, NotFound, RevisionQuery

from test_ooxml_parser import _docx, _paragraph

WORKSPACE = Path(__file__).resolve().parents[1]
FORMAL = WORKSPACE / "data/requirement-understanding/formal-v05"
HUMAN = ReviewActor(type="human", id="reviewer")


def invoke(root: Path, *args: str):
    return CliRunner().invoke(app, [*args, "--json"], env={"REQCOMP_DATA_DIR": str(root)})


def run_cli(root: Path, *args: str):
    result = invoke(root, *args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.fixture
def data(tmp_path):
    store = SQLiteStore(tmp_path / "需求数据")
    store.initialize()
    return store, Management(store, read_source_xml)


def make_package(tmp_path, project="alpha", document=None, text="领取优惠券后 7 天内可用"):
    source = _docx(tmp_path / "需求变更.docx", _paragraph(text))
    return prepare_docx(source, project, document)


def make_analysis(package):
    project = Project(id=package.document.project_id, name="示例")
    run = AnalysisRun(id="run-1", project_id=project.id, origin="model", label="示例分析",
                      parse_snapshot_ids=(package.snapshot.id,))
    target = next(item for item in package.targets if item.text and "优惠券" in item.text)
    evidence = Evidence(
        id="e-1", project_id=project.id, document_id=package.document.id, document_revision_id=package.revision.id,
        parse_snapshot_id=package.snapshot.id, target_type=target.target_type, target_id=target.target_id,
        location=target.location, excerpt="优惠券",
    )
    entry = Requirement(
        project_id=project.id, entity_id="coupon", revision_id="coupon-v1", title="优惠券",
        analysis_run_id=run.id, assertions=(Assertion(
            id="validity", text="领取后 7 天内可用", provenance="explicit",
            evidence=({"evidence_id": evidence.id, "relationship": "supports"},),
        ),),
    )
    issue = Question(
        project_id=project.id, entity_id="cutoff", revision_id="cutoff-v1", analysis_run_id=run.id,
        reason="缺少时区", related=(entry.ref,),
        assertions=(Assertion(id="question", text="按哪个时区截止？", provenance="proposed"),),
    )
    return AnalysisSubmission(run=run, source=package, evidence=(evidence,), revisions=(entry, issue), project=project)


def test_schema_init_version_and_foreign_keys(tmp_path):
    root = tmp_path / "新数据"
    assert not run_cli(root, "db", "status")["initialized"]
    assert not root.exists()
    first = run_cli(root, "db", "init")
    assert first == run_cli(root, "db", "init")
    assert first["schema_version"] == SCHEMA_VERSION and first["journal_mode"] == "wal"
    assert first["foreign_keys"]
    db_file = root / DATABASE_NAME
    with closing(connect(db_file, "rw")) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            db.execute("INSERT INTO documents VALUES ('nonexistent','d1','{}')")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    assert "unsupported database schema" in invoke(root, "db", "status").output
    assert invoke(root, "db", "init").exit_code == 1
    with closing(connect(db_file, "ro")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION + 1,)


def test_refuses_unrecognized_database_and_paths(tmp_path):
    with closing(connect(tmp_path / DATABASE_NAME, "rwc")) as db:
        db.execute("CREATE TABLE unrelated(id)")
    assert invoke(tmp_path, "db", "init").exit_code == 1
    with closing(connect(tmp_path / DATABASE_NAME, "ro")) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("unrelated",)]
    for path in ("../escape", "objects/../../escape", "C:/outside", "objects\\outside", "/outside"):
        with pytest.raises(ValueError):
            contained_path(tmp_path, path)


def test_cli_document_revisions_are_immutable_and_project_scoped(data, tmp_path):
    store, _ = data
    for project in ("alpha", "beta"):
        assert run_cli(store.root, "project", "create", "--id", project, "--name", project)["created"]
    source = _docx(tmp_path / "原始需求.docx", _paragraph("领取后 7 天失效"))
    original = source.read_bytes()
    first = run_cli(store.root, "document", "import", str(source), "--project", "alpha")
    doc_id = first["document"]["id"]
    assert source.read_bytes() == original
    managed = store.root / first["revision"]["original_path"]
    assert managed.read_bytes() == original
    assert not run_cli(store.root, "document", "import", str(source), "--project", "alpha")["created"]
    change = _docx(tmp_path / "新的版本.docx", _paragraph("领取后 14 天失效"))
    blocked = invoke(store.root, "document", "import", str(change), "--project", "beta", "--document", doc_id)
    assert blocked.exit_code == 1 and "unknown document" in blocked.output
    second = run_cli(store.root, "document", "import", str(change), "--project", "alpha", "--document", doc_id)
    assert first["revision"]["id"] != second["revision"]["id"]
    assert run_cli(store.root, "document", "list", "--project", "beta") == []
    history = run_cli(store.root, "document", "history", doc_id, "--project", "alpha")
    assert history == [first["revision"], second["revision"]]
    assert managed.read_bytes() == original


def test_cli_imports_formal_analysis_against_an_existing_parse_snapshot(data, tmp_path, monkeypatch):
    store, _ = data
    run_cli(store.root, "project", "create", "--id", "alpha", "--name", "示例")
    package = make_package(tmp_path)
    original = tmp_path / package.revision.filename
    result = run_cli(store.root, "document", "import", str(original), "--project", "alpha")
    assert result["snapshot"]["id"] == package.snapshot.id
    submission = make_analysis(package)
    analysis = FormalAnalysis(analysis_run=submission.run, evidence=submission.evidence,
                              revisions=submission.revisions)
    path = tmp_path / "分析结果.json"
    path.write_text(analysis.model_dump_json(), encoding="utf-8")

    def unexpected_parse(*args, **kwargs):
        raise AssertionError("analysis import must reuse the existing parse snapshot")

    monkeypatch.setattr("reqcomp.cli_data.prepare_docx", unexpected_parse)
    report = run_cli(store.root, "analysis", "import", str(path), "--project", "alpha")
    assert report["counts"]["parse_snapshots"] == 1
    assert report["new_revisions"] == 2 and report["new_evidence"] == 1
    assert run_cli(store.root, "evidence", "show", "e-1", "--project", "alpha")["source_xml"]


def test_analysis_retry_conflict_and_cross_project_foreign_key(data, tmp_path):
    store, service = data
    submission = make_analysis(make_package(tmp_path))
    assert service.import_analysis("alpha", submission, create_project=True)["new_revisions"] == 2
    assert not service.import_analysis("alpha", submission)["imported"]
    service.create_project(Project(id="beta", name="另一项目"))
    with pytest.raises(ValueError, match="different project"):
        service.import_analysis("beta", submission)
    conflicting = replace(submission, run=submission.run.model_copy(update={"label": "替换分析"}))
    with pytest.raises(DataConflict, match="different content"):
        service.import_analysis("alpha", conflicting)
    renamed = replace(submission, project=Project(id="alpha", name="其他项目名称"))
    with pytest.raises(DataConflict, match="different stored metadata"):
        service.import_analysis("alpha", renamed)
    assert service.project("alpha")["project"].name == "示例"
    bad_evidence = submission.evidence[0].model_copy(update={"project_id": "beta"})
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        with store.transaction(write=True) as repo:
            repo.save_evidence(bad_evidence)
    assert not service.find("beta", RevisionQuery(entity_id="coupon"))
    with pytest.raises(NotFound):
        service.evidence("beta", "e-1")
    assert service.project("alpha")["counts"]["analysis_runs"] == 1
    assert service.project("alpha")["counts"]["reviews"] == 0


def test_import_rolls_back_on_invalid_relationship_or_late_file_failure(data, tmp_path, monkeypatch):
    store, service = data
    submission = make_analysis(make_package(tmp_path))
    issue = submission.revisions[1]
    bad = issue.model_copy(update={"related": (issue.related[0].model_copy(update={"revision_id": "missing"}),)})
    with pytest.raises(ValueError, match="unknown related"):
        service.import_analysis("alpha", replace(submission, revisions=(submission.revisions[0], bad)),
                                create_project=True)
    assert service.projects() == ()
    assert not (store.root / "objects").exists()
    publish = FileBatch.publish

    def fail_after_publication(batch):
        publish(batch)
        raise OSError("simulated failure during file publication")

    with monkeypatch.context() as patched:
        patched.setattr(FileBatch, "publish", fail_after_publication)
        with pytest.raises(OSError, match="file publication"):
            service.import_analysis("alpha", submission, create_project=True)
    assert service.projects() == ()
    assert not any(file.is_file() for file in (store.root / "objects").rglob("*"))
    assert not list(store.root.glob(".staging-*"))
    assert service.import_analysis("alpha", submission, create_project=True)["imported"]


def test_review_persists_and_replacement_is_atomic(data, tmp_path):
    store, service = data
    submission = make_analysis(make_package(tmp_path))
    service.import_analysis("alpha", submission, create_project=True)
    first = submission.revisions[0]
    run_cli(store.root, "review", "confirm", first.revision_id, "--project", "alpha",
            "--actor", "reviewer", "--reason", "核对原件")
    revised = Requirement(
        project_id="alpha", entity_id="coupon", revision_id="coupon-v2", title="新版优惠券",
        number=2, previous=first.ref, assertions=(Assertion(
            id="validity", text="改用新版截止口径", provenance="human_supplied",
        ),),
    )
    path = tmp_path / "候选.json"
    path.write_text(revised.model_dump_json(), encoding="utf-8")
    run_cli(store.root, "requirement", "append", str(path), "--project", "alpha")
    with closing(connect(store.database, "rw")) as db:
        db.execute("""
            CREATE TRIGGER fail_new_confirmation BEFORE INSERT ON review_events
            WHEN NEW.revision_id = 'coupon-v2'
            BEGIN SELECT RAISE(ABORT, 'forced review failure'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="forced review failure"):
        service.review("alpha", revised.ref, ReviewAction.CONFIRM, actor=HUMAN, reason="切换新版")
    reopened = Management(SQLiteStore(store.root), read_source_xml)
    history = RevisionQuery(entity_id="coupon", view="history")
    assert [item.status for item in reopened.find("alpha", history)] == [ReviewStatus.CONFIRMED, ReviewStatus.PENDING]
    assert reopened.project("alpha")["counts"]["reviews"] == 1
    with closing(connect(store.database, "rw")) as db:
        db.execute("DROP TRIGGER fail_new_confirmation")
    events = run_cli(store.root, "review", "confirm", revised.revision_id, "--project", "alpha",
                     "--actor", "reviewer", "--reason", "切换新版")
    assert [event["action"] for event in events] == ["supersede", "confirm"]
    assert reopened.find("alpha", RevisionQuery(entity_id="coupon"))[0].revision.ref == revised.ref
    assert [item.status for item in reopened.find("alpha", history)] == [ReviewStatus.SUPERSEDED, ReviewStatus.CONFIRMED]
    assert reopened.evidence("alpha", "e-1")["source_xml"]
    assert not reopened.import_analysis("alpha", submission)["imported"]
    assert reopened.project("alpha")["counts"]["reviews"] == 3


def test_resolve_question_and_conflict_and_reject_pending(data, tmp_path):
    store, service = data
    submission = make_analysis(make_package(tmp_path))
    first_evidence = submission.evidence[0]
    second_evidence = first_evidence.model_copy(update={"id": "e-2", "excerpt": "领取"})
    clash = Conflict(
        project_id="alpha", entity_id="clash", revision_id="clash-v1", analysis_run_id=submission.run.id,
        assertions=(Assertion(id="conflict", text="两种截止表述有歧义", provenance="inferred",
                              evidence=tuple({"evidence_id": key, "relationship": "context"} for key in ("e-1", "e-2"))),),
    )
    service.import_analysis("alpha", replace(submission, evidence=(first_evidence, second_evidence),
                            revisions=(*submission.revisions, clash)), create_project=True)
    for kind, target in (("question", "cutoff-v1"), ("conflict", "clash-v1")):
        assert len(run_cli(store.root, kind, "list", "--project", "alpha")) == 1
        records = run_cli(store.root, "review", "resolve", target, "--project", "alpha", "--actor", "reviewer",
                          "--reason", "产品确认", "--decision", "按北京时间", "--evidence", "e-1")
        assert records[0]["resolution_evidence_ids"] == ["e-1"]
        assert run_cli(store.root, kind, "list", "--project", "alpha") == []
    run_cli(store.root, "review", "reject", "coupon-v1", "--project", "alpha",
            "--actor", "reviewer", "--reason", "有新口径")
    counts = run_cli(store.root, "project", "show", "--project", "alpha")["counts"]
    assert counts["review_states"] == {"pending_review": 0, "confirmed": 2, "rejected": 1, "superseded": 0}
    assert counts["open_questions"] == counts["open_conflicts"] == 0


def test_real_archives_queries_and_relocation(private_samples, data, tmp_path):
    store, _ = data
    expected = {private_samples["first"]: (62, 184, 42, 68, 17, 4), private_samples["second"]: (73, 310, 56, 122, 18, 1)}
    if not all((FORMAL / f"{code}.json").is_file() for code in expected):
        pytest.skip("private task 05 exports are unavailable")
    restored_checks = {}
    for code, totals in expected.items():
        path = FORMAL / f"{code}.json"
        submission = load_analysis(path, WORKSPACE)
        project = submission.run.project_id
        arguments = ("analysis", "import", str(path), "--project", project, "--workspace", str(WORKSPACE), "--create-project")
        first = run_cli(store.root, *arguments)
        second = run_cli(store.root, *arguments)
        assert first["imported"] and not second["imported"]
        assert second["new_revisions"] == second["new_evidence"] == 0
        counts = first["counts"]
        assert counts == second["counts"]
        assert tuple(counts[key] for key in (
            "revisions", "evidence_links", "evidence", "entity_links", "open_questions", "open_conflicts",
        )) == totals
        assert counts["review_states"]["pending_review"] == totals[0] and counts["reviews"] == 0
        entry = next(item for item in submission.revisions if item.kind == EntityKind.REQUIREMENT)
        result = run_cli(store.root, "requirement", "show", entry.entity_id, "--project", project)
        assert result["related"] and result["evidence"]
        filters = ("requirement", "search", "--project", project, "--related-to", entry.revision_id,
                   "--view", "history", "--source", "explicit")
        related = run_cli(store.root, *filters)
        assert related
        evidence_id = result["evidence"][0]["evidence"]["id"]
        evidence = run_cli(store.root, "evidence", "show", evidence_id, "--project", project)
        assert "wordprocessingml" in evidence["source_xml"]
        query = ("requirement", "search", "图", "--project", project, "--status", "pending_review")
        matches = run_cli(store.root, *query)
        expected_ids = {item.revision_id for item in submission.revisions if
                        "图" in getattr(item, "title", "") or any("图" in claim.text for claim in item.all_assertions())}
        assert {item["revision"]["revision_id"] for item in matches} == expected_ids
        restored_checks[project] = (counts, filters, related, evidence_id, evidence)
    moved = tmp_path / "搬迁后目录"
    copytree(store.root, moved)
    for project, (counts, filters, related, evidence_id, evidence) in restored_checks.items():
        assert run_cli(moved, "project", "show", "--project", project)["counts"] == counts
        assert run_cli(moved, *filters) == related
        assert run_cli(moved, "evidence", "show", evidence_id, "--project", project) == evidence
    assert Management(SQLiteStore(moved), read_source_xml).verify_evidence() == 98


def test_backup_with_committed_wal_and_restore_checks(data, tmp_path):
    store, service = data
    submission = make_analysis(make_package(tmp_path))
    service.import_analysis("alpha", submission, create_project=True)
    backup = tmp_path / "一致备份"
    with closing(connect(store.database, "ro")) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM projects").fetchone() == (1,)
        service.create_project(Project(id="wal-project", name="WAL 中的提交"))
        assert store.database.with_name(f"{DATABASE_NAME}-wal").stat().st_size > 32
        assert reader.execute("SELECT count(*) FROM projects").fetchone() == (1,)
        assert run_cli(store.root, "backup", "create", str(backup))["verified_evidence"] == 1
    assert not backup.joinpath(f"{DATABASE_NAME}-wal").exists()
    restored = tmp_path / "恢复后目录"
    assert run_cli(restored, "backup", "restore", str(backup))["verified_evidence"] == 1
    assert run_cli(restored, "db", "status")["journal_mode"] == "wal"
    assert {entry["id"] for entry in run_cli(restored, "project", "list")} == {"alpha", "wal-project"}
    assert invoke(restored, "backup", "restore", str(backup)).exit_code == 1
    assert run_cli(restored, "evidence", "show", "e-1", "--project", "alpha")["source_xml"]

    original = backup / submission.source.original.path
    contents = original.read_bytes()
    original.write_bytes(bytes([contents[0] ^ 1]) + contents[1:])
    rejected = tmp_path / "不完整备份的目标"
    with pytest.raises(DataConflict, match="SHA-256"):
        copy_data_directory(backup, rejected, read_source_xml, writable=True)
    assert not rejected.exists()
