# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Project OOXML snapshots into the Core document and evidence contracts."""

from collections.abc import Callable
from pathlib import Path

from pydantic import TypeAdapter

from reqcomp.core.domain.models import (
    DocumentRevision, Evidence, EvidenceTarget, ParseSnapshot, RelativePath,
    SourceDocument, SourceLocation, TablePosition, TargetType,
)
from reqcomp.core.management import Resource, SnapshotAsset, SourcePackage
from reqcomp.core.source_context import Asset, Diagnostic, DocumentContent, Element, Occurrence

from . import models as parsed_models
from .ooxml import OoxmlDocxParser

_relative = TypeAdapter(RelativePath)


def _table_position(
    element: parsed_models.DocumentElement, elements: dict[str, parsed_models.DocumentElement],
) -> TablePosition | None:
    row = cell = None
    current = element
    seen = set()
    while current:
        if current.id in seen:
            raise ValueError("parse snapshot contains cyclic element parents")
        seen.add(current.id)
        if current.kind == "table":
            details = cell.details if cell else row.details if row else {}
            return TablePosition(
                table_id=current.id, row_index=details.get("row_index"),
                cell_id=cell.id if cell else None, grid_start=details.get("grid_start"),
                grid_span=details.get("grid_span"),
            )
        if current.kind == "cell":
            cell = current
        elif current.kind == "row":
            row = current
        current = elements[current.parent_id] if current.parent_id else None
    return None


def source_targets(parsed: parsed_models.ParsedDocument) -> dict[str, EvidenceTarget]:
    elements = {element.id: element for element in parsed.elements}
    targets = {
        f"E{element.order:03d}": EvidenceTarget(
            target_type=TargetType.ELEMENT, target_id=element.id,
            location=SourceLocation.model_validate(element.location.model_dump()),
            text=element.text, table=_table_position(element, elements),
        )
        for element in parsed.elements
    }
    for index, occurrence in enumerate(parsed.asset_occurrences, 1):
        targets[f"I{index:02d}"] = EvidenceTarget(
            target_type=TargetType.OCCURRENCE, target_id=occurrence.id,
            location=SourceLocation.model_validate(occurrence.location.model_dump()),
            table=_table_position(elements[occurrence.element_id], elements),
        )
    if len(targets) != len(parsed.elements) + len(parsed.asset_occurrences):
        raise ValueError("parse snapshot contains duplicate element order")
    return targets


def source_package(
    document: SourceDocument, revision: DocumentRevision, snapshot: ParseSnapshot,
    original: Resource, parsed: Resource, read_asset: Callable[[parsed_models.Asset], bytes],
) -> SourcePackage:
    structure = parsed_models.ParsedDocument.model_validate_json(parsed.data)
    if (snapshot.document_revision_id != revision.id or structure.document.id != document.id
            or structure.revision.model_dump() != revision.model_dump(exclude={"original_path"})):
        raise ValueError("parse snapshot describes a different document revision")
    if (original.digest != revision.sha256 or len(original.data) != revision.size_bytes
            or parsed.digest != snapshot.artifact_sha256):
        raise ValueError("original or parse snapshot does not match the declared digest")
    assets = []
    if len({item.id for item in structure.assets}) != len(structure.assets):
        raise ValueError("parse snapshot contains duplicate asset IDs")
    for item in structure.assets:
        resource = Resource(read_asset(item))
        if resource.digest != item.sha256 or len(resource.data) != item.size_bytes:
            raise ValueError(f"asset does not match the parse snapshot: {item.id}")
        assets.append(SnapshotAsset(item.id, _relative.validate_python(item.path), resource))
    return SourcePackage(
        document=document, revision=revision.model_copy(update={"original_path": original.path}),
        snapshot=snapshot.model_copy(update={"artifact_path": parsed.path}),
        targets=tuple(source_targets(structure).values()), original=original, parsed=parsed, assets=tuple(assets),
        occurrence_assets={item.id: item.asset_id for item in structure.asset_occurrences if item.asset_id},
    )


def prepare_docx(path: Path, project_id: str, document: SourceDocument | None = None) -> SourcePackage:
    original = Resource(path.read_bytes())
    result = OoxmlDocxParser().parse(path, document_id=document.id if document else None)
    structure = result.structure
    parsed = Resource((structure.model_dump_json() + "\n").encode("utf-8"))
    revision = DocumentRevision.model_validate(structure.revision.model_dump())
    snapshot = ParseSnapshot(
        id=f"parse-{parsed.digest}", document_revision_id=revision.id, adapter="ooxml",
        artifact_sha256=parsed.digest,
    )
    if document is None:
        document = SourceDocument(id=revision.document_id, project_id=project_id, title=revision.filename)
    return source_package(document, revision, snapshot, original, parsed, lambda item: result.asset_bytes[item.id])


def read_source_xml(path: Path, evidence: Evidence, revision: DocumentRevision) -> str:
    return OoxmlDocxParser().read_source_xml(
        path, parsed_models.SourceLocation.model_validate(evidence.location.model_dump()),
        parsed_models.DocumentRevision.model_validate(revision.model_dump()),
    ).decode("utf-8")


def read_document_content(data: bytes, revision: DocumentRevision) -> DocumentContent:
    parsed = parsed_models.ParsedDocument.model_validate_json(data)
    if (parsed.document.id != revision.document_id
            or parsed.revision.model_dump() != revision.model_dump(exclude={"original_path"})):
        raise ValueError("parse snapshot describes a different document revision")
    targets = {(item.target_type, item.target_id): item for item in source_targets(parsed).values()}
    return DocumentContent(
        elements=tuple(Element.model_validate({
            **item.model_dump(include={"id", "kind", "order", "parent_id", "location", "text", "heading_level"}),
            "table": targets[TargetType.ELEMENT, item.id].table,
        }) for item in sorted(parsed.elements, key=lambda element: element.order)),
        occurrences=tuple(Occurrence.model_validate({
            **item.model_dump(include={"id", "element_id", "paragraph_id", "location", "asset_id", "placement",
                                       "previous_element_id", "next_element_id", "offset"}),
            "table": targets[TargetType.OCCURRENCE, item.id].table,
        }) for item in parsed.asset_occurrences),
        assets={item.id: Asset.model_validate(item.model_dump(include={"id", "sha256", "size_bytes", "media_type"}))
                for item in parsed.assets},
        diagnostics=tuple(Diagnostic.model_validate(item.model_dump()) for item in parsed.diagnostics),
    )
