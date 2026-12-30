# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
import json
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from reqcomp.adapters.parsing.models import ParseFailure, ParsedDocument
from reqcomp.adapters.parsing.ooxml import OoxmlDocxParser

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
FIXTURES = Path(__file__).parent / "fixtures" / "docx"
SAMPLES = sorted(path for path in FIXTURES.rglob("*") if path.suffix.lower() == ".docx" and path.is_file())
PRIVATE_CONFIG = Path(__file__).resolve().parents[1] / "data/private-tests.json"
SPIKE_BASELINE = json.loads(PRIVATE_CONFIG.read_bytes()).get("baselines", {}) if PRIVATE_CONFIG.is_file() else {}


def _docx(path, body, parts=None, relationships=()):
    """Build a small package for edge cases absent from the real samples."""
    parts = parts or {}
    document = (
        f'<w:document xmlns:w="{W}" xmlns:r="{R}" xmlns:w14="{W14}" '
        f'xmlns:m="{M}" xmlns:x="urn:test-extension"><w:body>{body}</w:body></w:document>'
    )
    overrides = (
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    )
    for part in parts:
        kind = Path(part).stem
        if kind in {"styles", "numbering", "header", "footer"}:
            overrides += (
                f'<Override PartName="/{part}" '
                f'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml"/>'
            )
    content_types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        f'{overrides}</Types>'
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr(
            "_rels/.rels", f'<Relationships xmlns="{REL}">'
            f'<Relationship Id="root" Type="{R}/officeDocument" Target="word/document.xml"/>'
            '</Relationships>',
        )
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "word/_rels/document.xml.rels", f'<Relationships xmlns="{REL}">'
            + "".join(
                f'<Relationship Id="{name}" Type="{R}/{kind}" Target="{target}"/>'
                for name, kind, target in relationships
            ) + '</Relationships>',
        )
        for name, contents in parts.items():
            archive.writestr(name, contents)
    return path


def _paragraph(text, native_id=""):
    attribute = f' w14:paraId="{native_id}"' if native_id else ""
    return f'<w:p{attribute}><w:r><w:t>{text}</w:t></w:r></w:p>'


@pytest.mark.parametrize("sample", SAMPLES or [None], ids=lambda path: path.stem if path else "missing")
def test_real_docx_round_trip_and_spike_regression(sample):
    if sample is None:
        pytest.skip("No real DOCX fixtures found")
    original = sample.read_bytes()
    mtime = sample.stat().st_mtime_ns
    result = OoxmlDocxParser().parse(sample)
    structure = result.structure
    checksum = sha256(original).hexdigest()
    assert structure.revision.sha256 == checksum
    assert structure.revision.size_bytes == len(original)
    assert ParsedDocument.model_validate_json(structure.model_dump_json()) == structure

    nodes_by_part = {}
    last_path_by_part = {}
    by_id = {}
    with ZipFile(BytesIO(original)) as archive:
        for order, element in enumerate(structure.elements):
            location = element.location
            assert location.revision_id == structure.revision.id
            assert element.order == order
            assert element.id not in by_id
            assert element.parent_id is None or element.parent_id in by_id
            by_id[element.id] = element
            if location.part not in nodes_by_part:
                nodes_by_part[location.part] = ElementTree.fromstring(archive.read(location.part))
            if location.part in last_path_by_part:
                assert last_path_by_part[location.part] < location.path
            last_path_by_part[location.part] = location.path
            node = nodes_by_part[location.part]
            for position in location.path:
                node = node[position]
            assert node.tag == location.qualified_name
            if element.runs:
                assert "".join(run.text for run in element.runs) == element.text
                assert all(element.text[run.start:run.end] == run.text for run in element.runs)

        for asset in structure.assets:
            data = result.asset_bytes[asset.id]
            assert sha256(data).hexdigest() == asset.sha256
            assert len(data) == asset.size_bytes
            assert asset.source_parts
            assert all(data == archive.read(part) for part in asset.source_parts)

        occurrences = structure.asset_occurrences
        assert len({item.id for item in occurrences}) == len(occurrences)
        for item in occurrences:
            assert item.location == by_id[item.element_id].location
            if item.asset_id is not None:
                assert item.asset_id in result.asset_bytes
            if item.paragraph_id is not None and item.offset is not None:
                assert item.text_before + item.text_after == by_id[item.paragraph_id].text
                assert len(item.text_before) == item.offset
            for neighbor in (item.previous_element_id, item.next_element_id):
                assert neighbor is None or neighbor in by_id

    if checksum in SPIKE_BASELINE:
        paragraph_count, picture_count, asset_count = SPIKE_BASELINE[checksum]
        paragraphs = [element for element in structure.elements if element.kind == "paragraph"]
        assert len(paragraphs) == paragraph_count
        assert len(occurrences) == picture_count
        assert len({item.asset_id for item in occurrences}) == asset_count
        assert all(item.placement == "inline" and item.paragraph_id for item in occurrences)
        tables = [element for element in structure.elements if element.kind == "table"]
        assert len(tables) == 1 and tables[0].details["grid_columns"] == 4
        assert sum(element.kind == "row" for element in structure.elements) == 27
        assert sum(element.kind == "cell" for element in structure.elements) == 35
        assert sum(element.kind == "cell" and element.details["grid_span"] > 1
                   for element in structure.elements) == 31
        assert any(element.kind == "wordart" and element.text for element in structure.elements)

    assert sample.read_bytes() == original
    assert sample.stat().st_mtime_ns == mtime


def test_version_bound_locations_and_stable_ids(tmp_path):
    first = _docx(
        tmp_path / "初稿.docx",
        _paragraph("Original", "1200AABC") + _paragraph("Same content")
        + _paragraph("Duplicate") + _paragraph("Duplicate"),
    )
    second = _docx(
        tmp_path / "新版.docx",
        _paragraph("Inserted") + _paragraph("Edited", "1200AABC") + _paragraph("Same content")
        + _paragraph("Duplicate") + _paragraph("Duplicate"),
    )
    parser = OoxmlDocxParser()
    previous = parser.parse(first)
    current = parser.parse(second, document_id=previous.structure.document.id)
    old, new = previous.structure, current.structure
    assert old.document.id == new.document.id
    assert old.revision.id != new.revision.id
    assert old.revision.sha256 != new.revision.sha256
    assert [element.id for element in old.elements] == [element.id for element in new.elements[1:]]
    assert len({element.id for element in old.elements}) == len(old.elements)
    assert old.elements[0].location.path != new.elements[1].location.path
    assert old.elements[0].location.native_id == "1200AABC"

    original_node = parser.read_source_xml(first, old.elements[0].location, old.revision)
    assert ElementTree.fromstring(original_node).findtext(f".//{{{W}}}t") == "Original"
    with pytest.raises(ParseFailure) as mismatch:
        parser.read_source_xml(second, old.elements[0].location, old.revision)
    assert mismatch.value.diagnostics[0].code == "revision_mismatch"
    with pytest.raises(ParseFailure, match="其他文档修订"):
        parser.read_source_xml(second, old.elements[0].location, new.revision)

    alias = tmp_path / "原件副本.docx"
    alias.write_bytes(first.read_bytes())
    copy = parser.parse(alias)
    assert copy.structure.revision.id == old.revision.id
    assert [element.id for element in copy.structure.elements] == [element.id for element in old.elements]


def test_headings_formatting_multilevel_numbering_and_stories(tmp_path):
    styles = (
        f'<w:styles xmlns:w="{W}">'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
        '<w:pPr><w:outlineLvl w:val="1"/><w:jc w:val="center"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Derived"><w:basedOn w:val="Heading2"/></w:style>'
        '</w:styles>'
    )
    numbering = (
        f'<w:numbering xmlns:w="{W}">'
        '<w:abstractNum w:abstractNumId="1">'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
        '<w:lvlText w:val="%1."/></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="lowerLetter"/>'
        '<w:lvlText w:val="%1.%2)"/></w:lvl></w:abstractNum>'
        '<w:abstractNum w:abstractNumId="2"><w:lvl w:ilvl="0">'
        '<w:numFmt w:val="bullet"/><w:lvlText w:val="●"/></w:lvl></w:abstractNum>'
        '<w:num w:numId="7"><w:abstractNumId w:val="1"/>'
        '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="3"/></w:lvlOverride></w:num>'
        '<w:num w:numId="8"><w:abstractNumId w:val="2"/></w:num>'
        '</w:numbering>'
    )

    def numbered(text, number, level):
        return (
            '<w:p><w:pPr><w:numPr>'
            f'<w:ilvl w:val="{level}"/><w:numId w:val="{number}"/>'
            f'</w:numPr></w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>'
        )

    heading = (
        '<w:p><w:pPr><w:pStyle w:val="Derived"/></w:pPr>'
        '<w:r><w:t>标题</w:t><w:tab/></w:r>'
        '<w:r><w:rPr><w:b w:val="0"/><w:i/><w:color w:val="AA2211"/>'
        '<w:u w:val="single"/></w:rPr><w:t>格式</w:t></w:r></w:p>'
    )
    body = heading + "".join(
        numbered(text, number, level)
        for text, number, level in [
            ("First", 7, 0), ("Child", 7, 1), ("Second", 7, 0), ("Restarted child", 7, 1),
            ("Bullet", 8, 0), ("Cancelled", 0, 0),
        ]
    ) + (
        '<w:sectPr><w:headerReference w:type="default" r:id="head"/>'
        '<w:footerReference w:type="default" r:id="foot"/></w:sectPr>'
    )
    source = _docx(
        tmp_path / "formats.docx", body,
        {
            "word/styles.xml": styles, "word/numbering.xml": numbering,
            "word/header.xml": f'<w:hdr xmlns:w="{W}">{_paragraph("Header")}</w:hdr>',
            "word/footer.xml": f'<w:ftr xmlns:w="{W}">{_paragraph("Footer")}</w:ftr>',
        },
        [("styles", "styles", "styles.xml"), ("num", "numbering", "numbering.xml"),
         ("head", "header", "header.xml"), ("foot", "footer", "footer.xml")],
    )
    structure = OoxmlDocxParser().parse(source).structure
    title = structure.elements[0]
    assert title.kind == "heading" and title.heading_level == 2
    assert title.text == "标题\t格式" and title.formatting["alignment"] == "center"
    assert title.runs[0].formatting["bold"] is True
    assert title.runs[0].formatting["size_pt"] == 14
    assert title.runs[1].formatting["bold"] is False
    assert title.runs[1].formatting["italic"] is True
    assert title.runs[1].formatting["underline"] == "single"
    assert title.runs[1].formatting["color"] == "AA2211"
    assert [element.numbering.label for element in structure.elements if element.numbering] == [
        "3.", "3.a)", "4.", "4.a)", "●",
    ]
    cancelled = next(element for element in structure.elements if element.text == "Cancelled")
    assert cancelled.numbering is None
    for kind, part, text in [
        ("header", "word/header.xml", "Header"), ("footer", "word/footer.xml", "Footer")
    ]:
        story = next(element for element in structure.elements if element.kind == kind)
        assert story.location.part == part
        assert any(element.text == text and element.parent_id == story.id for element in structure.elements)


def test_unknown_ooxml_and_formula_have_locatable_diagnostics(tmp_path):
    body = '<x:widget>' + _paragraph("Visible inside extension") + '</x:widget>'
    body += '<w:p><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></w:p>'
    source = _docx(tmp_path / "extensions.docx", body)
    parser = OoxmlDocxParser()
    structure = parser.parse(source).structure
    widget = next(element for element in structure.elements if element.kind == "unknown")
    formula = next(element for element in structure.elements if element.kind == "formula")
    assert widget.location.qualified_name == "{urn:test-extension}widget"
    assert formula.text == "x"
    assert any(element.text == "Visible inside extension" and element.parent_id == widget.id
               for element in structure.elements)
    for element in (widget, formula):
        assert any(diagnostic.location == element.location for diagnostic in structure.diagnostics)
        recovered = parser.read_source_xml(source, element.location, structure.revision)
        assert ElementTree.fromstring(recovered).tag == element.location.qualified_name


def test_corrupt_package_reports_checksum(tmp_path):
    source = tmp_path / "broken.docx"
    source.write_bytes(b"Not a ZIP archive")
    with pytest.raises(ParseFailure) as error:
        OoxmlDocxParser().parse(source)
    assert error.value.source_sha256 == sha256(source.read_bytes()).hexdigest()
    assert error.value.diagnostics[0].severity == "error"
    assert error.value.diagnostics[0].code == "invalid_docx"


def test_vertical_merge_image_context_and_export(tmp_path):
    from base64 import b64decode

    from reqcomp.adapters.parsing.export import export_result

    image = b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2sAAAAASUVORK5CYII="
    )

    def row(merge, text):
        return (
            '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/>'
            f'<w:vMerge {merge}/></w:tcPr>{_paragraph(text)}</w:tc></w:tr>'
        )

    table = (
        '<w:tbl><w:tblGrid><w:gridCol w:w="500"/><w:gridCol w:w="500"/></w:tblGrid>'
        + row('w:val="restart"', "Merged") + row("", "") + '</w:tbl>'
    )
    drawing = (
        '<w:p><w:r><w:t xml:space="preserve">Before </w:t><w:drawing>'
        '<wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<wp:docPr id="4" name="Diagram"/><wp:extent cx="10" cy="10"/>'
        '<a:graphic><a:graphicData><pic:pic><pic:blipFill><a:blip r:embed="img"/>'
        '</pic:blipFill></pic:pic></a:graphicData></a:graphic></wp:anchor>'
        '</w:drawing><w:t>After</w:t></w:r></w:p>'
    )
    source = _docx(
        tmp_path / "vertical-and-image.docx", table + drawing + _paragraph("Next"),
        {"word/media/pixel.png": image}, [("img", "image", "media/pixel.png")],
    )
    result = OoxmlDocxParser().parse(source)
    parsed = result.structure
    origin, continuation = [element for element in parsed.elements if element.kind == "cell"]
    assert origin.details["grid_span"] == continuation.details["grid_span"] == 2
    assert continuation.details["v_merge_origin_id"] == origin.id
    occurrence, = parsed.asset_occurrences
    assert occurrence.placement == "floating"
    assert occurrence.text_before == "Before " and occurrence.text_after == "After"
    assert occurrence.offset == 7
    by_id = {element.id: element for element in parsed.elements}
    assert by_id[occurrence.previous_element_id].kind == "table"
    assert by_id[occurrence.next_element_id].text == "Next"
    assert occurrence.asset_id == parsed.assets[0].id
    assert any(diagnostic.location == occurrence.location or (
        diagnostic.location is not None and diagnostic.location.ooxml_type == "anchor"
    ) for diagnostic in parsed.diagnostics)

    destination = tmp_path / "解析产物"
    assert export_result(result, destination) == destination
    assert ParsedDocument.model_validate_json(
        (destination / "document.json").read_text(encoding="utf-8")
    ) == parsed
    assert (destination / parsed.assets[0].path).read_bytes() == image
    assert parsed.assets[0].path in (destination / "preview.html").read_text(encoding="utf-8")
    assert json.loads((destination / "diagnostics.json").read_text(encoding="utf-8"))["status"] == "ok"
    before = (destination / "document.json").read_bytes()
    with pytest.raises((OSError, ValueError)):
        export_result(result, destination)
    assert (destination / "document.json").read_bytes() == before
