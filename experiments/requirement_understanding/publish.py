# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Validate and publish the two local analysis rounds against existing evidence."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from os.path import relpath
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from reqcomp.adapters.parsing.models import ParsedDocument

from models import EvidenceRef, ImageReview, RequirementAnalysis, ReviewDecision, SourceFinding

FILES = {
    "requirements": "requirements.json",
    "business_rules": "business-rules.json",
    "constraints": "constraints.json",
    "acceptance_criteria": "acceptance-criteria.json",
    "questions": "questions.json",
    "conflicts": "conflicts.json",
}
NORMATIVE = ("requirements", "business_rules", "constraints", "acceptance_criteria")
LABELS = {
    "requirements": "需求",
    "business_rules": "业务规则",
    "constraints": "约束",
    "acceptance_criteria": "验收条件",
    "questions": "待确认问题",
    "conflicts": "原文冲突",
}
REVIEW_LABELS = {
    "omission": "遗漏补录",
    "clarification": "待确认",
    "cross_section": "跨章节检查",
    "conflict": "冲突",
    "scope_correction": "范围校正",
    "visual_limit": "视觉证据边界",
}


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


class SourceIndex:
    def __init__(self, source: dict) -> None:
        self.source = source
        parsed_path = Path(source["document_json"])
        parsed_bytes = parsed_path.read_bytes()
        if sha256(parsed_bytes).hexdigest() != source["document_json_sha256"]:
            raise ValueError(f"解析结果已变化：{parsed_path}")
        self.doc = ParsedDocument.model_validate_json(parsed_bytes)
        original = Path(source["original_docx"])
        if sha256(original.read_bytes()).hexdigest() != self.doc.revision.sha256:
            raise ValueError(f"原始 DOCX 与解析修订的摘要不符：{original}")
        if self.doc.revision.id != source["revision_id"] or self.doc.revision.sha256 != source["sha256"]:
            raise ValueError(f"解析结果修订不符：{parsed_path}")
        self.elements = {item.id: item for item in self.doc.elements}
        self.aliases = {f"E{item.order:03d}": item for item in self.doc.elements}
        self.images = {f"I{n:02d}": item for n, item in enumerate(self.doc.asset_occurrences, 1)}
        for asset in self.doc.assets:
            if sha256((parsed_path.parent / asset.path).read_bytes()).hexdigest() != asset.sha256:
                raise ValueError(f"图片与正式解析结果的摘要不符：{asset.path}")

    def evidence(self, ref: str | dict) -> EvidenceRef:
        alias = ref if isinstance(ref, str) else ref["ref"]
        observation = None if isinstance(ref, str) else ref.get("note")
        if alias in self.images:
            item = self.images[alias]
            kind, medium, excerpt = "AssetOccurrence", "image", None
        else:
            item = self.aliases[alias]
            kind, medium, excerpt = "DocumentElement", "text", item.text
            parent = item
            while parent is not None:
                if parent.kind in {"table", "row", "cell"}:
                    medium = "table"
                    break
                parent = self.elements[parent.parent_id] if parent.parent_id else None
        if item.location.revision_id != self.doc.revision.id:
            raise ValueError(f"{alias} 的定位属于其他修订")
        return EvidenceRef(
            target_type=kind, target_id=item.id, document_id=self.doc.document.id,
            revision_id=self.doc.revision.id, source_location=item.location, alias=alias,
            medium=medium, excerpt=excerpt[:200] if excerpt else None, observation=observation,
        )

    def identifier(self, collection: str, key: str) -> str:
        value = json.dumps(["reqcomp-requirement-experiment", self.doc.document.id, collection, key])
        return f"{collection.removesuffix('s').replace('_', '-')}-{uuid5(NAMESPACE_URL, value)}"

    def image_review(self, records: list[dict]) -> list[ImageReview]:
        if Counter(item["ref"] for item in records) != Counter(self.images.keys()):
            raise ValueError(f"视觉审阅未逐个覆盖图片出现位置：{self.doc.revision.filename}")
        return [
            ImageReview(
                evidence=self.evidence({"ref": item["ref"], "note": item["observation"]}),
                observation=item["observation"], role=item["role"],
            )
            for item in records
        ]


def validated_analysis(draft: dict, index: SourceIndex) -> RequirementAnalysis:
    requirement_keys = {item["key"] for item in draft["requirements"]}
    collections = {}
    for collection in FILES:
        records = deepcopy(draft[collection])
        if len({item["key"] for item in records}) != len(records):
            raise ValueError(f"{collection} 中有重复的语义键")
        for record in records:
            related = record.pop("related", [])
            missing = set(related) - requirement_keys
            if missing:
                raise ValueError(f"{record['key']} 引用缺失需求：{missing}")
            evidence = [index.evidence(ref) for ref in record.pop("evidence")]
            record["related_requirements"] = [index.identifier("requirements", key) for key in related]
            record["id"] = index.identifier(collection, record["key"])
            if collection == "conflicts":
                if len({item.target_id for item in evidence}) < 2:
                    raise ValueError(f"{record['key']} 至少需要两个不同的冲突证据")
                record.update(conflicting_evidence=evidence, resolution_status="pending_review")
            else:
                record.update(source_evidence=evidence, status="pending_review")
        collections[collection] = records
    return RequirementAnalysis.model_validate(collections)


def reconciled_draft(draft: dict, changes: list[dict]) -> dict:
    final = deepcopy(draft)
    for change in changes:
        records = final[change["collection"]]
        action = change["action"]
        if action == "add":
            records.append(change["record"])
            continue
        position = next(i for i, item in enumerate(records) if item["key"] == change["key"])
        if action == "amend":
            records[position].update(change["fields"])
        elif action == "remove":
            records.pop(position)
        else:
            raise ValueError(f"未知审查操作：{action}")
    return final


def review_findings(items: list[dict], index: SourceIndex) -> list[SourceFinding]:
    return [
        SourceFinding(
            key=item["key"], kind=item["kind"], description=item["description"],
            provenance=item["provenance"], source_evidence=[index.evidence(ref) for ref in item["evidence"]],
            related_hint=item.get("related_hint"),
        )
        for item in items
    ]


def decisions_for(items: list[dict], index: SourceIndex, known_ids: set[str]) -> list[ReviewDecision]:
    decisions = []
    for row in items:
        affected = [index.identifier(*target.split("/", 1)) for target in row.get("entries", [])]
        if set(affected) - known_ids:
            raise ValueError(f"{row['key']} 引用了未知的审查条目：{row.get('entries')}")
        decisions.append(ReviewDecision(
            key=row["key"], kind=row["kind"], description=row["description"],
            source_evidence=[index.evidence(ref) for ref in row["evidence"]], affected_entries=affected,
        ))
    return decisions


def counts(analysis: RequirementAnalysis) -> dict[str, int]:
    return {name: len(getattr(analysis, name)) for name in FILES}


def evidence_counts(analysis: RequirementAnalysis) -> dict[str, Any]:
    norms = [
        item for name in NORMATIVE for item in getattr(analysis, name) if item.provenance == "Explicit"
    ]
    return {
        "table_normative": sum(any(ref.medium == "table" for ref in item.source_evidence) for item in norms),
        "image_normative": sum(any(ref.medium == "image" for ref in item.source_evidence) for item in norms),
        "image_only_normative": sum(all(ref.medium == "image" for ref in item.source_evidence) for item in norms),
        "table_requirements": sum(
            any(ref.medium == "table" for ref in item.source_evidence) for item in analysis.requirements
            if item.provenance == "Explicit"
        ),
        "image_requirements": sum(
            any(ref.medium == "image" for ref in item.source_evidence) for item in analysis.requirements
            if item.provenance == "Explicit"
        ),
    }


def aliases(refs: list[EvidenceRef]) -> str:
    return "、".join(dict.fromkeys(ref.alias for ref in refs))


def report_lines(
    source: dict, draft: dict, first: RequirementAnalysis, final: RequirementAnalysis,
    review: list[ReviewDecision], visuals: list[ImageReview], limits: list[SourceFinding],
    destination: Path,
) -> list[str]:
    parsed_link = Path(relpath(source["document_json"], destination)).as_posix()
    lines = [
        f"# {Path(source['original_docx']).stem}", "", draft["summary"], "",
        f"原件 SHA-256：`{source['sha256']}`。正式解析修订：`{source['revision_id']}`。", "",
        f"[源元素与插图索引](../inputs/{destination.name}.md) · [正式解析输出]({parsed_link})", "",
        "表格行序、原文及截图均来自输入索引。所有条目当前为待人工审阅，"
        "Explicit 表示出处明确，模型推断不会变为已确认规则。", "",
        "## 两轮结果", "",
        "| 实体 | 第一轮 | 第二轮审查后 |", "| --- | ---: | ---: |",
        *(f"| {LABELS[name]} | {counts(first)[name]} | {counts(final)[name]} |" for name in FILES),
        "",
        "**计数口径**：遗漏按对照原文后补入的独立发现计数。澄清、范围校正和冲突另列。"
        "验收条件的操作步骤属于提取后的验证写法，产品规则仍由相应证据界定。", "",
        "[第一轮结构化快照](round1-extraction.json) · [独立审查与复核决策](round2-review.json)", "",
        "## 第二轮复核发现", "",
    ]
    for decision in review:
        lines.append(
            f"- **{REVIEW_LABELS[decision.kind]}** {decision.description}（{aliases(decision.source_evidence)}）"
        )
    lines.extend(["", "## 待人工确认", ""])
    for question in final.questions:
        lines.append(f"- {question.question} {question.reason}（{aliases(question.source_evidence)}）")
    lines.extend(["", "## 原文冲突", ""])
    for conflict in final.conflicts:
        lines.append(f"- {conflict.description}（{aliases(conflict.conflicting_evidence)}）")
    if not final.conflicts:
        lines.append("现有材料中未识别出达到同一范围、同一状态下不可同时满足条件的冲突。")
    lines.extend(["", "## 逐图观察", ""])
    for image in visuals:
        lines.append(f"- **{image.evidence.alias}** {image.observation}（{image.role}）")
    lines.extend(["", "## 仍无法判定的内容与证据边界", ""])
    for limit in limits:
        lines.append(f"- {limit.description}（{aliases(limit.source_evidence)}）")
    lines.extend(["", "## 结构化结果", ""])
    lines.extend(f"- [{LABELS[name]}]({filename})" for name, filename in FILES.items())
    lines.append("")
    return lines


def main(root: Path) -> None:
    manifest = read_json(root / "inputs.json")
    overview = [
        "# 需求理解实验总览", "",
        "两轮均使用当前模型能力处理本地 OOXML 文档和截图。语义条目由模型提出，"
        "模型校验与证据解析由本地脚本执行。数值表示已提取的条目数量。", "",
        "| 样本 | 需求 | 规则 | 约束 | 验收 | 待确认 | 冲突 | 二轮遗漏 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    explanations, summary = [], {}
    for code, source in manifest.items():
        index = SourceIndex(source)
        round1 = read_json(root / f"round1-{code}.json")
        independent = read_json(root / f"round2-{code}-independent.json")
        reconciliation = read_json(root / f"reconciliation-{code}.json")
        first = validated_analysis(round1, index)
        final = validated_analysis(reconciled_draft(round1, reconciliation["changes"]), index)
        known_ids = {item.id for snapshot in (first, final) for name in FILES for item in getattr(snapshot, name)}
        decisions = decisions_for(reconciliation["decisions"], index, known_ids)
        limits = review_findings(reconciliation["limits"], index)
        first_images = index.image_review(round1["image_review"])
        second_images = index.image_review(independent["image_review"])
        blind_review = review_findings(independent["findings"], index)
        destination = root / code
        destination.mkdir(exist_ok=True)
        final_json = final.model_dump(mode="json")
        for name, filename in FILES.items():
            write_json(destination / filename, final_json[name])
        write_json(destination / "round1-extraction.json", {
            "source": source, "summary": round1["summary"], "counts": counts(first),
            "image_review": [item.model_dump(mode="json") for item in first_images],
            "analysis": first.model_dump(mode="json"),
        })
        review_counts = dict(Counter(item.kind for item in decisions))
        metrics = evidence_counts(final)
        write_json(destination / "round2-review.json", {
            "source": source, "independent_findings": [item.model_dump(mode="json") for item in blind_review],
            "image_review": [item.model_dump(mode="json") for item in second_images],
            "decisions": [item.model_dump(mode="json") for item in decisions],
            "limits": [item.model_dump(mode="json") for item in limits],
            "review_counts": review_counts, "first_counts": counts(first), "final_counts": counts(final),
            "evidence_counts": metrics,
        })
        (destination / "analysis-report.md").write_text("\n".join(
            report_lines(source, round1, first, final, decisions, second_images, limits, destination)
        ), encoding="utf-8")
        label = Path(source["original_docx"]).stem
        final_counts = counts(final)
        overview.append(
            f"| [{label}]({code}/analysis-report.md) | "
            + " | ".join(str(final_counts[name]) for name in FILES)
            + f" | {review_counts.get('omission', 0)} |"
        )
        explanations.extend([
            f"### {label}", "", round1["summary"], "",
            "第一轮 " + "，".join(
                f"{count} 条{LABELS[name]}" + ("候选" if name == "conflicts" else "")
                for name, count in counts(first).items()
            ) + "。", "",
            f"共审读 {len(second_images)} 次截图出现。图片支撑 {metrics['image_requirements']} 条需求、"
            f"{metrics['image_normative']} 条明确需求类条目，表格文字支撑 {metrics['table_requirements']} 条需求、"
            f"{metrics['table_normative']} 条明确需求类条目。仅图片举证 {metrics['image_only_normative']} 条。", "",
            f"仍有 {final_counts['questions']} 个待确认问题和 {final_counts['conflicts']} 项待处理的原文冲突。"
            "逐项原文证据和状态见文档报告。", "",
            *(f"- **{REVIEW_LABELS[item.kind]}** {item.description}（{aliases(item.source_evidence)}）"
              for item in decisions if item.kind in {"omission", "conflict"}),
            *(f"- **仍待核定** {item.description}（{aliases(item.source_evidence)}）"
              for item in limits if item.kind == "question"),
            "",
        ])
        summary[code] = {
            "source": source, "first_round": counts(first), "final": final_counts,
            "review": review_counts, "images_read": len(second_images), "evidence": metrics,
        }

    overview.extend([
        "", "证据贡献按**唯一最终条目**统计，限 Explicit 的需求、规则、约束、验收条件。"
        "同一条可能同时有图片和表格证据，两项数字不能相加。"
        "这批文档以表格为需求变更单容器，表格数字反映承载在表格里的文字。"
        "图片还通过各文档的独立审查记录来说明补充了哪些信息。", "", "## 分文档说明", "",
        *explanations,
    ])
    (root / "overview.md").write_text("\n".join(overview), encoding="utf-8")
    write_json(root / "overview.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path("data/requirement-understanding/v0.2"))
    main(parser.parse_args().root)
