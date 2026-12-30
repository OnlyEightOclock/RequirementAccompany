# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Connection lifecycle, schema initialization, and commit boundaries."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from reqcomp.core.management import NotFound

from .files import FileBatch, contained_path
from .repository import SQLiteRepository
from .schema import APPLICATION_ID, DATABASE_NAME, SCHEMA_VERSION, check_schema, migrate, schema_identity


def connect(path: Path, mode: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=5, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("SQLite foreign key enforcement is unavailable")
    except BaseException:
        db.close()
        raise
    return db


class SQLiteStore:
    def __init__(self, root: Path, *, allow_older_reads: bool = False) -> None:
        self.root = root.resolve()
        self.allow_older_reads = allow_older_reads

    @property
    def database(self) -> Path:
        return contained_path(self.root, DATABASE_NAME)

    def initialize(self) -> dict:
        from .backup import migration_backup

        backup = None
        self.root.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.database, "rwc")) as db:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                application, version = schema_identity(db)
                if application == APPLICATION_ID and 1 <= version < SCHEMA_VERSION:
                    backup = migration_backup(self.root, version)
                migrate(db)
                if backup is not None and db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("database migration produced broken foreign keys")
                db.commit()
            except BaseException as exc:
                db.rollback()
                if backup is not None:
                    exc.add_note(f"Pre-migration backup: {backup}")
                raise
            mode = db.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if mode != "wal":
                raise ValueError(f"could not enable SQLite WAL mode: {mode}")
        status = self.status()
        if backup is not None:
            status["migration_backup"] = str(backup)
        return status

    def status(self) -> dict:
        if not self.database.exists():
            return {"initialized": False, "data_dir": str(self.root), "expected_schema_version": SCHEMA_VERSION}
        with closing(connect(self.database, "ro")) as db:
            version = check_schema(db, allow_older=True)
            status = {
                "initialized": True, "data_dir": str(self.root), "schema_version": version,
                "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
                "foreign_keys": bool(db.execute("PRAGMA foreign_keys").fetchone()[0]),
            }
            if version != SCHEMA_VERSION:
                status.update(migration_required=True, expected_schema_version=SCHEMA_VERSION)
            return status

    @contextmanager
    def transaction(self, *, write: bool = False):
        if not self.database.is_file():
            raise NotFound("database is missing; run reqcomp db init")
        with closing(connect(self.database, "rw" if write else "ro")) as db:
            if not write:
                db.execute("BEGIN")
                check_schema(db, allow_older=self.allow_older_reads)
                yield SQLiteRepository(db, self.root)
                return

            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            check_schema(db)
            with TemporaryDirectory(prefix=".staging-", dir=self.root) as directory:
                batch = FileBatch(self.root, Path(directory))
                try:
                    yield SQLiteRepository(db, self.root, batch)
                    batch.publish()
                    db.commit()
                except BaseException:
                    if db.in_transaction:
                        # Keep the writer lock while removing only objects created by this transaction.
                        try:
                            batch.rollback()
                        finally:
                            db.rollback()
                    raise
