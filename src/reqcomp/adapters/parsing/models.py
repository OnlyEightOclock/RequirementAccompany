# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Versioned document interchange, independent of any parser or storage engine."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field


class Document(BaseModel):
    """Logical document identified by the caller across revisions."""

    id: str


class DocumentRevision(BaseModel):
    id: str
    document_id: str
    filename: str
    sha256: str
    size_bytes: int


class SourceLocation(BaseModel):
    revision_id: str
    part: str
    path: tuple[int, ...]
    ooxml_type: str
    qualified_name: str | None = None
    native_id: str | None = None


class TextRun(BaseModel):
    location: SourceLocation
    text: str
    start: int
    end: int
    formatting: dict[str, Any] = Field(default_factory=dict)


class ListMarker(BaseModel):
    num_id: str
    level: int
    kind: Literal["number", "bullet", "unresolved"]
    format: str | None = None
    template: str | None = None
    label: str | None = None
    start: int | None = None
    restart: int | None = None
    suffix: str | None = None


class DocumentElement(BaseModel):
    id: str
    kind: str
    order: int
    parent_id: str | None = None
    location: SourceLocation
    text: str | None = None
    heading_level: int | None = None
    formatting: dict[str, Any] = Field(default_factory=dict)
    runs: list[TextRun] = Field(default_factory=list)
    numbering: ListMarker | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class Asset(BaseModel):
    """One binary resource, addressed by the hash of its original bytes."""

    id: str
    sha256: str
    size_bytes: int
    media_type: str | None = None
    path: str
    source_parts: tuple[str, ...] = ()


class AssetReference(BaseModel):
    role: str
    relationship_id: str
    asset_id: str | None = None
    part: str | None = None
    external_target: str | None = None


class AssetOccurrence(BaseModel):
    """One use of a resource at a position in a specific revision."""

    id: str
    element_id: str
    location: SourceLocation
    asset_id: str | None = None
    placement: str | None = None
    relationship_id: str | None = None
    paragraph_id: str | None = None
    previous_element_id: str | None = None
    next_element_id: str | None = None
    text_before: str | None = None
    text_after: str | None = None
    offset: int | None = None
    references: list[AssetReference] = Field(default_factory=list)


class ParseDiagnostic(BaseModel):
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    location: SourceLocation | None = None
    part: str | None = None


class ParsedDocument(BaseModel):
    schema_version: Literal[1] = 1
    document: Document
    revision: DocumentRevision
    elements: list[DocumentElement]
    assets: list[Asset]
    asset_occurrences: list[AssetOccurrence]
    diagnostics: list[ParseDiagnostic]


@dataclass(frozen=True)
class ParseResult:
    structure: ParsedDocument
    asset_bytes: dict[str, bytes]


class ParseFailure(Exception):
    """A failed parse or source lookup, with diagnostics for callers and exports."""

    def __init__(
        self, diagnostics: list[ParseDiagnostic], *, source_sha256: str | None = None
    ) -> None:
        self.diagnostics = diagnostics
        self.source_sha256 = source_sha256
        super().__init__("\n".join(item.message for item in diagnostics))


class DocumentParser(Protocol):
    def parse(self, source: Path, *, document_id: str | None = None) -> ParseResult:
        """Read a source revision and return its structure and original resources."""
