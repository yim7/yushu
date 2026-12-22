from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    QUOTE = "quote"
    CODE = "code"
    IMAGE = "image"
    CAPTION = "caption"
    TABLE = "table"
    FOOTNOTE = "footnote"


class SectionRole(StrEnum):
    FRONTMATTER = "frontmatter"
    BODY = "body"
    BACKMATTER = "backmatter"


TRANSLATABLE_KINDS = frozenset(
    {
        BlockKind.HEADING,
        BlockKind.PARAGRAPH,
        BlockKind.LIST_ITEM,
        BlockKind.QUOTE,
        BlockKind.CAPTION,
        BlockKind.TABLE,
        BlockKind.FOOTNOTE,
    }
)


@dataclass(frozen=True, slots=True)
class SourceLocator:
    href: str
    anchor: str | None
    structural_index: str
    kind: str = "epub"
    page_index: int | None = None
    bbox: tuple[float, float, float, float] | None = None

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "kind": self.kind,
            "href": self.href,
            "anchor": self.anchor,
            "structural_index": self.structural_index,
        }
        if self.page_index is not None:
            result["page_index"] = self.page_index
        if self.bbox is not None:
            result["bbox"] = list(self.bbox)
        return result


@dataclass(frozen=True, slots=True)
class ImportedAsset:
    id: str
    href: str
    media_type: str


@dataclass(frozen=True, slots=True)
class ImportedBlock:
    id: str
    section_id: str
    ordinal: int
    kind: BlockKind
    source_text: str
    translatable: bool
    locator: SourceLocator
    asset_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ImportedSection:
    id: str
    book_id: str
    ordinal: int
    title: str
    role: SectionRole
    source_href: str
    word_count: int
    blocks: tuple[ImportedBlock, ...]


@dataclass(frozen=True, slots=True)
class ImportedBook:
    id: str
    source_sha256: str
    filename: str
    title: str
    author: str
    language: str
    publisher: str | None
    published_at: str | None
    sections: tuple[ImportedSection, ...]
    assets: tuple[ImportedAsset, ...]
    source_format: str = "epub"
