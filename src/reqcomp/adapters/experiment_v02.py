# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Convert the published v0.2 experiment into local formal-domain JSON snapshots."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, TypeAdapter

from reqcomp.adapters.parsing.domain import source_targets
from reqcomp.adapters.parsing.models import ParsedDocument
from reqcomp.core.domain.models import (
    AnalysisArtifact, AnalysisRun, DocumentRevision, EntityKind, Evidence, EvidenceLink,
    EvidenceRelation, EvidenceTarget, NonEmpty, ParseSnapshot, Project, Provenance,
    RelativePath, ReviewStatus, Revision, RevisionRef, SourceDocument, SourceLocation,
    TargetType, TextSpan, UnitInterval,
)
from reqcomp.core.domain.review import ProjectDomain

COLLECTIONS = {
    "requirements": ("requirements.json", EntityKind.REQUIREMENT),
    "business_rules": ("business-rules.json", EntityKind.RULE),
    "constraints": ("constraints.json", EntityKind.CONSTRAINT),
    "acceptance_criteria": ("acceptance-criteria.json", EntityKind.ACCEPTANCE),
    "questions": ("questions.json", EntityKind.QUESTION),
    "conflicts": ("conflicts.json", EntityKind.CONFLICT),
}
DEFAULT_INPUT = Path("data/requirement-understanding/v0.2")
_revision_type = TypeAdapter(Revision)
_relative_path = TypeAdapter(RelativePath)


def _stable_id(prefix: str, *parts: str) -> str:
    return f"{prefix}-{uuid5(NAMESPACE_URL, json.dumps(parts, ensure_ascii=False))}"


class LegacyCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: TargetType
    target_id: NonEmpty
    document_id: NonEmpty
    revision_id: NonEmpty
    source_location: SourceLocation
    alias: NonEmpty
    medium: Literal["text", "table", "image"]
    excerpt: str | None = None
    observation: NonEmpty | None = None


class IdMapping(BaseModel):
    source_file: RelativePath
    row: int
    legacy_id: NonEmpty
    legacy_key: NonEmpty
    legacy_provenance: NonEmpty
    legacy_status: NonEmpty
    legacy_confidence: UnitInterval | None = None
    target: RevisionRef


class Diagnostic(BaseModel):
    code: str
    source_file: RelativePath
    message: str
    row: int | None = None
    evidence_index: int | None = None


class UnmappedCitations(BaseModel):
    source_file: RelativePath
    row: int
    citations: tuple[EvidenceLink, ...]


class ConversionReport(BaseModel):
    input_entries: dict[str, int]
    output_entries: dict[str, int]
    input_citations: int
    converted_citations: int
    unique_evidence: int
    citation_media: dict[str, int]
    diagnostics: list[Diagnostic]
    unmapped_citations: list[UnmappedCitations]
    limitations: dict[str, int]


class ConvertedSample(BaseModel):
    schema_version: Literal[1] = 1
    initial_review_status: Literal[ReviewStatus.PENDING] = ReviewStatus.PENDING
    project: Project
    document: SourceDocument
    document_revision: DocumentRevision
    parse_snapshot: ParseSnapshot
    analysis_run: AnalysisRun
    revisions: tuple[Revision, ...]
    evidence: tuple[Evidence, ...]
    id_map: tuple[IdMapping, ...]
    report: ConversionReport


def _workspace_path(workspace: Path, value: str) -> Path:
    path = (workspace / _relative_path.validate_python(value)).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError(f"archive path escapes the workspace: {value}")
    return path


def _register_source(workspace: Path, source: dict, project: Project):
    parsed_path = _workspace_path(workspace, source["document_json"])
    source_path = _workspace_path(workspace, source["original_docx"])
    parsed_bytes = parsed_path.read_bytes()
    digest = sha256(parsed_bytes).hexdigest()
    if digest != source["document_json_sha256"]:
        raise ValueError(f"parsed snapshot digest does not match inputs.json: {parsed_path}")
    parsed = ParsedDocument.model_validate_json(parsed_bytes)
    original = source_path.read_bytes()
    if (parsed.document.id != parsed.revision.document_id
            or parsed.revision.id != source["revision_id"]
            or parsed.revision.sha256 != source["sha256"]
            or sha256(original).hexdigest() != parsed.revision.sha256
            or len(original) != parsed.revision.size_bytes):
        raise ValueError(f"original and parsed revision do not match inputs.json: {source_path}")
    for asset in parsed.assets:
        path = _workspace_path(workspace, (parsed_path.parent / asset.path).relative_to(workspace).as_posix())
        if sha256(path.read_bytes()).hexdigest() != asset.sha256:
            raise ValueError(f"asset digest does not match parsed snapshot: {path}")
    document = SourceDocument(id=parsed.document.id, title=parsed.revision.filename, project_id=project.id)
    revision = DocumentRevision(**parsed.revision.model_dump(), original_path=source["original_docx"])
    snapshot = ParseSnapshot(
        id=_stable_id("parse", revision.id, digest), document_revision_id=revision.id,
        adapter="ooxml", artifact_path=source["document_json"], artifact_sha256=digest,
    )
    return document, revision, snapshot, source_targets(parsed)


def _citation(
    raw: object, targets: dict[str, EvidenceTarget], snapshot: ParseSnapshot, domain: ProjectDomain,
) -> tuple[Evidence, EvidenceLink, str]:
    citation = LegacyCitation.model_validate(raw)
    target = targets.get(citation.alias)
    if target is None or (target.target_id, target.target_type) != (citation.target_id, citation.target_type):
        raise ValueError("legacy alias does not match the target ID and type")
    medium = "image" if target.target_type == TargetType.OCCURRENCE else "table" if target.table else "text"
    if citation.medium != medium:
        raise ValueError("legacy medium does not match target structure")
    span = None
    if citation.excerpt and target.text and target.text.startswith(citation.excerpt):
        span = TextSpan(start=0, end=len(citation.excerpt))
    evidence = Evidence(
        id=_stable_id("evidence", domain.project.id, snapshot.id, target.target_type,
                      target.target_id, citation.excerpt or ""),
        project_id=domain.project.id, document_id=citation.document_id,
        document_revision_id=citation.revision_id, parse_snapshot_id=snapshot.id,
        target_type=citation.target_type, target_id=citation.target_id, location=citation.source_location,
        excerpt=citation.excerpt, text_span=span, table=target.table,
    )
    domain.sources.check_reference(evidence)
    # The experiment annotated evidence for whole entries, without per-claim support labels.
    link = EvidenceLink(evidence_id=evidence.id, relationship=EvidenceRelation.CONTEXT,
                        note=citation.observation, source_alias=citation.alias)
    return evidence, link, medium


def _artifacts(workspace: Path, root: Path, code: str) -> tuple[AnalysisArtifact, ...]:
    paths = [root / name for name in (
        "inputs.json", "overview.json", "overview.md", f"inputs/{code}.md",
        f"round1-{code}.json", f"round2-{code}-independent.json", f"reconciliation-{code}.json",
    )]
    paths.extend(root / code / name for name in (
        "analysis-report.md", "round1-extraction.json", "round2-review.json",
        *(name for name, _ in COLLECTIONS.values()),
    ))
    return tuple(AnalysisArtifact(path=path.relative_to(workspace).as_posix(),
                                  sha256=sha256(path.read_bytes()).hexdigest()) for path in paths)


def _metadata(raw: dict, kind: EntityKind) -> dict:
    if kind == EntityKind.REQUIREMENT:
        return {"title": raw["title"]}
    if kind == EntityKind.QUESTION:
        return {"reason": raw["reason"]}
    if kind == EntityKind.ACCEPTANCE:
        return {"verification_method": {
            "id": "verification-method", "text": raw["verification_method"],
            "provenance": Provenance.PROPOSED,
        }}
    return {}


def convert_sample(workspace: Path, root: Path, code: str, source: dict, project: Project) -> ConvertedSample:
    domain = ProjectDomain(project)
    document, original, snapshot, targets = _register_source(workspace, source, project)
    domain.sources.add_document(document)
    domain.sources.add_revision(original)
    domain.sources.add_snapshot(snapshot, targets.values())
    artifacts = _artifacts(workspace, root, code)
    run = AnalysisRun(
        id=_stable_id("analysis-v02", project.id, snapshot.id, *(item.sha256 for item in artifacts)),
        project_id=project.id, origin="archived_model", parse_snapshot_ids=(snapshot.id,),
        label="Requirement understanding v0.2, reconciled model output", artifacts=artifacts,
    )
    domain.add_run(run)

    diagnostics: list[Diagnostic] = []
    unmapped = []
    evidence_by_id: dict[str, Evidence] = {}
    input_entries, output_entries, media = Counter(), Counter(), Counter()
    input_citations = converted_citations = 0
    accepted: list[tuple[Revision, IdMapping, list[object]]] = []
    requirement_refs: dict[str, RevisionRef] = {}
    entries_seen: set[tuple[EntityKind, str]] = set()
    for collection, (filename, kind) in COLLECTIONS.items():
        path = root / code / filename
        source_file = path.relative_to(workspace).as_posix()
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list):
            raise ValueError(f"expected a list of entries: {source_file}")
        input_entries[collection] = len(rows)
        output_entries[collection] = 0
        for row, raw in enumerate(rows):
            links = []
            try:
                if not isinstance(raw, dict):
                    raise ValueError("entry must be an object")
                evidence_field = "conflicting_evidence" if kind == EntityKind.CONFLICT else "source_evidence"
                status_field = "resolution_status" if kind == EntityKind.CONFLICT else "status"
                citations = raw[evidence_field]
                if not isinstance(citations, list):
                    raise ValueError("citations must be a list")
                input_citations += len(citations)
                for index, citation in enumerate(citations):
                    try:
                        entry, link, medium = _citation(citation, targets, snapshot, domain)
                    except (TypeError, ValueError) as error:
                        diagnostics.append(Diagnostic(code="invalid_citation", source_file=source_file,
                                                      row=row, evidence_index=index, message=str(error)))
                        continue
                    if entry.id not in evidence_by_id:
                        domain.sources.add_evidence(entry)
                        evidence_by_id[entry.id] = entry
                    links.append(link)
                    media[medium] += 1

                ref = RevisionRef(
                    project_id=project.id, kind=kind, entity_id=raw["id"],
                    revision_id=_stable_id("revision-v02", project.id, kind, raw["id"],
                                           snapshot.id, json.dumps(raw, sort_keys=True, ensure_ascii=False)),
                )
                identity = (kind, ref.entity_id)
                if identity in entries_seen:
                    raise ValueError(f"duplicate entity ID: {ref.entity_id}")
                provenance = raw["provenance"]
                if provenance == "Unresolved":
                    provenance = {
                        EntityKind.QUESTION: Provenance.PROPOSED,
                        EntityKind.CONFLICT: Provenance.INFERRED,
                    }[kind]
                else:
                    provenance = Provenance(provenance.lower())
                original_status = raw[status_field]
                if original_status != "pending_review":
                    diagnostics.append(Diagnostic(code="status_not_imported", source_file=source_file, row=row,
                                                  message=f"archived status {original_status!r} requires a human record"))
                references = raw.get("related_requirements", [])
                if not isinstance(references, list):
                    raise ValueError("related_requirements must be a list")
                related = []
                if kind != EntityKind.REQUIREMENT:
                    for legacy_id in references:
                        if isinstance(legacy_id, str) and legacy_id in requirement_refs:
                            related.append(requirement_refs[legacy_id])
                        else:
                            diagnostics.append(Diagnostic(code="unknown_related_requirement", source_file=source_file,
                                                          row=row, message=f"unmapped requirement: {legacy_id!r}"))
                description = "question" if kind == EntityKind.QUESTION else "description"
                metadata = _metadata(raw, kind)
                mapping = IdMapping(
                    source_file=source_file, row=row, legacy_id=ref.entity_id,
                    legacy_key=raw["key"], legacy_provenance=raw["provenance"], legacy_status=original_status,
                    legacy_confidence=raw.get("confidence"), target=ref,
                )
                candidate = _revision_type.validate_python({
                    **ref.model_dump(), **metadata, "analysis_run_id": run.id,
                    "assertions": [{"id": "legacy-summary", "text": raw[description],
                                    "provenance": provenance, "evidence": links}],
                    "related": related,
                })
                fields = set(raw) - {"id", "key", "provenance", "related_requirements",
                                     evidence_field, status_field, description, *metadata}
                if kind == EntityKind.REQUIREMENT:
                    fields.discard("confidence")
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                diagnostics.append(Diagnostic(code="unconverted_entry", source_file=source_file,
                                              row=row, message=str(error)))
                if links:
                    unmapped.append(UnmappedCitations(source_file=source_file, row=row, citations=tuple(links)))
                continue
            if fields:
                diagnostics.append(Diagnostic(code="archive_only_fields", source_file=source_file, row=row,
                                              message=", ".join(sorted(fields))))
            entries_seen.add(identity)
            if kind == EntityKind.REQUIREMENT:
                requirement_refs[ref.entity_id] = ref
            accepted.append((candidate, mapping, references))
            output_entries[collection] += 1
            converted_citations += len(links)

    revisions, mappings = [], []
    for candidate, mapping, references in accepted:
        if candidate.kind == EntityKind.REQUIREMENT:
            related = []
            for legacy_id in references:
                ref = requirement_refs.get(legacy_id) if isinstance(legacy_id, str) else None
                if ref is None or ref == candidate.ref:
                    diagnostics.append(Diagnostic(
                        code="unknown_related_requirement", source_file=mapping.source_file, row=mapping.row,
                        message=f"missing or self-referencing requirement: {legacy_id!r}",
                    ))
                else:
                    related.append(ref)
            candidate = _revision_type.validate_python({**candidate.model_dump(), "related": related})
        revisions.append(candidate)
        mappings.append(mapping)
    domain.add_candidates(revisions)
    return ConvertedSample(
        project=project, document=document, document_revision=original, parse_snapshot=snapshot,
        analysis_run=run, revisions=tuple(revisions), evidence=tuple(evidence_by_id.values()),
        id_map=tuple(mappings), report=ConversionReport(
            input_entries=dict(input_entries), output_entries=dict(output_entries),
            input_citations=input_citations, converted_citations=converted_citations,
            unique_evidence=len(evidence_by_id), citation_media=dict(media), diagnostics=diagnostics,
            unmapped_citations=unmapped,
            limitations={
                "entry_level_assertions": len(revisions),
                "image_citations_without_region": media["image"],
                "rules_without_structured_branches": output_entries["business_rules"],
                "conflicts_without_grouped_positions": output_entries["conflicts"],
            },
        ),
    )


def convert_experiment(workspace: Path, experiment: Path = DEFAULT_INPUT) -> dict[str, ConvertedSample]:
    workspace = workspace.resolve()
    root = _workspace_path(workspace, experiment.as_posix())
    manifest = json.loads((root / "inputs.json").read_bytes())
    converted = {}
    for code, source in manifest.items():
        if _relative_path.validate_python(code) != Path(code).name:
            raise ValueError(f"sample code must be a single path component: {code!r}")
        project = Project(id=_stable_id("project-v02", code), name=f"Archived experiment · {code}")
        converted[code] = convert_sample(workspace, root, code, source, project)
    return converted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--experiment", type=Path, default=DEFAULT_INPUT, help="workspace-relative input directory")
    parser.add_argument("--out", required=True, type=Path, help="new output directory")
    args = parser.parse_args()
    root = args.workspace.resolve()
    output = args.out.resolve()
    if output.is_relative_to(_workspace_path(root, args.experiment.as_posix())):
        parser.error("output must be outside the original experiment directory")
    converted = convert_experiment(root, args.experiment)
    output.mkdir(parents=True, exist_ok=False)
    for code, result in converted.items():
        (output / f"{code}.json").write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    summary = {code: result.report.model_dump(mode="json") for code, result in converted.items()}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(any(report["diagnostics"] for report in summary.values()))


if __name__ == "__main__":
    raise SystemExit(main())
