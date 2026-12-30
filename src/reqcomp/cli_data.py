# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Typer commands for project-scoped data management."""

from enum import StrEnum
from functools import wraps
import json
from pathlib import Path
import sqlite3
from typing import Annotated, Any

import typer
from pydantic import TypeAdapter

from reqcomp.adapters.analysis_input import FormalAnalysis, load_analysis
from reqcomp.adapters.parsing.domain import prepare_docx, read_document_content, read_source_xml
from reqcomp.adapters.parsing.models import ParseFailure
from reqcomp.adapters.storage.backup import copy_data_directory
from reqcomp.adapters.storage.sqlite import SQLiteStore
from reqcomp.core.domain.models import EntityKind, ImplementationStatus, Project, Provenance, ReviewStatus, Revision
from reqcomp.core.domain.review import ReviewAction, ReviewActor
from reqcomp.core.management import NotFound, RevisionQuery
from reqcomp.core.implementation import (
    ImplementationRecord, ImplementationTracking, StatusUpdate, TestEvidence, TrackingActor,
)
from reqcomp.runtime import management as _service
from reqcomp.settings import get_data_dir

ProjectOption = Annotated[str, typer.Option("--project", help="Exact project ID.")]
JsonOption = Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")]
ActorOption = Annotated[str, typer.Option("--actor", help="Human reviewer ID.")]
ReasonOption = Annotated[str, typer.Option("--reason", help="Reason for the review action.")]
FileArgument = Annotated[Path, typer.Argument(exists=True, file_okay=True, dir_okay=False, readable=True)]
_json = TypeAdapter(Any)
_revision = TypeAdapter(Revision)


class View(StrEnum):
    CURRENT = "current"
    CANDIDATES = "candidates"
    HISTORY = "history"


def _guard(function):
    @wraps(function)
    def command(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (KeyError, OSError, ParseFailure, ValueError, sqlite3.Error) as error:
            typer.echo(f"Error: {error}", err=True)
            for note in getattr(error, "__notes__", ()):
                typer.echo(note, err=True)
            raise typer.Exit(1) from error
    return command


def _emit(value, as_json: bool) -> None:
    body = _json.dump_python(value, mode="json")
    if as_json:
        typer.echo(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
    elif isinstance(body, list):
        if not body:
            typer.echo("No matching records.")
        for row in body:
            if "revision" in row:
                item = row["revision"]
                title = item.get("title") or item["assertions"][0]["text"]
                issue = " · open" if row["is_open"] else ""
                typer.echo(f'{item["entity_id"]}  v{item["number"]}  {item["revision_id"]}  '
                           f'{item["kind"]}  {row["status"]}{issue}\n  {title}')
            elif "name" in row or "title" in row:
                typer.echo(f'{row["id"]}  {row.get("name", row.get("title"))}')
            else:
                typer.echo(json.dumps(row, ensure_ascii=False, indent=2))
    else:
        typer.echo(json.dumps(body, ensure_ascii=False, indent=2))


db = typer.Typer(no_args_is_help=True)
project = typer.Typer(no_args_is_help=True)
document = typer.Typer(no_args_is_help=True)
analysis = typer.Typer(no_args_is_help=True)
requirement = typer.Typer(no_args_is_help=True)
evidence = typer.Typer(no_args_is_help=True)
question = typer.Typer(no_args_is_help=True)
conflict = typer.Typer(no_args_is_help=True)
review = typer.Typer(no_args_is_help=True)
backup = typer.Typer(no_args_is_help=True)
implementation = typer.Typer(no_args_is_help=True)


def register(app: typer.Typer) -> None:
    for name, group in (
        ("db", db), ("project", project), ("document", document), ("analysis", analysis),
        ("requirement", requirement), ("evidence", evidence), ("question", question),
        ("conflict", conflict), ("review", review), ("backup", backup), ("implementation", implementation),
    ):
        app.add_typer(group, name=name)


@db.command("init")
@_guard
def db_init(as_json: JsonOption = False) -> None:
    """Initialize an empty database or apply schema migrations."""
    _emit(SQLiteStore(get_data_dir()).initialize(), as_json)


@db.command("status")
@_guard
def db_status(as_json: JsonOption = False) -> None:
    """Check the database, schema version and foreign key enforcement."""
    _emit(SQLiteStore(get_data_dir()).status(), as_json)


@project.command("create")
@_guard
def project_create(project_id: Annotated[str, typer.Option("--id")],
                   name: Annotated[str, typer.Option("--name")], as_json: JsonOption = False) -> None:
    """Create a project with an explicit stable ID."""
    item = Project(id=project_id, name=name)
    _emit({"project": item, "created": _service().create_project(item)}, as_json)


@project.command("list")
@_guard
def project_list(as_json: JsonOption = False) -> None:
    """List projects in this data directory."""
    _emit(_service().projects(), as_json)


@project.command("show")
@_guard
def project_show(project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """Show project metadata and counts."""
    _emit(_service().project(project_id), as_json)


@project.command("resolve")
@_guard
def project_resolve(selector: str, as_json: JsonOption = False) -> None:
    """Resolve an exact project ID or a unique project name."""
    _emit(_service().resolve_project(selector), as_json)


@document.command("import")
@_guard
def document_import(
    source: FileArgument, project_id: ProjectOption, document_id: Annotated[str | None, typer.Option("--document")] = None,
    as_json: JsonOption = False,
) -> None:
    """Archive and parse a DOCX. Use --document to append an original revision."""
    service = _service()
    documents = service.documents(project_id)
    existing = next((item for item in documents if item.id == document_id), None)
    if document_id is not None and existing is None:
        raise NotFound(f"unknown document in this project: {document_id}")
    package = prepare_docx(source, project_id, existing)
    _emit(service.archive_document(project_id, package), as_json)


@document.command("list")
@_guard
def document_list(project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """List logical documents in a project."""
    _emit(_service().documents(project_id), as_json)


@document.command("history")
@_guard
def document_history(document_id: str, project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """List the immutable original revisions of a document."""
    _emit(_service().document_history(project_id, document_id), as_json)


@analysis.command("import")
@_guard
def analysis_import(
    source: FileArgument, project_id: ProjectOption,
    workspace: Annotated[Path, typer.Option("--workspace", file_okay=False, exists=True)] = Path("."),
    create_project: Annotated[bool, typer.Option("--create-project")] = False, as_json: JsonOption = False,
) -> None:
    """Import an existing structured analysis or task 05 archive as pending candidates."""
    submitted = load_analysis(source, workspace)
    _emit(_service().import_analysis(project_id, submitted, create_project=create_project), as_json)


@analysis.command("schema")
@_guard
def analysis_schema() -> None:
    """Print the JSON Schema for agent-authored formal analysis."""
    _emit(FormalAnalysis.model_json_schema(), False)


@analysis.command("source")
@_guard
def analysis_source(snapshot_id: str, project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """Read the archived parse manifest, exact evidence targets and local asset paths."""
    _emit(_service().analysis_source(project_id, snapshot_id, read_document_content), as_json)


@analysis.command("validate")
@_guard
def analysis_validate(
    source: FileArgument, project_id: ProjectOption,
    workspace: Annotated[Path, typer.Option("--workspace", file_okay=False, exists=True)] = Path("."),
    as_json: JsonOption = False,
) -> None:
    """Check formal structure, evidence and history against the store without writing."""
    _emit(_service().validate_analysis(project_id, load_analysis(source, workspace)), as_json)


@analysis.command("history")
@_guard
def analysis_history(
    project_id: ProjectOption, run: str | None = None, document: str | None = None,
    document_revision: str | None = None, related_revision: str | None = None, as_json: JsonOption = False,
    offset: Annotated[int, typer.Option(min=0)] = 0, limit: Annotated[int, typer.Option(min=1, max=40)] = 20,
) -> None:
    """List saved analysis runs and their new-to-historical relationships."""
    _emit(_service().analysis_history(
        project_id, run_id=run, document_id=document, document_revision_id=document_revision,
        related_revision_id=related_revision, offset=offset, limit=limit,
    ), as_json)


@requirement.command("list")
@_guard
def requirement_list(
    project_id: ProjectOption, kind: EntityKind = EntityKind.REQUIREMENT, view: View = View.CURRENT,
    as_json: JsonOption = False,
) -> None:
    """List current, candidate, or historical revisions."""
    _emit(_service().find(project_id, RevisionQuery(kind=kind, view=view)), as_json)


@requirement.command("search")
@_guard
def requirement_search(
    project_id: ProjectOption, text: Annotated[str | None, typer.Argument()] = None,
    entity_id: Annotated[str | None, typer.Option("--id")] = None, kind: EntityKind | None = None,
    status: ReviewStatus | None = None, source: Provenance | None = None, related_to: str | None = None,
    view: View = View.CURRENT, as_json: JsonOption = False, document: str | None = None,
    document_revision: str | None = None, analysis_run: str | None = None, revision: str | None = None,
) -> None:
    """Search titles and assertions or filter with exact IDs and revision attributes."""
    _emit(_service().find(project_id, RevisionQuery(
        kind=kind, entity_id=entity_id, text=text, status=status, provenance=source,
        related_to=related_to, view=view, document_id=document, document_revision_id=document_revision,
        analysis_run_id=analysis_run, revision_id=revision,
    )), as_json)


@requirement.command("show")
@_guard
def requirement_show(
    entity_id: str, project_id: ProjectOption, kind: EntityKind = EntityKind.REQUIREMENT,
    revision: str | None = None, as_json: JsonOption = False,
) -> None:
    """Show a requirement revision, its evidence, related revisions and review records."""
    _emit(_service().show(project_id, kind, entity_id, revision), as_json)


@requirement.command("history")
@_guard
def requirement_history(
    entity_id: str, project_id: ProjectOption, kind: EntityKind = EntityKind.REQUIREMENT,
    as_json: JsonOption = False,
) -> None:
    """Show all revisions of a logical entity in version order."""
    rows = _service().find(project_id, RevisionQuery(kind=kind, entity_id=entity_id, view="history"))
    if not rows:
        raise NotFound(f"unknown entity in this project: {entity_id}")
    _emit(rows, as_json)


@requirement.command("append")
@_guard
def requirement_append(source: FileArgument, project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """Append one full candidate revision from a formal revision JSON file."""
    item = _revision.validate_json(source.read_bytes())
    _service().append(project_id, item)
    _emit({"revision": item.ref, "status": ReviewStatus.PENDING}, as_json)


@implementation.command("schema")
@_guard
def implementation_schema(kind: str) -> None:
    """Print the JSON Schema for record, test or update input."""
    models = {"record": ImplementationRecord, "test": TestEvidence, "update": StatusUpdate}
    if kind not in models:
        raise ValueError("expected one of: record, test, update")
    _emit(models[kind].model_json_schema(), False)


@implementation.command("record")
@_guard
def implementation_record(source: FileArgument, as_json: JsonOption = False) -> None:
    """Append an implementation record for an explicit project and requirement revision."""
    record = ImplementationRecord.model_validate_json(source.read_bytes())
    _emit(ImplementationTracking(_service().store).record_implementation(record, actor=TrackingActor.HUMAN), as_json)


@implementation.command("test")
@_guard
def implementation_test(source: FileArgument, as_json: JsonOption = False) -> None:
    """Append an actual test result, manual acceptance, or verification gap."""
    record = TestEvidence.model_validate_json(source.read_bytes())
    _emit(ImplementationTracking(_service().store).record_test_evidence(record, actor=TrackingActor.HUMAN), as_json)


@implementation.command("update")
@_guard
def implementation_update(source: FileArgument, as_json: JsonOption = False) -> None:
    """Append a manual status correction or reassessment with a reason."""
    update = StatusUpdate.model_validate_json(source.read_bytes())
    _emit(ImplementationTracking(_service().store).update_status(update, actor=TrackingActor.HUMAN), as_json)


@implementation.command("show")
@_guard
def implementation_show(
    requirement_id: str, project_id: ProjectOption, revision: str | None = None, history: bool = False,
    offset: Annotated[int, typer.Option(min=0)] = 0, limit: Annotated[int, typer.Option(min=1, max=40)] = 20,
    as_json: JsonOption = False,
) -> None:
    """Show a revision's implementation status and, optionally, its records and events."""
    _emit(ImplementationTracking(_service().store).get_status(
        project_id, requirement_id, revision, include_history=history, offset=offset, limit=limit,
    ), as_json)


@implementation.command("list")
@_guard
def implementation_list(
    project_id: ProjectOption, status: ImplementationStatus | None = None, document: str | None = None,
    analysis_run: str | None = None, revision: str | None = None, document_revision: str | None = None,
    offset: Annotated[int, typer.Option(min=0)] = 0, limit: Annotated[int, typer.Option(min=1, max=40)] = 20,
    as_json: JsonOption = False,
) -> None:
    """List implementation progress, with an optional status or iteration filter."""
    _emit(ImplementationTracking(_service().store).list_statuses(
        project_id, status=status, document_id=document, analysis_run_id=analysis_run,
        revision_id=revision, document_revision_id=document_revision, offset=offset, limit=limit,
    ), as_json)


@evidence.command("show")
@_guard
def evidence_show(evidence_id: str, project_id: ProjectOption, as_json: JsonOption = False) -> None:
    """Show an evidence locator and its verified original OOXML node."""
    _emit(_service().evidence(project_id, evidence_id), as_json)


@question.command("list")
@_guard
def question_list(
    project_id: ProjectOption, all_revisions: Annotated[bool, typer.Option("--all")] = False,
    as_json: JsonOption = False,
) -> None:
    """List open questions, or include all historical revisions."""
    _list_issues(project_id, EntityKind.QUESTION, all_revisions, as_json)


@conflict.command("list")
@_guard
def conflict_list(
    project_id: ProjectOption, all_revisions: Annotated[bool, typer.Option("--all")] = False,
    as_json: JsonOption = False,
) -> None:
    """List open conflicts, or include all historical revisions."""
    _list_issues(project_id, EntityKind.CONFLICT, all_revisions, as_json)


def _list_issues(project_id: str, kind: EntityKind, all_revisions: bool, as_json: bool) -> None:
    _emit(_service().find(project_id, RevisionQuery(
        kind=kind, view="history" if all_revisions else "current", open_only=not all_revisions,
    )), as_json)


def _review(
    action: ReviewAction, revision_id: str, project_id: str, actor: str, reason: str,
    as_json: bool, resolution: str | None = None, resolution_evidence_ids: tuple[str, ...] = (),
) -> None:
    service = _service()
    entries = service.find(project_id, RevisionQuery(revision_id=revision_id, view="history"))
    if not entries:
        raise NotFound(f"unknown target revision in this project: {revision_id}")
    _emit(service.review(
        project_id, entries[0].revision.ref, action, actor=ReviewActor(type="human", id=actor),
        reason=reason, resolution=resolution, resolution_evidence_ids=resolution_evidence_ids,
    ), as_json)


@review.command("confirm")
@_guard
def review_confirm(revision_id: str, project_id: ProjectOption, actor: ActorOption,
                   reason: ReasonOption, as_json: JsonOption = False) -> None:
    """Confirm the exact candidate revision as a human reviewer."""
    _review(ReviewAction.CONFIRM, revision_id, project_id, actor, reason, as_json)


@review.command("reject")
@_guard
def review_reject(revision_id: str, project_id: ProjectOption, actor: ActorOption,
                  reason: ReasonOption, as_json: JsonOption = False) -> None:
    """Reject the exact candidate revision as a human reviewer."""
    _review(ReviewAction.REJECT, revision_id, project_id, actor, reason, as_json)


@review.command("resolve")
@_guard
def review_resolve(
    revision_id: str, project_id: ProjectOption, actor: ActorOption, reason: ReasonOption,
    decision: Annotated[str, typer.Option("--decision")],
    evidence_ids: Annotated[list[str] | None, typer.Option("--evidence")] = None, as_json: JsonOption = False,
) -> None:
    """Record a human decision on a question or conflict."""
    _review(ReviewAction.RESOLVE, revision_id, project_id, actor, reason, as_json, decision,
            tuple(evidence_ids or ()))


@backup.command("create")
@_guard
def backup_create(destination: Path, as_json: JsonOption = False) -> None:
    """Back up the entire active data directory into a new directory."""
    _emit(copy_data_directory(get_data_dir(), destination, read_source_xml), as_json)


@backup.command("restore")
@_guard
def backup_restore(source: Annotated[Path, typer.Argument(exists=True, file_okay=False)],
                   as_json: JsonOption = False) -> None:
    """Verify and restore a backup into a new REQCOMP_DATA_DIR."""
    _emit(copy_data_directory(source, get_data_dir(), read_source_xml, writable=True), as_json)
