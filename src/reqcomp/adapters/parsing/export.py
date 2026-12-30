# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Write a self-contained snapshot of a DOCX parse."""

from __future__ import annotations

import json
import ntpath
import os
import re
import stat
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from html import escape
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

from .models import ParseFailure, ParseResult


_STYLES = """
body { margin: 2rem auto; padding: 0 1rem; max-width: 76rem; color: #202532;
       font: 1rem/1.55 system-ui, sans-serif; background: #f6f7f9; }
h1, h2, h3, h4, h5, h6 { line-height: 1.25; overflow-wrap: anywhere; }
code, pre { overflow-wrap: anywhere; }
pre { white-space: pre-wrap; margin: .5rem 0; }
a { color: #184a87; }
.story { margin: 1.5rem 0; }
.element { margin: .6rem 0; padding: .45rem .7rem; border-left: 3px solid #b9c8dc;
           background: #fff; min-width: 0; }
.children { margin-left: .55rem; }
.element.table, .element.row, .element.cell { border-left-color: #668891; }
.element-title { display: block; color: #405075; font-size: .85rem; }
.document-text { white-space: pre-wrap; overflow-wrap: anywhere; margin: .35rem 0; }
.metadata { color: #404953; font-size: .85rem; }
details { margin: .25rem 0; }
summary { cursor: pointer; }
figure { margin: .6rem 0; }
img { max-width: 100%; max-height: 36rem; object-fit: contain; height: auto; }
"""

_KIND_LABELS = {
    "body": "正文", "paragraph": "段落", "heading": "标题", "table": "表格",
    "row": "表格行", "cell": "单元格", "table_row": "表格行", "table_cell": "单元格",
    "image": "图片", "attachment": "附件", "drawing": "绘图", "header": "页眉", "footer": "页脚",
    "footnote": "脚注", "endnote": "尾注", "comment": "批注", "textbox": "文本框",
}


def _path_stat(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    reparse_point = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    if stat.S_ISLNK(info.st_mode) or reparse_point:
        raise ValueError(f"输出路径不能经过符号链接或重解析点：{path}")
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"输出路径必须是目录：{path}")
    return info


def _check_destination(destination: Path, *, create_parents: bool = False) -> os.stat_result | None:
    for parent in reversed(destination.parents):
        if _path_stat(parent) is None:
            if not create_parents:
                raise ValueError(f"输出目录的上级目录已不存在：{parent}")
            parent.mkdir(exist_ok=True)
            _path_stat(parent)

    info = _path_stat(destination)
    if info is not None and (destination == destination.parent or any(destination.iterdir())):
        raise ValueError(f"输出目录必须为空或尚未创建：{destination}")
    return info


@contextmanager
def _staged_output(destination: Path) -> Iterator[tuple[Path, Path]]:
    if ".." in destination.parts:
        raise ValueError(f"输出路径不能包含上级目录跳转：{destination}")
    destination = destination.absolute()
    if os.name == "nt" and (
        destination.anchor.startswith(("\\\\?\\", "\\\\.\\"))
        or any(_windows_reserved(part) for part in destination.parts[1:])
    ):
        raise ValueError(f"输出路径包含保留名称或字符：{destination}")
    original = _check_destination(destination, create_parents=True)
    with TemporaryDirectory(prefix=".reqcomp-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "snapshot"
        staged.mkdir()
        yield staged, destination
        current = _check_destination(destination)
        if (original is None) != (current is None) or (
            original is not None and current is not None and not os.path.samestat(original, current)
        ):
            raise ValueError(f"导出期间输出目录发生变化：{destination}")

        # On Windows a directory rename requires the destination to be absent.
        if os.name == "nt" and current is not None:
            destination.rmdir()
            try:
                staged.rename(destination)
            except OSError:
                try:
                    destination.mkdir()
                except OSError:
                    pass
                raise
        else:
            staged.rename(destination)


def _windows_reserved(part: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return part.endswith((".", " ")) or ":" in part or PureWindowsPath(part).is_reserved()


def _asset_path(value: str) -> tuple[str, ...]:
    parts = tuple(value.split("/"))
    if len(parts) < 2 or parts[0] != "assets" or any(
        not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part)
        or _windows_reserved(part)
        for part in parts
    ):
        raise ValueError(f"不安全的附件路径：{value!r}")
    return parts


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _html(title: str, content: str) -> str:
    return (
        '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "img-src 'self' file:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">\n"
        f"<title>{escape(title)}</title>\n<style>{_STYLES}</style>\n</head>\n"
        f"<body>\n{content}\n</body>\n</html>\n"
    )


def _details(title: str, value: Any) -> str:
    serialized = json.dumps(value, ensure_ascii=False, indent=2)
    return f"<details><summary>{escape(title)}</summary><pre>{escape(serialized)}</pre></details>"


def _location(location: dict, *, with_type: bool = False) -> str:
    if not location:
        return ""
    route = "/".join(map(str, location.get("path") or ()))
    address = escape(str(location.get("part") or ""))
    if route:
        address += f" · {escape(route)}"
    if with_type and location.get("ooxml_type"):
        address += f' · {escape(str(location["ooxml_type"]))}'
    return f"<code>{address}</code>"


def _diagnostics(items: list[dict]) -> str:
    counts = Counter(item["severity"] for item in items)
    breakdown = "、".join(f"{escape(severity)} {count}" for severity, count in sorted(counts.items()))
    lines = ["<section><h2>解析诊断</h2>"]
    if items:
        lines.append(f"<p>共 {len(items)} 条（{breakdown}）</p><ul>")
        for item in items:
            severity = escape(str(item["severity"]))
            code = escape(str(item["code"]))
            message = escape(str(item["message"]))
            position = _location(item.get("location") or {}) or escape(str(item.get("part") or ""))
            lines.append(f"<li><strong>{severity}</strong> <code>{code}</code> {message} {position}</li>")
        lines.append("</ul>")
    else:
        lines.append("<p>没有诊断记录。</p>")
    lines.append('<p><a href="diagnostics.json" download>下载诊断 JSON</a></p></section>')
    return "\n".join(lines)


def _format_run(text: str, formatting: dict) -> str:
    result = escape(text)
    if formatting.get("bold") is True:
        result = f"<strong>{result}</strong>"
    if formatting.get("italic") is True:
        result = f"<em>{result}</em>"
    if formatting.get("underline") not in (None, False, "none", "0"):
        result = f"<u>{result}</u>"
    if formatting.get("strike") is True or formatting.get("double_strike") is True:
        result = f"<s>{result}</s>"
    if formatting.get("highlight") not in (None, False, "none"):
        result = f"<mark>{result}</mark>"
    color = formatting.get("color")
    if isinstance(color, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", color):
        result = f'<span style="color: #{color}">{result}</span>'
    return result


def _element_text(element: dict, anchors: list[dict]) -> str:
    text = element.get("text")
    if text is None:
        return ""
    runs = element.get("runs") or []
    if not runs or "".join(run["text"] for run in runs) != text:
        runs = [{"text": text, "formatting": {}}]
    anchored = sorted(
        (item for item in anchors if item["offset"] is not None and 0 <= item["offset"] <= len(text)),
        key=lambda item: item["offset"],
    )
    fragments = []
    anchor_index = 0
    start = 0
    for run in runs:
        segment = run["text"]
        end = start + len(segment)
        cursor = 0
        while anchor_index < len(anchored) and anchored[anchor_index]["offset"] <= end:
            occurrence = anchored[anchor_index]
            split = occurrence["offset"] - start
            fragments.append(_format_run(segment[cursor:split], run["formatting"]))
            target = escape(quote(occurrence["element_id"], safe=""), quote=True)
            fragments.append(f'<a href="#{target}">［查看附件位置］</a>')
            cursor = split
            anchor_index += 1
        fragments.append(_format_run(segment[cursor:], run["formatting"]))
        start = end
    body = "".join(fragments)
    numbering = element.get("numbering") or {}
    label = numbering.get("label")
    if label:
        separator = {"tab": "\t", "space": " ", "nothing": ""}.get(numbering.get("suffix"), " ")
        body = f"<strong>{escape(str(label))}</strong>{separator}{body}"
    level = element.get("heading_level")
    tag = f"h{max(1, min(level, 6))}" if isinstance(level, int) else "p"
    alignment = (element.get("formatting") or {}).get("alignment")
    style = f' style="text-align: {alignment}"' if alignment in ("left", "right", "center", "justify") else ""
    return f'<{tag} class="document-text"{style}>{body}</{tag}>'


def _table_position(details: dict) -> str:
    positions = []
    for key, label in (("grid_columns", "网格列数"), ("row_index", "行"), ("grid_start", "起始列"),
                       ("grid_span", "跨列数"), ("grid_before", "行前空列"), ("grid_after", "行后空列")):
        value = details.get(key)
        if isinstance(value, int):
            shown = value + 1 if key in ("row_index", "grid_start") else value
            positions.append(f"{label} {shown}")
    for axis, label in (("h", "横向合并"), ("v", "纵向合并")):
        value = details.get(f"{axis}_merge")
        if value:
            status = {"restart": "起始", "continue": "延续"}.get(value, escape(str(value)))
            origin = details.get(f"{axis}_merge_origin_id")
            if origin:
                status = f'<a href="#{escape(quote(origin), quote=True)}">{status}（查看起始单元格）</a>'
            positions.append(f"{label} {status}")
    if positions:
        return f'<p class="metadata">{" · ".join(positions)}</p>'
    return ""


def _asset_link(asset: dict, *, show_image: bool = False) -> str:
    url = escape(quote(asset["path"], safe="/"), quote=True)
    media = asset["media_type"] or "application/octet-stream"
    label = escape(f'附件 · {media} · {asset["size_bytes"]} 字节')
    linked = f'<a href="{url}" download>{label}</a>'
    if show_image and asset["_inline"]:
        return f'<figure><img src="{url}" alt="文档内嵌图片"><figcaption>{linked}</figcaption></figure>'
    return f"<p>{linked}</p>"


def _element_preview(element: dict, attachments: list[dict], anchors: list[dict], assets: dict[str, dict]) -> str:
    kind = str(element["kind"])
    label = escape(_KIND_LABELS.get(kind, kind))
    number = escape(str(element["order"]))
    element_id = escape(str(element["id"]), quote=True)
    css_kind = escape(kind, quote=True)
    location = element.get("location") or {}
    lines = [
        f'<section class="element {css_kind}" id="{element_id}">',
        f'<span class="element-title">{number} · {label} {_location(location, with_type=True)}</span>',
        _element_text(element, anchors),
        _table_position(element.get("details") or {}) if kind in ("table", "row", "cell", "table_row", "table_cell") else "",
    ]
    metadata = {
        name: element[name]
        for name in ("location", "details", "formatting", "numbering", "runs")
        if element.get(name)
    }
    if metadata:
        lines.append(_details("原文位置与结构属性", metadata))
    for occurrence in attachments:
        primary = occurrence.get("asset_id")
        referenced = [item.get("asset_id") for item in occurrence.get("references", [])]
        for asset_id in dict.fromkeys((primary, *referenced)):
            if asset_id in assets:
                lines.append(_asset_link(assets[asset_id], show_image=asset_id == primary))
        lines.append(_details("附件引用与锚点", occurrence))
    return "\n".join(lines)


def _story_label(part: str) -> str:
    name = part.rsplit("/", 1)[-1]
    if name == "document.xml":
        return "正文"
    for prefix, label in (("header", "页眉"), ("footer", "页脚"), ("footnotes", "脚注"),
                          ("endnotes", "尾注"), ("comments", "批注")):
        if name.startswith(prefix):
            return label
    return "文档部件"


def _render_document(document: dict, assets: dict[str, dict]) -> str:
    by_parent = defaultdict(list)
    by_part = defaultdict(list)
    occurrences = defaultdict(list)
    anchors = defaultdict(list)
    elements = sorted(document["elements"], key=lambda element: element["order"])
    element_ids = {element["id"] for element in elements}
    for element in elements:
        parent = element.get("parent_id")
        if parent in element_ids:
            by_parent[parent].append(element)
        else:
            by_part[(element.get("location") or {}).get("part") or ""].append(element)
    for occurrence in document["asset_occurrences"]:
        occurrences[occurrence["element_id"]].append(occurrence)
        if occurrence["paragraph_id"] != occurrence["element_id"]:
            anchors[occurrence["paragraph_id"]].append(occurrence)

    revision = document["revision"]
    title = revision["filename"]
    lines = [
        f"<header><h1>{escape(title)}</h1>",
        f'<p class="metadata">修订 <code>{escape(str(revision["id"]))}</code> · '
        f'SHA-256 <code>{escape(revision["sha256"])}</code></p>',
        f'<p>共 {len(elements)} 个元素、{len(assets)} 份附件。 '
        '<a href="document.json" download>下载结构 JSON</a></p></header>',
        _diagnostics(document["diagnostics"]),
        "<main>",
    ]
    for part, roots in by_part.items():
        lines.append(f'<section class="story"><h2>{_story_label(part)} <code>{escape(part)}</code></h2>')
        pending = list(reversed(roots))
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                lines.append(item)
                continue
            element_id = item["id"]
            lines.append(_element_preview(item, occurrences[element_id], anchors[element_id], assets))
            children = by_parent[element_id]
            if children:
                lines.append('<div class="children">')
                pending.append("</div></section>")
                pending.extend(reversed(children))
            else:
                lines.append("</section>")
        lines.append("</section>")
    lines.append("</main>")
    return _html(title, "\n".join(lines))


def _is_raster(media_type: str | None, content: bytes) -> bool:
    signatures = {
        "image/png": (b"\x89PNG\r\n\x1a\n",),
        "image/jpeg": (b"\xff\xd8\xff",),
        "image/gif": (b"GIF87a", b"GIF89a"),
        "image/bmp": (b"BM",),
    }
    if media_type == "image/webp":
        return content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    return content.startswith(signatures.get(media_type, ()))


def export_result(result: ParseResult, destination: Path) -> Path:
    """Publish a complete parse snapshot into a new or empty directory."""
    document = result.structure.model_dump(mode="json")
    with _staged_output(destination) as (staged, published):
        (staged / "assets").mkdir()
        preview_assets = {}
        exported_paths = set()
        for asset in document["assets"]:
            parts = _asset_path(asset["path"])
            canonical = asset["path"].casefold()
            if canonical in exported_paths:
                raise ValueError(f'附件输出路径重复：{asset["path"]}')
            exported_paths.add(canonical)
            content = result.asset_bytes.get(asset["id"])
            if content is None or len(content) != asset["size_bytes"] or sha256(content).hexdigest() != asset["sha256"]:
                raise ValueError(f'附件内容与元数据不匹配：{asset["id"]}')
            output = staged.joinpath(*parts)
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("xb") as file:
                file.write(content)
            preview_assets[asset["id"]] = {**asset, "_inline": _is_raster(asset["media_type"], content)}

        _write_json(staged / "document.json", document)
        _write_json(staged / "diagnostics.json", {"status": "ok", "diagnostics": document["diagnostics"]})
        (staged / "preview.html").write_text(_render_document(document, preview_assets), encoding="utf-8")
    return published


def export_failure(failure: ParseFailure, destination: Path, *, source_name: str) -> Path:
    """Publish parse diagnostics and their readable preview after a failed parse."""
    diagnostics = [item.model_dump(mode="json") for item in failure.diagnostics]
    with _staged_output(destination) as (staged, published):
        _write_json(staged / "diagnostics.json", {
            "status": "failed",
            "source_filename": source_name,
            "source_sha256": failure.source_sha256,
            "diagnostics": diagnostics,
        })
        report = f"<h1>DOCX 解析失败</h1><p>来源文件：{escape(source_name)}</p>{_diagnostics(diagnostics)}"
        (staged / "preview.html").write_text(_html("DOCX 解析失败", report), encoding="utf-8")
    return published
