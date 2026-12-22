from __future__ import annotations

import hashlib
import io
import math
import re
import statistics
import threading
import unicodedata
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pdfplumber
from pdfminer.pdfexceptions import PDFException
from pdfminer.psexceptions import PSException
from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdfium2 import PdfiumError  # type: ignore[import-untyped]

from .domain import (
    TRANSLATABLE_KINDS,
    BlockKind,
    ImportedAsset,
    ImportedBlock,
    ImportedBook,
    ImportedSection,
    SectionRole,
    SourceLocator,
)
from .math_convert import annotate_latex_math_in_block

_BBox = tuple[float, float, float, float]
_TABLE_CAPTION = re.compile(
    r"^table\s+(?:[a-z]\d+(?:\.\d+)*|\d+(?:\.\d+)*)"
    r"(?!\.\d)(?=\s*(?:$|[.:\-–—]))",
    re.IGNORECASE,
)
_CAPTION = re.compile(
    r"^(?:(?:figure|fig\.)\s*(?:[a-z]?\d+(?:\.\d+)*|[ivxlcdm]+)"
    r"(?!\.\d)(?=\s*(?:$|[.:\-–—]))|"
    r"table\s+(?:[a-z]\d+(?:\.\d+)*|\d+(?:\.\d+)*)"
    r"(?!\.\d)(?=\s*(?:$|[.:\-–—]))|"
    r"plate\s*(?:\d+(?:\.\d+)*|[ivxlcdm]+)"
    r"(?!\.\d)(?=\s*(?:$|[.:\-–—])))",
    re.IGNORECASE,
)
_HEADING_NUMBER = re.compile(
    r"^(?:\d+(?:\.\d+)*|[a-z]\.\d+(?:\.\d+)*)(?:\.)?\s+\S",
    re.IGNORECASE,
)
_MAJOR_HEADING = re.compile(r"^(?:chapter\s+)?\d+\.?\s+\S", re.IGNORECASE)
_LIST_MARKER = re.compile(r"^\s*(?:[•▪◦*-]|\(?\d{1,3}[.)])(?:\s+|$)")
_MONOSPACE = re.compile(r"(?:courier|mono|consolas|menlo)", re.IGNORECASE)
_EMPHASIS_FONT = re.compile(r"(?:italic|oblique)", re.IGNORECASE)
_BODY_END = re.compile(r"[.!?][\"'’”)]*$")
_CROP_PREFIX = "pdf-crop:"
_CROP_DPI = 144
_PARSER_VERSION = "pdf-v1"
_MAX_PDF_BYTES = 100 * 1024 * 1024
_MAX_PAGES = 5_000
_MIN_TEXT_PAGE_RATIO = 0.8
_TABLE_RISK = "PDF 表格仅按图片保留，未恢复单元格结构"
_GRAPHIC_PADDING = 8.0
_GRAPHIC_TEXT_OVERLAP = 0.35
_PDF_RENDER_LOCK = threading.Lock()


class PdfError(ValueError):
    """PDF 无法可靠地导入为规范化原文块。"""


@dataclass(frozen=True, slots=True)
class PdfOverrideBlock:
    """单页视觉覆写中的一个规范化内容块。"""

    kind: BlockKind
    text: str = ""
    bbox: _BBox | None = None
    crop_bbox: _BBox | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PdfPageOverride:
    """用人工或 VLM 提取的结果替换某一页（1-based）的默认粗解析。"""

    page: int
    blocks: tuple[PdfOverrideBlock, ...]
    source: str = "page-override"


@dataclass(frozen=True, slots=True)
class PdfParseOptions:
    """单书 PDF 解析适配项。"""

    page_overrides: Mapping[int, PdfPageOverride] = field(default_factory=dict)
    ignore_pages: frozenset[int] = frozenset()
    section_roles: Mapping[str, SectionRole] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Glyph:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    size: float
    font: str


@dataclass(frozen=True, slots=True)
class _Line:
    page_index: int
    text: str
    raw_text: str
    bbox: _BBox
    size: float
    max_size: float
    font: str
    mono_ratio: float
    bold_ratio: float


@dataclass(frozen=True, slots=True)
class _PageLayout:
    page_index: int
    width: float
    height: float
    lines: tuple[_Line, ...]
    graphics: tuple[_BBox, ...]


@dataclass(frozen=True, slots=True)
class _OutlineEntry:
    index: int
    title: str
    depth: int
    page_index: int
    top: float | None


@dataclass(frozen=True, slots=True)
class _SectionPlan:
    title: str
    role: SectionRole
    source_href: str
    start: tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Candidate:
    kind: BlockKind
    text: str
    page_index: int
    bbox: _BBox
    asset_href: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    fragments: tuple[tuple[int, _BBox], ...] = ()
    reading_order: int = 0


@dataclass(frozen=True, slots=True)
class _GraphicRegion:
    bbox: _BBox
    text_regions: tuple[_BBox, ...]


def parse_pdf(
    data: bytes,
    filename: str,
    *,
    options: PdfParseOptions | None = None,
) -> ImportedBook:
    """通用文字型 PDF 粗解析；复杂版面和疑难页通过单书 page_overrides 或可插拔后端处理。"""

    if len(data) > _MAX_PDF_BYTES:
        raise PdfError("PDF 文件超过允许的 100 MiB")
    active_options = options or PdfParseOptions()
    reader = _read_pdf(data)
    source_sha = hashlib.sha256(data).hexdigest()
    book_id = source_sha[:24]
    layouts = _load_page_layouts(data)

    overridden_indices = {
        page - 1 for page in active_options.page_overrides if 1 <= page <= len(layouts)
    }
    ignored_indices = {
        page - 1 for page in active_options.ignore_pages if 1 <= page <= len(layouts)
    }
    text_pages = sum(
        _page_has_text_layer(layout) or layout.page_index in overridden_indices
        for layout in layouts
        if layout.page_index not in ignored_indices
    )
    active_page_count = len(layouts) - len(ignored_indices)
    if active_page_count <= 0 or text_pages == 0:
        raise PdfError("PDF 没有可读取的文字层；扫描版暂不支持")
    textless_pages = active_page_count - text_pages
    if textless_pages > 1 and text_pages / active_page_count < _MIN_TEXT_PAGE_RATIO:
        raise PdfError("PDF 多数页面没有可靠文字层；扫描版或图片型 PDF 暂不支持")

    outline = _read_outline(reader, layouts)
    running_matter = _running_matter(layouts)
    body_size = _body_size(layouts, running_matter)
    outline_titles = {_heading_identity(entry.title) for entry in outline}
    page_lines = {
        layout.page_index: tuple(
            line
            for line_index, line in enumerate(layout.lines)
            if (layout.page_index, line_index) not in running_matter
        )
        for layout in layouts
    }
    hyphenated_word_pairs = _observed_hyphenated_word_pairs(
        line for lines in page_lines.values() for line in lines
    )

    candidates: list[_Candidate] = []
    for layout in layouts:
        page_number = layout.page_index + 1
        if layout.page_index in ignored_indices:
            continue
        override = active_options.page_overrides.get(page_number)
        if override is not None:
            candidates.extend(_override_candidates(layout, override))
            continue
        candidates.extend(
            _page_candidates(
                layout,
                page_lines[layout.page_index],
                body_size=body_size,
                outline_titles=outline_titles,
                hyphenated_word_pairs=hyphenated_word_pairs,
            )
        )

    if not candidates:
        raise PdfError("PDF 文字层存在，但没有可识别的正文块")

    plans = _section_plans(
        outline,
        layouts,
        candidates,
        filename,
        role_overrides=active_options.section_roles,
    )
    grouped = _assign_sections(plans, candidates)

    sections: list[ImportedSection] = []
    assets_by_href: dict[str, ImportedAsset] = {}
    global_ordinal = 0
    for plan, raw_candidates in grouped:
        section_candidates = _merge_cross_page_paragraphs(
            raw_candidates,
            hyphenated_word_pairs=hyphenated_word_pairs,
        )
        if not section_candidates:
            continue
        section_id = _stable_id(source_sha, _PARSER_VERSION, "section", plan.source_href)
        blocks: list[ImportedBlock] = []
        for ordinal, candidate in enumerate(section_candidates):
            asset_id: str | None = None
            if candidate.asset_href is not None:
                asset = assets_by_href.get(candidate.asset_href)
                if asset is None:
                    asset = ImportedAsset(
                        id=_stable_id(book_id, "pdf-asset", candidate.asset_href),
                        href=candidate.asset_href,
                        media_type="image/png",
                    )
                    assets_by_href[candidate.asset_href] = asset
                asset_id = asset.id

            bbox = _quantise_bbox(candidate.bbox)
            fingerprint = hashlib.sha256(
                f"{candidate.kind.value}:{_identity_text(candidate.text)}".encode()
            ).hexdigest()[:16]
            block_id = _stable_id(
                source_sha,
                _PARSER_VERSION,
                "block",
                candidate.kind.value,
                str(candidate.page_index),
                _bbox_token(bbox),
                fingerprint,
            )
            metadata = dict(candidate.metadata)
            if len(candidate.fragments) > 1:
                metadata["source_fragments"] = [
                    {"page_index": page_index, "bbox": list(_quantise_bbox(fragment_bbox))}
                    for page_index, fragment_bbox in candidate.fragments
                ]
            blocks.append(
                ImportedBlock(
                    id=block_id,
                    section_id=section_id,
                    ordinal=ordinal,
                    kind=candidate.kind,
                    source_text=candidate.text,
                    translatable=(
                        candidate.kind in TRANSLATABLE_KINDS
                        and bool(candidate.text.strip())
                        and not bool(metadata.get("verbatim"))
                    ),
                    locator=SourceLocator(
                        href=f"pdf:page/{candidate.page_index + 1}",
                        anchor=None,
                        structural_index=str(global_ordinal),
                        kind="pdf",
                        page_index=candidate.page_index,
                        bbox=bbox,
                    ),
                    asset_id=asset_id,
                    metadata=metadata,
                )
            )
            global_ordinal += 1

        sections.append(
            ImportedSection(
                id=section_id,
                book_id=book_id,
                ordinal=len(sections),
                title=plan.title,
                role=plan.role,
                source_href=plan.source_href,
                word_count=sum(_word_count(block.source_text) for block in blocks),
                blocks=tuple(blocks),
            )
        )

    if not sections:
        raise PdfError("PDF 没有可导入的章节")

    reader_metadata = _reader_metadata(reader)
    title = _metadata_text(reader_metadata, "/Title") or Path(filename).stem
    author = _metadata_text(reader_metadata, "/Author") or "未知作者"
    language = _metadata_text(reader_metadata, "/Language") or "und"
    return ImportedBook(
        id=book_id,
        source_sha256=source_sha,
        filename=filename,
        title=title,
        author=author,
        language=language,
        publisher=None,
        published_at=None,
        sections=tuple(sections),
        assets=tuple(assets_by_href.values()),
        source_format="pdf",
    )


def inspect_pdf_diagnostics(data: bytes) -> dict[str, Any]:
    """扫描 PDF 各页特征，列出可能需要视觉检查或 page-overrides 覆写的异常页。"""

    if len(data) > _MAX_PDF_BYTES:
        raise PdfError("PDF 文件超过允许的 100 MiB")
    reader = _read_pdf(data)
    layouts = _load_page_layouts(data)
    outline = _read_outline(reader, layouts)
    running_matter = _running_matter(layouts)
    body_size = _body_size(layouts, running_matter)
    outline_pages = {entry.page_index + 1 for entry in outline}

    flagged_pages: list[dict[str, Any]] = []
    previous_ended_sentence = True
    for layout in layouts:
        page_number = layout.page_index + 1
        active_lines = [
            line
            for index, line in enumerate(layout.lines)
            if (layout.page_index, index) not in running_matter
        ]
        reasons: list[str] = []
        if not _page_has_text_layer(layout):
            reasons.append("no_text_layer")
        if page_number in outline_pages:
            reasons.append("outline_chapter_start")
        if _page_looks_two_column(layout, active_lines, body_size):
            reasons.append("suspected_two_column")
        if any(line.max_size >= body_size * 2.0 and len(line.text) >= 12 for line in active_lines):
            reasons.append("suspected_drop_cap")
        if (
            previous_ended_sentence
            and active_lines
            and active_lines[0].text[:1].islower()
            and abs(active_lines[0].size - body_size) <= body_size * 0.2
        ):
            reasons.append("orphaned_lowercase_start")
        if len(layout.graphics) >= 12:
            reasons.append("dense_graphics")
        if any("(cid:" in line.text for line in active_lines):
            reasons.append("cid_font_placeholder")
        if reasons:
            flagged_pages.append(
                {
                    "page": page_number,
                    "reasons": reasons,
                    "line_count": len(active_lines),
                    "graphic_count": len(layout.graphics),
                }
            )
        previous_ended_sentence = not active_lines or bool(_BODY_END.search(active_lines[-1].text))

    return {
        "page_count": len(layouts),
        "body_size": body_size,
        "outline_entries": len(outline),
        "flagged_pages": flagged_pages,
    }


def pdf_page_count(path: str | Path) -> int:
    """快速读取 PDF 总页数。"""

    reader = _read_pdf(Path(path).read_bytes())
    return len(reader.pages)


def render_pdf_pages(
    path: str | Path,
    pages: Sequence[int],
    output_dir: Path,
    *,
    dpi: int = 150,
) -> list[dict[str, Any]]:
    """将指定 1-based 页码渲染为 PNG，便于人工或 VLM 视觉审阅与编写 page-overrides。"""

    if dpi < 72 or dpi > 300:
        raise PdfError("渲染 DPI 必须在 72 到 300 之间")
    unique_pages = sorted(set(pages))
    if not unique_pages:
        raise PdfError("至少需要指定一个页码")
    output_dir.mkdir(parents=True, exist_ok=True)

    rendered: list[dict[str, Any]] = []
    try:
        with _PDF_RENDER_LOCK, pdfplumber.open(str(path)) as document:
            total_pages = len(document.pages)
            for page_number in unique_pages:
                if page_number < 1 or page_number > total_pages:
                    raise PdfError(f"页码超出范围：{page_number}（总页数 {total_pages}）")
                page = document.pages[page_number - 1]
                try:
                    image = page.to_image(resolution=dpi).original
                    target = output_dir / f"page-{page_number:04d}.png"
                    image.save(target, format="PNG")
                    rendered.append(
                        {
                            "page": page_number,
                            "path": str(target),
                            "width_pt": float(page.width),
                            "height_pt": float(page.height),
                            "dpi": dpi,
                        }
                    )
                finally:
                    page.close()
    except PdfError:
        raise
    except (
        AttributeError,
        KeyError,
        MalformedPDFException,
        OSError,
        PDFException,
        PdfiumError,
        PdfminerException,
        PSException,
        TypeError,
        ValueError,
    ) as exc:
        raise PdfError(f"无法渲染 PDF 页面：{exc}") from exc
    return rendered


def read_pdf_asset(path: str | Path, href: str) -> bytes:
    """按受控 crop locator 渲染一张完整的 PDF 页面区域。"""

    page_index, bbox, dpi = _parse_crop_href(href)
    try:
        with _PDF_RENDER_LOCK, pdfplumber.open(str(path)) as document:
            if page_index < 0 or page_index >= len(document.pages):
                raise PdfError("PDF 图片页码超出范围")
            page = document.pages[page_index]
            try:
                bounded = _bbox_within_page(bbox, float(page.width), float(page.height))
                if bounded is None:
                    raise PdfError("PDF 图片裁剪区域超出页面范围")
                cropped = page.crop(bounded, strict=False)
                image = cropped.to_image(resolution=dpi).original
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                return buffer.getvalue()
            finally:
                page.close()
    except PdfError:
        raise
    except (
        AttributeError,
        KeyError,
        MalformedPDFException,
        OSError,
        PDFException,
        PdfiumError,
        PdfminerException,
        PSException,
        TypeError,
        ValueError,
    ) as exc:
        raise PdfError(f"无法渲染 PDF 图片区域：{exc}") from exc


def _load_page_layouts(data: bytes) -> list[_PageLayout]:
    try:
        with pdfplumber.open(io.BytesIO(data)) as document:
            layouts: list[_PageLayout] = []
            for page_index, page in enumerate(document.pages):
                layouts.append(_extract_page_layout(page, page_index))
                page.close()
            return layouts
    except (
        AttributeError,
        KeyError,
        MalformedPDFException,
        OSError,
        PDFException,
        PdfminerException,
        PSException,
        TypeError,
        ValueError,
    ) as exc:
        raise PdfError("PDF 文字层或版面对象无法读取") from exc


def _override_candidates(layout: _PageLayout, override: PdfPageOverride) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    step = max(layout.height / max(len(override.blocks), 1), 1.0)
    for index, block in enumerate(override.blocks):
        default_bbox: _BBox = (
            0.0,
            min(index * step, layout.height - 1.0),
            layout.width,
            min((index + 1) * step, layout.height),
        )
        bbox = block.crop_bbox or block.bbox or default_bbox
        asset_href: str | None = None
        metadata = dict(block.metadata)
        metadata.setdefault("override_source", override.source)
        if block.kind is BlockKind.IMAGE:
            crop = block.crop_bbox or block.bbox or (0.0, 0.0, layout.width, layout.height)
            asset_href = _crop_href(layout.page_index, crop)
            metadata.setdefault("crop_bbox", list(crop))
            text = ""
        elif block.kind is BlockKind.CODE:
            text = _normalise_code(block.text)
            metadata.setdefault("verbatim", True)
            metadata.setdefault("verbatim_kind", "code")
        else:
            raw_text = _normalise_text(block.text)
            text, metadata = annotate_latex_math_in_block(
                raw_text,
                metadata,
                block_key=f"p{layout.page_index + 1}:{index}",
            )
        candidates.append(
            _Candidate(
                kind=block.kind,
                text=text,
                page_index=layout.page_index,
                bbox=bbox,
                asset_href=asset_href,
                metadata=metadata,
                fragments=((layout.page_index, bbox),),
                reading_order=index,
            )
        )
    return candidates


def _page_looks_two_column(
    layout: _PageLayout,
    lines: Sequence[_Line],
    body_size: float,
) -> bool:
    if len(lines) < 8:
        return False
    midpoint = layout.width / 2
    left_only = sum(
        1
        for line in lines
        if line.bbox[2] < midpoint - body_size
        and (line.bbox[2] - line.bbox[0]) < layout.width * 0.45
    )
    right_only = sum(
        1
        for line in lines
        if line.bbox[0] > midpoint + body_size
        and (line.bbox[2] - line.bbox[0]) < layout.width * 0.45
    )
    return left_only >= 4 and right_only >= 4


def _read_pdf(data: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except (PyPdfError, OSError, ValueError, TypeError) as exc:
        raise PdfError("文件不是有效的 PDF") from exc
    if reader.is_encrypted:
        raise PdfError("PDF 已加密或受密码保护，暂不支持")
    try:
        page_count = len(reader.pages)
    except (AttributeError, PyPdfError, OSError, ValueError, TypeError) as exc:
        raise PdfError("无法读取 PDF 页面目录") from exc
    if page_count == 0:
        raise PdfError("PDF 没有页面")
    if page_count > _MAX_PAGES:
        raise PdfError(f"PDF 超过允许的 {_MAX_PAGES} 页上限")
    return reader


def _reader_metadata(reader: PdfReader) -> Mapping[str, Any] | None:
    try:
        metadata = reader.metadata
    except (PyPdfError, AttributeError, TypeError, ValueError):
        return None
    return metadata if isinstance(metadata, Mapping) else None


def _extract_page_layout(page: Any, page_index: int) -> _PageLayout:
    glyphs: list[_Glyph] = []
    for raw in page.chars:
        text = str(raw.get("text") or "")
        if not text or raw.get("upright", True) is False:
            continue
        glyphs.append(
            _Glyph(
                text=text,
                x0=float(raw["x0"]),
                top=float(raw["top"]),
                x1=float(raw["x1"]),
                bottom=float(raw["bottom"]),
                size=float(raw.get("size") or float(raw["bottom"]) - float(raw["top"])),
                font=str(raw.get("fontname") or ""),
            )
        )

    # 同一字形有时被原 PDF 在同一坐标重复绘制；视觉上仍只有一个字符。
    lines = _cluster_lines(list(dict.fromkeys(glyphs)), page_index)
    graphics: list[_BBox] = []
    for collection_name in ("images", "rects", "curves", "lines"):
        for item in getattr(page, collection_name):
            bbox = _object_bbox(item)
            if bbox is None:
                continue
            width = bbox[2] - bbox[0]
            height = bbox[3] - bbox[1]
            if max(width, height) < 3:
                continue
            if width > float(page.width) * 0.65 and height < 2 and bbox[1] < 0.12 * page.height:
                continue
            graphics.append(bbox)
    return _PageLayout(
        page_index=page_index,
        width=float(page.width),
        height=float(page.height),
        lines=tuple(lines),
        graphics=tuple(graphics),
    )


def _cluster_lines(glyphs: Sequence[_Glyph], page_index: int) -> list[_Line]:
    groups: list[list[_Glyph]] = []
    for glyph in sorted(glyphs, key=lambda item: (item.top, item.x0)):
        selected: list[_Glyph] | None = None
        for group in reversed(groups[-8:]):
            visible_reference = [item for item in group if item.text.strip()]
            reference = visible_reference or group
            typical_size = statistics.median(item.size for item in reference)
            typical_top = statistics.median(item.top for item in reference)
            typical_bottom = statistics.median(item.bottom for item in reference)
            tolerance = max(1.2, min(typical_size, glyph.size) * 0.22)
            if glyph.text.strip() and visible_reference:
                size_ratio = max(typical_size, glyph.size) / max(
                    min(typical_size, glyph.size), 0.1
                )
                reference_bbox = _union_bbox(_glyph_bbox(item) for item in visible_reference)
                if (
                    size_ratio >= 1.15
                    and _horizontal_gap(_glyph_bbox(glyph), reference_bbox) > typical_size * 1.25
                ):
                    continue
            if (
                abs(glyph.bottom - typical_bottom) <= tolerance
                or abs(glyph.top - typical_top) <= tolerance
            ):
                selected = group
                break
        if selected is None:
            groups.append([glyph])
        else:
            selected.append(glyph)

    groups = _merge_inline_code_groups(groups)
    lines: list[_Line] = []
    for group in groups:
        ordered = sorted(group, key=lambda item: (item.x0, item.top))
        runs: list[list[_Glyph]] = [[]]
        previous: _Glyph | None = None
        median_size = statistics.median(item.size for item in ordered)
        for glyph in ordered:
            if previous is not None:
                gap = glyph.x0 - previous.x1
                if gap > max(7.0, median_size * 0.75):
                    runs.append([])
            runs[-1].append(glyph)
            previous = glyph
        run_lines = [_make_line(run, page_index) for run in runs if run]
        lines.extend(_join_numbered_heading_runs(run_lines))
    return sorted(lines, key=lambda line: (line.bbox[1], line.bbox[0]))


def _merge_inline_code_groups(groups: Sequence[Sequence[_Glyph]]) -> list[list[_Glyph]]:
    """把同基线、填补正文空隙的小字号等宽文字归回原行。"""

    result = [list(group) for group in groups]
    removed: set[int] = set()
    for index, group in enumerate(result):
        visible = [glyph for glyph in group if glyph.text.strip()]
        if (
            not visible
            or sum(bool(_MONOSPACE.search(g.font)) for g in visible) < len(visible) * 0.8
        ):
            continue
        size = statistics.median(g.size for g in visible)
        baseline = statistics.median(g.bottom for g in visible)
        for base_index, base in enumerate(result):
            if base_index == index or base_index in removed:
                continue
            prose = [glyph for glyph in base if glyph.text.strip()]
            if not prose or sum(bool(_MONOSPACE.search(g.font)) for g in prose) > len(prose) * 0.2:
                continue
            base_size = statistics.median(g.size for g in prose)
            if not base_size * 0.65 <= size <= base_size * 0.95:
                continue
            if abs(baseline - statistics.median(g.bottom for g in prose)) > size * 0.22:
                continue
            combined = sorted([*group, *base], key=lambda g: g.x0)
            if any(
                right.x0 - left.x1 > max(7.0, base_size * 0.75)
                for left, right in zip(combined, combined[1:], strict=False)
            ):
                continue
            if any(
                min(code.x1, body.x1) - max(code.x0, body.x0) > 1.0
                for code in visible
                for body in prose
            ):
                continue
            result[base_index].extend(group)
            removed.add(index)
            break
    return [group for index, group in enumerate(result) if index not in removed]


def _make_line(glyphs: Sequence[_Glyph], page_index: int) -> _Line:
    visible = [glyph for glyph in glyphs if glyph.text.strip()]
    considered = visible or list(glyphs)
    sizes = [glyph.size for glyph in considered]
    dominant_font = Counter(glyph.font for glyph in considered).most_common(1)[0][0]
    visible_count = max(len(visible), 1)
    mono_count = sum(bool(_MONOSPACE.search(glyph.font)) for glyph in visible)
    bold_count = sum("bold" in glyph.font.casefold() for glyph in visible)
    median_size = statistics.median(sizes)
    raw_parts: list[str] = []
    text_parts: list[str] = []
    previous: _Glyph | None = None
    for glyph in glyphs:
        raw_parts.append(glyph.text)
        if previous is not None:
            gap = glyph.x0 - previous.x1
            previous_has_space = previous.text[-1:].isspace()
            current_has_space = glyph.text[:1].isspace()
            threshold = max(0.8, min(previous.size, glyph.size) * 0.14)
            if gap > threshold and not previous_has_space and not current_has_space:
                text_parts.append(" ")
        text_parts.append(glyph.text)
        previous = glyph
    return _Line(
        page_index=page_index,
        text=_normalise_text("".join(text_parts)),
        raw_text="".join(raw_parts).rstrip(),
        bbox=_union_bbox(_glyph_bbox(glyph) for glyph in glyphs),
        size=median_size,
        max_size=max(sizes),
        font=dominant_font,
        mono_ratio=mono_count / visible_count,
        bold_ratio=bold_count / visible_count,
    )


def _join_numbered_heading_runs(lines: Sequence[_Line]) -> list[_Line]:
    if len(lines) != 2:
        return list(lines)
    first, second = lines
    if not re.fullmatch(r"\d+(?:\.\d+)*", first.text):
        return list(lines)
    if second.bbox[0] - first.bbox[2] > max(first.size, second.size) * 4:
        return list(lines)
    glyph_weight = max(len(first.text), 1) + max(len(second.text), 1)
    return [
        _Line(
            page_index=first.page_index,
            text=f"{first.text} {second.text}",
            raw_text=f"{first.raw_text} {second.raw_text}",
            bbox=_union_bbox((first.bbox, second.bbox)),
            size=(first.size * len(first.text) + second.size * len(second.text)) / glyph_weight,
            max_size=max(first.max_size, second.max_size),
            font=second.font,
            mono_ratio=max(first.mono_ratio, second.mono_ratio),
            bold_ratio=max(first.bold_ratio, second.bold_ratio),
        )
    ]


def _running_matter(layouts: Sequence[_PageLayout]) -> set[tuple[int, int]]:
    body_size = _provisional_body_size(layouts)
    occurrences: Counter[tuple[int, int, str]] = Counter()
    candidates: dict[tuple[int, int], tuple[int, int, str]] = {}
    protected_table_caption_lines: set[tuple[int, int]] = set()
    for layout in layouts:
        for line_index, line in enumerate(layout.lines):
            if _TABLE_CAPTION.match(line.text):
                protected_table_caption_lines.add((layout.page_index, line_index))
        for line_index, line in enumerate(layout.lines):
            top_band = line.bbox[1] < layout.height * 0.09
            bottom_band = line.bbox[3] > layout.height * 0.94
            if not top_band and not bottom_band:
                continue
            normalised = re.sub(r"\d+", "#", line.text.casefold())
            normalised = re.sub(r"\s+", " ", normalised).strip()
            key = (round(line.bbox[1] / layout.height * 100), round(line.size), normalised)
            occurrences[key] += 1
            candidates[(layout.page_index, line_index)] = key

    result: set[tuple[int, int]] = set()
    for location, key in candidates.items():
        if location in protected_table_caption_lines:
            continue
        page_index, line_index = location
        line = layouts[page_index].lines[line_index]
        text = key[2]
        standalone_page_number = bool(re.fullmatch(r"(?:#|[ivxlcdm]+)", text, flags=re.IGNORECASE))
        small_edge_text = line.size <= body_size * 0.9
        if occurrences[key] >= 2 or standalone_page_number or small_edge_text:
            result.add(location)
    return result


def _provisional_body_size(layouts: Sequence[_PageLayout]) -> float:
    weights: Counter[float] = Counter()
    for layout in layouts:
        for line in layout.lines:
            if line.bbox[1] < layout.height * 0.09 or line.bbox[3] > layout.height * 0.94:
                continue
            if line.mono_ratio >= 0.7 or _CAPTION.match(line.text) or len(line.text) < 20:
                continue
            weights[round(line.size * 2) / 2] += len(line.text)
    return weights.most_common(1)[0][0] if weights else 10.0


def _body_size(layouts: Sequence[_PageLayout], running_matter: set[tuple[int, int]]) -> float:
    weights: Counter[float] = Counter()
    for layout in layouts:
        for line_index, line in enumerate(layout.lines):
            if (layout.page_index, line_index) in running_matter:
                continue
            if line.mono_ratio >= 0.7 or _CAPTION.match(line.text) or len(line.text) < 20:
                continue
            weights[round(line.size * 2) / 2] += len(line.text)
    return weights.most_common(1)[0][0] if weights else 10.0


def _page_has_text_layer(layout: _PageLayout) -> bool:
    text = " ".join(line.text for line in layout.lines)
    return sum(character.isalnum() for character in text) >= 12


def _page_candidates(
    layout: _PageLayout,
    lines: Sequence[_Line],
    *,
    body_size: float,
    outline_titles: set[str],
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> list[_Candidate]:
    caption_groups = _caption_groups(lines, body_size)
    caption_indices = {index for group in caption_groups for index in group}
    figure_regions = _associate_figures(layout, lines, caption_groups)
    diagram_indices: set[int] = set()
    candidates: list[_Candidate] = []

    for group, graphic_region in figure_regions:
        region = graphic_region.bbox
        caption = _caption_candidate(
            [lines[index] for index in group],
            hyphenated_word_pairs=hyphenated_word_pairs,
        )
        is_table = caption.text.casefold().startswith("table")
        image_metadata: dict[str, Any] = {
            "content_type": "table" if is_table else "figure",
            "captioned": True,
            "crop_bbox": list(region),
        }
        if is_table:
            image_metadata["risks"] = [_TABLE_RISK]
            caption = replace(caption, metadata={"risks": [_TABLE_RISK]})
        candidates.append(
            _Candidate(
                kind=BlockKind.IMAGE,
                text="",
                page_index=layout.page_index,
                bbox=region,
                asset_href=_crop_href(layout.page_index, region),
                metadata=image_metadata,
                fragments=((layout.page_index, region),),
            )
        )
        candidates.append(caption)
        diagram_indices.update(_graphic_line_indices(lines, caption_indices, graphic_region))

    for graphic_region in _uncaptioned_graphic_regions(
        layout,
        consumed_regions=[region.bbox for _, region in figure_regions],
    ):
        region = graphic_region.bbox
        candidates.append(
            _Candidate(
                kind=BlockKind.IMAGE,
                text="",
                page_index=layout.page_index,
                bbox=region,
                asset_href=_crop_href(layout.page_index, region),
                metadata={
                    "content_type": "figure",
                    "captioned": False,
                    "crop_bbox": list(region),
                },
                fragments=((layout.page_index, region),),
            )
        )
        diagram_indices.update(_graphic_line_indices(lines, caption_indices, graphic_region))

    usable = [
        (index, line)
        for index, line in enumerate(lines)
        if index not in caption_indices and index not in diagram_indices and line.text
    ]
    candidates.extend(
        _text_candidates(
            usable,
            body_size=body_size,
            outline_titles=outline_titles,
            hyphenated_word_pairs=hyphenated_word_pairs,
        )
    )
    ordered = sorted(candidates, key=lambda item: (item.bbox[1], item.bbox[0]))
    return [replace(candidate, reading_order=index) for index, candidate in enumerate(ordered)]


def _graphic_line_indices(
    lines: Sequence[_Line],
    excluded_indices: set[int],
    region: _GraphicRegion,
) -> set[int]:
    return {
        index
        for index, line in enumerate(lines)
        if index not in excluded_indices
        and _bbox_belongs_to_graphic_regions(line.bbox, region.text_regions)
    }


def _bbox_belongs_to_graphic_regions(bbox: _BBox, regions: Sequence[_BBox]) -> bool:
    return any(_overlap_ratio(bbox, region) >= _GRAPHIC_TEXT_OVERLAP for region in regions)


def _text_candidates(
    usable: Sequence[tuple[int, _Line]],
    *,
    body_size: float,
    outline_titles: set[str],
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    primary_left = _primary_column_left([line for _, line in usable], body_size)
    position = 0
    while position < len(usable):
        _, line = usable[position]
        if line.mono_ratio >= 0.75:
            code_lines = [line]
            following = position + 1
            while following < len(usable):
                _, next_line = usable[following]
                if next_line.mono_ratio < 0.75:
                    break
                if (
                    next_line.bbox[1] - code_lines[-1].bbox[3]
                    > max(code_lines[-1].size, next_line.size) * 1.5
                ):
                    break
                code_lines.append(next_line)
                following += 1
            if len(code_lines) >= 2 or _looks_like_code(line.text):
                candidates.append(_code_candidate(code_lines))
                position = following
                continue

        if _is_heading(line, body_size, outline_titles):
            heading_lines = [line]
            following = position + 1
            while following < len(usable):
                _, next_line = usable[following]
                if not _heading_lines_belong_together(heading_lines[-1], next_line):
                    break
                if (
                    not _is_heading(next_line, body_size, outline_titles)
                    and next_line.font != heading_lines[-1].font
                ):
                    break
                heading_lines.append(next_line)
                following += 1
            candidates.append(
                _Candidate(
                    kind=BlockKind.HEADING,
                    text=_join_lines(heading_lines, hyphenated_word_pairs=hyphenated_word_pairs),
                    page_index=line.page_index,
                    bbox=_union_bbox(item.bbox for item in heading_lines),
                    metadata={"heading_level": _heading_level(line, body_size)},
                    fragments=tuple((item.page_index, item.bbox) for item in heading_lines),
                )
            )
            position = following
            continue

        marker = _LIST_MARKER.match(line.text)
        if marker is not None:
            item_lines = [replace(line, text=line.text[marker.end() :].strip())]
            following = position + 1
            while following < len(usable):
                _, next_line = usable[following]
                if (
                    next_line.mono_ratio >= 0.75
                    or _LIST_MARKER.match(next_line.text)
                    or _is_heading(next_line, body_size, outline_titles)
                ):
                    break
                if (
                    next_line.bbox[1] - item_lines[-1].bbox[3]
                    > max(next_line.size, item_lines[-1].size) * 1.2
                ):
                    break
                if next_line.bbox[0] <= line.bbox[0] + body_size * 0.6:
                    break
                item_lines.append(next_line)
                following += 1
            candidates.append(
                _text_candidate(
                    BlockKind.LIST_ITEM,
                    item_lines,
                    hyphenated_word_pairs=hyphenated_word_pairs,
                )
            )
            position = following
            continue

        paragraph_lines = [line]
        following = position + 1
        while following < len(usable):
            _, next_line = usable[following]
            if (
                next_line.mono_ratio >= 0.75
                or _is_heading(next_line, body_size, outline_titles)
                or _LIST_MARKER.match(next_line.text)
            ):
                break
            if _paragraph_break(paragraph_lines[-1], next_line, primary_left, body_size):
                break
            paragraph_lines.append(next_line)
            following += 1
        candidates.append(
            _text_candidate(
                BlockKind.PARAGRAPH,
                paragraph_lines,
                hyphenated_word_pairs=hyphenated_word_pairs,
            )
        )
        position = following

    return candidates


def _caption_groups(lines: Sequence[_Line], body_size: float) -> list[tuple[int, ...]]:
    groups: list[tuple[int, ...]] = []
    position = 0
    while position < len(lines):
        if not _CAPTION.match(lines[position].text):
            position += 1
            continue
        indices = [position]
        following = position + 1
        while following < len(lines):
            previous = lines[indices[-1]]
            candidate = lines[following]
            if candidate.size > body_size * 0.96:
                break
            if candidate.bbox[1] - previous.bbox[3] > max(candidate.size, previous.size):
                break
            if abs(candidate.bbox[0] - previous.bbox[0]) > body_size * 3:
                break
            indices.append(following)
            following += 1
        groups.append(tuple(indices))
        position = following
    return groups


def _associate_figures(
    layout: _PageLayout,
    lines: Sequence[_Line],
    caption_groups: Sequence[tuple[int, ...]],
) -> list[tuple[tuple[int, ...], _GraphicRegion]]:
    available = _cluster_graphics(layout.graphics)
    result: list[tuple[tuple[int, ...], _GraphicRegion]] = []
    for group in caption_groups:
        caption_bbox = _union_bbox(lines[index].bbox for index in group)
        best: _BBox | None = None
        best_score = math.inf
        for region in available:
            vertical_gap = max(0.0, caption_bbox[1] - region[3], region[1] - caption_bbox[3])
            horizontal_gap = max(0.0, caption_bbox[0] - region[2], region[0] - caption_bbox[2])
            if vertical_gap > layout.height * 0.28 or horizontal_gap > layout.width * 0.28:
                continue
            score = vertical_gap + horizontal_gap * 0.5
            if region[1] > caption_bbox[3]:
                score += layout.height * 0.08
            if score < best_score:
                best = region
                best_score = score
        if best is None:
            continue
        members = _captioned_graphic_members(best, available, caption_bbox, lines, group)
        for member in members:
            available.remove(member)
        result.append(
            (
                group,
                _make_graphic_region(layout, lines, members, excluded_indices=set(group)),
            )
        )
    return result


def _captioned_graphic_members(
    nearest: _BBox,
    available: Sequence[_BBox],
    caption_bbox: _BBox,
    lines: Sequence[_Line],
    caption_indices: Sequence[int],
) -> tuple[_BBox, ...]:
    members = [nearest]
    if nearest[3] > caption_bbox[1]:
        return tuple(members)

    caption_size = max(lines[index].max_size for index in caption_indices)
    maximum_gap = caption_size * 6.0
    current = nearest
    candidates = sorted(
        (region for region in available if region != nearest and region[3] <= nearest[1]),
        key=lambda region: region[3],
        reverse=True,
    )
    for candidate in candidates:
        gap = current[1] - candidate[3]
        if gap < 0:
            continue
        if gap > maximum_gap:
            break
        if not _graphics_horizontally_aligned(candidate, current, caption_size):
            break
        intervening = _lines_between_graphics(
            candidate,
            current,
            lines,
            excluded_indices=set(caption_indices),
        )
        if any(_CAPTION.match(line.text) for line in intervening):
            break
        ownership_regions = (
            (
                candidate[0] - _GRAPHIC_PADDING,
                candidate[1] - _GRAPHIC_PADDING,
                candidate[2] + _GRAPHIC_PADDING,
                candidate[3] + _GRAPHIC_PADDING,
            ),
            (
                current[0] - _GRAPHIC_PADDING,
                current[1] - _GRAPHIC_PADDING,
                current[2] + _GRAPHIC_PADDING,
                current[3] + _GRAPHIC_PADDING,
            ),
        )
        bridge_is_owned = bool(intervening) and all(
            _bbox_belongs_to_graphic_regions(line.bbox, ownership_regions) for line in intervening
        )
        if intervening and not bridge_is_owned:
            break
        if gap > caption_size * 1.75 and not bridge_is_owned:
            break
        members.append(candidate)
        current = candidate
    return tuple(members)


def _lines_between_graphics(
    first: _BBox,
    second: _BBox,
    lines: Sequence[_Line],
    *,
    excluded_indices: set[int],
) -> list[_Line]:
    upper, lower = sorted((first, second), key=lambda bbox: bbox[1])
    corridor = _union_bbox((upper, lower))
    return [
        line
        for index, line in enumerate(lines)
        if index not in excluded_indices
        and line.bbox[1] < lower[1]
        and line.bbox[3] > upper[3]
        and _horizontal_overlap_ratio(line.bbox, corridor) >= 0.5
    ]


def _graphics_horizontally_aligned(first: _BBox, second: _BBox, text_size: float) -> bool:
    first_width = first[2] - first[0]
    second_width = second[2] - second[0]
    width_ratio = min(first_width, second_width) / max(first_width, second_width, 1.0)
    first_center = (first[0] + first[2]) / 2
    second_center = (second[0] + second[2]) / 2
    return (
        width_ratio >= 0.85
        and _horizontal_overlap_ratio(first, second) >= 0.9
        and abs(first_center - second_center) <= text_size * 1.6
    )


def _make_graphic_region(
    layout: _PageLayout,
    lines: Sequence[_Line],
    members: Sequence[_BBox],
    *,
    excluded_indices: set[int],
) -> _GraphicRegion:
    core_text_regions = tuple(
        _padded_bbox(member, layout.width, layout.height, _GRAPHIC_PADDING) for member in members
    )
    absorbed_lines = [
        line.bbox
        for index, line in enumerate(lines)
        if index not in excluded_indices
        and _bbox_belongs_to_graphic_regions(line.bbox, core_text_regions)
    ]
    content_bbox = _union_bbox((*members, *absorbed_lines))
    return _GraphicRegion(
        bbox=_padded_bbox(content_bbox, layout.width, layout.height, _GRAPHIC_PADDING),
        text_regions=(*core_text_regions, *absorbed_lines),
    )


def _cluster_graphics(graphics: Sequence[_BBox]) -> list[_BBox]:
    clusters: list[_BBox] = []
    for graphic in graphics:
        merged = graphic
        remaining: list[_BBox] = []
        for cluster in clusters:
            if _boxes_near(merged, cluster, 12.0):
                merged = _union_bbox((merged, cluster))
            else:
                remaining.append(cluster)
        remaining.append(merged)
        clusters = remaining
    return clusters


def _uncaptioned_graphic_regions(
    layout: _PageLayout,
    *,
    consumed_regions: Sequence[_BBox],
) -> list[_GraphicRegion]:
    result: list[_GraphicRegion] = []
    for cluster in _cluster_graphics(layout.graphics):
        if any(_overlap_ratio(cluster, region) >= 0.8 for region in consumed_regions):
            continue
        width = cluster[2] - cluster[0]
        height = cluster[3] - cluster[1]
        if width < max(36.0, layout.width * 0.1):
            continue
        if height < max(24.0, layout.height * 0.035):
            continue
        result.append(
            _make_graphic_region(layout, layout.lines, (cluster,), excluded_indices=set())
        )
    return result


def _caption_candidate(
    lines: Sequence[_Line],
    *,
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> _Candidate:
    return _Candidate(
        kind=BlockKind.CAPTION,
        text=_join_lines(lines, hyphenated_word_pairs=hyphenated_word_pairs),
        page_index=lines[0].page_index,
        bbox=_union_bbox(line.bbox for line in lines),
        fragments=tuple((line.page_index, line.bbox) for line in lines),
    )


def _code_candidate(lines: Sequence[_Line]) -> _Candidate:
    base_x = min(line.bbox[0] for line in lines)
    character_widths = [line.size * 0.6 for line in lines if line.size > 0]
    character_width = statistics.median(character_widths) if character_widths else 6.0
    code: list[str] = []
    for line in lines:
        raw = line.raw_text.rstrip()
        if raw[:1].isspace():
            code.append(raw)
            continue
        content = raw if re.search(r"\s", raw) else line.text
        indentation = max(0, round((line.bbox[0] - base_x) / character_width))
        code.append(" " * indentation + content.lstrip())
    return _Candidate(
        kind=BlockKind.CODE,
        text="\n".join(code),
        page_index=lines[0].page_index,
        bbox=_union_bbox(line.bbox for line in lines),
        metadata={"verbatim": True, "verbatim_kind": "code"},
        fragments=tuple((line.page_index, line.bbox) for line in lines),
    )


def _text_candidate(
    kind: BlockKind,
    lines: Sequence[_Line],
    *,
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> _Candidate:
    return _Candidate(
        kind=kind,
        text=_join_lines(lines, hyphenated_word_pairs=hyphenated_word_pairs),
        page_index=lines[0].page_index,
        bbox=_union_bbox(line.bbox for line in lines),
        fragments=tuple((line.page_index, line.bbox) for line in lines),
    )


def _observed_hyphenated_word_pairs(lines: Iterable[_Line]) -> frozenset[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for line in lines:
        for token in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)+", line.text):
            parts = token.casefold().split("-")
            pairs.update(zip(parts[:-1], parts[1:], strict=True))
    return frozenset(pairs)


def _join_lines(
    lines: Sequence[_Line],
    *,
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> str:
    text = lines[0].text.strip()
    for line in lines[1:]:
        following = line.text.strip()
        if text.endswith("-") and (following[:1].islower() or following[:1].isdigit()):
            text = _join_hyphenated_line_break(
                text,
                following,
                hyphenated_word_pairs=hyphenated_word_pairs,
            )
        else:
            text = f"{text} {following}"
    return _normalise_text(text)


def _join_hyphenated_line_break(
    text: str,
    following: str,
    *,
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> str:
    if following[:1].isdigit():
        return text + following
    trailing = re.search(r"(?P<token>[^\W\d_]+(?:-[^\W\d_]+)*)-$", text)
    leading = re.match(r"(?P<token>[^\W\d_]+(?:-[^\W\d_]+)*)", following)
    preserve_hyphen = False
    if trailing is not None and leading is not None:
        trailing_parts = trailing.group("token").casefold().split("-")
        leading_token = leading.group("token").casefold()
        pair = (trailing_parts[-1], leading_token.split("-", 1)[0])
        preserve_hyphen = (
            len(trailing_parts) > 1 or "-" in leading_token or pair in hyphenated_word_pairs
        )
    return text + following if preserve_hyphen else text[:-1] + following


def _paragraph_break(previous: _Line, current: _Line, primary_left: float, size: float) -> bool:
    vertical_gap = current.bbox[1] - previous.bbox[3]
    if vertical_gap > size * 1.2:
        return True
    indented = current.bbox[0] > primary_left + size * 0.8
    return indented and bool(_BODY_END.search(previous.text))


def _merge_cross_page_paragraphs(
    candidates: Sequence[_Candidate],
    *,
    hyphenated_word_pairs: frozenset[tuple[str, str]],
) -> list[_Candidate]:
    result = list(candidates)
    previous_index = 0
    while previous_index < len(result) - 1:
        previous = result[previous_index]
        following = result[previous_index + 1]
        if not _paragraphs_form_continuation(previous, following):
            previous_index += 1
            continue
        joined = (
            _join_hyphenated_line_break(
                previous.text,
                following.text,
                hyphenated_word_pairs=hyphenated_word_pairs,
            )
            if previous.text.endswith("-")
            else f"{previous.text} {following.text}"
        )
        metadata = dict(previous.metadata)
        risks = [str(risk) for risk in metadata.get("risks", [])]
        for risk in following.metadata.get("risks", []):
            if str(risk) not in risks:
                risks.append(str(risk))
        if risks:
            metadata["risks"] = risks
        result[previous_index] = replace(
            previous,
            text=_normalise_text(joined),
            metadata=metadata,
            fragments=previous.fragments + following.fragments,
        )
        del result[previous_index + 1]
    return result


def _paragraphs_form_continuation(previous: _Candidate, following: _Candidate) -> bool:
    if previous.kind is not BlockKind.PARAGRAPH or following.kind is not BlockKind.PARAGRAPH:
        return False
    if following.page_index != previous.page_index + 1:
        return False
    if previous.metadata.get("override_source") or following.metadata.get("override_source"):
        return False
    if _BODY_END.search(previous.text):
        return False
    if previous.text.endswith("-") and following.text[:1].isdigit():
        return True
    return following.text[:1].islower()


def _section_plans(
    outline: Sequence[_OutlineEntry],
    layouts: Sequence[_PageLayout],
    candidates: Sequence[_Candidate],
    filename: str,
    *,
    role_overrides: Mapping[str, SectionRole] = {},
) -> list[_SectionPlan]:
    roots = [entry for entry in outline if entry.depth == 0]
    direct_children = [entry for entry in outline if entry.depth == 1] if len(roots) == 1 else []
    if len(direct_children) >= 2:
        major = [roots[0], *direct_children]
    else:
        major = [
            entry
            for entry in outline
            if _MAJOR_HEADING.match(entry.title)
            or entry.depth == 0
            or _section_role(entry.title) is not SectionRole.BODY
        ]
    if not major and outline:
        minimum_depth = min(entry.depth for entry in outline)
        major = [entry for entry in outline if entry.depth == minimum_depth]

    plans: list[_SectionPlan] = []
    if major:
        starts = _outline_candidate_starts(major, layouts, candidates)
        first_body = next(
            (index for index, entry in enumerate(major) if _MAJOR_HEADING.match(entry.title)), 0
        )
        first_start = starts[0]
        first_candidate = min(_candidate_key(candidate) for candidate in candidates)
        if first_candidate < first_start:
            plans.append(
                _SectionPlan(
                    title="Front Matter",
                    role=role_overrides.get("front matter", SectionRole.FRONTMATTER),
                    source_href="pdf:frontmatter",
                    start=first_candidate,
                )
            )
        for index, (entry, start) in enumerate(zip(major, starts, strict=True)):
            role = role_overrides.get(entry.title.strip().casefold(), _section_role(entry.title))
            if (
                entry.title.strip().casefold() not in role_overrides
                and index < first_body
                and role is SectionRole.BODY
            ):
                role = SectionRole.FRONTMATTER
            plans.append(
                _SectionPlan(
                    title=entry.title,
                    role=role,
                    source_href=(
                        f"pdf:outline/{entry.index:04d}@p{entry.page_index + 1}"
                        f"y{_outline_start(entry, layouts)[1]:.1f}"
                    ),
                    start=start,
                )
            )
    else:
        first = min(candidates, key=_candidate_key)
        heading = next(
            (candidate.text for candidate in candidates if candidate.kind is BlockKind.HEADING),
            Path(filename).stem,
        )
        plans.append(
            _SectionPlan(
                title=heading,
                role=role_overrides.get(heading.strip().casefold(), _section_role(heading)),
                source_href="pdf:document",
                start=_candidate_key(first),
            )
        )
    return plans


def _assign_sections(
    plans: Sequence[_SectionPlan], candidates: Sequence[_Candidate]
) -> list[tuple[_SectionPlan, list[_Candidate]]]:
    result: list[tuple[_SectionPlan, list[_Candidate]]] = [(plan, []) for plan in plans]
    ordered = sorted(candidates, key=lambda item: (item.page_index, item.reading_order))
    for candidate in ordered:
        key = _candidate_key(candidate)
        selected = 0
        for index, plan in enumerate(plans):
            if plan.start <= key:
                selected = index
            else:
                break
        result[selected][1].append(candidate)
    return result


def _candidate_key(candidate: _Candidate) -> tuple[int, int]:
    return (candidate.page_index, candidate.reading_order)


def _outline_candidate_starts(
    entries: Sequence[_OutlineEntry],
    layouts: Sequence[_PageLayout],
    candidates: Sequence[_Candidate],
) -> list[tuple[int, int]]:
    by_page: dict[int, list[_Candidate]] = {}
    for candidate in sorted(candidates, key=_candidate_key):
        by_page.setdefault(candidate.page_index, []).append(candidate)

    starts: list[tuple[int, int]] = []
    previous = (-1, -1)
    for entry in entries:
        page_candidates = by_page.get(entry.page_index, [])
        identity = _heading_identity(entry.title)
        exact = [
            candidate
            for candidate in page_candidates
            if candidate.text and _heading_identity(candidate.text) == identity
        ]
        if exact:
            anchor = min(
                exact,
                key=lambda candidate: (
                    candidate.kind is not BlockKind.HEADING,
                    abs(candidate.bbox[1] - _outline_start(entry, layouts)[1]),
                    candidate.reading_order,
                ),
            )
        elif page_candidates:
            target_y = _outline_start(entry, layouts)[1]
            eligible = [
                candidate for candidate in page_candidates if _candidate_key(candidate) >= previous
            ]
            anchor = min(
                eligible or page_candidates,
                key=lambda candidate: (
                    abs(candidate.bbox[1] - target_y),
                    candidate.reading_order,
                ),
            )
        else:
            anchor = None

        start = _candidate_key(anchor) if anchor is not None else (entry.page_index, 0)
        if start < previous:
            later = [
                candidate for candidate in page_candidates if _candidate_key(candidate) >= previous
            ]
            start = _candidate_key(later[0]) if later else previous
        starts.append(start)
        previous = start
    return starts


def _read_outline(reader: PdfReader, layouts: Sequence[_PageLayout]) -> list[_OutlineEntry]:
    entries: list[_OutlineEntry] = []

    def walk(items: Iterable[Any], depth: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
                continue
            page_index = _destination_page(reader, item)
            if page_index is None or page_index < 0 or page_index >= len(layouts):
                continue
            raw_top = getattr(item, "top", None)
            top = float(raw_top) if raw_top is not None else None
            title = _normalise_text(str(getattr(item, "title", "")))
            if not title:
                continue
            entries.append(
                _OutlineEntry(
                    index=len(entries),
                    title=title,
                    depth=depth,
                    page_index=page_index,
                    top=top,
                )
            )

    try:
        walk(reader.outline, 0)
    except (AttributeError, IndexError, KeyError, PyPdfError, TypeError, ValueError):
        return []
    return entries


def _destination_page(reader: PdfReader, item: Any) -> int | None:
    try:
        page_index = reader.get_destination_page_number(item)
    except (AttributeError, IndexError, KeyError, PyPdfError, TypeError, ValueError):
        return None
    return int(page_index) if page_index is not None else None


def _outline_start(entry: _OutlineEntry, layouts: Sequence[_PageLayout]) -> tuple[int, float]:
    if entry.top is None:
        return (entry.page_index, 0.0)
    height = layouts[entry.page_index].height
    return (entry.page_index, max(0.0, min(height, height - entry.top)))


def _is_heading(line: _Line, body_size: float, outline_titles: set[str]) -> bool:
    text = _normalise_text(line.text)
    if _heading_identity(text) in outline_titles:
        return True
    if len(text) > 180 or _LIST_MARKER.match(text) or "(cid:" in text:
        return False
    if _HEADING_NUMBER.match(text) and line.size >= body_size * 0.9:
        return (
            line.size >= body_size * 1.04
            or line.bold_ratio >= 0.6
            or bool(_EMPHASIS_FONT.search(line.font))
        )
    if re.match(r"^(?:chapter|part)\b", text, re.IGNORECASE):
        return True
    if line.size >= body_size * 1.18:
        return True
    return line.bold_ratio >= 0.6 and line.size >= body_size * 1.04


def _heading_level(line: _Line, body_size: float) -> int:
    match = re.match(r"^((?:\d+|[a-z])(?:\.\d+)*)\.?\b", line.text, re.IGNORECASE)
    if match:
        return min(match.group(1).count(".") + 1, 6)
    if line.size >= body_size * 1.8:
        return 1
    if line.size >= body_size * 1.3:
        return 2
    return 3


def _heading_lines_belong_together(previous: _Line, current: _Line) -> bool:
    if abs(previous.size - current.size) > max(0.5, previous.size * 0.06):
        return False
    vertical_gap = current.bbox[1] - previous.bbox[3]
    if vertical_gap < -previous.size * 0.1 or vertical_gap > previous.size * 0.35:
        return False
    if bool(_HEADING_NUMBER.match(previous.text)) and bool(_HEADING_NUMBER.match(current.text)):
        return False
    alignment_tolerance = previous.size * 0.6
    numbered_prefix = re.match(r"^(?:\d+|[a-z])(?:\.\d+)*\.?\s+", previous.text, re.IGNORECASE)
    hanging_indent = bool(
        numbered_prefix
        and 0 < current.bbox[0] - previous.bbox[0] <= len(numbered_prefix.group()) * previous.size
    )
    return (
        hanging_indent
        or abs(previous.bbox[0] - current.bbox[0]) <= alignment_tolerance
        or abs(previous.bbox[2] - current.bbox[2]) <= alignment_tolerance
        or abs((previous.bbox[0] + previous.bbox[2]) - (current.bbox[0] + current.bbox[2]))
        <= alignment_tolerance * 2
    )


def _primary_column_left(lines: Sequence[_Line], body_size: float) -> float:
    starts: Counter[int] = Counter()
    for line in lines:
        if abs(line.size - body_size) > body_size * 0.15 or len(line.text) < 20:
            continue
        starts[round(line.bbox[0] / 6)] += len(line.text)
    if not starts:
        return min((line.bbox[0] for line in lines), default=0.0)
    return starts.most_common(1)[0][0] * 6.0


def _looks_like_code(text: str) -> bool:
    if re.match(r"^\s*[>$%]\s+\S+(?:\s+\S+)*\s*$", text) and re.search(r"\s(?:--?|/)\S+", text):
        return True
    return bool(re.search(r"[{};=]|\b(?:class|struct|void|int|float|return)\b", text))


def _section_role(title: str) -> SectionRole:
    value = title.strip().casefold()
    if re.match(
        r"^(?:cover|title page|copyright|dedication|(?:brief |detailed )?(?:table of )?contents|"
        r"preface|foreword|front matter|acknowledg(?:e)?ments|"
        r"about (?:this book|the authors?|the cover))\b",
        value,
    ):
        return SectionRole.FRONTMATTER
    if re.match(r"^(?:appendix|bibliography|references|index|glossary)\b", value):
        return SectionRole.BACKMATTER
    return SectionRole.BODY


def _crop_href(page_index: int, bbox: _BBox) -> str:
    bbox_value = ",".join(f"{value:.2f}" for value in _quantise_bbox(bbox))
    return f"{_CROP_PREFIX}page={page_index}&bbox={bbox_value}&dpi={_CROP_DPI}"


def _parse_crop_href(href: str) -> tuple[int, _BBox, int]:
    if not href.startswith(_CROP_PREFIX):
        raise PdfError("PDF 图片定位器无效")
    try:
        query = urllib.parse.parse_qs(href.removeprefix(_CROP_PREFIX), strict_parsing=True)
        page_index = int(query["page"][0])
        values = tuple(float(value) for value in query["bbox"][0].split(","))
        dpi = int(query["dpi"][0])
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise PdfError("PDF 图片定位器无效") from exc
    if len(values) != 4 or not all(math.isfinite(value) for value in values):
        raise PdfError("PDF 图片定位器无效")
    if dpi != _CROP_DPI:
        raise PdfError("PDF 图片分辨率不受支持")
    bbox: _BBox = (values[0], values[1], values[2], values[3])
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise PdfError("PDF 图片裁剪区域无效")
    return page_index, bbox, dpi


def _object_bbox(item: Mapping[str, Any]) -> _BBox | None:
    try:
        x0 = float(item["x0"])
        top = float(item["top"])
        x1 = float(item["x1"])
        bottom = float(item["bottom"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x0, top, x1, bottom)):
        return None
    return (min(x0, x1), min(top, bottom), max(x0, x1), max(top, bottom))


def _glyph_bbox(glyph: _Glyph) -> _BBox:
    return (glyph.x0, glyph.top, glyph.x1, glyph.bottom)


def _union_bbox(boxes: Iterable[_BBox]) -> _BBox:
    items = list(boxes)
    if not items:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        min(box[0] for box in items),
        min(box[1] for box in items),
        max(box[2] for box in items),
        max(box[3] for box in items),
    )


def _padded_bbox(bbox: _BBox, width: float, height: float, padding: float) -> _BBox:
    return (
        max(0.0, bbox[0] - padding),
        max(0.0, bbox[1] - padding),
        min(width, bbox[2] + padding),
        min(height, bbox[3] + padding),
    )


def _boxes_near(first: _BBox, second: _BBox, distance: float) -> bool:
    return (
        first[0] <= second[2] + distance
        and second[0] <= first[2] + distance
        and first[1] <= second[3] + distance
        and second[1] <= first[3] + distance
    )


def _horizontal_gap(first: _BBox, second: _BBox) -> float:
    return max(0.0, second[0] - first[2], first[0] - second[2])


def _horizontal_overlap_ratio(first: _BBox, second: _BBox) -> float:
    overlap = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
    smallest_width = min(first[2] - first[0], second[2] - second[0])
    return overlap / smallest_width if smallest_width > 0 else 0.0


def _overlap_ratio(first: _BBox, second: _BBox) -> float:
    x_overlap = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
    y_overlap = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
    area = max((first[2] - first[0]) * (first[3] - first[1]), 1.0)
    return (x_overlap * y_overlap) / area


def _bbox_within_page(bbox: _BBox, width: float, height: float) -> _BBox | None:
    clamped: _BBox = (
        max(0.0, min(width, bbox[0])),
        max(0.0, min(height, bbox[1])),
        max(0.0, min(width, bbox[2])),
        max(0.0, min(height, bbox[3])),
    )
    if clamped[2] - clamped[0] < 1.0 or clamped[3] - clamped[1] < 1.0:
        return None
    return clamped


def _quantise_bbox(bbox: _BBox) -> _BBox:
    return (round(bbox[0], 1), round(bbox[1], 1), round(bbox[2], 1), round(bbox[3], 1))


def _bbox_token(bbox: _BBox) -> str:
    return ",".join(f"{value:.1f}" for value in bbox)


def _normalise_text(value: str) -> str:
    normalised = unicodedata.normalize("NFKC", value).replace("\u00a0", " ")
    return re.sub(r"\s+", " ", normalised).strip()


def _normalise_code(value: str) -> str:
    lines = [line.rstrip() for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip("\n")


def _heading_identity(value: str) -> str:
    normalised = _normalise_text(value).casefold()
    normalised = re.sub(r"^(\d+(?:\.\d+)*)\.\s+", r"\1 ", normalised)
    return re.sub(r"\s+", " ", normalised)


def _identity_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _metadata_text(metadata: Any, key: str) -> str | None:
    if not isinstance(metadata, Mapping):
        return None
    raw = metadata.get(key)
    if raw is None:
        return None
    value = _normalise_text(str(raw))
    return value or None


def _word_count(value: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", value, flags=re.UNICODE))


def _stable_id(*parts: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "yushu:" + ":".join(parts)).hex
