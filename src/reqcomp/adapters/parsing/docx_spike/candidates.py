# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Native captures and projections for the two library-based candidates."""

from __future__ import annotations

import base64
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

from .model import Asset, Element, Locator, NativeWriter, Result


_DOCLING_KINDS = {
    "text": "paragraph",
    "paragraph": "paragraph",
    "section_header": "heading",
    "title": "heading",
    "page_header": "header",
    "page_footer": "footer",
    "list_item": "list_item",
    "picture": "image",
    "table": "table",
    "formula": "formula",
}


def parse_docling(source: Path, *, save_native: NativeWriter | None = None) -> Result:
    from docling.datamodel.base_models import InputFormat
    from docling.document_converter import DocumentConverter

    converter = DocumentConverter(allowed_formats=[InputFormat.DOCX])
    conversion = converter.convert(source, raises_on_error=False)
    native = {
        "status": conversion.status.value,
        "errors": [error.model_dump(mode="json") for error in conversion.errors],
        "document": conversion.document.export_to_dict(),
    }
    if save_native is not None:
        save_native(native, {})
    return _project_docling(native)


def _project_docling(native: dict[str, Any]) -> Result:
    document = native["document"]
    elements: list[Element] = []
    assets: dict[str, Asset] = {}
    notices = [
        "Docling references identify converted nodes, without an OOXML part or anchor path.",
        "Docling pictures can be re-encoded. Their native parent and order do not establish a Word paragraph anchor.",
    ]
    if native["status"] != "success":
        notices.append(f"Docling conversion status: {native['status']}")
    for error in native["errors"]:
        notices.append(f"Docling conversion error: {error['error_message']}")

    nodes = {
        item["self_ref"]: item
        for value in document.values()
        if isinstance(value, list)
        for item in value
        if isinstance(item, dict) and "self_ref" in item
    }
    groups = {group["self_ref"] for group in document["groups"]}
    visited: set[str] = set()

    def visit_children(node: dict[str, Any], parent_ref: str | None) -> None:
        children = [child["$ref"] for child in node["children"]]
        for index, ref in enumerate(children):
            previous_ref = children[index - 1] if index > 0 else None
            next_ref = children[index + 1] if index + 1 < len(children) else None
            visit(ref, parent_ref, previous_ref, next_ref)

    def visit(
        ref: str,
        parent_ref: str | None,
        previous_ref: str | None = None,
        next_ref: str | None = None,
    ) -> None:
        if ref in visited:
            return
        node = nodes.get(ref)
        if node is None:
            notices.append(f"Docling node reference could not be resolved: {ref}")
            return
        visited.add(ref)
        label = node["label"]
        kind = _DOCLING_KINDS.get(label, "group" if ref in groups else "unknown")
        details = {"native_label": label, "content_layer": node["content_layer"]}
        if node.get("parent"):
            details["native_parent_ref"] = node["parent"]["$ref"]
        if node.get("prov"):
            details["page_provenance_advisory"] = node["prov"]
        if kind == "list_item":
            details["list_kind"] = "number" if node.get("enumerated") else "bullet"
            details["marker"] = node.get("marker")
        asset_id = None
        if kind == "image":
            details.update(previous_ref=previous_ref, next_ref=next_ref)
            asset = _docling_picture(node.get("image"))
            if asset is None:
                notices.append(f"Docling picture has no decodable embedded bytes: {ref}")
            else:
                assets[asset.id] = asset
                asset_id = asset.id
        if kind == "table":
            details["num_rows"] = node["data"]["num_rows"]
            details["num_cols"] = node["data"]["num_cols"]
        elements.append(
            Element(ref, kind, parent_ref, node.get("text"), node.get("level"), asset_id=asset_id, details=details)
        )
        if kind == "table":
            project_table(ref, node["data"])
        visit_children(node, ref)

    def project_table(table_ref: str, data: dict[str, Any]) -> None:
        # Traverse rich cells at their first grid row, then follow each cell's native child order.
        cells_by_row: dict[int, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        for index, cell in enumerate(data["table_cells"]):
            cells_by_row[cell["start_row_offset_idx"]].append((index, cell))
        for row in range(data["num_rows"]):
            row_ref = f"{table_ref}/row/{row}"
            elements.append(Element(row_ref, "row", table_ref, details={"row_index": row}))
            for index, cell in cells_by_row[row]:
                cell_ref = f"{table_ref}/data/table_cells/{index}"
                content_ref = cell.get("ref", {}).get("$ref")
                elements.append(
                    Element(
                        cell_ref,
                        "cell",
                        row_ref,
                        cell["text"],
                        details={
                            "row_index": row,
                            "col_index": cell["start_col_offset_idx"],
                            "grid_span": cell["col_span"],
                            "row_span": cell["row_span"],
                            "native_content_ref": content_ref,
                        },
                    )
                )
                if content_ref is not None:
                    visit(content_ref, cell_ref)

    for root in (document["body"], document["furniture"]):
        visit_children(root, None)
    if unvisited := nodes.keys() - visited:
        notices.append(f"Docling exported {len(unvisited)} nodes outside the traversed body and furniture trees.")

    return Result(native=native, elements=elements, assets=list(assets.values()), notices=notices)


def _docling_picture(image: dict[str, Any] | None) -> Asset | None:
    if image is None:
        return None
    header, separator, payload = image["uri"].partition(",")
    if not separator or not header.startswith("data:") or not header.endswith(";base64"):
        return None
    try:
        data = base64.b64decode(payload, validate=True)
    except ValueError:
        return None
    media_type = image["mimetype"]
    extension = {"image/jpeg": "jpg", "image/svg+xml": "svg"}.get(media_type, media_type.split("/")[-1])
    return Asset(data=data, extension=extension, media_type=media_type)


def parse_python_docx(source: Path, *, save_native: NativeWriter | None = None) -> Result:
    from docx import Document

    capture = _PythonDocxCapture()
    native = capture.document(Document(source))
    if save_native is not None:
        save_native(native, capture.native_files)
    return Result(
        native=native,
        elements=_project_python_docx(native),
        assets=list(capture.assets.values()),
        notices=capture.notices,
        native_files=capture.native_files,
    )


def _position(node: Any, part: str) -> dict[str, Any]:
    path = []
    current = node
    while (parent := current.getparent()) is not None:
        siblings = [sibling for sibling in parent if isinstance(sibling.tag, str)]
        path.append(siblings.index(current))
        current = parent
    return {"part": part, "path": list(reversed(path)), "ooxml_type": node.tag.rsplit("}", 1)[-1]}


def _position_ref(position: dict[str, Any]) -> str:
    path = "/".join(map(str, position["path"]))
    return f"{position['part']}#/{path}"


class _PythonDocxCapture:
    """Record the public structural iteration and identify the XML behind its objects."""

    def __init__(self) -> None:
        self.assets: dict[str, Asset] = {}
        self.native_files: dict[str, bytes] = {}
        self.notices = [
            "python-docx has no native JSON export. This capture records its document, section, table, paragraph, "
            "run and drawing APIs. XML from those objects supplies paths, direct numbering properties, "
            "merge-origin flags and image anchor metadata.",
            "Row.cells repeats horizontally spanned cells and points vertical continuation slots to the origin. "
            "The projection emits each exposed origin cell once.",
            "Public iteration omits unsupported wrapper content, including block-level revisions, content controls, "
            "legacy drawings, text boxes and equations. Auto-number markers and inherited numbering are unresolved.",
        ]

    def document(self, document: Any) -> dict[str, Any]:
        part = str(document.part.partname).lstrip("/")
        body = self.blocks(document, part)
        parts = {}
        previous_parts: dict[str, str] = {}
        sections = []
        for section_index, section in enumerate(document.sections):
            stories = {}
            for kind in ("header", "footer"):
                for prefix in ("", "first_page_", "even_page_"):
                    variant = prefix + kind
                    story = getattr(section, variant)
                    linked = story.is_linked_to_previous
                    if linked:
                        # Accessing .part on an undefined linked story can create a blank part.
                        story_part = previous_parts.get(variant)
                    else:
                        story_part = str(story.part.partname).lstrip("/")
                        previous_parts[variant] = story_part
                        if story_part not in parts:
                            parts[story_part] = {
                                "api_type": kind,
                                "position": _position(story._element, story_part),
                                "section_index": section_index,
                                "variant": variant,
                                "blocks": self.blocks(story, story_part),
                            }
                    stories[variant] = {"is_linked_to_previous": linked, "part": story_part}
            sections.append(
                {
                    "different_first_page_header_footer": section.different_first_page_header_footer,
                    "stories": stories,
                }
            )
        return {
            "format": "python-docx API observations",
            "body": body,
            "sections": sections,
            "odd_and_even_pages_header_footer": document.settings.odd_and_even_pages_header_footer,
            "header_footer_parts": list(parts.values()),
            "document_inline_shapes": [
                {
                    "position": _position(shape._inline, part),
                    "type": shape.type.name,
                    "width_emu": shape.width,
                    "height_emu": shape.height,
                }
                for shape in document.inline_shapes
            ],
            "notices": self.notices,
        }

    def blocks(self, container: Any, part: str) -> list[dict[str, Any]]:
        from docx.text.paragraph import Paragraph

        return [
            self.paragraph(block, part) if isinstance(block, Paragraph) else self.table(block, part)
            for block in container.iter_inner_content()
        ]

    def table(self, table: Any, part: str) -> dict[str, Any]:
        rows = []
        for row in table.rows:
            grid_cells = []
            cells: dict[str, dict[str, Any]] = {}
            for offset, cell in enumerate(row.cells, row.grid_cols_before):
                position = _position(cell._tc, part)
                ref = _position_ref(position)
                grid_cells.append(ref)
                if cell._tc.getparent() is row._tr and ref not in cells:
                    cells[ref] = {
                        "position": position,
                        "col_index": offset,
                        "text": cell.text,
                        "grid_span": cell.grid_span,
                        "v_merge": cell._tc.vMerge,
                        "blocks": self.blocks(cell, part),
                    }
            rows.append(
                {
                    "position": _position(row._tr, part),
                    "grid_cols_before": row.grid_cols_before,
                    "grid_cols_after": row.grid_cols_after,
                    "grid_cell_refs": grid_cells,
                    "origin_cells": list(cells.values()),
                }
            )
        return {
            "api_type": "Table",
            "position": _position(table._tbl, part),
            "num_cols": len(table.columns),
            "rows": rows,
        }

    def paragraph(self, paragraph: Any, part: str) -> dict[str, Any]:
        from docx.drawing import Drawing
        from docx.text.hyperlink import Hyperlink

        contents = []
        text_offset = 0
        for item in paragraph.iter_inner_content():
            hyperlink = isinstance(item, Hyperlink)
            runs = []
            for run in (item.runs if hyperlink else [item]):
                segments = []
                for segment in run.iter_inner_content():
                    if isinstance(segment, str):
                        segments.append({"api_type": "text", "text": segment})
                        text_offset += len(segment)
                    elif isinstance(segment, Drawing):
                        segments.append(self.drawing(segment, part, text_offset))
                    else:
                        segments.append({"api_type": type(segment).__name__})
                runs.append({"position": _position(run._r, part), "text": run.text, "segments": segments})
            if hyperlink:
                contents.append({"api_type": "Hyperlink", "text": item.text, "runs": runs})
            else:
                contents.append({"api_type": "Run", "runs": runs})

        props = paragraph._p.pPr
        numbering = props.numPr if props is not None else None
        return {
            "api_type": "Paragraph",
            "position": _position(paragraph._p, part),
            "text": paragraph.text,
            "style_id": paragraph.style.style_id,
            "style_name": paragraph.style.name,
            "numbering_id": numbering.numId.val if numbering is not None and numbering.numId is not None else None,
            "numbering_level": numbering.ilvl.val if numbering is not None and numbering.ilvl is not None else None,
            "contents": contents,
        }

    def drawing(self, drawing: Any, part: str, text_offset: int) -> dict[str, Any]:
        xml = drawing._drawing
        anchors = xml.xpath("./wp:inline | ./wp:anchor")
        anchor = anchors[0] if anchors else xml
        position = _position(anchor, part)
        item = {
            "api_type": "Drawing",
            "position": position,
            "has_picture": drawing.has_picture,
            "placement": {"inline": "inline", "anchor": "floating"}.get(position["ooxml_type"]),
            "paragraph_run_text_offset": text_offset,
        }
        if not item["has_picture"]:
            self.notices.append(f"Drawing without an exposed picture at {_position_ref(position)}.")
            return item
        relationships = anchor.xpath("./a:graphic/a:graphicData/pic:pic/pic:blipFill/a:blip/@r:embed")
        if not relationships or (image_part := drawing.part.related_parts.get(relationships[0])) is None:
            self.notices.append(f"Picture with no internal image target at {_position_ref(position)}.")
            return item
        name = str(image_part.partname).lstrip("/")
        extension = PurePosixPath(name).suffix.lstrip(".").lower() or "bin"
        asset = Asset(data=image_part.blob, extension=extension, part=name, media_type=image_part.content_type)
        filename = f"images/{asset.id.removeprefix('sha256:')}.{extension}"
        self.assets.setdefault(asset.id, asset)
        self.native_files[filename] = asset.data
        item.update(relationship_id=relationships[0], media_part=name, asset_id=asset.id, native_file=filename)
        return item


def _project_python_docx(native: dict[str, Any]) -> list[Element]:
    elements: list[Element] = []

    def append(item, kind, parent_ref=None, text=None, level=None, asset_id=None, **details) -> str:
        position = item["position"]
        ref = _position_ref(position)
        locus = Locator(position["part"], tuple(position["path"]), position["ooxml_type"])
        elements.append(Element(ref, kind, parent_ref, text, level, locus, asset_id, details))
        return ref

    def blocks(items: list[dict[str, Any]], parent_ref: str | None = None) -> None:
        refs = [_position_ref(item["position"]) for item in items]
        for index, item in enumerate(items):
            if item["api_type"] == "Table":
                table(item, parent_ref)
            else:
                previous_ref = refs[index - 1] if index > 0 else None
                next_ref = refs[index + 1] if index + 1 < len(refs) else None
                paragraph(item, parent_ref, previous_ref, next_ref)

    def table(item: dict[str, Any], parent_ref: str | None) -> None:
        ref = append(item, "table", parent_ref, num_rows=len(item["rows"]), num_cols=item["num_cols"])
        for row_index, row in enumerate(item["rows"]):
            row_ref = append(row, "row", ref, row_index=row_index, layout_cell_refs=row["grid_cell_refs"])
            for cell in row["origin_cells"]:
                cell_ref = append(
                    cell, "cell", row_ref, text=cell["text"], row_index=row_index,
                    col_index=cell["col_index"], grid_span=cell["grid_span"], v_merge=cell["v_merge"],
                )
                blocks(cell["blocks"], cell_ref)

    def paragraph(item: dict[str, Any], parent_ref: str | None, previous_ref: str | None, next_ref: str | None) -> None:
        kind, level, details = _paragraph_kind(item)
        ref = append(item, kind, parent_ref, text=item["text"], level=level, **details)
        segments = [segment for content in item["contents"] for run in content["runs"] for segment in run["segments"]]
        run_text = "".join(segment["text"] for segment in segments if segment["api_type"] == "text")
        for segment in segments:
            if segment["api_type"] != "Drawing":
                continue
            offset = segment["paragraph_run_text_offset"]
            append(
                segment, "image" if segment["has_picture"] else "unknown", ref,
                asset_id=segment.get("asset_id"), paragraph_ref=ref,
                previous_ref=previous_ref, next_ref=next_ref, placement=segment["placement"],
                paragraph_run_text_offset=offset, prefix=run_text[:offset], suffix=run_text[offset:],
                media_part=segment.get("media_part"),
            )

    blocks(native["body"])
    for part in native["header_footer_parts"]:
        ref = append(part, part["api_type"], section_index=part["section_index"], variant=part["variant"])
        blocks(part["blocks"], ref)
    return elements


def _paragraph_kind(item: dict[str, Any]) -> tuple[str, int | None, dict[str, Any]]:
    style = item["style_id"]
    details: dict[str, Any] = {"style_id": style, "style_name": item["style_name"]}
    if match := re.fullmatch(r"Heading([1-9])", style):
        return "heading", int(match[1]), details
    if style == "Title":
        return "heading", None, details
    if item["numbering_id"] == 0:
        return "paragraph", None, details
    if item["numbering_id"] is not None or re.fullmatch(r"List(Bullet|Number)[2-5]?", style):
        details["numbering_id"] = item["numbering_id"]
        details["list_kind"] = "unresolved"
        if item["numbering_id"] is None:
            details["list_kind"] = "bullet" if style.startswith("ListBullet") else "number"
        return "list_item", item["numbering_level"], details
    return "paragraph", None, details
