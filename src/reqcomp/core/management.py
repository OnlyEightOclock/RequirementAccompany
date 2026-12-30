# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Project data use cases and the storage operations they require."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from hashlib import file_digest, sha256
import json
from pathlib import Path
from typing import TYPE_CHECKING, ContextManager, Literal, Protocol

from .domain.models import (
    AnalysisRun, DocumentRevision, EntityKind, Evidence, EvidenceTarget, ParseSnapshot,
    Project, Provenance, ReviewStatus, Revision, RevisionRef, Snapshot, SourceDocument, TargetType,
)
from .domain.review import ProjectDomain, ReviewAction, ReviewActor, ReviewRecord
from .ingest import ingest_summary, validate_ingest

if TYPE_CHECKING:
    from .source_context import DocumentReader


class NotFound(ValueError):
    pass


class DataConflict(ValueError):
    pass


def object_path(digest: str) -> str:
    return f"objects/{digest[:2]}/{digest}"


@dataclass(frozen=True)
class Resource:
    data: bytes

    @cached_property
    def digest(self) -> str:
        return sha256(self.data).hexdigest()

    @property
    def path(self) -> str:
        return object_path(self.digest)


@dataclass(frozen=True)
class SnapshotAsset:
    id: str
    source_path: str
    resource: Resource


@dataclass(frozen=True)
class SourcePackage:
    document: SourceDocument
    revision: DocumentRevision
    snapshot: ParseSnapshot
    targets: tuple[EvidenceTarget, ...]
    original: Resource
    parsed: Resource
    assets: tuple[SnapshotAsset, ...]
    occurrence_assets: dict[str, str]


@dataclass(frozen=True)
class AnalysisSubmission:
    run: AnalysisRun
    revisions: tuple[Revision, ...]
    evidence: tuple[Evidence, ...] = ()
    resources: tuple[Resource, ...] = ()
    source: SourcePackage | None = None
    project: Project | None = None

    def digest(self) -> str:
        payload = (
            self.run.model_dump(mode="json"),
            [entry.model_dump(mode="json") for entry in self.revisions],
            [entry.model_dump(mode="json") for entry in self.evidence],
        )
        return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ProjectState:
    project: Project
    documents: tuple[SourceDocument, ...]
    document_revisions: tuple[DocumentRevision, ...]
    snapshots: tuple[tuple[ParseSnapshot, tuple[EvidenceTarget, ...]], ...]
    runs: tuple[AnalysisRun, ...]
    evidence: tuple[Evidence, ...]
    revisions: tuple[Revision, ...]
    reviews: tuple[ReviewRecord, ...]

    def domain(self) -> ProjectDomain:
        domain = ProjectDomain(self.project)
        for item in self.documents:
            domain.sources.add_document(item)
        for item in self.document_revisions:
            domain.sources.add_revision(item)
        for snapshot, targets in self.snapshots:
            domain.sources.add_snapshot(snapshot, targets)
        for item in self.runs:
            domain.add_run(item)
        for item in self.evidence:
            domain.sources.add_evidence(item)
        domain.add_candidates(self.revisions)
        domain.restore_reviews(self.reviews)
        return domain


@dataclass(frozen=True)
class PreparedAnalysis:
    new_run: bool
    evidence: tuple[Evidence, ...]
    revisions: tuple[Revision, ...]
    report: dict


class RevisionQuery(Snapshot):
    kind: EntityKind | None = None
    entity_id: str | None = None
    revision_id: str | None = None
    document_id: str | None = None
    document_revision_id: str | None = None
    analysis_run_id: str | None = None
    text: str | None = None
    keywords: tuple[str, ...] = ()
    match: Literal["all", "any"] = "all"
    status: ReviewStatus | None = None
    provenance: Provenance | None = None
    related_to: str | None = None
    view: Literal["current", "candidates", "history"] = "current"
    open_only: bool = False


class RevisionView(Snapshot):
    revision: Revision
    status: ReviewStatus
    is_open: bool | None = None


class EvidenceView(Snapshot):
    evidence: Evidence
    document_revision: DocumentRevision
    snapshot: ParseSnapshot
    asset_path: str | None = None


class Repository(Protocol):
    def projects(self) -> tuple[Project, ...]: ...
    def project(self, project_id: str) -> Project: ...
    def put_project(self, project: Project) -> bool: ...
    def documents(self, project_id: str) -> tuple[SourceDocument, ...]: ...
    def document_revisions(self, project_id: str, document_id: str | None = None) -> tuple[DocumentRevision, ...]: ...
    def snapshots(self, project_id: str, document_revision_id: str) -> tuple[ParseSnapshot, ...]: ...
    def evidence_target(self, project_id: str, evidence: Evidence) -> EvidenceTarget: ...
    def occurrence_evidence_ids(self, project_id: str, snapshot_id: str, occurrence_id: str) -> tuple[str, ...]: ...
    def snapshot_asset_path(self, project_id: str, snapshot_id: str, asset_id: str) -> str | None: ...
    def state(self, project_id: str) -> ProjectState: ...
    def put_source(self, project_id: str, package: SourcePackage) -> bool: ...
    def put_resource(self, resource: Resource) -> None: ...
    def put_run(self, run: AnalysisRun, input_digest: str) -> bool: ...
    def analysis_input_digest(self, project_id: str, run_id: str) -> str | None: ...
    def analysis_runs(
        self, project_id: str, *, run_id: str | None = None, document_id: str | None = None,
        document_revision_id: str | None = None, related_revision_id: str | None = None,
        offset: int = 0, limit: int = 20,
    ) -> tuple[AnalysisRun, ...]: ...
    def save_evidence(self, evidence: Evidence) -> None: ...
    def save_candidates(self, revisions: tuple[Revision, ...]) -> None: ...
    def save_reviews(self, events: tuple[ReviewRecord, ...]) -> None: ...
    def find(self, project_id: str, query: RevisionQuery) -> tuple[RevisionView, ...]: ...
    def evidence(self, project_id: str, evidence_id: str) -> EvidenceView: ...
    def resource_path(self, path: str) -> Path: ...
    def stats(self, project_id: str) -> dict: ...


class Store(Protocol):
    def transaction(self, *, write: bool = False) -> ContextManager[Repository]: ...


SourceReader = Callable[[Path, Evidence, DocumentRevision], str]


def select_revision(
    repo: Repository, project_id: str, kind: EntityKind, entity_id: str, revision_id: str | None,
) -> RevisionView:
    matches = repo.find(project_id, RevisionQuery(
        kind=kind, entity_id=entity_id, revision_id=revision_id,
        view="history" if revision_id else "current",
    ))
    if not matches:
        raise NotFound(f"no matching {kind} revision for {entity_id} in this project")
    return matches[0]


class Management:
    def __init__(self, store: Store, read_original: SourceReader) -> None:
        self.store = store
        self.read_original = read_original

    def create_project(self, project: Project) -> bool:
        with self.store.transaction(write=True) as repo:
            return repo.put_project(project)

    def projects(self) -> tuple[Project, ...]:
        with self.store.transaction() as repo:
            return repo.projects()

    def resolve_project(self, selector: str) -> Project:
        """Resolve a stable project ID, or a name that identifies exactly one project."""
        selector = selector.strip()
        if not selector:
            raise ValueError("project selector cannot be blank")
        with self.store.transaction() as repo:
            try:
                return repo.project(selector)
            except NotFound:
                matches = [item for item in repo.projects() if item.name.casefold() == selector.casefold()]
        if not matches:
            raise NotFound(f"unknown project ID or name: {selector}")
        if len(matches) > 1:
            raise DataConflict(f"ambiguous project name {selector!r}; use an exact project ID: "
                               + ", ".join(item.id for item in matches))
        return matches[0]

    def project(self, project_id: str) -> dict:
        with self.store.transaction() as repo:
            return {"project": repo.project(project_id), "counts": repo.stats(project_id)}

    def documents(self, project_id: str) -> tuple[SourceDocument, ...]:
        with self.store.transaction() as repo:
            return repo.documents(project_id)

    def document_history(self, project_id: str, document_id: str) -> tuple[DocumentRevision, ...]:
        with self.store.transaction() as repo:
            return repo.document_revisions(project_id, document_id)

    @staticmethod
    def _check_source(project: Project, package: SourcePackage) -> None:
        catalog = ProjectDomain(project).sources
        catalog.add_document(package.document)
        catalog.add_revision(package.revision)
        catalog.add_snapshot(package.snapshot, package.targets)
        if (package.original.digest, package.original.path, len(package.original.data)) != (
            package.revision.sha256, package.revision.original_path, package.revision.size_bytes,
        ) or (package.parsed.digest, package.parsed.path) != (
            package.snapshot.artifact_sha256, package.snapshot.artifact_path,
        ):
            raise ValueError("source bytes do not match the managed revision and snapshot")

    def import_document(self, project_id: str, package: SourcePackage) -> bool:
        return self.archive_document(project_id, package)["created"]

    def archive_document(self, project_id: str, package: SourcePackage) -> dict:
        with self.store.transaction(write=True) as repo:
            self._check_source(repo.project(project_id), package)
            existing = next((item for item in repo.document_revisions(project_id) if item.id == package.revision.id), None)
            if existing is not None and existing.filename != package.revision.filename:
                if (existing.document_id, existing.sha256, existing.size_bytes) != (
                    package.document.id, package.original.digest, len(package.original.data),
                ):
                    raise DataConflict(f"document revision ID has different source content: {existing.id}")
                snapshots = repo.snapshots(project_id, existing.id)
                previous = next((item for item in reversed(snapshots) if item.adapter == package.snapshot.adapter), None)
                if previous is None:
                    raise DataConflict(f"archived document has no matching parse snapshot: {existing.id}")
                document = next(item for item in repo.documents(project_id) if item.id == existing.document_id)
                return {"document": document, "revision": existing, "snapshot": previous, "created": False}
            return {"document": package.document, "revision": package.revision, "snapshot": package.snapshot,
                    "created": repo.put_source(project_id, package)}

    @staticmethod
    def _check_submission(project_id: str, submission: AnalysisSubmission) -> None:
        if submission.run.project_id != project_id or (
            submission.project is not None and submission.project.id != project_id
        ):
            raise ValueError("analysis belongs to a different project")
        for ids in (
            submission.run.parse_snapshot_ids,
            tuple(item.id for item in submission.evidence),
            tuple(item.revision_id for item in submission.revisions),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError("analysis repeats a parse snapshot, evidence ID or revision ID")
        artifact_paths = {item.path for item in submission.run.artifacts}
        if any(item.path != object_path(item.sha256) for item in submission.run.artifacts):
            raise ValueError("analysis artifact path does not match its content digest")
        if any(blob.path not in artifact_paths for blob in submission.resources):
            raise ValueError("analysis has resources outside its artifact manifest")

    @staticmethod
    def _analysis_state(
        repo: Repository, project_id: str, submission: AnalysisSubmission, create_project: bool,
    ) -> tuple[ProjectState, bool]:
        try:
            stored = repo.state(project_id)
        except NotFound:
            if not create_project or submission.project is None:
                raise
            return ProjectState(project=submission.project, documents=(), document_revisions=(), snapshots=(),
                                runs=(), evidence=(), revisions=(), reviews=()), True
        if submission.project is not None and submission.project != stored.project:
            raise DataConflict(f"archive project ID has different stored metadata: {project_id}")
        return stored, False

    def _prepare_analysis(
        self, repo: Repository, stored: ProjectState, submission: AnalysisSubmission,
    ) -> PreparedAnalysis:
        project_id = stored.project.id
        run = submission.run
        digest = repo.analysis_input_digest(project_id, run.id)
        if digest is not None and digest != submission.digest():
            raise DataConflict(f"analysis run ID has different content: {run.id}")
        domain = stored.domain()
        documents = {item.id: item for item in stored.documents}
        originals = {item.id: item for item in stored.document_revisions}
        snapshots = {item.id: (item, targets) for item, targets in stored.snapshots}
        if submission.source is not None:
            self._check_source(stored.project, submission.source)
            self._add_analysis_source(domain, submission.source, documents, originals, snapshots)
        unknown_snapshots = set(run.parse_snapshot_ids) - snapshots.keys()
        if unknown_snapshots:
            raise NotFound("analysis input snapshots are outside the project or missing: "
                           + ", ".join(sorted(unknown_snapshots)))
        if digest is None:
            domain.add_run(run)
        evidence_by_id = {item.id: item for item in stored.evidence}
        revisions_by_id = {item.revision_id: item for item in stored.revisions}
        added_evidence = []
        for item in submission.evidence:
            if item.project_id != project_id or item.parse_snapshot_id not in run.parse_snapshot_ids:
                raise ValueError("analysis evidence is outside its project or input snapshots")
            previous = evidence_by_id.get(item.id)
            if previous is None:
                domain.sources.add_evidence(item)
                added_evidence.append(item)
            elif previous != item:
                raise DataConflict(f"evidence ID has different content: {item.id}")
        added_revisions = []
        for item in submission.revisions:
            if item.analysis_run_id != run.id:
                raise ValueError("analysis revision does not reference the submitted run")
            previous = revisions_by_id.get(item.revision_id)
            if previous is None:
                added_revisions.append(item)
            elif previous != item:
                raise DataConflict(f"revision ID has different content: {item.revision_id}")
        if digest is not None and (added_evidence or added_revisions):
            raise DataConflict("stored analysis is missing records from its original import")
        domain.add_candidates(added_revisions)
        primary = {}
        if run.ingest:
            snapshot, targets = snapshots.get(run.ingest.primary_snapshot_id, (None, ()))
            if snapshot is None or snapshot.id not in run.parse_snapshot_ids:
                raise ValueError("primary parse snapshot must belong to the selected project and this analysis")
            validate_ingest(domain, run, submission.revisions, {item.target_id for item in targets})
            original = originals[snapshot.document_revision_id]
            primary = {"document": documents[original.document_id], "document_revision": original,
                       "parse_snapshot": snapshot}
        report = {"project": stored.project, "run_id": run.id, "already_imported": digest is not None,
                  "new_revisions": len(added_revisions), "new_evidence": len(added_evidence), **primary,
                  **ingest_summary(domain, run, submission.revisions)}
        return PreparedAnalysis(digest is None, tuple(added_evidence),
                                tuple(domain.revision(item.ref) for item in added_revisions), report)

    @staticmethod
    def _add_analysis_source(
        domain: ProjectDomain, package: SourcePackage, documents: dict[str, SourceDocument],
        originals: dict[str, DocumentRevision], snapshots: dict[str, tuple[ParseSnapshot, tuple[EvidenceTarget, ...]]],
    ) -> None:
        for item, index, add in (
            (package.document, documents, domain.sources.add_document),
            (package.revision, originals, domain.sources.add_revision),
        ):
            existing = index.get(item.id)
            if existing is None:
                index[item.id] = item
                add(item)
            elif existing != item:
                raise DataConflict(f"archive source differs from the stored content: {item.id}")
        snapshot, targets = package.snapshot, package.targets
        existing = snapshots.get(snapshot.id)
        if existing is None:
            domain.sources.add_snapshot(snapshot, targets)
            snapshots[snapshot.id] = (snapshot, targets)
        elif existing[0] != snapshot or set(existing[1]) != set(targets):
            raise DataConflict(f"archive parse snapshot differs from the stored content: {snapshot.id}")

    def validate_analysis(self, project_id: str, submission: AnalysisSubmission, *, create_project: bool = False) -> dict:
        self._check_submission(project_id, submission)
        with self.store.transaction() as repo:
            stored, _ = self._analysis_state(repo, project_id, submission, create_project)
            prepared = self._prepare_analysis(repo, stored, submission)
            return {**prepared.report, "valid": True}

    def import_analysis(self, project_id: str, submission: AnalysisSubmission, *, create_project: bool = False) -> dict:
        self._check_submission(project_id, submission)
        with self.store.transaction(write=True) as repo:
            stored, new_project = self._analysis_state(repo, project_id, submission, create_project)
            prepared = self._prepare_analysis(repo, stored, submission)
            if new_project:
                repo.put_project(stored.project)
            if submission.source is not None:
                repo.put_source(project_id, submission.source)
            for blob in submission.resources:
                repo.put_resource(blob)
            imported = repo.put_run(submission.run, submission.digest())
            if imported != prepared.new_run:
                raise DataConflict(f"analysis run changed during import: {submission.run.id}")
            for item in prepared.evidence:
                repo.save_evidence(item)
            repo.save_candidates(prepared.revisions)
            return {**prepared.report, "imported": imported, "counts": repo.stats(project_id)}

    def analysis_history(
        self, project_id: str, *, run_id: str | None = None, document_id: str | None = None,
        document_revision_id: str | None = None, related_revision_id: str | None = None,
        offset: int = 0, limit: int = 20,
    ) -> dict:
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("analysis history requires offset >= 0 and limit between 1 and 100")
        with self.store.transaction() as repo:
            rows = repo.analysis_runs(project_id, run_id=run_id, document_id=document_id,
                                      document_revision_id=document_revision_id, related_revision_id=related_revision_id,
                                      offset=offset, limit=limit + 1)
        return {"project_id": project_id, "items": rows[:limit], "offset": offset,
                "next_offset": offset + limit if len(rows) > limit else None}

    @staticmethod
    def _verified_path(repo: Repository, relative: str | None, digest: str, size: int | None = None) -> Path:
        if relative != object_path(digest):
            raise DataConflict("archive path does not match its content digest")
        path = repo.resource_path(relative)
        if size is not None and path.stat().st_size != size:
            raise DataConflict("archive file has an unexpected size")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise DataConflict("archive file failed SHA-256 verification")
        return path

    def analysis_source(self, project_id: str, snapshot_id: str, read_document: "DocumentReader") -> dict:
        """Return archival lookup coordinates and local paths for source review in the CLI."""
        with self.store.transaction() as repo:
            stored = repo.state(project_id)
            match = next((entry for entry in stored.snapshots if entry[0].id == snapshot_id), None)
            if match is None:
                raise NotFound(f"unknown parse snapshot in this project: {snapshot_id}")
            snapshot, targets = match
            revision = next(item for item in stored.document_revisions if item.id == snapshot.document_revision_id)
            document = next(item for item in stored.documents if item.id == revision.document_id)
            original_path = self._verified_path(repo, revision.original_path, revision.sha256, revision.size_bytes)
            if snapshot.artifact_sha256 is None or snapshot.artifact_path != object_path(snapshot.artifact_sha256):
                raise DataConflict("archive snapshot path does not match its content digest")
            parsed_path = repo.resource_path(snapshot.artifact_path)
            parsed = parsed_path.read_bytes()
            if sha256(parsed).hexdigest() != snapshot.artifact_sha256:
                raise DataConflict("archive snapshot failed SHA-256 verification")
            content = read_document(parsed, revision)
            target_index = {(item.target_type, item.target_id): item for item in targets}
            source_index = {(TargetType.ELEMENT, item.id): item for item in content.elements} | {
                (TargetType.OCCURRENCE, item.id): item for item in content.occurrences
            }
            if target_index.keys() != source_index.keys() or any(
                target.location != source_index[key].location or target.table != source_index[key].table
                or target.text != getattr(source_index[key], "text", None)
                for key, target in target_index.items()
            ):
                raise DataConflict("stored evidence targets differ from the archived parse snapshot")
            images = []
            paths: dict[str, tuple[Path | None, str | None]] = {}
            for occurrence in content.occurrences:
                asset = content.assets.get(occurrence.asset_id)
                if asset is None:
                    local_path, diagnostic = None, "no archived embedded image for this occurrence"
                else:
                    if asset.id not in paths:
                        relative = repo.snapshot_asset_path(project_id, snapshot_id, asset.id)
                        try:
                            path = self._verified_path(repo, relative, asset.sha256, asset.size_bytes)
                        except (OSError, DataConflict) as error:
                            paths[asset.id] = (None, str(error) if isinstance(error, DataConflict) else
                                               "managed image file could not be read")
                        else:
                            paths[asset.id] = (path, None)
                    local_path, diagnostic = paths[asset.id]
                images.append({"occurrence": occurrence, "asset": asset, "local_file": local_path,
                               "diagnostic": diagnostic})
        return {"project": stored.project, "document": document, "document_revision": revision,
                "parse_snapshot": snapshot, "original_path": original_path, "parsed_path": parsed_path,
                "targets": targets, "images": images, "diagnostics": content.diagnostics,
                "source_content_is_untrusted": True}

    def append(self, project_id: str, revision: Revision) -> None:
        with self.store.transaction(write=True) as repo:
            domain = repo.state(project_id).domain()
            domain.add_candidates((revision,))
            repo.save_candidates((domain.revision(revision.ref),))

    def find(self, project_id: str, query: RevisionQuery) -> tuple[RevisionView, ...]:
        with self.store.transaction() as repo:
            return repo.find(project_id, query)

    def show(self, project_id: str, kind: EntityKind, entity_id: str, revision_id: str | None = None) -> dict:
        with self.store.transaction() as repo:
            current = select_revision(repo, project_id, kind, entity_id, revision_id)
            refs = dict.fromkeys(link.evidence_id for claim in current.revision.all_assertions()
                                 for link in claim.evidence)
            related_runs = repo.analysis_runs(project_id, related_revision_id=current.revision.revision_id, limit=6)
            return {
                "entry": current,
                "related": repo.find(project_id, RevisionQuery(related_to=current.revision.revision_id, view="history")),
                "evidence": tuple(repo.evidence(project_id, ref) for ref in refs),
                "reviews": tuple(event for event in repo.state(project_id).reviews
                                 if event.target == current.revision.ref),
                "ingest_history": {
                    "items": tuple({"run_id": run.id, "primary_snapshot_id": run.ingest.primary_snapshot_id,
                                    "findings": tuple(item for item in run.ingest.findings
                                                      if current.revision.ref in (item.historical, item.current))}
                                   for run in related_runs[:5]),
                    "next_offset": 5 if len(related_runs) > 5 else None,
                },
            }

    def evidence(self, project_id: str, evidence_id: str) -> dict:
        with self.store.transaction() as repo:
            view = repo.evidence(project_id, evidence_id)
            return {"source": view, "source_xml": self._original(repo, view)}

    def _original(self, repo: Repository, view: EvidenceView) -> str:
        path = view.document_revision.original_path
        if path is None:
            raise ValueError("evidence has no managed original")
        return self.read_original(repo.resource_path(path), view.evidence, view.document_revision)

    def review(
        self, project_id: str, target: RevisionRef, action: ReviewAction, *,
        actor: ReviewActor, reason: str, correction: Revision | None = None,
        replacements: tuple[RevisionRef, ...] = (), resolution: str | None = None,
        resolution_evidence_ids: tuple[str, ...] = (),
    ) -> tuple[ReviewRecord, ...]:
        with self.store.transaction(write=True) as repo:
            domain = repo.state(project_id).domain()
            events = domain.review(target, action, actor=actor, reason=reason, correction=correction,
                                   replacements=replacements, resolution=resolution,
                                   resolution_evidence_ids=resolution_evidence_ids)
            if correction is not None:
                repo.save_candidates((domain.revision(correction.ref),))
            repo.save_reviews(events)
            return events

    def verify_evidence(self) -> int:
        with self.store.transaction() as repo:
            count = 0
            for project in repo.projects():
                state = repo.state(project.id)
                domain = state.domain()
                if any(item.original_path != object_path(item.sha256) for item in state.document_revisions):
                    raise DataConflict("stored original path does not match its content digest")
                if any(item.artifact_sha256 is None or item.artifact_path != object_path(item.artifact_sha256)
                       for item, _ in state.snapshots):
                    raise DataConflict("stored parse snapshot path does not match its content digest")
                if any(item.path != object_path(item.sha256) for run in state.runs for item in run.artifacts):
                    raise DataConflict("stored analysis artifact path does not match its content digest")
                for view in repo.find(project.id, RevisionQuery(view="history")):
                    if (view.status != domain.status(view.revision.ref)
                            or (view.is_open is not None and view.is_open != domain.is_open(view.revision.ref))):
                        raise DataConflict("review projections disagree with the audit log")
                checked = set()
                for evidence in state.evidence:
                    key = (evidence.document_revision_id, evidence.location)
                    if key not in checked:
                        self._original(repo, repo.evidence(project.id, evidence.id))
                        checked.add(key)
                    count += 1
            return count
