# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Load existing structured analysis and the local artifacts it references."""

import json
from pathlib import Path
from typing import Literal

from reqcomp.core.domain.models import AnalysisArtifact, AnalysisRun, Evidence, Revision, Snapshot
from reqcomp.core.management import AnalysisSubmission, Resource

from .experiment_v02 import ConvertedSample
from .parsing.domain import source_package
from .storage.files import contained_path


class FormalAnalysis(Snapshot):
    schema_version: Literal[1] = 1
    analysis_run: AnalysisRun
    revisions: tuple[Revision, ...]
    evidence: tuple[Evidence, ...] = ()


def load_analysis(path: Path, workspace: Path) -> AnalysisSubmission:
    workspace = workspace.resolve()
    envelope = Resource(path.read_bytes())
    raw = json.loads(envelope.data)
    source = project = None
    if isinstance(raw, dict) and "document_revision" in raw:
        sample = ConvertedSample.model_validate(raw)
        if sample.report.diagnostics or sample.report.unmapped_citations:
            raise ValueError("analysis export has unresolved conversion diagnostics")
        project = sample.project
        original_path = sample.document_revision.original_path
        parsed_path = sample.parse_snapshot.artifact_path
        if original_path is None or parsed_path is None:
            raise ValueError("analysis export is missing the original or parse snapshot path")
        original_file = contained_path(workspace, original_path)
        parse_file = contained_path(workspace, parsed_path)
        source = source_package(
            sample.document, sample.document_revision, sample.parse_snapshot,
            Resource(original_file.read_bytes()), Resource(parse_file.read_bytes()),
            lambda item: contained_path(parse_file.parent, item.path).read_bytes(),
        )
        raw = {"analysis_run": sample.analysis_run, "revisions": sample.revisions, "evidence": sample.evidence}
    analysis = FormalAnalysis.model_validate(raw)
    resources = []
    for artifact in analysis.analysis_run.artifacts:
        resource = Resource(contained_path(workspace, artifact.path).read_bytes())
        if resource.digest != artifact.sha256:
            raise ValueError(f"analysis artifact hash mismatch: {artifact.path}")
        resources.append(resource)
    resources.append(envelope)
    run = analysis.analysis_run.model_copy(update={
        "artifacts": tuple(AnalysisArtifact(path=resource.path, sha256=resource.digest) for resource in resources),
    })
    return AnalysisSubmission(
        run=run, revisions=analysis.revisions, evidence=analysis.evidence,
        resources=tuple(resources), source=source, project=project,
    )
