# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Consistent database and resource copies into a new data directory."""

from contextlib import closing
from pathlib import Path
from shutil import copyfile, rmtree
from tempfile import TemporaryDirectory
from uuid import uuid4

from reqcomp.core.management import DataConflict, Management, SourceReader

from .files import contained_path, verify_object
from .schema import DATABASE_NAME, check_schema
from .sqlite import SQLiteStore, connect


def _snapshot(source: Path, stage: Path) -> tuple[int, int]:
    origin = SQLiteStore(source)
    copy = SQLiteStore(stage)
    with closing(connect(origin.database, "ro")) as incoming, closing(connect(copy.database, "rwc")) as outgoing:
        check_schema(incoming, allow_older=True)
        incoming.backup(outgoing)
        outgoing.execute("PRAGMA journal_mode = DELETE")
        version = check_schema(outgoing, allow_older=True)
        if [row[0] for row in outgoing.execute("PRAGMA integrity_check")] != ["ok"]:
            raise DataConflict("copied SQLite database failed integrity_check")
        if outgoing.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise DataConflict("copied SQLite database has broken foreign keys")
        resources = outgoing.execute("SELECT path,sha256,size_bytes FROM resources").fetchall()

    for path, digest, size in resources:
        original = verify_object(source, path, digest, size)
        target = contained_path(stage, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(original, target)
        verify_object(stage, path, digest, size)
    return version, len(resources)


def _publish(stage: Path, destination: Path) -> None:
    # Reserve the final name without overwriting an existing folder. Publish the DB last.
    destination.mkdir(exist_ok=False)
    try:
        if (stage / "objects").is_dir():
            (stage / "objects").rename(destination / "objects")
        (stage / DATABASE_NAME).rename(destination / DATABASE_NAME)
    except BaseException:
        rmtree(destination)
        raise


def migration_backup(source: Path, version: int) -> Path:
    """Copy the old committed schema and its objects while the caller holds the writer lock."""
    backups = contained_path(source, "backups")
    backups.mkdir(exist_ok=True)
    destination = backups / f"pre-migration-v{version}-{uuid4().hex}"
    with TemporaryDirectory(prefix=".reqcomp-copy-", dir=backups) as directory:
        stage = Path(directory).resolve()
        actual_version, _ = _snapshot(source, stage)
        if actual_version != version:
            raise DataConflict("migration backup schema does not match the locked source")
        _publish(stage, destination)
    return destination


def copy_data_directory(
    source: Path, destination: Path, read_original: SourceReader, *, writable: bool = False,
) -> dict:
    """Create a checked standalone copy, using SQLite backup even with committed WAL frames."""
    source = source.resolve()
    destination = destination.resolve()
    if destination.is_relative_to(source):
        raise ValueError("copy destination must be outside the source data directory")
    if destination.exists():
        raise FileExistsError(f"destination already exists: {destination}")
    database = SQLiteStore(source).database
    if not database.is_file():
        raise FileNotFoundError(database)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".reqcomp-copy-", dir=destination.parent) as directory:
        stage = Path(directory).resolve()
        copy = SQLiteStore(stage, allow_older_reads=True)
        version, resource_count = _snapshot(source, stage)
        checked = Management(copy, read_original).verify_evidence()
        if writable:
            with closing(connect(copy.database, "rw")) as outgoing:
                mode = outgoing.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                if mode != "wal":
                    raise ValueError(f"could not enable SQLite WAL mode: {mode}")
        _publish(stage, destination)
    return {"directory": str(destination), "schema_version": version,
            "resources": resource_count, "verified_evidence": checked}
