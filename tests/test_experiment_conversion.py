# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
import json
from pathlib import Path
from shutil import copytree

import pytest

from reqcomp.adapters.experiment_v02 import COLLECTIONS, DEFAULT_INPUT, convert_experiment
from reqcomp.adapters.parsing.models import DocumentRevision, SourceLocation
from reqcomp.adapters.parsing.ooxml import OoxmlDocxParser
from reqcomp.core.domain.models import EvidenceRelation, ReviewStatus

WORKSPACE = Path(__file__).resolve().parents[1]


@pytest.fixture
def archive():
    root = WORKSPACE / DEFAULT_INPUT
    if not (root / "inputs.json").is_file():
        pytest.skip("private v0.2 experiment archive is unavailable")
    return root


def test_real_experiment_preserves_every_valid_citation_and_revision_link(private_samples, archive):
    expected = {private_samples["first"]: (62, 184, 42, 68), private_samples["second"]: (73, 310, 56, 122)}
    parser = OoxmlDocxParser()
    converted = convert_experiment(WORKSPACE)
    assert converted.keys() == expected.keys()
    for code, result in converted.items():
        entries, citations, unique_evidence, related = expected[code]
        assert result.report.input_entries == result.report.output_entries
        assert len(result.revisions) == len(result.id_map) == entries
        assert result.report.input_citations == result.report.converted_citations == citations
        assert len(result.evidence) == result.report.unique_evidence == unique_evidence
        assert not result.report.diagnostics and not result.report.unmapped_citations
        assert result.initial_review_status == ReviewStatus.PENDING
        assert sum(len(revision.related) for revision in result.revisions) == related
        assert result.analysis_run.origin == "archived_model"

        references = {row.legacy_id: row.target for row in result.id_map}
        revisions = {revision.ref: revision for revision in result.revisions}
        evidence = {item.id: item for item in result.evidence}
        for filename, kind in COLLECTIONS.values():
            for row in json.loads((archive / code / filename).read_bytes()):
                revision = revisions[references[row["id"]]]
                assert revision.kind == kind
                assert revision.entity_id == row["id"]
                assert revision.related == tuple(references[related_id] for related_id in row["related_requirements"])
                source = row.get("source_evidence", row.get("conflicting_evidence"))
                for link, raw in zip(revision.assertions[0].evidence, source, strict=True):
                    item = evidence[link.evidence_id]
                    assert link.relationship == EvidenceRelation.CONTEXT
                    assert link.source_alias == raw["alias"]
                    assert link.note == raw["observation"]
                    assert item.target_id == raw["target_id"]
                    assert item.target_type == raw["target_type"]
                    assert item.document_id == raw["document_id"]
                    assert item.document_revision_id == raw["revision_id"]
                    assert item.location.model_dump(mode="json") == raw["source_location"]
                    assert item.excerpt == raw["excerpt"]
        parsed_revision = DocumentRevision.model_validate(result.document_revision.model_dump())
        for item in result.evidence:
            assert parser.read_source_xml(
                WORKSPACE / result.document_revision.original_path,
                SourceLocation.model_validate(item.location.model_dump()), parsed_revision,
            )


def test_bad_citation_and_unmapped_row_are_reported_with_remaining_evidence(private_samples, archive, tmp_path):
    for directory in (DEFAULT_INPUT, Path(private_samples["parser_dir"]), Path("tests/fixtures/docx")):
        copytree(WORKSPACE / directory, tmp_path / directory)
    path = tmp_path / DEFAULT_INPUT / private_samples["first"] / "requirements.json"
    rows = json.loads(path.read_bytes())
    rows[0]["source_evidence"][0]["target_id"] = "does-not-exist"
    unconverted = {**rows[1], "id": "unconverted", "key": "unconverted"}
    del unconverted["title"]
    rows.append(unconverted)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    result = convert_experiment(tmp_path)[private_samples["first"]]
    assert result.report.input_entries["requirements"] == 11
    assert result.report.output_entries["requirements"] == 10
    assert result.report.converted_citations == 183
    assert [(item.code, item.row, item.evidence_index) for item in result.report.diagnostics] == [
        ("invalid_citation", 0, 0),
        ("unconverted_entry", 10, None),
    ]
    unmatched, = result.report.unmapped_citations
    assert unmatched.row == 10
    assert len(unmatched.citations) == len(unconverted["source_evidence"])
    assert {link.evidence_id for link in unmatched.citations} <= {item.id for item in result.evidence}
