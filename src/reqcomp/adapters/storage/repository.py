# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""SQLite row mapping and queries, scoped to a unit of work."""

from collections import defaultdict
from pathlib import Path
import sqlite3

from pydantic import TypeAdapter

from reqcomp.core.domain.models import (
    AnalysisRun, DocumentRevision, EntityKind, Evidence, EvidenceTarget, ParseSnapshot,
    Project, ReviewStatus, Revision, SourceDocument,
)
from reqcomp.core.domain.review import ISSUES, ReviewAction, ReviewRecord, issue_is_open
from reqcomp.core.implementation import ImplementationRecord, StatusUpdate, TrackingEvent
from reqcomp.core.management import (
    DataConflict, EvidenceView, NotFound, ProjectState, Resource, RevisionQuery, RevisionView, SourcePackage,
)

from .files import FileBatch, contained_path

_revision = TypeAdapter(Revision)


class SQLiteRepository:
    def __init__(self, db: sqlite3.Connection, root: Path, batch: FileBatch | None = None) -> None:
        self.db = db
        self.root = root
        self.batch = batch

    def _records(self, model, sql: str, args: tuple) -> tuple:
        return tuple(model.model_validate_json(row[0]) for row in self.db.execute(sql, args))

    def _immutable(self, table: str, key: dict, contents: dict) -> bool:
        # Table and column names are supplied only by this adapter.
        fields = ", ".join(contents)
        predicate = " AND ".join(f"{column} = ?" for column in key)
        existing = self.db.execute(
            f"SELECT {fields} FROM {table} WHERE {predicate}", tuple(key.values()),
        ).fetchone()
        if existing is not None:
            if tuple(existing) != tuple(contents.values()):
                raise DataConflict(f"{table} key has different content: {tuple(key.values())}")
            return False
        columns = (*key, *contents)
        placeholders = ", ".join("?" for _ in columns)
        self.db.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                        (*key.values(), *contents.values()))
        return True

    def projects(self) -> tuple[Project, ...]:
        return tuple(Project(id=row[0], name=row[1]) for row in self.db.execute(
            "SELECT id, name FROM projects ORDER BY id",
        ))

    def project(self, project_id: str) -> Project:
        row = self.db.execute("SELECT name FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise NotFound(f"unknown project: {project_id}")
        return Project(id=project_id, name=row[0])

    def put_project(self, project: Project) -> bool:
        return self._immutable("projects", {"id": project.id}, {"name": project.name})

    def documents(self, project_id: str) -> tuple[SourceDocument, ...]:
        self.project(project_id)
        return self._records(SourceDocument, "SELECT body FROM documents WHERE project_id = ? ORDER BY id",
                             (project_id,))

    def document_revisions(self, project_id: str, document_id: str | None = None) -> tuple[DocumentRevision, ...]:
        self.project(project_id)
        if document_id is not None:
            if not self.db.execute("SELECT 1 FROM documents WHERE project_id = ? AND id = ?",
                                   (project_id, document_id)).fetchone():
                raise NotFound(f"unknown document in this project: {document_id}")
            return self._records(DocumentRevision, """
                SELECT body FROM document_revisions WHERE project_id = ? AND document_id = ? ORDER BY rowid
            """, (project_id, document_id))
        return self._records(DocumentRevision, """
            SELECT body FROM document_revisions WHERE project_id = ? ORDER BY rowid
        """, (project_id,))

    def snapshots(self, project_id: str, document_revision_id: str) -> tuple[ParseSnapshot, ...]:
        return self._records(ParseSnapshot, """
            SELECT body FROM parse_snapshots WHERE project_id = ? AND document_revision_id = ? ORDER BY rowid
        """, (project_id, document_revision_id))

    def evidence_target(self, project_id: str, evidence: Evidence) -> EvidenceTarget:
        row = self.db.execute("""
            SELECT body FROM parse_targets WHERE project_id = ? AND snapshot_id = ?
                AND target_type = ? AND target_id = ?
        """, (project_id, evidence.parse_snapshot_id, evidence.target_type, evidence.target_id)).fetchone()
        if row is None:
            raise NotFound("evidence target is missing from the stored snapshot index")
        return EvidenceTarget.model_validate_json(row[0])

    def occurrence_evidence_ids(self, project_id: str, snapshot_id: str, occurrence_id: str) -> tuple[str, ...]:
        return tuple(row[0] for row in self.db.execute("""
            SELECT id FROM evidence WHERE project_id = ? AND snapshot_id = ?
                AND target_type = 'AssetOccurrence' AND target_id = ? ORDER BY id
        """, (project_id, snapshot_id, occurrence_id)))

    def snapshot_asset_path(self, project_id: str, snapshot_id: str, asset_id: str) -> str | None:
        row = self.db.execute("""
            SELECT resource_path FROM snapshot_assets WHERE project_id = ? AND snapshot_id = ? AND asset_id = ?
        """, (project_id, snapshot_id, asset_id)).fetchone()
        return row[0] if row else None

    def state(self, project_id: str) -> ProjectState:
        params = (project_id,)
        targets = defaultdict(list)
        for row in self.db.execute("SELECT snapshot_id, body FROM parse_targets WHERE project_id = ?", params):
            targets[row[0]].append(EvidenceTarget.model_validate_json(row[1]))
        snapshots = self._records(ParseSnapshot, "SELECT body FROM parse_snapshots WHERE project_id = ?", params)
        return ProjectState(
            project=self.project(project_id), documents=self.documents(project_id),
            document_revisions=self.document_revisions(project_id),
            snapshots=tuple((item, tuple(targets[item.id])) for item in snapshots),
            runs=self._records(AnalysisRun, "SELECT body FROM analysis_runs WHERE project_id = ?", params),
            evidence=self._records(Evidence, "SELECT body FROM evidence WHERE project_id = ?", params),
            revisions=tuple(_revision.validate_json(row[0]) for row in self.db.execute(
                "SELECT body FROM entity_revisions WHERE project_id = ? ORDER BY sequence", params,
            )),
            reviews=self._records(ReviewRecord, """
                SELECT body FROM review_events WHERE project_id = ? ORDER BY sequence
            """, params),
        )

    def put_resource(self, resource: Resource) -> None:
        if self.batch is None:
            raise RuntimeError("managed resources require a write transaction")
        self.batch.add(resource)
        self._immutable("resources", {"path": resource.path},
                        {"sha256": resource.digest, "size_bytes": len(resource.data)})

    def resource_path(self, path: str) -> Path:
        return contained_path(self.root, path)

    def put_source(self, project_id: str, package: SourcePackage) -> bool:
        for item in (package.original, package.parsed, *(asset.resource for asset in package.assets)):
            self.put_resource(item)
        doc, rev, snap = package.document, package.revision, package.snapshot
        self._immutable("documents", {"project_id": project_id, "id": doc.id}, {"body": doc.model_dump_json()})
        self._immutable("document_revisions", {"project_id": project_id, "id": rev.id}, {
            "document_id": doc.id, "original_path": rev.original_path, "body": rev.model_dump_json(),
        })
        created = self._immutable("parse_snapshots", {"project_id": project_id, "id": snap.id}, {
            "document_revision_id": rev.id, "artifact_path": snap.artifact_path, "body": snap.model_dump_json(),
        })
        keys = {"project_id": project_id, "snapshot_id": snap.id}
        if not created:
            for table, expected in (("snapshot_assets", len(package.assets)), ("parse_targets", len(package.targets))):
                count = self.db.execute(
                    f"SELECT count(*) FROM {table} WHERE project_id = ? AND snapshot_id = ?",
                    (project_id, snap.id),
                ).fetchone()[0]
                if count != expected:
                    raise DataConflict(f"snapshot side tables differ for {snap.id}")
        for asset in package.assets:
            inserted = self._immutable("snapshot_assets", {**keys, "asset_id": asset.id},
                                       {"source_path": asset.source_path, "resource_path": asset.resource.path})
            if inserted and not created:
                raise DataConflict(f"stored snapshot has different assets: {snap.id}")
        for target in package.targets:
            asset_id = package.occurrence_assets.get(target.target_id) if target.target_type == "AssetOccurrence" else None
            inserted = self._immutable("parse_targets", {
                **keys, "target_type": target.target_type, "target_id": target.target_id,
            }, {"asset_id": asset_id, "body": target.model_dump_json()})
            if inserted and not created:
                raise DataConflict(f"stored snapshot has different targets: {snap.id}")
        return created

    def put_run(self, run: AnalysisRun, input_digest: str) -> bool:
        new = self._immutable("analysis_runs", {"project_id": run.project_id, "id": run.id},
                              {"input_digest": input_digest, "body": run.model_dump_json()})
        if new:
            self.db.executemany("INSERT INTO analysis_inputs VALUES (?, ?, ?)", (
                (run.project_id, run.id, snapshot) for snapshot in run.parse_snapshot_ids
            ))
            self.db.executemany("INSERT INTO analysis_artifacts VALUES (?, ?, ?, ?)", (
                (run.project_id, run.id, index, resource.path) for index, resource in enumerate(run.artifacts)
            ))
        return new

    def analysis_input_digest(self, project_id: str, run_id: str) -> str | None:
        row = self.db.execute(
            "SELECT input_digest FROM analysis_runs WHERE project_id = ? AND id = ?", (project_id, run_id),
        ).fetchone()
        return row[0] if row else None

    def analysis_runs(
        self, project_id: str, *, run_id: str | None = None, document_id: str | None = None,
        document_revision_id: str | None = None, related_revision_id: str | None = None,
        offset: int = 0, limit: int = 20,
    ) -> tuple[AnalysisRun, ...]:
        self.project(project_id)
        for value, table, label in (
            (run_id, "analysis_runs", "analysis run"), (document_id, "documents", "document"),
            (document_revision_id, "document_revisions", "document revision"),
            (related_revision_id, "entity_revisions", "revision"),
        ):
            if value is not None and not self.db.execute(
                f"SELECT 1 FROM {table} WHERE project_id = ? AND id = ?", (project_id, value),
            ).fetchone():
                raise NotFound(f"unknown {label} in this project: {value}")
        return self._records(AnalysisRun, """
            SELECT run.body FROM analysis_runs AS run
            WHERE run.project_id = ? AND (? IS NULL OR run.id = ?) AND (
                (? IS NULL AND ? IS NULL) OR EXISTS (
                    SELECT 1 FROM analysis_inputs AS input
                    JOIN parse_snapshots AS snapshot ON snapshot.project_id = input.project_id
                        AND snapshot.id = input.snapshot_id
                    JOIN document_revisions AS revision ON revision.project_id = snapshot.project_id
                        AND revision.id = snapshot.document_revision_id
                    WHERE input.project_id = run.project_id AND input.run_id = run.id
                        AND input.snapshot_id = COALESCE(json_extract(run.body, '$.ingest.primary_snapshot_id'),
                                                         input.snapshot_id)
                        AND (? IS NULL OR revision.document_id = ?)
                        AND (? IS NULL OR revision.id = ?)
                )
            )
            AND (? IS NULL OR EXISTS (
                SELECT 1 FROM json_each(run.body, '$.ingest.findings') AS finding
                WHERE json_extract(finding.value, '$.historical.revision_id') = ?
                    OR json_extract(finding.value, '$.current.revision_id') = ?
            ))
            ORDER BY run.rowid DESC LIMIT ? OFFSET ?
        """, (project_id, run_id, run_id, document_id, document_revision_id, document_id, document_id,
              document_revision_id, document_revision_id, related_revision_id, related_revision_id,
              related_revision_id, limit, offset))

    def save_evidence(self, evidence: Evidence) -> None:
        self.db.execute("""
            INSERT INTO evidence (
                project_id,id,document_id,document_revision_id,snapshot_id,target_type,target_id,body
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (evidence.project_id, evidence.id, evidence.document_id, evidence.document_revision_id,
              evidence.parse_snapshot_id, evidence.target_type, evidence.target_id, evidence.model_dump_json()))

    def save_candidates(self, revisions: tuple[Revision, ...]) -> None:
        for revision in revisions:
            project_id, revision_id = revision.project_id, revision.revision_id
            self.db.execute("""
                INSERT INTO entities (project_id,kind,id) VALUES (?, ?, ?)
                ON CONFLICT(project_id,kind,id) DO NOTHING
            """, (project_id, revision.kind, revision.entity_id))
            claims = revision.all_assertions()
            self.db.execute("""
                INSERT INTO entity_revisions (
                    project_id,id,kind,entity_id,number,previous_id,run_id,title_search,text_search,body
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (project_id, revision_id, revision.kind, revision.entity_id, revision.number,
                  revision.previous.revision_id if revision.previous else None, revision.analysis_run_id,
                  getattr(revision, "title", "").casefold(), "\n".join(claim.text for claim in claims).casefold(),
                  revision.model_dump_json()))
            for claim in claims:
                self.db.execute("INSERT INTO assertions VALUES (?, ?, ?, ?)",
                                (project_id, revision_id, claim.id, claim.provenance))
                self.db.executemany("INSERT INTO evidence_links VALUES (?, ?, ?, ?, ?, ?)", (
                    (project_id, revision_id, claim.id, index, link.evidence_id, link.relationship)
                    for index, link in enumerate(claim.evidence)
                ))
        for revision in revisions:
            links = [("related", ref.revision_id) for ref in revision.related]
            links.extend((link.relation, link.source.revision_id) for link in revision.lineage)
            self.db.executemany("INSERT INTO entity_links VALUES (?, ?, ?, ?, ?)", (
                (revision.project_id, revision.revision_id, index, target, relation)
                for index, (relation, target) in enumerate(links)
            ))

    def save_reviews(self, events: tuple[ReviewRecord, ...]) -> None:
        for event in events:
            target = event.target
            updated = self.db.execute("""
                UPDATE entity_revisions SET status = ?, resolved = MAX(resolved, ?)
                WHERE project_id = ? AND id = ? AND status = ?
            """, (event.after, event.action == ReviewAction.RESOLVE, target.project_id,
                  target.revision_id, event.before))
            if updated.rowcount != 1:
                raise DataConflict(f"review projection changed for {target.revision_id}")
            self.db.execute("""
                INSERT INTO review_events (project_id,id,revision_id,action,body) VALUES (?, ?, ?, ?, ?)
            """, (target.project_id, event.id, target.revision_id, event.action, event.model_dump_json()))
            self.db.executemany("INSERT INTO review_replacements VALUES (?, ?, ?, ?)", (
                (target.project_id, event.id, index, ref.revision_id)
                for index, ref in enumerate(event.replacements)
            ))
            self.db.executemany("INSERT INTO review_evidence VALUES (?, ?, ?, ?)", (
                (target.project_id, event.id, index, evidence_id)
                for index, evidence_id in enumerate(event.resolution_evidence_ids)
            ))

    def find(
        self, project_id: str, query: RevisionQuery, *, limit: int | None = None, offset: int = 0,
    ) -> tuple[RevisionView, ...]:
        self.project(project_id)
        filters = []
        args: list = [project_id]
        for value, clause in (
            (query.kind, "r.kind = ?"), (query.entity_id, "r.entity_id = ?"),
            (query.revision_id, "r.id = ?"), (query.status, "r.status = ?"),
        ):
            if value is not None:
                filters.append(clause)
                args.append(value)
        for value, table, label in (
            (query.document_id, "documents", "document"),
            (query.document_revision_id, "document_revisions", "document revision"),
            (query.analysis_run_id, "analysis_runs", "analysis run"),
            (query.revision_id, "entity_revisions", "revision"),
        ):
            if value is not None and not self.db.execute(
                f"SELECT 1 FROM {table} WHERE project_id = ? AND id = ?", (project_id, value),
            ).fetchone():
                raise NotFound(f"unknown {label} in this project: {value}")
        if query.analysis_run_id is not None:
            filters.append("r.run_id = ?")
            args.append(query.analysis_run_id)
        source_filters = []
        for value, column in (
            (query.document_id, "d.document_id"),
            (query.document_revision_id, "d.id"),
        ):
            if value is not None:
                source_filters.append(f"{column} = ?")
                args.append(value)
        if source_filters:
            source_where = " AND ".join(source_filters)
            filters.append(f"""EXISTS (
                SELECT 1 FROM analysis_runs a
                JOIN analysis_inputs i ON i.project_id = a.project_id AND i.run_id = a.id
                JOIN parse_snapshots s ON s.project_id = i.project_id AND s.id = i.snapshot_id
                JOIN document_revisions d ON d.project_id = s.project_id AND d.id = s.document_revision_id
                WHERE a.project_id = r.project_id AND a.id = r.run_id
                    AND i.snapshot_id = COALESCE(json_extract(a.body, '$.ingest.primary_snapshot_id'), i.snapshot_id)
                    AND {source_where}
            )""")
        keywords = (query.text,) if query.text else query.keywords
        if keywords:
            operator = " AND " if query.match == "all" else " OR "
            term = "(instr(r.title_search, ?) > 0 OR instr(r.text_search, ?) > 0)"
            filters.append("(" + operator.join([term] * len(keywords)) + ")")
            for keyword in keywords:
                args.extend([keyword.casefold()] * 2)
        if query.provenance is not None:
            filters.append("""EXISTS (
                SELECT 1 FROM assertions a WHERE a.project_id = r.project_id
                AND a.revision_id = r.id AND a.provenance = ?
            )""")
            args.append(query.provenance)
        if query.related_to is not None:
            if not self.db.execute("SELECT 1 FROM entity_revisions WHERE project_id = ? AND id = ?",
                                   (project_id, query.related_to)).fetchone():
                raise NotFound(f"unknown related revision: {query.related_to}")
            filters.append("""EXISTS (
                SELECT 1 FROM entity_links l WHERE l.project_id = r.project_id
                AND ((l.source_id = r.id AND l.target_id = ?) OR (l.target_id = r.id AND l.source_id = ?))
            )""")
            args.extend([query.related_to] * 2)
        active = ""
        rank = ""
        if query.view == "current":
            active = "AND status IN ('confirmed', 'pending_review')"
            filters.append("r.rank = 1")
            rank = """, row_number() OVER (
                PARTITION BY project_id, kind, entity_id ORDER BY (status = 'confirmed') DESC, number DESC
            ) AS rank"""
        elif query.view == "candidates":
            active = "AND status = 'pending_review'"
        if query.open_only:
            filters.append("r.kind IN ('question', 'conflict') AND r.status IN ('pending_review', 'confirmed') "
                           "AND NOT r.resolved")
        where = " AND ".join(filters) if filters else "1"
        pagination = ""
        if limit is not None:
            pagination = "LIMIT ? OFFSET ?"
            args.extend((limit, offset))
        rows = self.db.execute(f"""
            WITH selected AS (
                SELECT *{rank}
                FROM entity_revisions WHERE project_id = ? {active}
            )
            SELECT body, kind, status, resolved FROM selected r WHERE {where}
            ORDER BY kind, entity_id, number
            {pagination}
        """, args)
        views = []
        for body, kind, status, resolved in rows:
            opened = issue_is_open(kind, status, resolved) if kind in ISSUES else None
            views.append(RevisionView(revision=_revision.validate_json(body), status=status, is_open=opened))
        return tuple(views)

    def tracking_event(self, project_id: str, record_id: str) -> TrackingEvent | None:
        records = self._records(TrackingEvent, """
            SELECT body FROM implementation_events WHERE project_id = ? AND id = ?
        """, (project_id, record_id))
        return records[0] if records else None

    def active_tracking_events(self, project_id: str, revision_id: str) -> tuple[TrackingEvent, ...]:
        return self._records(TrackingEvent, """
            SELECT body FROM implementation_events e
            WHERE e.project_id = ? AND e.revision_id = ? AND e.event_type != 'status'
                AND NOT EXISTS (
                    SELECT 1 FROM implementation_invalidations i
                    WHERE i.project_id = e.project_id AND i.revision_id = e.revision_id
                        AND i.invalidated_record_id = e.id
                )
            ORDER BY e.sequence
        """, (project_id, revision_id))

    def tracking_history(
        self, project_id: str, revision_id: str, *, limit: int, offset: int = 0,
    ) -> tuple[TrackingEvent, ...]:
        return self._records(TrackingEvent, """
            SELECT body FROM implementation_events WHERE project_id = ? AND revision_id = ?
            ORDER BY sequence DESC LIMIT ? OFFSET ?
        """, (project_id, revision_id, limit, offset))

    def save_tracking_event(self, event: TrackingEvent) -> None:
        record = event.record
        subject = (record.project_id, record.revision_id, record.id)
        if isinstance(record, ImplementationRecord):
            event_type = "implementation"
        elif isinstance(record, StatusUpdate):
            event_type = "status"
        else:
            event_type = "test"
        self.db.execute("""
            INSERT INTO implementation_events (project_id, revision_id, id, requirement_id, event_type, body)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (*subject, record.requirement_id, event_type, event.model_dump_json()))
        if isinstance(record, StatusUpdate):
            self.db.executemany("""
                INSERT INTO implementation_invalidations (project_id, revision_id, update_id, invalidated_record_id)
                VALUES (?, ?, ?, ?)
            """, ((*subject, record_id) for record_id in record.invalidated_record_ids))
            return
        self.db.executemany("""
            INSERT INTO implementation_acceptance (project_id, revision_id, record_id, acceptance_revision_id)
            VALUES (?, ?, ?, ?)
        """, ((*subject, criterion) for criterion in record.acceptance_revision_ids))
        if isinstance(record, ImplementationRecord):
            self.db.executemany("""
                INSERT INTO implementation_assertions (project_id, revision_id, record_id, assertion_id)
                VALUES (?, ?, ?, ?)
            """, ((*subject, assertion) for assertion in record.covered_assertion_ids))

    def evidence(self, project_id: str, evidence_id: str) -> EvidenceView:
        self.project(project_id)
        row = self.db.execute("""
            SELECT e.body, d.body, s.body, a.resource_path
            FROM evidence e
            JOIN document_revisions d ON d.project_id = e.project_id AND d.id = e.document_revision_id
            JOIN parse_snapshots s ON s.project_id = e.project_id AND s.id = e.snapshot_id
            JOIN parse_targets t ON t.project_id = e.project_id AND t.snapshot_id = e.snapshot_id
                AND t.target_type = e.target_type AND t.target_id = e.target_id
            LEFT JOIN snapshot_assets a ON a.project_id = t.project_id AND a.snapshot_id = t.snapshot_id
                AND a.asset_id = t.asset_id
            WHERE e.project_id = ? AND e.id = ?
        """, (project_id, evidence_id)).fetchone()
        if row is None:
            raise NotFound(f"unknown evidence in this project: {evidence_id}")
        return EvidenceView(evidence=Evidence.model_validate_json(row[0]),
                            document_revision=DocumentRevision.model_validate_json(row[1]),
                            snapshot=ParseSnapshot.model_validate_json(row[2]), asset_path=row[3])

    def stats(self, project_id: str) -> dict:
        counts = {
            label: self.db.execute(f"SELECT count(*) FROM {table} WHERE project_id = ?", (project_id,)).fetchone()[0]
            for label, table in (
                ("documents", "documents"), ("document_revisions", "document_revisions"),
                ("parse_snapshots", "parse_snapshots"), ("analysis_runs", "analysis_runs"),
                ("entities", "entities"), ("revisions", "entity_revisions"), ("evidence", "evidence"),
                ("evidence_links", "evidence_links"), ("entity_links", "entity_links"), ("reviews", "review_events"),
            )
        }
        states = dict.fromkeys(ReviewStatus, 0)
        open_issues = dict.fromkeys(ISSUES, 0)
        for kind, status, resolved, count in self.db.execute("""
            SELECT kind, status, resolved, count(*) FROM entity_revisions
            WHERE project_id = ? GROUP BY kind, status, resolved
        """, (project_id,)):
            states[status] += count
            if issue_is_open(kind, status, resolved):
                open_issues[kind] += count
        return {**counts, "review_states": states, "open_questions": open_issues[EntityKind.QUESTION],
                "open_conflicts": open_issues[EntityKind.CONFLICT]}
