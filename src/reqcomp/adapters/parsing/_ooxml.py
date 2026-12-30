# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Read DOCX stories with locations into the original OOXML package."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import posixpath
from typing import BinaryIO
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as XML
from zipfile import BadZipFile, ZipFile, ZipInfo

from ._capture import Asset, Element, Locator, NativeWriter, RawDiagnostic, Result
from ._word_text import WordStyles


NAMESPACES = {
    'w': ('http://schemas.openxmlformats.org/wordprocessingml/2006/main', 'http://purl.oclc.org/ooxml/wordprocessingml/main'),
    'w14': ('http://schemas.microsoft.com/office/word/2010/wordml',),
    'r': ('http://schemas.openxmlformats.org/officeDocument/2006/relationships', 'http://purl.oclc.org/ooxml/officeDocument/relationships'),
    'wp': ('http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing', 'http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing'),
    'a': ('http://schemas.openxmlformats.org/drawingml/2006/main', 'http://purl.oclc.org/ooxml/drawingml/main'),
    'm': ('http://schemas.openxmlformats.org/officeDocument/2006/math', 'http://purl.oclc.org/ooxml/officeDocument/math'),
    'mc': ('http://schemas.openxmlformats.org/markup-compatibility/2006',),
    'v': ('urn:schemas-microsoft-com:vml',),
    'o': ('urn:schemas-microsoft-com:office:office',),
    'asvg': ('http://schemas.microsoft.com/office/drawing/2016/SVG/main',),
}
FAMILIES = {uri: prefix for prefix, uris in NAMESPACES.items() for uri in uris}
NodePath = tuple[int, ...]
VOLATILE_IDS = {f'{{{uri}}}{name}' for uri in NAMESPACES['w14'] for name in ('paraId', 'textId')}
REVISION_PREFIXES = tuple(f'{{{uri}}}rsid' for uri in NAMESPACES['w'])
STORY_ELEMENTS = {'header': 'w:hdr', 'footer': 'w:ftr'}
SUPPLEMENTAL_STORIES = {'footnotes', 'endnotes', 'comments', 'commentsExtended', 'glossaryDocument', 'aFChunk'}
ATTACHMENT_NODES = {
    'w:altChunk': {'aFChunk'}, 'o:OLEObject': {'oleObject', 'package', 'embeddedPackage'},
    'a:audioFile': {'audio', 'media'}, 'a:videoFile': {'video', 'media'}, 'a:quickTimeFile': {'video', 'media'},
}
OFFICE_RELATIONS = tuple(f'{uri}/' for uri in NAMESPACES['r'])
MICROSOFT_RELATIONS = (
    'http://schemas.microsoft.com/office/2006/relationships/',
    'http://schemas.microsoft.com/office/2007/relationships/',
    'http://schemas.microsoft.com/office/2011/relationships/',
)


def _name(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


def _kind(node: XML.Element) -> str:
    namespace, _, local = node.tag.removeprefix('{').rpartition('}')
    prefix = FAMILIES.get(namespace)
    return f'{prefix}:{local}' if prefix else node.tag


def _attr(node: XML.Element | None, name: str, family: str = 'w') -> str | None:
    if node is not None:
        for uri in NAMESPACES[family]:
            value = node.get(f'{{{uri}}}{name}')
            if value is not None:
                return value
    return None


def _children(node: XML.Element, path: NodePath):
    for index, child in enumerate(node):
        yield child, (*path, index)


def _child(node: XML.Element | None, kind: str) -> XML.Element | None:
    return next((child for child in node if _kind(child) == kind), None) if node is not None else None


def _value(node: XML.Element | None, kind: str) -> str | None:
    return _attr(_child(node, kind), 'val')


def _integer(value: str | None, default: int | None = None) -> int | None:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _enabled(node: XML.Element | None) -> bool:
    return node is not None and _attr(node, 'val') not in {'0', 'false', 'off'}


def _safe_name(name: str) -> bool:
    return (
        bool(name)
        and not name.startswith('/')
        and '\\' not in name
        and ':' not in name
        and all(piece not in {'', '.', '..'} for piece in name.split('/'))
    )


def _target(source: str, target: str, members: set[str]) -> str | None:
    try:
        parsed = urlsplit(target)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or not parsed.path:
        return None
    for target_path in (unquote(parsed.path), parsed.path):
        if target_path.startswith('/'):
            name = posixpath.normpath(target_path.removeprefix('/'))
        else:
            name = posixpath.normpath(posixpath.join(posixpath.dirname(source), target_path))
        if _safe_name(name) and name in members:
            return name
    return None


def _relationship_source(part: str) -> str | None:
    if part == '_rels/.rels':
        return ''
    path = PurePosixPath(part)
    if path.parent.name == '_rels' and path.suffix == '.rels':
        return (path.parent.parent / path.stem).as_posix()
    return None


def _relationship_type(link: dict) -> str | None:
    for prefix in (*OFFICE_RELATIONS, *MICROSOFT_RELATIONS):
        if link['type'].startswith(prefix):
            return link['type'][len(prefix):]
    return None


def _drawing_id(node: XML.Element) -> tuple[str | None, str | None]:
    properties = _child(node, 'wp:docPr')
    if properties is not None:
        return properties.get('id'), 'drawing'
    if _kind(node).startswith('v:'):
        return node.get('id'), 'vml_shape'
    return None, None


@dataclass
class _Package:
    archive: ZipFile
    include_native: bool
    entries: dict[str, ZipInfo] = field(default_factory=dict)
    native: dict = field(default_factory=dict)
    native_files: dict[str, bytes] = field(default_factory=dict)
    roots: dict[str, XML.Element] = field(default_factory=dict)
    relations: dict[str, dict[str, dict]] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)
    diagnostics: list[RawDiagnostic] = field(default_factory=list)
    content_types: dict[str, str] = field(default_factory=dict)

    def notice(self, code, message, part=None, path=None, node=None, *, severity='warning') -> None:
        self.diagnostics.append(RawDiagnostic(
            code=code, message=message, severity=severity, part=part, path=path,
            ooxml_type=_name(node.tag) if node is not None else None,
        ))
        self.notices.append(f'{_ref(part, path)} {message}' if part is not None and path is not None else message)

    def capture(self) -> None:
        for entry in self.archive.infolist():
            if entry.is_dir():
                continue
            if not _safe_name(entry.filename) or entry.filename in self.entries:
                self.notice('invalid_part_name', f'包中存在不安全或重复的部件名，已跳过：{entry.filename!r}')
                continue
            self.entries[entry.filename] = entry

        manifest = self._xml('[Content_Types].xml') if '[Content_Types].xml' in self.entries else None
        if manifest is None and '[Content_Types].xml' not in self.entries:
            self.notice('missing_content_types', '包中缺少 [Content_Types].xml，媒体类型可能未知。')
        defaults, overrides = {}, {}
        if manifest is not None:
            for node in manifest:
                content_type = node.get('ContentType', '')
                if _name(node.tag) == 'Default':
                    defaults[node.get('Extension', '').casefold()] = content_type
                elif _name(node.tag) == 'Override':
                    overrides[unquote(node.get('PartName', '')).removeprefix('/')] = content_type

        inventory = []
        output_names = {name.casefold() for name in self.native_files}
        for name, entry in self.entries.items():
            extension = PurePosixPath(name).name.rpartition('.')[2].casefold()
            content_type = overrides.get(name, defaults.get(extension))
            info = {'part': name, 'size_bytes': entry.file_size, 'content_type': content_type}
            inventory.append(info)
            if content_type:
                self.content_types[name] = content_type
            is_xml = name.casefold().endswith(('.xml', '.rels')) or bool(content_type and content_type.endswith(('+xml', '/xml')))
            if is_xml and name != '[Content_Types].xml':
                output_name = f'parts/{name}'.casefold()
                keep = self.include_native and output_name not in output_names
                if self.include_native:
                    if not keep:
                        self.notice('native_output_name_collision', f'原生文件名在大小写不敏感的输出目录中冲突：{name}', name)
                    output_names.add(output_name)
                self._xml(name, keep=keep)
            if f'parts/{name}' in self.native_files:
                info['native_file'] = f'parts/{name}'

        names = set(self.entries)
        for name, root in self.roots.items():
            source = _relationship_source(name)
            if source is None:
                continue
            links = self.relations.setdefault(source, {})
            for node, path in _children(root, ()):
                if _name(node.tag) != 'Relationship':
                    continue
                rel_id, target, rel_type = node.get('Id'), node.get('Target'), node.get('Type')
                if not rel_id or target is None or not rel_type or rel_id in links:
                    self.notice('invalid_relationship', f'包关系无效或重复：{rel_id!r}', name, path, node)
                    continue
                external = node.get('TargetMode') == 'External'
                links[rel_id] = {
                    'type': rel_type,
                    'target': target,
                    'external': external,
                    'part': None if external else _target(source, target, names),
                }

        self.native = {
            'parts': inventory,
            'relationships': self.relations,
            'main_part': self.related('', 'officeDocument'),
            'capture_notices': list(self.notices),
        }

    def _xml(self, name: str, *, keep: bool | None = None) -> XML.Element | None:
        try:
            payload = self.archive.read(self.entries[name])
        except (BadZipFile, OSError, RuntimeError) as exc:
            self.notice('unreadable_part', f'无法读取包内 XML 部件：{name} ({exc})', name)
            return None
        if self.include_native and keep is not False:
            self.native_files[f'parts/{name}'] = payload
        try:
            root = XML.fromstring(payload)
        except XML.ParseError as exc:
            self.notice('invalid_xml', f'XML 无法解析，可回查原件部件：{name} ({exc})', name)
            return None
        self.roots[name] = root
        return root

    def related(self, source: str, relation: str) -> str | None:
        return next((
            link['part'] for link in self.relations.get(source, {}).values()
            if _relationship_type(link) == relation and link['part']
        ), None)


@dataclass
class _Paragraph:
    ref: str
    pieces: list[str] = field(default_factory=list)
    images: list[tuple[dict, int]] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)
    length: int = 0
    style_id: str | None = None
    in_run: bool = False

    def add(self, text: str) -> None:
        self.pieces.append(text)
        self.length += len(text)

    def record_run(self, node, path, start, text, formatting) -> None:
        self.runs.append({
            'text': text, 'start': start, 'end': self.length, 'formatting': formatting,
            'path': path, 'ooxml_type': _name(node.tag), 'qualified_name': node.tag,
        })

    def finish(self) -> str:
        text = ''.join(self.pieces)
        for details, offset in self.images:
            details.update(paragraph_ref=self.ref, paragraph_run_text_offset=offset, prefix=text[:offset], suffix=text[offset:])
        return text


def _text_token(node: XML.Element) -> str | None:
    kind = _kind(node)
    if kind in {'w:t', 'm:t', 'w:delText'}:
        return node.text or ''
    return {'w:tab': '\t', 'w:ptab': '\t', 'w:br': '\n', 'w:cr': '\n', 'w:noBreakHyphen': '\u2011', 'w:softHyphen': '\u00ad'}.get(kind)


def _raw_text(node: XML.Element) -> str:
    return ''.join(
        _text_token(item) or (item.get('string', '') if _kind(item) == 'v:textpath' else '')
        for item in node.iter()
    )


def _ref(part: str, path: NodePath) -> str:
    return f'ooxml:{part}#{".".join(str(index) for index in path)}'


BLOCK_PROPERTIES = {'w:tblPr', 'w:tblGrid', 'w:trPr', 'w:tblPrEx', 'w:tcPr', 'w:sdtPr', 'w:sdtEndPr', 'w:customXmlPr'}
INLINE_PROPERTIES = {'w:rPr', 'w:pPr', 'w:sdtPr', 'w:sdtEndPr', 'w:smartTagPr', 'w:customXmlPr', 'w:proofErr'}
REVISION_NODES = {'w:ins', 'w:del', 'w:moveFrom', 'w:moveTo'}
BLOCK_WRAPPERS = {'w:sdt', 'w:sdtContent', 'w:customXml'} | REVISION_NODES
INLINE_WRAPPERS = {'w:r', 'w:hyperlink', 'w:smartTag', 'w:sdtContent', 'w:dir', 'w:bdo'}
MARKERS = {
    'w:bookmarkStart': 'bookmark', 'w:bookmarkEnd': 'bookmark', 'w:lastRenderedPageBreak': 'page_break_marker',
    'w:commentRangeStart': 'comment_marker', 'w:commentRangeEnd': 'comment_marker', 'w:commentReference': 'comment_marker',
    'w:footnoteReference': 'footnote_marker', 'w:endnoteReference': 'endnote_marker',
    'w:permStart': 'permission_marker', 'w:permEnd': 'permission_marker',
}


class _Projection:
    def __init__(self, package: _Package, main: str) -> None:
        self.package = package
        self.main = main
        self.elements: list[Element] = []
        self.assets: dict[str, Asset] = {}
        self.part_assets: dict[str, Asset] = {}
        self.sections: list[tuple[Element, list[dict]]] = []
        self.story_references: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.section = 1
        self.story = main
        self.signatures: dict[XML.Element, str] = {}
        self.styles = WordStyles(
            self.related_root('styles', 'w:styles'),
            self.related_root('numbering', 'w:numbering'),
        )

    def related_root(self, relationship, expected):
        for link in self.package.relations.get(self.main, {}).values():
            if _relationship_type(link) != relationship:
                continue
            part = link['part']
            if part is None:
                self.package.notice(
                    'relationship_target_missing', f'无法读取 {relationship} 关系指向的包内部件：{link["target"]}', self.main,
                )
                return None
            root = self.package.roots.get(part)
            if root is None or _kind(root) != expected:
                self.package.notice('unexpected_part_type', f'{relationship} 关系指向的部件没有 {expected} 根元素。', part, (), root)
                return None
            return root
        return None

    def notice(self, code, part, path, node, message) -> None:
        self.package.notice(code, message, part, path, node)

    def signature(self, node: XML.Element) -> str:
        if node not in self.signatures:
            attributes = sorted(
                (name, value) for name, value in node.attrib.items()
                if not name.startswith(REVISION_PREFIXES) and name not in VOLATILE_IDS
            )
            text = node.text if node.text and (node.text.strip() or _text_token(node) is not None) else None
            data = [node.tag, attributes, text, [self.signature(child) for child in node]]
            encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.signatures[node] = sha256(encoded).hexdigest()
        return self.signatures[node]

    def emit(
        self, node, path, part, kind, parent, section, *,
        text=None, level=None, asset_id=None, details=None, at=None, native=None,
    ) -> Element:
        details = details if details is not None else {}
        if section is not None:
            details['section'] = section
        if native is None:
            if _kind(node) == 'w:p':
                native = (_attr(node, 'paraId', 'w14'), 'paragraph')
            else:
                native = _drawing_id(node)
        native_id, native_type = native
        if native_id:
            details['native_id_type'] = native_type
        element = Element(
            ref=_ref(part, path), kind=kind, parent_ref=parent, text=text, level=level,
            locator=Locator(part, path, _name(node.tag), node.tag, native_id), asset_id=asset_id, details=details,
            signature=self.signature(node) if not native_id and not text else None,
        )
        if at is None:
            self.elements.append(element)
        else:
            self.elements.insert(at, element)
        return element

    def project(self) -> None:
        root = self.package.roots[self.main]
        if _kind(root) != 'w:document':
            raise ValueError(f'DOCX 主文档部件须以 w:document 为根元素：{self.main}')
        body = next(((node, path) for node, path in _children(root, ()) if _kind(node) == 'w:body'), None)
        if body is None:
            raise ValueError(f'DOCX 正文部件缺少 w:body：{self.main}')
        for node, path in _children(*body):
            self.block(node, path, self.main, None, self.section)
        self.stories()
        self.link_image_context()

    def block(self, node, path, part, parent, section) -> None:
        kind = _kind(node)
        if kind == 'w:p':
            self.paragraph(node, path, part, parent, section)
        elif kind == 'w:tbl':
            self.table(node, path, part, parent, section)
        elif kind == 'w:sectPr' and part == self.main:
            self.section_end(node, path, parent, section)
        elif kind in {'m:oMath', 'm:oMathPara'}:
            self.formula(node, path, part, parent, section)
        elif kind == 'mc:AlternateContent':
            self.alternate(node, path, part, parent, section)
        elif kind in ATTACHMENT_NODES:
            self.attachment(node, path, part, parent, section)
        elif kind in MARKERS:
            self.emit(node, path, part, MARKERS[kind], parent, section, details={'attributes': dict(node.attrib)})
        elif kind not in BLOCK_PROPERTIES:
            wrapper_parent = self.wrapper(node, path, part, parent, section)
            for child, child_path in _children(node, path):
                self.block(child, child_path, part, wrapper_parent, section)

    def wrapper(self, node, path, part, parent, section) -> str | None:
        kind = _kind(node)
        if kind == 'w:sdtContent':
            return parent
        if kind in REVISION_NODES:
            normalized = 'revision'
            self.notice('unsupported_revision_display', part, path, node, '已保留修订节点及原文，修订显示规则未完整实现。')
        elif kind in BLOCK_WRAPPERS:
            normalized = 'content_control' if kind == 'w:sdt' else 'custom_xml'
        else:
            normalized = 'unknown'
            self.notice('unknown_ooxml', part, path, node, f'保留但未完整解释的节点：{node.tag}')
        return self.emit(
            node, path, part, normalized, parent, section, text=_raw_text(node) or None,
            details={'native_tag': node.tag, 'attributes': dict(node.attrib)},
        ).ref

    def alternate(self, node, path, part, parent, section, flow=None) -> None:
        branches = list(_children(node, path))
        selected = next(((child, child_path) for child, child_path in branches if _kind(child) == 'mc:Fallback'), None)
        if selected is None and branches:
            selected = branches[0]
        details = {
            'branches': [{'path': list(child_path), 'type': _name(child.tag), 'requires': child.get('Requires')} for child, child_path in branches],
            'selected_path': list(selected[1]) if selected else None,
        }
        ref = self.emit(node, path, part, 'alternate_content', parent, section, details=details).ref
        self.notice(
            'alternate_content_selection', part, path, node,
            '备选内容优先投影 Fallback，另选分支及命名空间兼容条件需回查原始 XML。',
        )
        if selected is not None:
            for child, child_path in _children(*selected):
                if flow is None:
                    self.block(child, child_path, part, ref, section)
                else:
                    self.inline(child, child_path, part, ref, section, flow)

    def paragraph(self, node, path, part, parent, section) -> None:
        kind, level, details = self.styles.paragraph(node, story=self.story)
        for warning in details.pop('formatting_notices', []):
            self.notice(warning['code'], part, path, node, warning['message'])
        flow = _Paragraph(_ref(part, path), style_id=details.get('style_id'))
        start = len(self.elements)
        for child, child_path in _children(node, path):
            if _kind(child) == 'w:pPr':
                for prop, prop_path in _children(child, child_path):
                    if _kind(prop) == 'w:sectPr' and part == self.main:
                        self.section_end(prop, prop_path, flow.ref, section)
            else:
                self.inline(child, child_path, part, flow.ref, section, flow)
        details['runs'] = flow.runs
        self.emit(node, path, part, kind, parent, section, text=flow.finish(), level=level, details=details, at=start)

    def inline(self, node, path, part, parent, section, flow) -> None:
        kind = _kind(node)
        if kind == 'w:r' and not flow.in_run:
            start = flow.length
            first_piece = len(flow.pieces)
            flow.in_run = True
            for child, child_path in _children(node, path):
                self.inline(child, child_path, part, parent, section, flow)
            flow.in_run = False
            flow.record_run(
                node, path, start, ''.join(flow.pieces[first_piece:]), self.styles.run_format(node, flow.style_id),
            )
            return
        token = _text_token(node)
        if token is not None:
            start = flow.length
            flow.add(token)
            if not flow.in_run:
                flow.record_run(node, path, start, token, {})
            if kind == 'w:br' and _attr(node, 'type') in {'page', 'column'}:
                self.emit(node, path, part, 'break', parent, section, details={'type': _attr(node, 'type')})
            return
        if kind in INLINE_PROPERTIES:
            return
        if kind in {'m:oMath', 'm:oMathPara'}:
            self.formula(node, path, part, parent, section)
            return
        if kind in {'w:drawing', 'w:pict'}:
            self.drawing(node, path, part, parent, section, flow)
            return
        if kind in ATTACHMENT_NODES:
            self.attachment(node, path, part, parent, section)
            return
        if kind in {'wp:inline', 'wp:anchor'}:
            placement = 'floating' if kind == 'wp:anchor' else 'inline'
            self.frame(node, path, part, parent, section, flow, placement)
            return
        if kind == 'mc:AlternateContent':
            self.alternate(node, path, part, parent, section, flow)
            return
        if kind in MARKERS:
            self.emit(node, path, part, MARKERS[kind], parent, section, details={'attributes': dict(node.attrib)})
            return
        if kind in {'w:instrText', 'w:delInstrText', 'w:fldChar', 'w:fldSimple'}:
            parent = self.emit(
                node, path, part, 'field', parent, section, text=node.text or _attr(node, 'instr'),
                details={'native_tag': node.tag, 'attributes': dict(node.attrib)},
            ).ref
        elif kind not in INLINE_WRAPPERS:
            parent = self.wrapper(node, path, part, parent, section)
        if kind in {'w:del', 'w:moveFrom'}:
            deleted_flow = _Paragraph(flow.ref, style_id=flow.style_id)
            for child, child_path in _children(node, path):
                self.inline(child, child_path, part, parent, section, deleted_flow)
            deleted_flow.finish()
        else:
            for child, child_path in _children(node, path):
                self.inline(child, child_path, part, parent, section, flow)

    def formula(self, node, path, part, parent, section) -> None:
        self.emit(node, path, part, 'formula', parent, section, text=_raw_text(node) or None, details={'format': 'omml'})
        self.notice(
            'unsupported_omml', part, path, node, '公式保留原始 OMML 和文字片段，未将数学结构转换成可排版公式。',
        )

    def table(self, node, path, part, parent, section) -> None:
        grid = _child(node, 'w:tblGrid')
        widths = [_integer(_attr(col, 'w')) for col in grid if _kind(col) == 'w:gridCol'] if grid is not None else []
        table = self.emit(node, path, part, 'table', parent, section, details={'grid_columns': len(widths), 'grid_widths': widths})
        vertical: dict[tuple[int, int], str] = {}
        row_index = 0
        for row, row_path in _children(node, path):
            if _kind(row) != 'w:tr':
                self.block(row, row_path, part, table.ref, section)
                continue
            props = _child(row, 'w:trPr')
            column = _integer(_value(props, 'w:gridBefore'), 0)
            row_element = self.emit(row, row_path, part, 'row', table.ref, section, details={
                'row_index': row_index, 'grid_before': column, 'grid_after': _integer(_value(props, 'w:gridAfter'), 0),
            })
            current_vertical = {}
            horizontal = None
            for cell, cell_path in _children(row, row_path):
                if _kind(cell) != 'w:tc':
                    self.block(cell, cell_path, part, row_element.ref, section)
                    continue
                props = _child(cell, 'w:tcPr')
                declared_span = _value(props, 'w:gridSpan')
                span = _integer(declared_span, 1 if declared_span is None else None)
                if span is None or span < 1:
                    self.notice('invalid_grid_span', part, cell_path, cell, f'单元格跨列数无效，按一列处理：{declared_span!r}')
                    span = 1
                v_merge = _child(props, 'w:vMerge')
                h_merge = _child(props, 'w:hMerge')
                v_value = (_attr(v_merge, 'val') or 'continue') if v_merge is not None else None
                h_value = (_attr(h_merge, 'val') or 'continue') if h_merge is not None else None
                details = {'row_index': row_index, 'grid_start': column, 'grid_span': span, 'v_merge': v_value, 'h_merge': h_value}
                cell_element = self.emit(cell, cell_path, part, 'cell', row_element.ref, section, details=details)
                columns = (column, column + span)
                if v_value == 'restart':
                    current_vertical[columns] = cell_element.ref
                elif v_value == 'continue':
                    origin = vertical.get(columns)
                    if origin is not None:
                        details['v_merge_origin_ref'] = origin
                        current_vertical[columns] = origin
                    else:
                        self.notice('invalid_vertical_merge', part, cell_path, cell, '垂直合并未找到覆盖相同网格列的上一行起始单元格。')
                if h_value == 'continue' and horizontal is not None:
                    details['h_merge_origin_ref'] = horizontal
                elif h_value == 'continue':
                    self.notice('invalid_horizontal_merge', part, cell_path, cell, '水平合并未找到本行起始单元格。')
                else:
                    horizontal = cell_element.ref if h_value == 'restart' else None
                for child, child_path in _children(cell, cell_path):
                    self.block(child, child_path, part, cell_element.ref, section)
                column += span
            vertical = current_vertical
            row_index += 1

    def drawing_nodes(self, node, path):
        kind = _kind(node)
        if kind in {'a:blip', 'w:txbxContent', 'v:textpath', 'v:imagedata', 'mc:AlternateContent', *ATTACHMENT_NODES}:
            yield node, path
        else:
            for child, child_path in _children(node, path):
                yield from self.drawing_nodes(child, child_path)

    def drawing(self, node, path, part, parent, section, flow) -> None:
        for child, child_path in _children(node, path):
            kind = _kind(child)
            if kind in {'wp:inline', 'wp:anchor', 'mc:AlternateContent'}:
                self.inline(child, child_path, part, parent, section, flow)
            elif kind in {'v:shape', 'v:group', 'v:rect', 'v:oval', 'v:roundrect', 'v:line'}:
                style = child.get('style', '').replace(' ', '').casefold()
                placement = 'floating' if 'position:absolute' in style else 'inline'
                self.frame(child, child_path, part, parent, section, flow, placement)
            elif kind != 'v:shapetype':
                self.wrapper(child, child_path, part, parent, section)

    def frame(self, frame, path, part, parent, section, flow, placement) -> None:
        nodes = list(self.drawing_nodes(frame, path))
        native = _drawing_id(frame)
        shown = False
        metadata = {}
        if placement == 'floating':
            self.notice('unsupported_floating_layout', part, path, frame, '已保留浮动绘图的锚点，页面位置需回查原件。')
        properties = _child(frame, 'wp:docPr')
        extent = _child(frame, 'wp:extent')
        if properties is not None:
            metadata = {key: properties.get(key) for key in ('name', 'descr', 'title') if properties.get(key) is not None}
        if extent is not None:
            metadata['extent_emu'] = {key: _integer(extent.get(key)) for key in ('cx', 'cy')}
        for node, node_path in nodes:
            kind = _kind(node)
            child_native = native if len(nodes) == 1 else (None, None)
            if native[0] and len(nodes) != 1:
                metadata['drawing_native_id'] = native[0]
            if kind == 'w:txbxContent':
                textbox = self.emit(
                    node, node_path, part, 'textbox', parent, section,
                    details={'placement': placement, **metadata}, native=child_native,
                )
                self.notice(
                    'unsupported_textbox', part, node_path, node, '已读取文本框内容及锚点，文本框在页面中的排版需回查原件。',
                )
                previous_story, self.story = self.story, textbox.ref
                try:
                    for child, child_path in _children(node, node_path):
                        self.block(child, child_path, part, textbox.ref, section)
                finally:
                    self.story = previous_story
            elif kind == 'v:textpath' and node.get('string') is not None:
                self.emit(
                    node, node_path, part, 'wordart', parent, section, text=node.get('string'),
                    details={'placement': placement, **metadata}, native=child_native,
                )
            elif kind in ATTACHMENT_NODES:
                self.attachment(node, node_path, part, parent, section)
            elif kind == 'mc:AlternateContent':
                self.alternate(node, node_path, part, parent, section, flow)
            elif kind in {'a:blip', 'v:imagedata'}:
                image_source = self.image_sources(node)
                if not image_source and kind == 'v:imagedata' and node.get('src') is None:
                    continue
                location_node, location_path = (frame, path) if len(nodes) == 1 else (node, node_path)
                self.image(
                    location_node, location_path, part, parent, section, flow, placement, image_source,
                    {'source_node_path': list(node_path), 'vml_source': node.get('src'), **metadata}, native=child_native,
                )
            else:
                continue
            shown = True
        if not shown:
            self.wrapper(frame, path, part, parent, section)

    @staticmethod
    def image_sources(node) -> dict[str, str]:
        sources = {}
        for name in ('embed', 'id', 'link', 'pict'):
            value = _attr(node, name, 'r')
            if value:
                sources[name] = value
        office_id = _attr(node, 'relid', 'o')
        if office_id:
            sources['vml'] = office_id
        svg = next((child for child in node.iter() if _kind(child) == 'asvg:svgBlip'), None)
        svg_id = _attr(svg, 'embed', 'r')
        if svg_id:
            sources['svg'] = svg_id
        return sources

    def resource_sources(self, node, path, part, sources, expected) -> list[dict]:
        records = []
        for role, rel_id in sources.items():
            record = {'role': role, 'relationship_id': rel_id}
            records.append(record)
            link = self.package.relations.get(part, {}).get(rel_id)
            if link is None:
                self.notice('relationship_missing', part, path, node, f'资源关系不存在：{rel_id}')
                continue
            record.update(link)
            if _relationship_type(link) not in expected:
                self.notice('relationship_type_mismatch', part, path, node, f'资源关系类型不符：{rel_id} {link["type"]}')
                continue
            if link['external']:
                self.notice('external_resource', part, path, node, f'已保留外部资源关系：{rel_id}')
                continue
            target = link['part']
            if target is None:
                self.notice('relationship_target_missing', part, path, node, f'资源关系找不到包内部件：{rel_id}')
                continue
            if target not in self.part_assets:
                try:
                    data = self.package.archive.read(self.package.entries[target])
                except (BadZipFile, OSError, RuntimeError) as exc:
                    self.notice('unreadable_part', part, path, node, f'无法读取关系指向的包内部件：{target} ({exc})')
                    continue
                asset = Asset(
                    data=data,
                    extension=PurePosixPath(target).suffix[1:].lower() or 'bin',
                    part=target, media_type=self.package.content_types.get(target),
                )
                self.part_assets[target] = asset
                self.assets.setdefault(asset.id, asset)
            record['asset_id'] = self.part_assets[target].id
        return records

    def image(self, node, path, part, parent, section, flow, placement, sources, details, *, native) -> None:
        records = self.resource_sources(node, path, part, sources, {'image'})
        primary = next((record for record in records if 'asset_id' in record), {})
        if not records:
            self.notice('relationship_missing', part, path, node, '图片未声明可读取的包内媒体关系。')
        details.update(placement=placement, image_sources=records)
        if primary:
            details.update(relationship_id=primary['relationship_id'], media_part=primary['part'])
        self.emit(node, path, part, 'image', parent, section, asset_id=primary.get('asset_id'), details=details, native=native)
        flow.images.append((details, flow.length))

    def attachment(self, node, path, part, parent, section) -> None:
        kind = _kind(node)
        sources = {
            role: rel_id for role in ('id', 'embed', 'link')
            if (rel_id := _attr(node, role, 'r'))
        }
        records = self.resource_sources(node, path, part, sources, ATTACHMENT_NODES[kind])
        if not records:
            self.notice('relationship_missing', part, path, node, '附件未声明可读取的包内关系。')
        primary = next((record for record in records if 'asset_id' in record), {})
        details = {'resource_sources': records, 'attributes': dict(node.attrib)}
        if primary:
            details.update(relationship_id=primary['relationship_id'], media_part=primary['part'])
        self.emit(node, path, part, 'attachment', parent, section, asset_id=primary.get('asset_id'), details=details)

    def section_end(self, node, path, parent, section) -> None:
        details = {'title_page': _enabled(_child(node, 'w:titlePg')), 'break_type': _value(node, 'w:type')}
        element = self.emit(node, path, self.main, 'section', parent, section, details=details)
        section_links = []
        for child, child_path in _children(node, path):
            kind = {'w:headerReference': 'header', 'w:footerReference': 'footer'}.get(_kind(child))
            if kind is None:
                continue
            rel_id = _attr(child, 'id', 'r')
            link = self.package.relations.get(self.main, {}).get(rel_id)
            target = None
            if link is None:
                self.notice('relationship_missing', self.main, child_path, child, f'页眉或页脚关系不存在：{rel_id!r}')
            elif _relationship_type(link) != kind:
                self.notice('relationship_type_mismatch', self.main, child_path, child, f'页眉或页脚关系类型不符：{rel_id}')
            elif link['part'] is None:
                self.notice('relationship_target_missing', self.main, child_path, child, f'页眉或页脚关系找不到包内部件：{rel_id}')
            else:
                target = link['part']
            section_links.append({
                'kind': kind, 'variant': _attr(child, 'type'), 'relationship_id': rel_id, 'part': target,
                'owner_part': self.main, 'reference_path': list(child_path), 'section': section,
            })
        details['story_references'] = section_links
        self.sections.append((element, section_links))
        self.section += 1

    def stories(self) -> None:
        settings = self.related_root('settings', 'w:settings')
        even_odd = _enabled(_child(settings, 'w:evenAndOddHeaders'))
        previous = {}
        for element, explicit in self.sections:
            section = element.details['section']
            element.details['even_and_odd_headers'] = even_odd
            for link in explicit:
                previous[(link['kind'], link['variant'])] = link
            inherited = []
            for (kind, variant), link in previous.items():
                projected_link = dict(link)
                projected_link['current_section'] = section
                projected_link['inherited'] = section != link['section']
                projected_link['enabled'] = (
                    (variant == 'default') or (variant == 'first' and element.details['title_page']) or (variant == 'even' and even_odd)
                )
                inherited.append(projected_link)
                if link['part'] is not None:
                    self.story_references[(kind, link['part'])].append(projected_link)
            element.details['effective_story_references'] = inherited
        for (kind, part), links in self.story_references.items():
            root = self.package.roots.get(part)
            if root is None or _kind(root) != STORY_ELEMENTS[kind]:
                self.notice('unexpected_part_type', part, (), root, f'关系目标的页眉或页脚 XML 无法读取：{kind}')
                continue
            self.story = part
            story = self.emit(root, (), part, kind, None, None, details={'section_references': links})
            for child, path in _children(root, ()):
                self.block(child, path, part, story.ref, None)
        for link in self.package.relations.get(self.main, {}).values():
            link_kind = _relationship_type(link)
            unreferenced_story = link_kind in STORY_ELEMENTS and (link_kind, link['part']) not in self.story_references
            if link_kind in SUPPLEMENTAL_STORIES or unreferenced_story:
                part = link['part']
                root = self.package.roots.get(part)
                self.package.notice(
                    'preserved_story', f'已保留从属部件的原始关系，可从 DOCX 原件回查：{link_kind} {link["target"]}',
                    part or self.main, () if root is not None else None, root,
                )

    def link_image_context(self) -> None:
        siblings = defaultdict(list)
        for element in self.elements:
            if element.kind in {'paragraph', 'heading', 'list_item', 'table'}:
                siblings[(element.locator.part, element.parent_ref)].append(element.ref)
        adjacent = {}
        for refs in siblings.values():
            for index, ref in enumerate(refs):
                adjacent[ref] = {
                    'previous_ref': refs[index - 1] if index else None,
                    'next_ref': refs[index + 1] if index + 1 < len(refs) else None,
                }
        for element in self.elements:
            if element.kind == 'image' and element.details.get('paragraph_ref') in adjacent:
                element.details.update(adjacent[element.details['paragraph_ref']])


def capture_ooxml(
    source: Path | BinaryIO, *, include_native: bool = False, save_native: NativeWriter | None = None,
) -> Result:
    """Read OOXML from a source file or seekable binary stream."""
    try:
        archive = ZipFile(source)
    except (BadZipFile, OSError) as exc:
        raise ValueError(f'无法打开 DOCX ZIP 包：{exc}') from exc
    with archive:
        package = _Package(archive, include_native or save_native is not None)
        package.capture()
        if save_native is not None:
            save_native(package.native, package.native_files)
        main = package.native['main_part']
        if main is None:
            raise ValueError('DOCX 包缺少有效的内部 officeDocument 主文档关系。')
        if main not in package.roots:
            raise ValueError(f'无法读取 DOCX 主文档 XML 部件：{main}')
        project = _Projection(package, main)
        project.project()
        return Result(
            package.native, project.elements, list(project.assets.values()), package.notices,
            package.native_files, package.diagnostics,
        )


def parse_ooxml(source: Path | BinaryIO, *, save_native: NativeWriter | None = None) -> Result:
    """Keep the spike entry point and its native output."""
    return capture_ooxml(source, include_native=True, save_native=save_native)
