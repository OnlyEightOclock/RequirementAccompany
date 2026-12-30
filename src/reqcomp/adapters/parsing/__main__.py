# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Parse one DOCX and export a local structure snapshot and preview."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .export import export_failure, export_result
from .models import ParseFailure
from .ooxml import OoxmlDocxParser


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, metavar="SOURCE", help="待解析的 DOCX 文件")
    parser.add_argument("--out", type=Path, required=True, metavar="DIRECTORY", help="新建或空的输出目录")
    parser.add_argument("--document-id", metavar="ID", help="指定逻辑文档 ID")
    args = parser.parse_args(argv)

    try:
        try:
            result = OoxmlDocxParser().parse(args.source, document_id=args.document_id)
        except ParseFailure as failure:
            output = export_failure(failure, args.out, source_name=args.source.name)
            print(f"DOCX 解析失败，诊断已保存到 {output / 'diagnostics.json'}", file=sys.stderr)
            return 1
        output = export_result(result, args.out)
    except (OSError, ValueError) as failure:
        print(f"DOCX 导出失败：{failure}", file=sys.stderr)
        return 1

    print(f"DOCX 已导出到 {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
