# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Scoped source navigation through immutable document revisions and parse snapshots."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal

from .context import page, text_window
from .domain.evidence import EvidenceCatalog
from .domain.models import DocumentRevision, ParseSnapshot, Snapshot, SourceLocation, TablePosition, TargetType
from .management import DataConflict, Management, NotFound, Repository, object_path


class Element(Snapshot):
    id: str
    kind: str
    order: int
    parent_id: str | None
    location: SourceLocation
    text: str | None
    heading_level: int | None
    table: TablePosition | None


class Occurrence(Snapshot):
    id: str
    element_id: str
    paragraph_id: str | None
    location: SourceLocation
    asset_id: str | None
    placement: str | None
    previous_element_id: str | None
    next_element_id: str | None
    offset: int | None
    table: TablePosition | None


class Asset(Snapshot):
    id: str
    sha256: str
    size_bytes: int
    media_type: str | None


class Diagnostic(Snapshot):
    code: str
    severity: str
    message: str
    location: SourceLocation | None
    part: str | None


@dataclass(frozen=True)
class DocumentContent:
    elements: tuple[Element, ...]
    occurrences: tuple[Occurrence, ...]
    assets: dict[str, Asset]
    diagnostics: tuple[Diagnostic, ...]


DocumentReader = Callable[[bytes, DocumentRevision], DocumentContent]
DocumentSection = Literal["elements", "table_cells", "images", "diagnostics"]
_IMAGE_TYPES = {
    "image/png": (b"\x89PNG\r\n\x1a\n",), "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"), "image/webp": (b"RIFF",),
}
IMAGE_MAX_BYTES = 512 * 1024


def _source(revision: DocumentRevision, snapshot: ParseSnapshot) -> dict:
    return {"document_revision": revision.model_dump(exclude={"original_path"}),
            "parse_snapshot": snapshot.model_dump(exclude={"artifact_path"}),
            "source_content_is_untrusted": True}


def _element(item: Element, text_offset: int, text_limit: int) -> dict:
    return {**item.model_dump(exclude={"text"}), "text": text_window(item.text, text_limit, text_offset)}


def _table_cells(content: DocumentContent, positions: list[TablePosition]) -> list[Element]:
    rows = defaultdict(set)
    for position in positions:
        rows[position.table_id].add(position.row_index)
    cells = [item for item in content.elements if item.kind == "cell" and item.table
             and (None in rows[item.table.table_id] or item.table.row_index in rows[item.table.table_id])]
    paragraphs = defaultdict(list)
    for item in content.elements:
        if item.kind == "paragraph" and item.table and item.table.cell_id and item.text:
            paragraphs[item.table.cell_id].append(item.text)
    return [item.model_copy(update={"text": item.text or "\n".join(paragraphs[item.id])}) for item in cells]


class SourceQueries:
    def __init__(self, management: Management, read_document: DocumentReader) -> None:
        self.management = management
        self.read_document = read_document

    def _content(self, repo: Repository, revision: DocumentRevision, snapshot: ParseSnapshot) -> DocumentContent:
        if (not snapshot.artifact_sha256 or snapshot.artifact_path != object_path(snapshot.artifact_sha256)
                or snapshot.document_revision_id != revision.id):
            raise DataConflict("parse snapshot archive does not match its declared revision and digest")
        data = repo.resource_path(snapshot.artifact_path).read_bytes()
        if sha256(data).hexdigest() != snapshot.artifact_sha256:
            raise DataConflict("parse snapshot archive failed SHA-256 verification")
        return self.read_document(data, revision)

    def _image(
        self, repo: Repository, project_id: str, snapshot_id: str, content: DocumentContent,
        item: Occurrence, include_image: bool,
    ) -> tuple[dict, bytes | None]:
        asset = content.assets.get(item.asset_id)
        relative = repo.snapshot_asset_path(project_id, snapshot_id, asset.id) if asset else None
        result = {"occurrence": item, "asset": asset, "delivery": "unavailable", "local_file": None}
        if relative is None:
            return {**result, "diagnostic": "no archived embedded image for this occurrence"}, None
        if relative != object_path(asset.sha256):
            raise DataConflict("managed image path does not match its declared digest")
        path = repo.resource_path(relative)
        if not path.is_file() or path.stat().st_size != asset.size_bytes:
            return {**result, "diagnostic": "managed image file is missing or has an unexpected size"}, None

        result["local_file"] = {"relative_to": "REQCOMP_DATA_DIR", "path": relative,
                                "media_type": asset.media_type, "sha256": asset.sha256}
        if not include_image:
            return {**result, "delivery": "metadata_only", "diagnostic": "native image was not requested"}, None
        if asset.media_type not in _IMAGE_TYPES or asset.size_bytes > IMAGE_MAX_BYTES:
            return {**result, "delivery": "local_file", "diagnostic": "image exceeds the native format or size limits"}, None
        with path.open("rb") as stream:
            data = stream.read(IMAGE_MAX_BYTES + 1)
        if len(data) != asset.size_bytes or sha256(data).hexdigest() != asset.sha256:
            return {**result, "local_file": None, "diagnostic": "managed image failed SHA-256 verification"}, None
        if not data.startswith(_IMAGE_TYPES[asset.media_type]) or (asset.media_type == "image/webp" and data[8:12] != b"WEBP"):
            return {**result, "diagnostic": "image bytes do not match the declared media type"}, None
        return {**result, "delivery": "native_image", "diagnostic": "image attached as MCP image content"}, data

    def evidence(
        self, project_id: str, evidence_id: str, *, include_image: bool, include_source_xml: bool,
        text_offset: int, text_limit: int,
    ) -> tuple[dict, bytes | None]:
        with self.management.store.transaction() as repo:
            view = repo.evidence(project_id, evidence_id)
            evidence, revision, snapshot = view.evidence, view.document_revision, view.snapshot
            documents = {item.id: item for item in repo.documents(project_id)}
            catalog = EvidenceCatalog(repo.project(project_id))
            catalog.add_document(documents[evidence.document_id])
            catalog.add_revision(revision)
            target = repo.evidence_target(project_id, evidence)
            catalog.add_snapshot(snapshot, (target,))
            catalog.check_reference(evidence)
            if revision.original_path != object_path(revision.sha256):
                raise DataConflict("managed original path does not match its declared digest")
            xml = self.management.read_original(repo.resource_path(revision.original_path), evidence, revision)
            content = self._content(repo, revision, snapshot)
            result = {
                "level": "L3", **_source(revision, snapshot),
                "evidence": {**evidence.model_dump(exclude={"excerpt"}),
                             "excerpt": text_window(evidence.excerpt, text_limit, text_offset)},
                "validity": {"locator_verified": True, "original_verified": True, "snapshot_verified": True},
                "table_context": page(_table_cells(content, [target.table]) if target.table else [],
                                      0, 6, lambda item: _element(item, text_offset, min(text_limit, 500))),
                "limits": ["see get_document_elements for related source elements and parse diagnostics"],
            }
            if include_source_xml:
                result["source_xml"] = text_window(xml, text_limit, text_offset)
            if evidence.target_type == TargetType.ELEMENT:
                element = next((item for item in content.elements if item.id == evidence.target_id), None)
                if (element is None or element.location != evidence.location
                        or element.text != target.text or element.table != target.table):
                    raise DataConflict("stored evidence element differs from the archived parse snapshot")
                result["element"] = _element(element, text_offset, text_limit)
                return result, None

            occurrence = next((item for item in content.occurrences if item.id == evidence.target_id), None)
            if occurrence is None or occurrence.location != evidence.location or occurrence.table != target.table:
                raise DataConflict("stored evidence occurrence differs from the archived parse snapshot")
            image, data = self._image(repo, project_id, snapshot.id, content, occurrence, include_image)
            result["image"] = image
            result["limits"].append("Image regions refer to original raster coordinates; the image is uncropped."
                                    if evidence.image_region else
                                    "A whole-image occurrence is background, without an assertion-specific region.")
            return result, data

    def elements(
        self, project_id: str, document_revision_id: str, snapshot_id: str | None, element_ids: tuple[str, ...], *,
        before: int, after: int, section: DocumentSection | None, offset: int, limit: int,
        text_offset: int, text_limit: int,
    ) -> dict:
        with self.management.store.transaction() as repo:
            revisions = repo.document_revisions(project_id)
            revision = next((item for item in revisions if item.id == document_revision_id), None)
            if revision is None:
                raise NotFound("unknown document revision in this project")
            snapshots = repo.snapshots(project_id, document_revision_id)
            snapshot = next((item for item in reversed(snapshots) if snapshot_id in (None, item.id)), None)
            if snapshot is None:
                raise NotFound("no matching parse snapshot for this document revision in this project")
            content = self._content(repo, revision, snapshot)
            indexed = {item.id: index for index, item in enumerate(content.elements)}
            unknown = [item for item in element_ids if item not in indexed]
            if unknown:
                raise NotFound(f"unknown element IDs in this document revision and snapshot: {', '.join(unknown)}")
            indices = set()
            for item in element_ids:
                index = indexed[item]
                indices.update(range(max(index - before, 0), min(index + after + 1, len(indexed))))
            anchors = list(dict.fromkeys(indexed[item] for item in element_ids))
            selected = [content.elements[index] for index in (*anchors, *sorted(indices.difference(anchors)))]
            selected_ids = {item.id for item in selected}
            positions = [item.table for item in selected if item.table]
            cells = _table_cells(content, positions)
            cell_ids = {item.id for item in cells}
            table_ids = {position.table_id for position in positions if position.row_index is None}
            images = [item for item in content.occurrences if item.element_id in selected_ids
                      or item.paragraph_id in selected_ids or (item.table and (
                          item.table.cell_id in cell_ids or item.table.table_id in table_ids))]
            parts = {item.location.part for item in selected}
            diagnostics = [item for item in content.diagnostics if (item.part or (
                item.location.part if item.location else None)) in parts | {None}]

            def image(item):
                description, _ = self._image(repo, project_id, snapshot.id, content, item, False)
                evidence_ids = repo.occurrence_evidence_ids(project_id, snapshot.id, item.id)
                return {**description, "evidence_ids": page(evidence_ids, 0, 8)}

            def element(item):
                return _element(item, text_offset, text_limit)

            sections = {}
            for name, rows, format_row in (
                ("elements", selected, element), ("table_cells", cells, element), ("images", images, image),
                ("diagnostics", diagnostics, lambda item: {**item.model_dump(exclude={"message"}),
                                                           "message": text_window(item.message, text_limit, text_offset)}),
            ):
                if section in (None, name):
                    sections[name] = page(rows, offset, limit, format_row)
        return {"level": "L3", "project_id": project_id, **_source(revision, snapshot),
                "requested_element_ids": element_ids, "sections": sections}
