# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Resolve basic Word text formatting and automatic list markers from OOXML."""

from __future__ import annotations

from dataclasses import dataclass
import re
from xml.etree.ElementTree import Element


_WORD = (
    'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
    'http://purl.oclc.org/ooxml/wordprocessingml/main',
)
_WORD_2012 = 'http://schemas.microsoft.com/office/word/2012/wordml'
_FALSE = {'0', 'false', 'off'}
_TOKEN = re.compile(r'%([1-9])')
_HEADING = re.compile(r'Heading([1-9])')
_NUMBER_FORMATS = {'decimal', 'decimalZero', 'upperLetter', 'lowerLetter', 'upperRoman', 'lowerRoman', 'none'}
_RUN_TOGGLES = (
    ('b', 'bold'), ('bCs', 'bold_cs'), ('i', 'italic'), ('iCs', 'italic_cs'),
    ('strike', 'strike'), ('dstrike', 'double_strike'),
)
_ROMAN = (
    (1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'), (90, 'XC'),
    (50, 'L'), (40, 'XL'), (10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I'),
)


def _name(tag: str) -> str:
    namespace, _, name = tag.removeprefix('{').partition('}')
    return name if namespace in _WORD else ''


def _children(node: Element | None, name: str):
    if node is not None:
        yield from (child for child in node if _name(child.tag) == name)


def _child(node: Element | None, name: str) -> Element | None:
    return next(_children(node, name), None)


def _attr(node: Element | None, name: str) -> str | None:
    if node is not None:
        for namespace in _WORD:
            value = node.get(f'{{{namespace}}}{name}')
            if value is not None:
                return value
    return None


def _attributes(node: Element | None) -> dict[str, str]:
    if node is None:
        return {}
    return {name: value for tag, value in node.attrib.items() if (name := _name(tag))}


def _value(node: Element | None, name: str) -> str | None:
    return _attr(_child(node, name), 'val')


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _inherit(layers: list[Element | None], name: str) -> str | None:
    return next((value for layer in reversed(layers) if (value := _value(layer, name)) is not None), None)


def _paragraph_format(layers: list[Element | None]) -> dict:
    formatting = {}
    for layer in layers:
        if layer is None:
            continue
        for name, key in (
            ('jc', 'alignment'), ('textAlignment', 'text_alignment'), ('textDirection', 'text_direction'),
        ):
            value = _value(layer, name)
            if value is not None:
                formatting[key] = value
        for name, key in (
            ('keepNext', 'keep_next'), ('keepLines', 'keep_lines'), ('pageBreakBefore', 'page_break_before'),
            ('widowControl', 'widow_control'), ('bidi', 'right_to_left'),
        ):
            setting = _child(layer, name)
            if setting is not None:
                formatting[key] = _attr(setting, 'val') not in _FALSE
        for name, key in (('ind', 'indent'), ('spacing', 'spacing')):
            attributes = _attributes(_child(layer, name))
            if attributes:
                entries = formatting.setdefault(key, {})
                if name == 'ind':
                    # These settings are mutually exclusive, including across style layers.
                    groups = (('firstLine', 'firstLineChars'), ('hanging', 'hangingChars'))
                    for own, opposite in (groups, groups[::-1]):
                        if any(attribute in attributes for attribute in own):
                            for attribute in opposite:
                                entries.pop(attribute, None)
                for attribute, value in attributes.items():
                    number = _int(value)
                    entries[attribute] = value if number is None else number
    return formatting


def _apply_run_format(formatting: dict, properties: Element | None, *, toggles: dict | None = None) -> None:
    if properties is None:
        return
    settings = formatting if toggles is None else toggles
    for name, key in _RUN_TOGGLES:
        setting = _child(properties, name)
        if setting is not None:
            settings[key] = _attr(setting, 'val') not in _FALSE
    for name, key in (('u', 'underline'), ('highlight', 'highlight'), ('vertAlign', 'vertical_align')):
        value = _value(properties, name)
        if value is not None:
            formatting[key] = value
    for name, key in (('sz', 'size_pt'), ('szCs', 'size_cs_pt')):
        value = _int(_value(properties, name))
        if value is not None:
            formatting[key] = value / 2
    color = _child(properties, 'color')
    if color is not None:
        for attr, key in (('val', 'color'), ('themeColor', 'theme_color'),
                          ('themeTint', 'theme_tint'), ('themeShade', 'theme_shade')):
            value = _attr(color, attr)
            if value is None:
                formatting.pop(key, None)
            else:
                formatting[key] = value
    declared_fonts = _attributes(_child(properties, 'rFonts'))
    if declared_fonts:
        fonts = formatting.setdefault('fonts', {})
        for plain, themed in (('ascii', 'asciiTheme'), ('hAnsi', 'hAnsiTheme'),
                              ('eastAsia', 'eastAsiaTheme'), ('cs', 'cstheme')):
            if plain in declared_fonts and themed not in declared_fonts:
                fonts.pop(themed, None)
        fonts.update(declared_fonts)


@dataclass(frozen=True)
class _ListLevel:
    node: Element
    abstract_id: str | None
    number_format: str
    template: str | None
    start: int
    restart: int | None
    suffix: str
    custom_format: str | None
    restart_after_break: bool


def _sequence_text(number: int, number_format: str) -> str | None:
    if number_format == 'decimal':
        return str(number)
    if number_format == 'decimalZero':
        return f'{number:02d}'
    if number_format == 'none':
        return ''
    # Word repeats the letter after Z: AA, BB, CC.
    if number_format in {'upperLetter', 'lowerLetter'} and 1 <= number <= 26 * 256:
        repeats, offset = divmod(number - 1, 26)
        return chr(ord('A' if number_format == 'upperLetter' else 'a') + offset) * (repeats + 1)
    if number_format in {'upperRoman', 'lowerRoman'} and 1 <= number <= 3999:
        parts = []
        for value, symbol in _ROMAN:
            count, number = divmod(number, value)
            parts.append(symbol * count)
        result = ''.join(parts)
        return result if number_format == 'upperRoman' else result.lower()
    return None


class WordStyles:
    def __init__(self, styles: Element | None, numbering: Element | None) -> None:
        self.styles = {key: node for node in _children(styles, 'style') if (key := _attr(node, 'styleId'))}
        self.default_style = next((
            key for key, node in self.styles.items()
            if _attr(node, 'type') == 'paragraph' and _attr(node, 'default') in {'1', 'true', 'on'}
        ), None)
        defaults = _child(styles, 'docDefaults')
        self.default_paragraph = _child(_child(defaults, 'pPrDefault'), 'pPr')
        self.default_run = _child(_child(defaults, 'rPrDefault'), 'rPr')
        self.nums = {key: node for node in _children(numbering, 'num') if (key := _attr(node, 'numId'))}
        self.abstracts = {
            key: node for node in _children(numbering, 'abstractNum') if (key := _attr(node, 'abstractNumId'))
        }
        self.levels: dict[tuple[str, int], _ListLevel | None] = {}
        self.counters: dict[tuple[str, str], dict[int, int]] = {}
        self.section_lists: dict[str, set[str]] = {}

    def _style_chain(self, style_id: str | None, kind: str):
        visited = set()
        while style_id is not None and style_id not in visited:
            visited.add(style_id)
            style = self.styles.get(style_id)
            if style is None or _attr(style, 'type') not in (kind, None):
                break
            yield style
            style_id = _value(style, 'basedOn')

    def _number_nodes(self, num_id: str):
        visited = set()
        while num_id and num_id in self.nums and num_id not in visited:
            visited.add(num_id)
            number = self.nums[num_id]
            abstract_id = _value(number, 'abstractNumId')
            abstract = self.abstracts.get(abstract_id)
            yield number, abstract, abstract_id
            link = _value(abstract, 'numStyleLink')
            num_id = next((
                value for style in self._style_chain(link, 'numbering')
                if (value := _value(_child(_child(style, 'pPr'), 'numPr'), 'numId')) is not None
            ), None)

    def _level(self, num_id: str, level: int) -> _ListLevel | None:
        key = (num_id, level)
        if key not in self.levels:
            self.levels[key] = self._read_level(num_id, level)
        return self.levels[key]

    def _read_level(self, num_id: str, level: int) -> _ListLevel | None:
        override_start = None
        section_restart = False
        for number, abstract, abstract_id in self._number_nodes(num_id):
            if abstract is not None and abstract.get(f'{{{_WORD_2012}}}restartNumberingAfterBreak', '0') not in _FALSE:
                section_restart = True
            override = next((item for item in _children(number, 'lvlOverride')
                             if _int(_attr(item, 'ilvl')) == level), None)
            if override_start is None:
                override_start = _int(_value(override, 'startOverride'))
            base = next((item for item in _children(abstract, 'lvl')
                         if _int(_attr(item, 'ilvl')) == level), None)
            node = _child(override, 'lvl')
            if node is None:
                node = base
            if node is not None:
                # Word uses startOverride to change the starting value of an instance.
                start = override_start if override_start is not None else _int(_value(base, 'start'))
                marker = _child(node, 'lvlText')
                template = _attr(marker, 'val')
                if _attr(marker, 'null') in {'1', 'true', 'on'}:
                    template = ''
                mode = _child(node, 'numFmt')
                return _ListLevel(
                    node, abstract_id, _attr(mode, 'val') or 'decimal', template,
                    0 if start is None else start, _int(_value(node, 'lvlRestart')),
                    _value(node, 'suff') or 'tab', _attr(mode, 'format'), section_restart,
                )
        return None

    def _style_list_level(self, num_id: str, style_ids: list[str]) -> int:
        for style_id in style_ids:
            for level in range(9):
                definition = self._level(num_id, level)
                if definition is not None and _value(definition.node, 'pStyle') == style_id:
                    return level
        return 0

    def _label(self, definition: _ListLevel, num_id: str, level: int, counts: dict[int, int]) -> str:
        template = definition.template
        if _child(definition.node, 'lvlPicBulletId') is not None:
            raise ValueError('The list marker is a picture bullet.')
        if definition.number_format == 'none' and template is None:
            return ''
        if template is None:
            raise ValueError('The numbering level has no marker template.')
        if definition.number_format == 'bullet':
            return template
        legal = _child(definition.node, 'isLgl')
        legal = legal is not None and _attr(legal, 'val') not in _FALSE
        if not legal and definition.number_format not in _NUMBER_FORMATS:
            raise ValueError(f'Unsupported list numbering format: {definition.number_format}.')

        def replace(match: re.Match[str]) -> str:
            index = int(match[1]) - 1
            if index > level:
                raise ValueError('The marker template references a deeper list level.')
            other = self._level(num_id, index)
            if other is None:
                raise ValueError(f'The marker template references missing level {index + 1}.')
            number = counts.get(index, other.start)
            number_format = 'decimal' if legal else other.number_format
            text = _sequence_text(number, number_format)
            if text is None:
                raise ValueError(f'Cannot display {number} as {number_format} at level {index + 1}.')
            return text

        return _TOKEN.sub(replace, template)

    def _numbering(self, story: str, num_id: str, level: int, definition: _ListLevel | None, details: dict) -> None:
        numbering = dict(num_id=num_id, level=level, kind='unresolved', format=None, template=None,
                         label=None, start=None, restart=None, suffix=None)
        details.update(num_id=num_id, list_level=level, list_kind='unresolved', numbering=numbering)
        if definition is None:
            details['formatting_notices'] = [{
                'code': 'numbering_level_missing',
                'message': f'List {num_id} has no definition for level {level + 1}.',
            }]
            return
        notices = []
        counts = self.counters.setdefault((story, num_id), {})
        if definition.restart_after_break:
            self.section_lists.setdefault(story, set()).add(num_id)
            details['restart_numbering_after_break'] = True
        counts[level] = counts[level] + 1 if level in counts else definition.start
        for child_level in tuple(counts):
            if child_level <= level:
                continue
            child = self._level(num_id, child_level)
            restart = child.restart if child is not None else None
            trigger = restart if restart is not None and 0 <= restart <= child_level else child_level
            if level < trigger:
                del counts[child_level]
        numbering.update(format=definition.number_format, template=definition.template, start=definition.start,
                         restart=definition.restart, suffix=definition.suffix)
        try:
            label = self._label(definition, num_id, level, counts)
        except ValueError as error:
            notices.append({'code': 'numbering_label_unresolved', 'message': str(error)})
        else:
            kind = 'bullet' if definition.number_format == 'bullet' else 'number'
            numbering.update(kind=kind, label=label)
        if notices:
            details['formatting_notices'] = notices
        details.update(
            abstract_num_id=definition.abstract_id,
            list_kind='unresolved' if definition.number_format == 'none' else numbering['kind'],
            number_format=definition.number_format, level_text=definition.template, start=definition.start,
            level_restart=definition.restart, number_suffix=definition.suffix,
        )
        if definition.custom_format is not None:
            details['custom_number_format'] = definition.custom_format
        marker_format = {}
        _apply_run_format(marker_format, _child(definition.node, 'rPr'))
        if marker_format:
            details['marker_formatting'] = marker_format

    def paragraph(self, node: Element, *, story: str) -> tuple[str, int | None, dict]:
        direct = _child(node, 'pPr')
        style_id = _value(direct, 'pStyle') or self.default_style
        style = self.styles.get(style_id)
        chain = list(self._style_chain(style_id, 'paragraph'))
        style_layers = [_child(item, 'pPr') for item in reversed(chain)]
        layers = [self.default_paragraph, *style_layers, direct]
        details = {'style_id': style_id, 'style_name': _value(style, 'name')}
        outline = _int(_inherit(layers, 'outlineLvl'))
        heading = None
        if outline is not None:
            details['outline_level'] = outline
            if 0 <= outline < 9:
                heading = outline + 1
        else:
            candidates = [(_attr(item, 'styleId'), item) for item in chain] or [(style_id, style)]
            for key, item in candidates:
                match = _HEADING.fullmatch(key or '')
                name = _value(item, 'name')
                if (match and _attr(item, 'type') in (None, 'paragraph')
                        and _attr(item, 'customStyle') not in {'1', 'true', 'on'}
                        and (name is None or name.casefold() == f'heading {match[1]}')):
                    heading = int(match[1])
                    break
        number_layers = [_child(layer, 'numPr') for layer in layers]
        num_id = _inherit(number_layers, 'numId')
        direct_number = _child(direct, 'numPr')
        level = _int(_value(direct_number, 'ilvl'))
        definition = None
        if num_id is not None and num_id != '0':
            if level is None:
                candidates = [key for item in chain if (key := _attr(item, 'styleId'))]
                level = self._style_list_level(num_id, candidates) if _value(direct_number, 'numId') is None else 0
            definition = self._level(num_id, level) if 0 <= level < 9 else None
            self._numbering(story, num_id, level, definition, details)
        elif num_id == '0':
            details.update(num_id=num_id, numbering_cancelled=True, list_level=level)
        list_properties = _child(definition.node, 'pPr') if definition is not None else None
        details['formatting'] = _paragraph_format([self.default_paragraph, list_properties, *style_layers, direct])
        # A paragraph-level section break ends this paragraph's section.
        if _child(direct, 'sectPr') is not None:
            for section_num_id in self.section_lists.pop(story, ()):
                self.counters.pop((story, section_num_id), None)
        if heading is not None:
            return 'heading', heading, details
        if num_id is not None and num_id != '0' and level is not None:
            return 'list_item', min(9, max(1, level + 1)), details
        return 'paragraph', None, details

    def run_format(self, run: Element, paragraph_style_id: str | None) -> dict:
        direct = _child(run, 'rPr')
        character_style_id = _value(direct, 'rStyle')
        formatting = {}
        _apply_run_format(formatting, self.default_run)
        for item in reversed(list(self._style_chain(paragraph_style_id or self.default_style, 'paragraph'))):
            _apply_run_format(formatting, _child(item, 'rPr'))
        # Character styles toggle bold and similar properties relative to the paragraph style.
        toggles = {}
        for item in reversed(list(self._style_chain(character_style_id, 'character'))):
            _apply_run_format(formatting, _child(item, 'rPr'), toggles=toggles)
        for key, enabled in toggles.items():
            if enabled:
                formatting[key] = not formatting.get(key, False)
        _apply_run_format(formatting, direct)
        if character_style_id is not None:
            formatting.update(style_id=character_style_id, style_name=_value(self.styles.get(character_style_id), 'name'))
        if direct is not None and len(direct):
            formatting['properties'] = {name: _attributes(node) for node in direct if (name := _name(node.tag))}
        return formatting
