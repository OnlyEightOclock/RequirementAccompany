# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Internal interchange types for locating material in an OOXML package."""

from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any


@dataclass(frozen=True)
class Locator:
    """Address an XML element inside a specific source revision."""

    part: str
    path: tuple[int, ...]
    ooxml_type: str
    qualified_name: str | None = None
    native_id: str | None = None


@dataclass
class Element:
    ref: str
    kind: str
    parent_ref: str | None = None
    text: str | None = None
    level: int | None = None
    locator: Locator | None = None
    asset_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    signature: str | None = None


@dataclass(frozen=True)
class Asset:
    data: bytes = field(repr=False)
    extension: str
    part: str | None = None
    media_type: str | None = None

    @property
    def id(self) -> str:
        return f"sha256:{sha256(self.data).hexdigest()}"


NativeWriter = Callable[[Any, dict[str, bytes]], None]


@dataclass(frozen=True)
class RawDiagnostic:
    code: str
    message: str
    severity: str = 'warning'
    part: str | None = None
    path: tuple[int, ...] | None = None
    ooxml_type: str | None = None


@dataclass
class Result:
    native: Any
    elements: list[Element]
    assets: list[Asset]
    notices: list[str]
    native_files: dict[str, bytes] = field(default_factory=dict)
    diagnostics: list[RawDiagnostic] = field(default_factory=list)
