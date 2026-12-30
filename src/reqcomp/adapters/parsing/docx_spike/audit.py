# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Compare candidate output without using content to assign source locations."""

from __future__ import annotations

from collections import Counter, defaultdict
from difflib import SequenceMatcher
from html import escape
from pathlib import PurePosixPath
from typing import Any, Iterator
from unicodedata import normalize
from urllib.parse import quote

from .model import Element, Locator, Result

_BASELINE = "ooxml"
_EXAMPLE_LIMIT = 5
_PARAGRAPH_KINDS = {"paragraph", "heading", "list_item"}
_TEXT_KINDS = _PARAGRAPH_KINDS | {"cell", "textbox", "formula"}
_RASTER_EXTENSIONS = {".avif", ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".webp"}
_SPECIAL_KINDS = (
    "list_item", "header", "footer", "textbox", "formula", "revision",
    "comment_marker", "content_control", "alternate_content", "unknown",
)
_STRUCTURE_DETAILS = {
    "style_name": "样式",
    "list_kind": "列表类型",
    "marker": "列表标记",
    "number_format": "编号格式",
    "level_text": "编号模板",
    "num_rows": "行数",
    "num_cols": "列数",
    "row_index": "行序号",
    "grid_start": "起始网格列",
    "col_index": "列序号",
    "grid_span": "跨列数",
    "row_span": "跨行数",
    "v_merge": "纵向合并",
    "h_merge": "横向合并",
    "native_label": "原生类型",
    "native_tag": "原始标签",
}


def _text(element: Element) -> str:
    return normalize("NFC", " ".join((element.text or "").split()))


def _ancestors(element: Element, by_ref: dict[str, Element]) -> Iterator[Element]:
    seen = {element.ref}
    parent = by_ref.get(element.parent_ref) if element.parent_ref is not None else None
    while parent is not None and parent.ref not in seen:
        yield parent
        seen.add(parent.ref)
        parent = by_ref.get(parent.parent_ref) if parent.parent_ref is not None else None


def _location(locator: Locator) -> dict[str, Any]:
    return {"part": locator.part, "path": list(locator.path), "ooxml_type": locator.ooxml_type}


def _evidence(element: Element) -> dict[str, Any]:
    snippet = _text(element)
    return {
        "ref": element.ref,
        "kind": element.kind,
        "parent_ref": element.parent_ref,
        "text": snippet if len(snippet) <= 140 else snippet[:139] + "…",
        "locator": _location(element.locator) if element.locator is not None else None,
        "asset_id": element.asset_id,
    }


def _stats(result: Result) -> dict[str, Any]:
    elements = result.elements
    kinds = Counter(element.kind for element in elements)
    by_ref = {element.ref: element for element in elements}
    paragraphs = [element for element in elements if element.kind in _PARAGRAPH_KINDS]
    images = [element for element in elements if element.kind == "image"]
    cells = [element for element in elements if element.kind == "cell"]
    headings_by_level = Counter(
        str(element.level) if element.level is not None else "unspecified"
        for element in elements
        if element.kind == "heading"
    )
    placements = Counter(str(element.details.get("placement") or "unspecified") for element in images)
    contexts: Counter[str] = Counter()
    asset_ids = {asset.id for asset in result.assets}
    for element in images:
        context = {parent.kind for parent in _ancestors(element, by_ref)}
        contexts.update(context & {"cell", "header", "footer", "textbox"})
        for key in ("paragraph_ref", "previous_ref", "next_ref"):
            ref = element.details.get(key)
            if isinstance(ref, str) and ref in by_ref:
                contexts[key] += 1

    return {
        "counts": {
            "elements": len(elements),
            "paragraphs": len(paragraphs),
            "nonempty_paragraphs": sum(bool(_text(element)) for element in paragraphs),
            "headings": kinds["heading"],
            "tables": kinds["table"],
            "rows": kinds["row"],
            "cells": kinds["cell"],
            "images": len(images),
            "images_with_assets": sum(element.asset_id in asset_ids for element in images),
            "unknown": kinds["unknown"],
            "unlocated": sum(element.locator is None for element in elements),
            "assets": len(asset_ids),
            "asset_parts": len({asset.part for asset in result.assets if asset.part is not None}),
        },
        "by_kind": dict(kinds),
        "headings_by_level": dict(headings_by_level),
        "image_placements": dict(placements),
        "image_contexts": dict(contexts),
        "special_features": {
            **{kind: kinds[kind] for kind in _SPECIAL_KINDS},
            "numbered_paragraphs": sum(element.details.get("list_kind") == "number" for element in paragraphs),
            "bulleted_paragraphs": sum(element.details.get("list_kind") == "bullet" for element in paragraphs),
            "nested_tables": sum(
                any(parent.kind == "table" for parent in _ancestors(element, by_ref))
                for element in elements
                if element.kind == "table"
            ),
            "cells_spanning_columns": sum((cell.details.get("grid_span") or 1) > 1 for cell in cells),
            "vertical_merge_origins": sum(
                (cell.details.get("row_span") or 1) > 1 or cell.details.get("v_merge") == "restart"
                for cell in cells
            ),
            "vertical_merge_continuations": sum(cell.details.get("v_merge") == "continue" for cell in cells),
        },
        "notices": result.notices,
    }


_Coordinate = tuple[str, tuple[int, ...]]


def _locations(elements: list[Element]) -> dict[_Coordinate, list[Element]]:
    grouped: dict[_Coordinate, list[Element]] = defaultdict(list)
    for element in elements:
        if element.locator is not None:
            grouped[element.locator.part, element.locator.path].append(element)
    return grouped


def _compare_locators(baseline: Result, candidate: Result) -> dict[str, Any]:
    left = _locations(baseline.elements)
    right = _locations(candidate.elements)
    matched = []
    missing = []
    conflicts = 0
    same_kind = 0
    for coordinate, original in left.items():
        if len(original) != 1:
            continue
        counterparts = right.get(coordinate, [])
        if len(counterparts) != 1:
            if len(missing) < _EXAMPLE_LIMIT:
                missing.append({
                    "baseline": _evidence(original[0]),
                    "reason": "ambiguous_candidate" if counterparts else "missing_candidate",
                })
            continue
        baseline_element, candidate_element = original[0], counterparts[0]
        baseline_loc, candidate_loc = baseline_element.locator, candidate_element.locator
        if baseline_loc is None or candidate_loc is None:
            continue
        if baseline_loc.ooxml_type != candidate_loc.ooxml_type:
            conflicts += 1
            if len(missing) < _EXAMPLE_LIMIT:
                missing.append({
                    "baseline": _evidence(baseline_element),
                    "candidate": _evidence(candidate_element),
                    "reason": "ooxml_type_mismatch",
                })
            continue
        matched.append((baseline_element, candidate_element))
        same_kind += baseline_element.kind == candidate_element.kind

    return {
        "baseline_unique": sum(len(group) == 1 for group in left.values()),
        "candidate_unique": sum(len(group) == 1 for group in right.values()),
        "matched": len(matched),
        "same_kind": same_kind,
        "baseline_ambiguous": sum(len(group) > 1 for group in left.values()),
        "candidate_ambiguous": sum(len(group) > 1 for group in right.values()),
        "ooxml_type_mismatches": conflicts,
        "examples": {
            "matched": [
                {"baseline": _evidence(first), "candidate": _evidence(second)}
                for first, second in matched[:_EXAMPLE_LIMIT]
            ],
            "baseline_unmatched": missing,
        },
    }


def _text_units(elements: list[Element]) -> list[tuple[str, Element]]:
    by_ref = {element.ref: element for element in elements}
    units = [(_text(element), element) for element in elements if element.kind in _TEXT_KINDS]
    # Some candidates emit cell or text box text without paragraphs. If both are
    # present, use the more detailed units to avoid counting a container twice.
    nonempty = [(text, element) for text, element in units if text]
    with_text_descendants = {
        ancestor.ref
        for _, element in nonempty
        for ancestor in _ancestors(element, by_ref)
        if ancestor.kind in {"cell", "textbox"}
    }
    return [(text, element) for text, element in nonempty if element.ref not in with_text_descendants]


def _unmatched_examples(
    units: list[tuple[str, Element]], counterpart_counts: Counter[str]
) -> list[dict[str, Any]]:
    remaining = counterpart_counts.copy()
    examples = []
    for text, element in units:
        if remaining[text]:
            remaining[text] -= 1
        else:
            examples.append(_evidence(element))
            if len(examples) == _EXAMPLE_LIMIT:
                break
    return examples


def _compare_text(left: list[tuple[str, Element]], right: list[tuple[str, Element]]) -> dict[str, Any]:
    left_counts = Counter(text for text, _ in left)
    right_counts = Counter(text for text, _ in right)
    matched = sum((left_counts & right_counts).values())
    return {
        "baseline_units": len(left),
        "candidate_units": len(right),
        "matched": matched,
        "baseline_only": len(left) - matched,
        "candidate_only": len(right) - matched,
        "examples": {
            "baseline_only": _unmatched_examples(left, right_counts),
            "candidate_only": _unmatched_examples(right, left_counts),
        },
    }


_BlockKey = tuple[str, tuple[str, ...]]


def _top_level_blocks(
    elements: list[Element], units: list[tuple[str, Element]]
) -> list[tuple[_BlockKey, Element]]:
    by_ref = {element.ref: element for element in elements}
    table_text: dict[str, list[str]] = defaultdict(list)
    for text, element in units:
        for parent in _ancestors(element, by_ref):
            if parent.kind == "table" and parent.parent_ref is None:
                table_text[parent.ref].append(text)
    blocks = []
    for element in elements:
        if element.parent_ref is not None or element.details.get("content_layer") == "furniture":
            continue
        text = _text(element)
        if element.kind in _PARAGRAPH_KINDS and text:
            blocks.append((("text", (text,)), element))
        if element.kind == "table" and table_text[element.ref]:
            blocks.append((("table", tuple(table_text[element.ref])), element))
    return blocks


def _compare_order(
    left: list[tuple[_BlockKey, Element]], right: list[tuple[_BlockKey, Element]]
) -> dict[str, Any]:
    left_counts = Counter(key for key, _ in left)
    right_counts = Counter(key for key, _ in right)
    unique_shared = {key for key in left_counts if left_counts[key] == right_counts[key] == 1}
    left_order = [key for key, _ in left if key in unique_shared]
    right_order = [key for key, _ in right if key in unique_shared]
    matcher = SequenceMatcher(None, left_order, right_order, autojunk=False)
    right_positions = {key: index for index, key in enumerate(right_order, start=1)}
    counterparts = dict(right)
    examples = []
    for index, (key, element) in enumerate(
        ((key, element) for key, element in left if key in unique_shared), start=1
    ):
        if right_positions[key] != index:
            examples.append({
                "baseline_rank": index,
                "candidate_rank": right_positions[key],
                "baseline": _evidence(element),
                "candidate": _evidence(counterparts[key]),
            })
            if len(examples) == _EXAMPLE_LIMIT:
                break
    return {
        "baseline_blocks": len(left),
        "candidate_blocks": len(right),
        "distinct_shared_blocks": len(unique_shared),
        "matched_in_order": sum(block.size for block in matcher.get_matching_blocks()),
        "same_order": left_order == right_order if len(unique_shared) >= 2 else None,
        "same_complete_sequence": [key for key, _ in left] == [key for key, _ in right]
        if left or right else None,
        "examples": examples,
    }


def _paragraph_blocks(elements: list[Element]) -> list[tuple[_BlockKey, Element]]:
    paragraphs = ((element, _text(element)) for element in elements if element.kind in _PARAGRAPH_KINDS)
    return [(("text", (text,)), element) for element, text in paragraphs if text]


def _image_occurrences(result: Result) -> list[tuple[str, Element]]:
    asset_ids = {asset.id for asset in result.assets}
    return [
        (element.asset_id, element)
        for element in result.elements
        if element.kind == "image" and element.asset_id is not None and element.asset_id in asset_ids
    ]


def _compare_images(baseline: Result, candidate: Result) -> dict[str, Any]:
    left = _image_occurrences(baseline)
    right = _image_occurrences(candidate)
    left_counts = Counter(asset_id for asset_id, _ in left)
    right_counts = Counter(asset_id for asset_id, _ in right)
    shared = left_counts & right_counts
    return {
        "baseline_unique": len(left_counts),
        "candidate_unique": len(right_counts),
        "matched_unique": len(shared),
        "baseline_occurrences": len(left),
        "candidate_occurrences": len(right),
        "matched_occurrences": sum(shared.values()),
        "examples": {
            "baseline_only": _unmatched_examples(left, right_counts),
            "candidate_only": _unmatched_examples(right, left_counts),
        },
    }


def audit(results: dict[str, Result], errors: dict[str, str]) -> dict[str, Any]:
    parsers = {name: _stats(result) for name, result in results.items()}
    comparisons = {}
    baseline = results.get(_BASELINE)
    if baseline is not None:
        baseline_units = _text_units(baseline.elements)
        baseline_blocks = _top_level_blocks(baseline.elements, baseline_units)
        baseline_paragraphs = _paragraph_blocks(baseline.elements)
        baseline_counts = parsers[_BASELINE]["counts"]
        for name, candidate in results.items():
            if name == _BASELINE:
                continue
            candidate_units = _text_units(candidate.elements)
            candidate_blocks = _top_level_blocks(candidate.elements, candidate_units)
            candidate_counts = parsers[name]["counts"]
            kind_differences = Counter(parsers[name]["by_kind"])
            kind_differences.subtract(parsers[_BASELINE]["by_kind"])
            comparisons[name] = {
                "baseline": _BASELINE,
                "structure_count_diff": {
                    kind: candidate_counts[kind] - count for kind, count in baseline_counts.items()
                },
                "kind_count_diff": dict(kind_differences),
                "locator_coverage": _compare_locators(baseline, candidate),
                "text_unit_match": _compare_text(baseline_units, candidate_units),
                "top_level_order": _compare_order(baseline_blocks, candidate_blocks),
                "paragraph_order": _compare_order(baseline_paragraphs, _paragraph_blocks(candidate.elements)),
                "image_digest_overlap": _compare_images(baseline, candidate),
            }
    return {
        "parsers": parsers,
        "errors": errors,
        "comparisons": comparisons,
        "method": {
            "baseline": "直接 OOXML 结果作为对照，仍需人工回查原件验证。",
            "locators": "比较包内文件、XML 子节点路径和类型，排除重复位置。",
            "text": "统一 Unicode NFC 和空白后比较文本及其出现次数。文本匹配不补写原文定位。",
            "order": "分别比较正文顶层文本与表格块、所有非空段落。相对顺序只计算双方均出现一次的共有项，不补写原文定位。",
            "images": "按图片资源原始字节的 SHA-256 摘要比较，重新编码可能改变摘要。",
            "differences": "计数差值等于候选结果减去直接 OOXML 对照值。",
        },
    }


_STYLE = """
body { font: 16px/1.5 system-ui, sans-serif; color: #22313b; margin: 24px auto; padding: 0 16px; max-width: 1000px; }
h1, h2 { color: #10252e; overflow-wrap: anywhere; }
section { margin: 32px 0; }
ol { padding-left: 0; list-style: none; }
li { border-left: 3px solid #9fb4bf; margin: 10px 0 10px min(calc(var(--depth) * 20px), 30%); padding: 7px 12px; background: #f4f7f8; overflow-wrap: anywhere; }
li:target { border-color: #176da0; background: #e6f4ff; }
code, .meta { font-size: .88rem; color: #405661; }
.meta { display: block; }
.text { white-space: pre-wrap; margin: 4px 0; }
.notice { background: #fff5de; padding: 8px 12px; }
img { display: block; max-width: 100%; max-height: 360px; object-fit: contain; margin: 8px 0; }
a { color: #115684; }
"""


def _local_asset_url(path: str) -> str | None:
    if not path or any(character in path for character in ("\\", ":", "\x00")):
        return None
    if any(part in {"", ".", ".."} for part in path.split("/")):
        return None
    return quote(path, safe="/")


def _image_html(element: Element, asset_paths: dict[str, str], anchors: dict[str, str]) -> str:
    path = asset_paths.get(element.asset_id) if element.asset_id is not None else None
    url = _local_asset_url(path) if path is not None else None
    context = [f"放置方式 {escape(str(element.details.get('placement') or '未知'))}"]
    for key, label in (("paragraph_ref", "所在段落"), ("previous_ref", "前文"), ("next_ref", "后文")):
        ref = element.details.get(key)
        if isinstance(ref, str) and ref:
            text = escape(ref)
            if ref in anchors:
                text = f'<a href="#{anchors[ref]}">{text}</a>'
            context.append(f"{label} {text}")
    before = element.details.get("prefix")
    after = element.details.get("suffix")
    if isinstance(before, str) and before.strip():
        context.append(f"锚点前文字 {escape(before[-100:])}")
    if isinstance(after, str) and after.strip():
        context.append(f"锚点后文字 {escape(after[:100])}")
    if isinstance(offset := element.details.get("run_text_offset"), int):
        context.append(f"文字片段内偏移 {offset}")
    output = f'<span class="meta">{" · ".join(context)}</span>'
    if url is None or path is None:
        return output + '<span class="meta">无可用的本地图片资源</span>'
    escaped_url = escape(url, quote=True)
    if PurePosixPath(path).suffix.lower() in _RASTER_EXTENSIONS:
        alt = escape(element.text or element.ref, quote=True)
        output += f'<img src="{escaped_url}" alt="{alt}" loading="lazy">'
    return output + f'<a href="{escaped_url}" download>获取图片资源</a>'


def preview(
    source_label: str,
    source_id: str,
    results: dict[str, Result],
    asset_paths: dict[str, dict[str, str]],
    errors: dict[str, str],
) -> str:
    """Render each candidate's elements in the order returned by that candidate."""
    title = escape(source_label)
    lines = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{title} · DOCX 解析预览</title><style>{_STYLE}</style>",
        f"<body><h1>{title}</h1><p>来源标识 <code>{escape(source_id)}</code></p>",
        "<p>按各解析器的输出顺序展示。缩进表示父子关系，位置以包内文件和从零开始的 XML 子节点序号表示。</p>",
    ]
    for index, name in enumerate(dict.fromkeys([*results, *errors])):
        lines.append(f"<section><h2>{escape(name)}</h2>")
        if name in errors:
            lines.append(f'<p class="notice">解析失败 · {escape(errors[name])}</p>')
        result = results.get(name)
        if result is not None:
            for notice in result.notices:
                lines.append(f'<p class="notice">{escape(str(notice))}</p>')
            if not result.elements:
                lines.append("<p>无解析元素。</p>")
            by_ref = {element.ref: element for element in result.elements}
            anchors = {
                element.ref: f"parser-{index}-element-{offset}"
                for offset, element in enumerate(result.elements)
            }
            lines.append("<ol>")
            for offset, element in enumerate(result.elements):
                depth = sum(1 for _ in _ancestors(element, by_ref))
                lines.append(f'<li id="parser-{index}-element-{offset}" style="--depth:{depth}">')
                lines.append(f"<strong>{escape(element.kind)}</strong> · <code>{escape(element.ref)}</code>")
                if element.level is not None:
                    lines.append(f'<span class="meta">级别 {escape(str(element.level))}</span>')
                if element.parent_ref is not None:
                    parent = escape(element.parent_ref)
                    if element.parent_ref in anchors:
                        parent = f'<a href="#{anchors[element.parent_ref]}">{parent}</a>'
                    lines.append(f'<span class="meta">父元素 {parent}</span>')
                if element.locator is None:
                    lines.append('<span class="meta">无原文定位</span>')
                else:
                    loc = element.locator
                    path = "/" + "/".join(str(part) for part in loc.path)
                    location_text = escape(f"{loc.part} · {path} · {loc.ooxml_type}")
                    lines.append(f'<span class="meta">原文位置 <code>{location_text}</code></span>')
                details = [
                    f"{label} {escape(str(value))}"
                    for key, label in _STRUCTURE_DETAILS.items()
                    if (value := element.details.get(key)) is not None
                ]
                if details:
                    lines.append(f'<span class="meta">{" · ".join(details)}</span>')
                if element.text:
                    lines.append(f'<p class="text">{escape(element.text)}</p>')
                if element.kind == "image":
                    lines.append(_image_html(element, asset_paths.get(name, {}), anchors))
                lines.append("</li>")
            lines.append("</ol>")
        lines.append("</section>")
    lines.append("</body></html>")
    return "\n".join(lines)
