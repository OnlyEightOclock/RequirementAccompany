# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Production DOCX parser backed by the original OOXML package."""

from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from . import _capture
from ._ooxml import capture_ooxml
from .models import (
    Asset,
    AssetOccurrence,
    AssetReference,
    Document,
    DocumentElement,
    DocumentRevision,
    ParseDiagnostic,
    ParseFailure,
    ParsedDocument,
    ParseResult,
    SourceLocation,
    TextRun,
)

_CAPTURE_ERRORS = (
    BadZipFile, ElementTree.ParseError, EOFError, OSError, ValueError, RuntimeError,
    KeyError, ZlibError,
)


def _id(prefix: str, *parts: Any) -> str:
    key = json.dumps(["reqcomp.docx", prefix, *parts], ensure_ascii=True, separators=(",", ":"))
    return f"{prefix}-{uuid5(NAMESPACE_URL, key)}"


def _failure(
    code: str,
    message: str,
    checksum: str | None = None,
    location: SourceLocation | None = None,
) -> ParseFailure:
    diagnostic = ParseDiagnostic(
        code=code, severity="error", message=message, location=location,
        part=location.part if location else None,
    )
    return ParseFailure([diagnostic], source_sha256=checksum)


def _snapshot(source: Path) -> bytes:
    try:
        return source.read_bytes()
    except OSError as error:
        raise _failure("source_unreadable", f"无法读取 DOCX {source.name}（{error}）") from error


def _native_key(element: _capture.Element) -> tuple[str, str, str] | None:
    location = element.locator
    if location is None or not location.native_id:
        return None
    return (
        location.part,
        element.details.get("native_id_type", location.ooxml_type),
        location.native_id,
    )


def _element_ids(elements: list[_capture.Element], document_id: str) -> dict[str, str]:
    native_counts = Counter(key for element in elements if (key := _native_key(element)))
    repetitions: Counter[tuple[str, str, str, str]] = Counter()
    ids = {}
    for element in elements:
        location = element.locator
        if location is None:
            raise ValueError(f"OOXML 元素没有来源定位：{element.ref}")
        if element.ref in ids:
            raise ValueError(f"OOXML 元素定位重复：{element.ref}")
        native = _native_key(element)
        if native and native_counts[native] == 1:
            ids[element.ref] = _id("element", document_id, "native", *native)
        else:
            identity = (
                location.part, element.kind, location.ooxml_type,
                element.asset_id or element.text or element.signature or "",
            )
            repetitions[identity] += 1
            ids[element.ref] = _id(
                "element", document_id, "content", *identity, repetitions[identity]
            )
    return ids


def _location(location: _capture.Locator, revision_id: str) -> SourceLocation:
    return SourceLocation(
        revision_id=revision_id,
        part=location.part,
        path=location.path,
        ooxml_type=location.ooxml_type,
        qualified_name=location.qualified_name,
        native_id=location.native_id,
    )


def _reference(record: dict[str, Any]) -> AssetReference:
    return AssetReference(
        role=record["role"],
        relationship_id=record["relationship_id"],
        part=record.get("part"),
        asset_id=record.get("asset_id"),
        external_target=record.get("target") if record.get("external") else None,
    )


def _project(
    captured: _capture.Result, document: Document, revision: DocumentRevision
) -> ParseResult:
    ids = _element_ids(captured.elements, document.id)
    elements = []
    occurrences = []
    parts_by_asset: dict[str, set[str]] = defaultdict(set)
    locations_by_coordinate: dict[tuple[str, tuple[int, ...]], SourceLocation] = {}
    for order, raw in enumerate(captured.elements):
        element_id = ids[raw.ref]
        location = _location(raw.locator, revision.id)
        locations_by_coordinate[location.part, location.path] = location
        details = raw.details.copy()
        runs = [
            TextRun(
                location=SourceLocation(
                    revision_id=revision.id, part=location.part, path=run["path"],
                    ooxml_type=run["ooxml_type"], qualified_name=run.get("qualified_name"),
                ),
                text=run["text"], start=run["start"], end=run["end"],
                formatting=run["formatting"],
            )
            for run in details.pop("runs", [])
        ]
        formatting = details.pop("formatting", {})
        numbering = details.pop("numbering", None)
        if raw.kind in {"image", "attachment"}:
            source_metadata = details.pop("image_sources", []) or details.pop("resource_sources", [])
            references = [_reference(record) for record in source_metadata]
            relationship_id = details.pop("relationship_id", None)
            if relationship_id is None and references:
                relationship_id = references[0].relationship_id
            for record in references:
                if record.asset_id is not None and record.part is not None:
                    parts_by_asset[record.asset_id].add(record.part)
            occurrences.append(
                AssetOccurrence(
                    id=_id("occurrence", element_id),
                    element_id=element_id,
                    location=location,
                    asset_id=raw.asset_id,
                    placement=details.pop("placement", None),
                    relationship_id=relationship_id,
                    paragraph_id=ids.get(details.pop("paragraph_ref", None)),
                    previous_element_id=ids.get(details.pop("previous_ref", None)),
                    next_element_id=ids.get(details.pop("next_ref", None)),
                    text_before=details.pop("prefix", None),
                    text_after=details.pop("suffix", None),
                    offset=details.pop("paragraph_run_text_offset", None),
                    references=references,
                )
            )
        else:
            for name in ("h_merge_origin_ref", "v_merge_origin_ref"):
                if name in details:
                    details[name.removesuffix("_ref") + "_id"] = ids[details.pop(name)]
        elements.append(
            DocumentElement(
                id=element_id,
                kind=raw.kind,
                order=order,
                parent_id=ids[raw.parent_ref] if raw.parent_ref is not None else None,
                location=location,
                text=raw.text,
                heading_level=raw.level if raw.kind == "heading" else None,
                formatting=formatting,
                runs=runs,
                numbering=numbering,
                details=details,
            )
        )

    assets = []
    asset_bytes = {}
    for raw in captured.assets:
        asset_id = raw.id
        checksum = asset_id.split(":", 1)[1]
        suffix = raw.extension.lower().lstrip(".")
        if not re.fullmatch(r"[a-z0-9]{1,12}", suffix):
            suffix = "bin"
        parts = parts_by_asset[asset_id]
        if raw.part:
            parts.add(raw.part)
        assets.append(
            Asset(
                id=asset_id, sha256=checksum, size_bytes=len(raw.data), media_type=raw.media_type,
                path=f"assets/{checksum}.{suffix}", source_parts=tuple(sorted(parts)),
            )
        )
        asset_bytes[asset_id] = raw.data

    diagnostics = []
    for raw in captured.diagnostics:
        location = locations_by_coordinate.get((raw.part, raw.path))
        if location is None and raw.part is not None and raw.path is not None and raw.ooxml_type:
            location = SourceLocation(
                revision_id=revision.id, part=raw.part, path=raw.path, ooxml_type=raw.ooxml_type
            )
        diagnostics.append(
            ParseDiagnostic(
                code=raw.code, severity=raw.severity, message=raw.message,
                part=raw.part, location=location,
            )
        )
    return ParseResult(
        structure=ParsedDocument(
            document=document, revision=revision, elements=elements, assets=assets,
            asset_occurrences=occurrences, diagnostics=diagnostics,
        ),
        asset_bytes=asset_bytes,
    )


class OoxmlDocxParser:
    """Read a DOCX snapshot and project it into the public document contract."""

    def parse(self, source: Path, *, document_id: str | None = None) -> ParseResult:
        source = Path(source)
        original = _snapshot(source)
        checksum = sha256(original).hexdigest()
        if document_id is not None and not document_id.strip():
            raise _failure("invalid_document_id", "文档 ID 必须包含非空字符。", checksum)
        document = Document(id=document_id if document_id is not None else _id("document", checksum))
        revision = DocumentRevision(
            id=_id("revision", document.id, checksum), document_id=document.id,
            filename=source.name, sha256=checksum, size_bytes=len(original),
        )
        try:
            captured = capture_ooxml(BytesIO(original))
        except _CAPTURE_ERRORS as error:
            raise _failure(
                "invalid_docx", f"无法解析 DOCX {source.name}（{type(error).__name__}：{error}）", checksum
            ) from error
        try:
            return _project(captured, document, revision)
        except (ValueError, KeyError) as error:
            raise _failure(
                "invalid_projection",
                f"DOCX {source.name} 已读取，生成结构时出现错误（{error}）",
                checksum,
            ) from error

    def read_source_xml(
        self, source: Path, location: SourceLocation, revision: DocumentRevision
    ) -> bytes:
        """Verify the revision and return the located node serialized as XML."""
        if location.revision_id != revision.id:
            raise _failure(
                "revision_mismatch", "原文定位属于其他文档修订。", location=location
            )
        original = _snapshot(Path(source))
        checksum = sha256(original).hexdigest()
        if checksum != revision.sha256:
            raise _failure(
                "revision_mismatch", "原件 SHA-256 与该文档修订不一致。", checksum, location
            )
        try:
            with ZipFile(BytesIO(original)) as package:
                node = ElementTree.fromstring(package.read(location.part))
            for offset in location.path:
                if offset < 0:
                    raise IndexError(offset)
                node = node[offset]
            if location.qualified_name is not None:
                matching_type = node.tag == location.qualified_name
            else:
                matching_type = node.tag.rsplit("}", 1)[-1] == location.ooxml_type
            if not matching_type:
                raise ValueError(f"定位命中 {node.tag}，预期 {location.ooxml_type}")
        except (*_CAPTURE_ERRORS, IndexError) as error:
            raise _failure(
                "location_unresolvable",
                f"无法在修订原件中回查 {location.part} 的元素路径 {location.path}（{error}）",
                checksum, location,
            ) from error
        return ElementTree.tostring(node, encoding="utf-8")
