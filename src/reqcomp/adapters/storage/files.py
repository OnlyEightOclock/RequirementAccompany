# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Staging and verification for immutable content-addressed files."""

from hashlib import file_digest
import os
from pathlib import Path

from pydantic import TypeAdapter

from reqcomp.core.domain.models import RelativePath
from reqcomp.core.management import DataConflict, Resource, object_path

_relative = TypeAdapter(RelativePath)


def contained_path(root: Path, relative: str) -> Path:
    path = (root / _relative.validate_python(relative)).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"path escapes the data directory: {relative}")
    return path


def verify_object(root: Path, relative: str, digest: str, size: int) -> Path:
    if relative != object_path(digest):
        raise DataConflict(f"invalid managed object path: {relative}")
    path = contained_path(root, relative)
    _verify_file(path, digest, size)
    return path


def _verify_file(path: Path, digest: str, size: int) -> None:
    if path.stat().st_size != size:
        raise DataConflict(f"resource size does not match: {path}")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != digest:
            raise DataConflict(f"resource SHA-256 does not match: {path}")


class FileBatch:
    def __init__(self, root: Path, stage: Path) -> None:
        self.root = root
        self.stage = stage
        self.pending: dict[str, Resource] = {}
        self.published: list[Path] = []

    def add(self, item: Resource) -> None:
        final = contained_path(self.root, item.path)
        if final.exists():
            verify_object(self.root, item.path, item.digest, len(item.data))
        elif item.path not in self.pending:
            path = self.stage / item.digest
            with path.open("xb") as stream:
                stream.write(item.data)
                stream.flush()
                os.fsync(stream.fileno())
            _verify_file(path, item.digest, len(item.data))
            self.pending[item.path] = item

    def publish(self) -> None:
        for relative, item in self.pending.items():
            final = contained_path(self.root, relative)
            final.parent.mkdir(parents=True, exist_ok=True)
            staged = self.stage / item.digest
            try:
                if os.name == "nt":
                    staged.rename(final)  # Windows rename fails if the destination exists.
                else:
                    os.link(staged, final)
            except FileExistsError:
                verify_object(self.root, relative, item.digest, len(item.data))
            else:
                self.published.append(final)
        if os.name != "nt":
            directories = {file.parent for file in self.published}
            for directory in sorted(directories):
                _sync_directory(directory)
            if directories:
                _sync_directory(self.root / "objects")
                _sync_directory(self.root)

    def rollback(self) -> None:
        for path in reversed(self.published):
            path.unlink(missing_ok=True)


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
