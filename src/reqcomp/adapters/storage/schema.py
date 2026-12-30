# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""SQLite schema and transactional migration statements."""

import sqlite3

APPLICATION_ID = 0x52514350
DATABASE_NAME = "reqcomp.sqlite3"

MIGRATIONS = ("""
CREATE TABLE projects (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL
);
CREATE TABLE resources (
    path TEXT PRIMARY KEY NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0)
);
CREATE TABLE documents (
    project_id TEXT NOT NULL REFERENCES projects(id),
    id TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, id)
);
CREATE TABLE document_revisions (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    original_path TEXT NOT NULL REFERENCES resources(path),
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, id, document_id),
    FOREIGN KEY (project_id, document_id) REFERENCES documents(project_id, id)
);
CREATE INDEX document_history ON document_revisions(project_id, document_id);
CREATE TABLE parse_snapshots (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    document_revision_id TEXT NOT NULL,
    artifact_path TEXT NOT NULL REFERENCES resources(path),
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    UNIQUE (project_id, id, document_revision_id),
    FOREIGN KEY (project_id, document_revision_id) REFERENCES document_revisions(project_id, id)
);
CREATE INDEX revision_snapshots ON parse_snapshots(project_id, document_revision_id);
CREATE TABLE snapshot_assets (
    project_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    resource_path TEXT NOT NULL REFERENCES resources(path),
    PRIMARY KEY (project_id, snapshot_id, asset_id),
    UNIQUE (project_id, snapshot_id, source_path),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES parse_snapshots(project_id, id)
);
CREATE TABLE parse_targets (
    project_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    asset_id TEXT,
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, snapshot_id, target_type, target_id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES parse_snapshots(project_id, id),
    FOREIGN KEY (project_id, snapshot_id, asset_id)
        REFERENCES snapshot_assets(project_id, snapshot_id, asset_id)
);
CREATE TABLE analysis_runs (
    project_id TEXT NOT NULL REFERENCES projects(id),
    id TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, id)
);
CREATE TABLE analysis_inputs (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, snapshot_id),
    FOREIGN KEY (project_id, run_id) REFERENCES analysis_runs(project_id, id),
    FOREIGN KEY (project_id, snapshot_id) REFERENCES parse_snapshots(project_id, id)
);
CREATE TABLE analysis_artifacts (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    resource_path TEXT NOT NULL REFERENCES resources(path),
    PRIMARY KEY (project_id, run_id, position),
    FOREIGN KEY (project_id, run_id) REFERENCES analysis_runs(project_id, id)
);
CREATE TABLE evidence (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    document_revision_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY (project_id, document_revision_id, document_id)
        REFERENCES document_revisions(project_id, id, document_id),
    FOREIGN KEY (project_id, snapshot_id, document_revision_id)
        REFERENCES parse_snapshots(project_id, id, document_revision_id),
    FOREIGN KEY (project_id, snapshot_id, target_type, target_id)
        REFERENCES parse_targets(project_id, snapshot_id, target_type, target_id)
);
CREATE INDEX evidence_by_source ON evidence(project_id, document_revision_id, snapshot_id);
CREATE TABLE entities (
    project_id TEXT NOT NULL REFERENCES projects(id),
    kind TEXT NOT NULL CHECK (kind IN ('requirement','business_rule','constraint','acceptance_criterion','question','conflict')),
    id TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, id)
);
CREATE TABLE entity_revisions (
    sequence INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    number INTEGER NOT NULL CHECK (number > 0),
    previous_id TEXT,
    run_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review','confirmed','rejected','superseded')),
    resolved INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0,1)),
    title_search TEXT NOT NULL,
    text_search TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (project_id, id),
    UNIQUE (project_id, id, kind, entity_id),
    UNIQUE (project_id, kind, entity_id, number),
    CHECK ((number = 1) = (previous_id IS NULL)),
    FOREIGN KEY (project_id, kind, entity_id) REFERENCES entities(project_id, kind, id),
    FOREIGN KEY (project_id, previous_id, kind, entity_id)
        REFERENCES entity_revisions(project_id, id, kind, entity_id),
    FOREIGN KEY (project_id, run_id) REFERENCES analysis_runs(project_id, id)
);
CREATE UNIQUE INDEX one_confirmed ON entity_revisions(project_id, kind, entity_id)
    WHERE status = 'confirmed';
CREATE INDEX revision_filters ON entity_revisions(project_id, kind, status, entity_id);
CREATE TABLE assertions (
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    id TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('explicit','inferred','proposed','human_supplied')),
    PRIMARY KEY (project_id, revision_id, id),
    FOREIGN KEY (project_id, revision_id) REFERENCES entity_revisions(project_id, id)
);
CREATE INDEX assertions_source ON assertions(project_id, provenance, revision_id);
CREATE TABLE evidence_links (
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    assertion_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    evidence_id TEXT NOT NULL,
    relationship TEXT NOT NULL CHECK (relationship IN ('supports','contradicts','context')),
    PRIMARY KEY (project_id, revision_id, assertion_id, position),
    FOREIGN KEY (project_id, revision_id, assertion_id) REFERENCES assertions(project_id, revision_id, id),
    FOREIGN KEY (project_id, evidence_id) REFERENCES evidence(project_id, id)
);
CREATE INDEX evidence_occurrences ON evidence_links(project_id, evidence_id);
CREATE TABLE entity_links (
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    target_id TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN ('related','split_from','merged_from')),
    PRIMARY KEY (project_id, source_id, position),
    FOREIGN KEY (project_id, source_id) REFERENCES entity_revisions(project_id, id),
    FOREIGN KEY (project_id, target_id) REFERENCES entity_revisions(project_id, id)
);
CREATE INDEX related_revisions ON entity_links(project_id, target_id, source_id);
CREATE TABLE review_events (
    sequence INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    action TEXT NOT NULL,
    body TEXT NOT NULL,
    UNIQUE (project_id, id),
    FOREIGN KEY (project_id, revision_id) REFERENCES entity_revisions(project_id, id)
);
CREATE INDEX reviews_for_revision ON review_events(project_id, revision_id, sequence);
CREATE TABLE review_replacements (
    project_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    revision_id TEXT NOT NULL,
    PRIMARY KEY (project_id, event_id, position),
    FOREIGN KEY (project_id, event_id) REFERENCES review_events(project_id, id),
    FOREIGN KEY (project_id, revision_id) REFERENCES entity_revisions(project_id, id)
);
CREATE TABLE review_evidence (
    project_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    evidence_id TEXT NOT NULL,
    PRIMARY KEY (project_id, event_id, position),
    FOREIGN KEY (project_id, event_id) REFERENCES review_events(project_id, id),
    FOREIGN KEY (project_id, evidence_id) REFERENCES evidence(project_id, id)
);
""", """
CREATE UNIQUE INDEX revision_kind_identity ON entity_revisions(project_id, id, kind);
CREATE TABLE implementation_events (
    sequence INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    requirement_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    requirement_kind TEXT NOT NULL DEFAULT 'requirement' CHECK (requirement_kind = 'requirement'),
    event_type TEXT NOT NULL CHECK (event_type IN ('implementation', 'test', 'status')),
    body TEXT NOT NULL,
    UNIQUE (project_id, id),
    UNIQUE (project_id, revision_id, id),
    FOREIGN KEY (project_id, revision_id, requirement_kind, requirement_id)
        REFERENCES entity_revisions(project_id, id, kind, entity_id)
);
CREATE INDEX implementation_history ON implementation_events(project_id, revision_id, sequence);
CREATE TABLE implementation_acceptance (
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    acceptance_revision_id TEXT NOT NULL,
    acceptance_kind TEXT NOT NULL DEFAULT 'acceptance_criterion'
        CHECK (acceptance_kind = 'acceptance_criterion'),
    PRIMARY KEY (project_id, revision_id, record_id, acceptance_revision_id),
    FOREIGN KEY (project_id, revision_id, record_id)
        REFERENCES implementation_events(project_id, revision_id, id),
    FOREIGN KEY (project_id, acceptance_revision_id, acceptance_kind)
        REFERENCES entity_revisions(project_id, id, kind)
);
CREATE TABLE implementation_assertions (
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    assertion_id TEXT NOT NULL,
    PRIMARY KEY (project_id, revision_id, record_id, assertion_id),
    FOREIGN KEY (project_id, revision_id, record_id)
        REFERENCES implementation_events(project_id, revision_id, id),
    FOREIGN KEY (project_id, revision_id, assertion_id)
        REFERENCES assertions(project_id, revision_id, id)
);
CREATE TABLE implementation_invalidations (
    project_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    invalidated_record_id TEXT NOT NULL,
    update_id TEXT NOT NULL,
    PRIMARY KEY (project_id, revision_id, invalidated_record_id, update_id),
    FOREIGN KEY (project_id, revision_id, invalidated_record_id)
        REFERENCES implementation_events(project_id, revision_id, id),
    FOREIGN KEY (project_id, revision_id, update_id)
        REFERENCES implementation_events(project_id, revision_id, id)
);
""")

SCHEMA_VERSION = len(MIGRATIONS)


def schema_identity(connection: sqlite3.Connection) -> tuple[int, int]:
    return (connection.execute("PRAGMA application_id").fetchone()[0],
            connection.execute("PRAGMA user_version").fetchone()[0])


def check_schema(connection: sqlite3.Connection, *, allow_older: bool = False) -> int:
    application, version = schema_identity(connection)
    if application != APPLICATION_ID:
        raise ValueError("database does not have the ReqComp application ID")
    if version != SCHEMA_VERSION and not (allow_older and 1 <= version < SCHEMA_VERSION):
        raise ValueError(f"unsupported database schema {version}; expected {SCHEMA_VERSION}; run reqcomp db init")
    return version


def migrate(connection: sqlite3.Connection) -> None:
    application, version = schema_identity(connection)
    if application == version == 0:
        if connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            raise ValueError("refusing to initialize a nonempty unrecognized database")
        connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    elif application != APPLICATION_ID or not 1 <= version <= SCHEMA_VERSION:
        raise ValueError(f"unrecognized database or unsupported schema {version}")

    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        statement = ""
        for line in script.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                connection.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError(f"incomplete database migration {number}")
        connection.execute(f"PRAGMA user_version = {number}")
