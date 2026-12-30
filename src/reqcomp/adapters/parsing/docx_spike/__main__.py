# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Run the three DOCX adapters against all samples in a fixture tree."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from platform import python_version, system
from time import perf_counter
from typing import Any

from .audit import audit, preview
from .candidates import parse_docling, parse_python_docx
from .model import Result
from .ooxml import parse_ooxml

PARSERS = {
    "ooxml": parse_ooxml,
    "python-docx": parse_python_docx,
    "docling": parse_docling,
}


def discover_samples(root: Path) -> list[Path]:
    def report_error(error: OSError) -> None:
        raise error

    return sorted(
        (
            Path(directory) / name
            for directory, _, names in os.walk(root, onerror=report_error)
            for name in names
            if Path(name).suffix.lower() == ".docx"
        ),
        key=lambda path: path.relative_to(root).as_posix(),
    )


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def store_native(directory: Path, data: Any, files: dict[str, bytes]) -> None:
    write_json(directory / "native.json", data)
    for name, payload in files.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or "\\" in name or ":" in name:
            raise ValueError(f"Unsupported native artifact path {name!r}")
        path = directory / "native" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def store_assets(
    directory: Path, results: dict[str, Result]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    assets: dict[str, dict[str, Any]] = {}
    paths: dict[str, dict[str, str]] = {}
    for parser, result in results.items():
        paths[parser] = {}
        for asset in result.assets:
            asset_id = asset.id
            if asset_id not in assets:
                suffix = asset.extension.lower().lstrip(".")
                if not re.fullmatch(r"[a-z0-9]{1,12}", suffix):
                    suffix = "bin"
                filename = f"assets/{asset_id.split(':', 1)[1]}.{suffix}"
                path = directory / filename
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(asset.data)
                assets[asset_id] = {
                    "path": filename,
                    "size": len(asset.data),
                    "observations": [],
                }

            observation = {
                "parser": parser,
                "part": asset.part,
                "media_type": asset.media_type,
            }
            entry = assets[asset_id]
            if observation not in entry["observations"]:
                entry["observations"].append(observation)
            paths[parser][asset_id] = entry["path"]
    return assets, paths


def version_of(distribution: str) -> str | None:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return None


def run_sample(path: Path, source_root: Path, directory: Path) -> dict[str, Any]:
    relative_path = path.relative_to(source_root).as_posix()
    before_hash = digest(path)
    source = {
        "id": f"sha256:{before_hash}",
        "relative_path": relative_path,
        "size": path.stat().st_size,
    }
    write_json(directory / "source.json", source)
    results: dict[str, Result] = {}
    errors: dict[str, str] = {}
    timings: dict[str, float] = {}
    for name, parse in PARSERS.items():
        candidate_dir = directory / name
        candidate_dir.mkdir()
        started = perf_counter()

        def save_native(data: Any, files: dict[str, bytes]) -> None:
            store_native(candidate_dir, data, files)

        try:
            result = parse(path, save_native=save_native)
            if not (candidate_dir / "native.json").is_file():
                save_native(result.native, result.native_files)
            results[name] = result
        except Exception as error:
            errors[name] = f"{type(error).__name__}: {error}"
            write_json(candidate_dir / "error.json", {"error": errors[name]})
        finally:
            timings[name] = round(perf_counter() - started, 3)

    try:
        verified = digest(path) == before_hash
    except OSError as error:
        verified = False
        errors["source"] = f"无法复核原件：{error}"
    if not verified and "source" not in errors:
        errors["source"] = "解析前后原文件摘要不一致，这份结果不能用作可靠对照"

    assets, asset_paths = store_assets(directory, results)
    write_json(
        directory / "normalized.json",
        {
            "schema_version": 1,
            "source": source,
            "original_bytes_verified": verified,
            "assets": assets,
            "parsers": {
                name: {
                    "native": f"{name}/native.json",
                    "elements": [
                        {"order": order, **asdict(element)}
                        for order, element in enumerate(result.elements)
                    ],
                }
                for name, result in results.items()
            },
        },
    )
    diagnostics = audit(results, errors)
    diagnostics.update(source=source, original_bytes_verified=verified, elapsed_seconds=timings)
    write_json(directory / "diagnostics.json", diagnostics)
    (directory / "diagnostics.md").write_text(
        sample_report(diagnostics), encoding="utf-8"
    )
    (directory / "preview.html").write_text(
        preview(relative_path, source["id"], results, asset_paths, errors),
        encoding="utf-8",
    )
    return diagnostics


def stats_rows(diagnostics: dict[str, Any]) -> list[str]:
    rows = [
        "| 解析器 | 段落 | 标题（层级） | 表格 | 图片出现 | 资源 | 未识别 | 无原件定位 |",
        "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in PARSERS:
        if name not in diagnostics["parsers"]:
            rows.append(f"| {name} | 失败 | — | — | — | — | — | — |")
            continue
        item = diagnostics["parsers"][name]
        counts = item["counts"]
        levels = ", ".join(f"{level}×{count}" for level, count in item["headings_by_level"].items())
        rows.append(
            f"| {name} | {counts['paragraphs']} | {counts['headings']} ({levels or '—'}) | "
            f"{counts['tables']} | {counts['images']} | {counts['assets']} | "
            f"{counts['unknown']} | {counts['unlocated']} |"
        )
    return rows


def sample_report(diagnostics: dict[str, Any]) -> str:
    source = diagnostics["source"]
    lines = [
        "# DOCX 样本诊断",
        "",
        f"原始文件 `{source['relative_path']}`",
        "",
        f"文件摘要 `{source['id']}`",
        "",
        f"原件字节复核 {'一致' if diagnostics['original_bytes_verified'] else '未通过'}。",
        "",
        *stats_rows(diagnostics),
        "",
        "段落计数合计正文段落、标题及列表段落，包括可见于预览的子结构。"
        "不同解析器的元素建模粒度可能不同，计数与下方定位、文本和结构证据一起解读。",
        "",
        "## 定位、文本与原始顺序",
        "",
        "| 解析器 | 原件位置相符 | 文本单元相符 | 正文顶层顺序 | 段落顺序 | 图片字节相符（按出现） |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, comparison in diagnostics["comparisons"].items():
        locations = comparison["locator_coverage"]
        text = comparison["text_unit_match"]
        block_order = comparison["top_level_order"]
        paragraph_order = comparison["paragraph_order"]
        images = comparison["image_digest_overlap"]
        lines.append(
            f"| {name} | {locations['matched']}/{locations['baseline_unique']} | "
            f"{text['matched']}/{text['baseline_units']} | "
            f"{block_order['matched_in_order']}/{block_order['distinct_shared_blocks']} | "
            f"{paragraph_order['matched_in_order']}/{paragraph_order['distinct_shared_blocks']} | "
            f"{images['matched_occurrences']}/{images['baseline_occurrences']} |"
        )
    lines.extend(
        [
            "",
            "对照数据以本次 OOXML 直接解析作检查基线。"
            "顺序分母是两边各自唯一的共同项，少于两项时证据不足。"
            "段落顺序涵盖表格单元格内的段落。",
            "",
            "## 功能边界与异常",
            "",
        ]
    )
    for name, item in diagnostics["parsers"].items():
        lines.extend([f"### {name}", ""])
        lines.extend(f"- {notice}" for notice in item["notices"])
        if not item["notices"]:
            lines.append("- 本次运行未报告适配器警告。")
        lines.append("")
    for name, error in diagnostics["errors"].items():
        lines.append(f"- {name} 失败 · {error}")

    lines.extend(
        [
            "",
            "[人工结构预览](preview.html) · [统一结构](normalized.json) · [完整诊断数据](diagnostics.json)",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, default=Path("tests/fixtures/docx"))
    parser.add_argument("--out", type=Path, default=Path("data/docx-spike"))
    args = parser.parse_args(argv)

    source_root = args.samples.resolve()
    if not source_root.is_dir():
        print(f"缺少 DOCX 测试样本目录：{source_root}", file=sys.stderr)
        return 2
    try:
        samples = discover_samples(source_root)
    except OSError as error:
        print(f"无法遍历 DOCX 测试样本目录：{error}", file=sys.stderr)
        return 2
    if not samples:
        print(f"样本目录及其子目录中没有 DOCX 文件：{source_root}", file=sys.stderr)
        return 2
    out = args.out.resolve()
    if out.is_relative_to(source_root):
        parser.error("实验输出目录必须位于样本目录之外")

    out.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=out))
    print(f"样本 {len(samples)} 份，实验目录 {run}", flush=True)
    manifest = {
        "run_id": run.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sample_root": str(source_root),
        "environment": {
            "platform": system(),
            "python": python_version(),
            "docling-slim": version_of("docling-slim"),
            "python-docx": version_of("python-docx"),
        },
        "samples": [],
    }
    lines = [
        "# DOCX 解析实验结果",
        "",
        f"样本数 {len(samples)}。环境 {system()} / Python {python_version()}。"
        f"Docling {manifest['environment']['docling-slim']}，"
        f"python-docx {manifest['environment']['python-docx']}。",
        "",
        "每份样本的诊断和统一输出均记录原件相对路径、字节摘要和原件复核结果。",
        "",
    ]
    failed = False
    for index, path in enumerate(samples, 1):
        directory = run / f"sample-{index:03d}"
        directory.mkdir()
        relative_path = path.relative_to(source_root).as_posix()
        print(f"[{index}/{len(samples)}] {relative_path}", flush=True)
        try:
            diagnostics = run_sample(path, source_root, directory)
        except Exception as error:
            failed = True
            failure = {"relative_path": relative_path, "error": f"{type(error).__name__}: {error}"}
            write_json(directory / "failure.json", failure)
            manifest["samples"].append({"directory": directory.name, **failure})
            lines.extend(
                [
                    f"## 样本 {index} · {relative_path}",
                    "",
                    f"实验产物生成失败。[失败详情]({directory.name}/failure.json)",
                    "",
                ]
            )
            print(f"样本 {index} 失败：{failure['error']}", file=sys.stderr)
            continue

        failed |= bool(diagnostics["errors"])
        manifest["samples"].append(
            {
                "directory": directory.name,
                "source": diagnostics["source"],
                "original_bytes_verified": diagnostics["original_bytes_verified"],
                "errors": diagnostics["errors"],
            }
        )
        lines.extend(
            [
                f"## 样本 {index} · {relative_path}",
                "",
                *stats_rows(diagnostics),
                "",
                f"[诊断报告]({directory.name}/diagnostics.md) · "
                f"[结构预览]({directory.name}/preview.html) · "
                f"[统一 JSON]({directory.name}/normalized.json)",
                "",
            ]
        )
    write_json(run / "manifest.json", manifest)
    (run / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"实验汇总 {run / 'report.md'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
