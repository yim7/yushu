from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .domain import (
    BlockKind,
    ImportedAsset,
    ImportedBlock,
    ImportedBook,
    ImportedSection,
    SectionRole,
    SourceLocator,
)
from .epub import inspect_epub_diagnostics, parse_epub, read_epub_asset
from .epub_export import export_epub
from .pdf import PdfParseOptions, inspect_pdf_diagnostics, parse_pdf, read_pdf_asset
from .recipe import BookRecipe, apply_recipe_postprocessing, load_recipe

IR_SCHEMA_VERSION = 1
IR_FILENAME = "book.ir.json"
DIAGNOSTICS_FILENAME = "diagnostics.json"
THEME_CSS_FILENAME = "theme.css"
IR_ASSET_PREFIX = "ir-asset:"

PdfBackendFunc = Callable[[bytes, str, PdfParseOptions | None], ImportedBook]


class IrError(ValueError):
    """Book IR 格式、引用或来源完整性校验失败。"""


@dataclass(frozen=True, slots=True)
class IrBundle:
    """落盘的规范化中间稿包：包含校验后的 ImportedBook、原书字节、可选资产与样式。"""

    directory: Path
    book: ImportedBook
    source_path: Path
    assets_dir: Path
    diagnostics: dict[str, Any]
    theme_css: str | None = None


def _builtin_pdf_backend(
    data: bytes,
    filename: str,
    options: PdfParseOptions | None,
) -> ImportedBook:
    return parse_pdf(data, filename, options=options)


_PDF_BACKENDS: dict[str, PdfBackendFunc] = {
    "builtin": _builtin_pdf_backend,
}


def register_pdf_backend(name: str, backend: PdfBackendFunc) -> None:
    """注册可插拔的 PDF 粗解析后端（如 MinerU / Marker / VLM 适配器）。"""

    normalised = name.strip().casefold()
    if not normalised:
        raise IrError("PDF 后端名称不能为空")
    _PDF_BACKENDS[normalised] = backend


def list_pdf_backends() -> tuple[str, ...]:
    return tuple(sorted(_PDF_BACKENDS))


def get_pdf_backend(name: str) -> PdfBackendFunc:
    normalised = name.strip().casefold()
    backend = _PDF_BACKENDS.get(normalised)
    if backend is None:
        supported = ", ".join(list_pdf_backends())
        raise IrError(f"不支持的 PDF 后端：{name!r}（已注册：{supported}）")
    return backend


def book_to_ir_dict(
    book: ImportedBook,
    *,
    diagnostics: Mapping[str, Any] | None = None,
    recipe_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """将 ImportedBook 序列化为可读、可 diff 的 Book IR v1 字典。"""

    payload: dict[str, Any] = {
        "schema_version": IR_SCHEMA_VERSION,
        "book": {
            "id": book.id,
            "source_sha256": book.source_sha256,
            "filename": book.filename,
            "source_format": book.source_format,
            "title": book.title,
            "author": book.author,
            "language": book.language,
            "publisher": book.publisher,
            "published_at": book.published_at,
        },
        "assets": [
            {
                "id": asset.id,
                "href": asset.href,
                "media_type": asset.media_type,
            }
            for asset in book.assets
        ],
        "sections": [
            {
                "id": section.id,
                "ordinal": section.ordinal,
                "title": section.title,
                "role": section.role.value,
                "source_href": section.source_href,
                "word_count": section.word_count,
                "blocks": [
                    {
                        "id": block.id,
                        "ordinal": block.ordinal,
                        "kind": block.kind.value,
                        "source_text": block.source_text,
                        "translatable": block.translatable,
                        "locator": block.locator.as_dict(),
                        "asset_id": block.asset_id,
                        "metadata": block.metadata,
                    }
                    for block in section.blocks
                ],
            }
            for section in book.sections
        ],
    }
    if recipe_summary is not None:
        payload["recipe"] = dict(recipe_summary)
    if diagnostics is not None:
        payload["diagnostics"] = dict(diagnostics)
    return payload


def book_from_ir_dict(payload: Mapping[str, Any]) -> ImportedBook:
    """反序列化并严格校验 Book IR v1 字典。"""

    if not isinstance(payload, Mapping):
        raise IrError("Book IR 根节点必须是 JSON 对象")
    version = payload.get("schema_version")
    if version != IR_SCHEMA_VERSION:
        raise IrError(f"不支持的 Book IR 版本：{version!r}（需要 {IR_SCHEMA_VERSION}）")

    raw_book = payload.get("book")
    if not isinstance(raw_book, Mapping):
        raise IrError("Book IR 缺少 book 对象")
    book_id = _require_str(raw_book, "id", "book.id")
    source_sha256 = _require_str(raw_book, "source_sha256", "book.source_sha256")
    filename = _require_str(raw_book, "filename", "book.filename")
    source_format = _require_str(raw_book, "source_format", "book.source_format")
    if source_format not in {"epub", "pdf"}:
        raise IrError(f"不支持的 source_format：{source_format!r}")
    title = _require_str(raw_book, "title", "book.title")
    author = _require_str(raw_book, "author", "book.author")
    language = _require_str(raw_book, "language", "book.language")
    publisher = str(raw_book["publisher"]) if raw_book.get("publisher") is not None else None
    published_at = (
        str(raw_book["published_at"]) if raw_book.get("published_at") is not None else None
    )

    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list):
        raise IrError("Book IR 缺少 assets 数组")
    assets: list[ImportedAsset] = []
    seen_asset_ids: set[str] = set()
    for item in raw_assets:
        if not isinstance(item, Mapping):
            raise IrError("assets 元素必须是对象")
        asset_id = _require_str(item, "id", "assets[].id")
        if asset_id in seen_asset_ids:
            raise IrError(f"重复的 asset id：{asset_id}")
        seen_asset_ids.add(asset_id)
        assets.append(
            ImportedAsset(
                id=asset_id,
                href=_require_str(item, "href", "assets[].href"),
                media_type=_require_str(item, "media_type", "assets[].media_type"),
            )
        )

    raw_sections = payload.get("sections")
    if not isinstance(raw_sections, list) or not raw_sections:
        raise IrError("Book IR 至少需要一个章节")

    sections: list[ImportedSection] = []
    seen_section_ids: set[str] = set()
    seen_section_hrefs: set[str] = set()
    seen_block_ids: set[str] = set()
    for expected_sec_ordinal, raw_section in enumerate(raw_sections):
        if not isinstance(raw_section, Mapping):
            raise IrError("sections 元素必须是对象")
        section_id = _require_str(raw_section, "id", "sections[].id")
        if section_id in seen_section_ids:
            raise IrError(f"重复的 section id：{section_id}")
        seen_section_ids.add(section_id)
        source_href = _require_str(raw_section, "source_href", "sections[].source_href")
        if source_href in seen_section_hrefs:
            raise IrError(f"重复的 section source_href：{source_href}")
        seen_section_hrefs.add(source_href)
        try:
            role = SectionRole(_require_str(raw_section, "role", "sections[].role"))
        except ValueError as exc:
            raise IrError(f"无效的章节角色：{raw_section.get('role')!r}") from exc

        raw_blocks = raw_section.get("blocks")
        if not isinstance(raw_blocks, list):
            raise IrError(f"章节 {section_id} 缺少 blocks 数组")
        blocks: list[ImportedBlock] = []
        for expected_block_ordinal, raw_block in enumerate(raw_blocks):
            if not isinstance(raw_block, Mapping):
                raise IrError("blocks 元素必须是对象")
            block_id = _require_str(raw_block, "id", "blocks[].id")
            if block_id in seen_block_ids:
                raise IrError(f"重复的 block id：{block_id}")
            seen_block_ids.add(block_id)
            try:
                kind = BlockKind(_require_str(raw_block, "kind", "blocks[].kind"))
            except ValueError as exc:
                raise IrError(f"无效的内容块类型：{raw_block.get('kind')!r}") from exc
            asset_id_raw = raw_block.get("asset_id")
            asset_id_val = str(asset_id_raw) if asset_id_raw is not None else None
            if asset_id_val is not None and asset_id_val not in seen_asset_ids:
                raise IrError(f"块 {block_id} 引用了不存在的 asset_id：{asset_id_val}")
            locator = _parse_locator(raw_block.get("locator"), block_id)
            metadata = raw_block.get("metadata")
            if metadata is None:
                metadata_dict: dict[str, Any] = {}
            elif isinstance(metadata, Mapping):
                metadata_dict = dict(metadata)
            else:
                raise IrError(f"块 {block_id} 的 metadata 必须是对象")
            blocks.append(
                ImportedBlock(
                    id=block_id,
                    section_id=section_id,
                    ordinal=expected_block_ordinal,
                    kind=kind,
                    source_text=str(raw_block.get("source_text") or ""),
                    translatable=bool(raw_block.get("translatable", False)),
                    locator=locator,
                    asset_id=asset_id_val,
                    metadata=metadata_dict,
                )
            )
        sections.append(
            ImportedSection(
                id=section_id,
                book_id=book_id,
                ordinal=expected_sec_ordinal,
                title=_require_str(raw_section, "title", "sections[].title"),
                role=role,
                source_href=source_href,
                word_count=int(raw_section.get("word_count", 0)),
                blocks=tuple(blocks),
            )
        )

    return ImportedBook(
        id=book_id,
        source_sha256=source_sha256,
        filename=filename,
        title=title,
        author=author,
        language=language,
        publisher=publisher,
        published_at=published_at,
        sections=tuple(sections),
        assets=tuple(assets),
        source_format=source_format,
    )


def parse_to_ir(
    source_path: Path,
    *,
    output_dir: Path | None = None,
    recipe_path: Path | None = None,
    pdf_backend: str | None = None,
) -> tuple[ImportedBook, dict[str, Any], BookRecipe]:
    """解析源书并应用单书 recipe/page-overrides/patches/transform，可选落盘为 Book IR 目录。"""

    resolved_source = source_path.expanduser().resolve()
    data = resolved_source.read_bytes()
    recipe = load_recipe(recipe_path) if recipe_path is not None else BookRecipe()
    source_format = _detect_source_format(data, resolved_source.name)

    if source_format == "epub":
        book = parse_epub(data, resolved_source.name, options=recipe.epub)
        diagnostics = inspect_epub_diagnostics(data)
    else:
        backend_name = (pdf_backend or recipe.pdf_backend or "builtin").strip()
        backend = get_pdf_backend(backend_name)
        book = backend(data, resolved_source.name, recipe.pdf_options)
        diagnostics = inspect_pdf_diagnostics(data)
        diagnostics["pdf_backend"] = backend_name

    book = apply_recipe_postprocessing(book, recipe)
    diagnostics["summary"] = {
        "book_id": book.id,
        "source_format": book.source_format,
        "source_sha256": book.source_sha256,
        "section_count": len(book.sections),
        "block_count": sum(len(section.blocks) for section in book.sections),
        "translatable_block_count": sum(
            1 for section in book.sections for block in section.blocks if block.translatable
        ),
        "asset_count": len(book.assets),
    }

    if output_dir is not None:
        write_ir_bundle(
            output_dir,
            book,
            data,
            diagnostics=diagnostics,
            recipe=recipe,
        )
    return book, diagnostics, recipe


def write_ir_bundle(
    output_dir: Path,
    book: ImportedBook,
    source_bytes: bytes,
    *,
    diagnostics: Mapping[str, Any] | None = None,
    recipe: BookRecipe | None = None,
) -> IrBundle:
    """将 Book IR、原书副本、诊断报告与可选单书 theme.css 原子写入目标目录。"""

    target_dir = output_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    source_target = target_dir / f"source.{book.source_format}"
    _atomic_write_bytes(source_target, source_bytes)

    recipe_summary: dict[str, Any] | None = None
    theme_css: str | None = None
    if recipe is not None:
        recipe_summary = {
            "source_dir": str(recipe.source_dir) if recipe.source_dir else None,
            "pdf_backend": recipe.pdf_backend,
            "page_override_pages": sorted(recipe.pdf_options.page_overrides),
            "ignored_pages": sorted(recipe.pdf_options.ignore_pages),
            "patch_count": len(recipe.patches),
            "has_transform_hook": recipe.transform_path is not None,
            "has_theme_css": recipe.theme_css_path is not None,
        }
        if recipe.theme_css_path is not None:
            theme_css = recipe.theme_css_path.read_text(encoding="utf-8")
            _atomic_write_bytes(target_dir / THEME_CSS_FILENAME, theme_css.encode("utf-8"))

    ir_payload = book_to_ir_dict(
        book,
        diagnostics=diagnostics,
        recipe_summary=recipe_summary,
    )
    _atomic_write_bytes(
        target_dir / IR_FILENAME,
        (json.dumps(ir_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    if diagnostics is not None:
        _atomic_write_bytes(
            target_dir / DIAGNOSTICS_FILENAME,
            (json.dumps(dict(diagnostics), ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )

    assets_dir = target_dir / "assets"
    if recipe is not None and recipe.source_dir is not None:
        recipe_assets = recipe.source_dir / "assets"
        if recipe_assets.is_dir():
            assets_dir.mkdir(parents=True, exist_ok=True)
            for item in recipe_assets.iterdir():
                if item.is_file():
                    shutil.copy2(item, assets_dir / item.name)

    return IrBundle(
        directory=target_dir,
        book=book,
        source_path=source_target,
        assets_dir=assets_dir,
        diagnostics=dict(diagnostics or {}),
        theme_css=theme_css,
    )


def load_ir_bundle(ir_dir: Path) -> IrBundle:
    """读取并校验落盘的 Book IR 目录（包含原书 SHA-256 与资产完整性）。"""

    resolved = ir_dir.expanduser().resolve()
    ir_file = resolved / IR_FILENAME
    if not ir_file.is_file():
        raise IrError(f"目录缺少 {IR_FILENAME}：{resolved}")
    try:
        payload = json.loads(ir_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IrError(f"无法读取 {ir_file}：{exc}") from exc

    book = book_from_ir_dict(payload)
    source_path = resolved / f"source.{book.source_format}"
    if not source_path.is_file():
        raise IrError(f"Book IR 目录缺少原书文件：{source_path.name}")
    actual_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
    if actual_sha != book.source_sha256:
        raise IrError("Book IR 中的 source_sha256 与原书文件实际摘要不一致")

    assets_dir = resolved / "assets"
    for asset in book.assets:
        if asset.href.startswith(IR_ASSET_PREFIX):
            asset_file = safe_ir_asset_path(assets_dir, asset.href)
            if not asset_file.is_file():
                raise IrError(f"Book IR 缺少自定义资产文件：{asset.href}")

    diagnostics_file = resolved / DIAGNOSTICS_FILENAME
    diagnostics: dict[str, Any] = {}
    if diagnostics_file.is_file():
        loaded_diag = json.loads(diagnostics_file.read_text(encoding="utf-8"))
        if isinstance(loaded_diag, dict):
            diagnostics = loaded_diag

    theme_css_path = resolved / THEME_CSS_FILENAME
    theme_css = theme_css_path.read_text(encoding="utf-8") if theme_css_path.is_file() else None
    return IrBundle(
        directory=resolved,
        book=book,
        source_path=source_path,
        assets_dir=assets_dir,
        diagnostics=diagnostics,
        theme_css=theme_css,
    )


def build_ir_preview_epub(bundle: IrBundle) -> bytes:
    """将未翻译的 Book IR 直接渲染为可预览的 EPUB 3 字节流，用于在翻译前审阅结构与图片。"""

    book = bundle.book
    assets_by_id = {asset.id: asset for asset in book.assets}

    def read_asset(asset_id: str) -> tuple[bytes, str]:
        asset = assets_by_id.get(asset_id)
        if asset is None:
            raise IrError(f"找不到资产：{asset_id}")
        if asset.href.startswith(IR_ASSET_PREFIX):
            return safe_ir_asset_path(bundle.assets_dir, asset.href).read_bytes(), asset.media_type
        if book.source_format == "pdf":
            return read_pdf_asset(bundle.source_path, asset.href), asset.media_type
        return read_epub_asset(str(bundle.source_path), asset.href), asset.media_type

    sections_payload: list[dict[str, Any]] = []
    for section in book.sections:
        blocks_payload: list[dict[str, Any]] = []
        for block in section.blocks:
            preview_text = (
                str(block.metadata.get("inline_source_text") or block.source_text)
                if block.translatable
                else block.source_text
            )
            blocks_payload.append(
                {
                    "id": block.id,
                    "ordinal": block.ordinal,
                    "kind": block.kind.value,
                    "source_text": block.source_text,
                    "translated_text": preview_text if block.translatable else None,
                    "translatable": block.translatable,
                    "locator": block.locator.as_dict(),
                    "asset_id": block.asset_id,
                    "metadata": block.metadata,
                }
            )
        sections_payload.append(
            {
                "id": section.id,
                "ordinal": section.ordinal,
                "title": section.title,
                "translated_title": section.title,
                "role": section.role.value,
                "source_href": section.source_href,
                "blocks": blocks_payload,
            }
        )

    book_payload = {
        "id": book.id,
        "title": f"[IR 预览] {book.title}",
        "author": book.author,
        "language": book.language,
    }
    return export_epub(book_payload, sections_payload, read_asset, theme_css=bundle.theme_css)


def safe_ir_asset_path(assets_dir: Path, href: str) -> Path:
    """安全解析 ir-asset:<relpath> 资产路径，防止目录穿越。"""

    if not href.startswith(IR_ASSET_PREFIX):
        raise IrError(f"无效的 IR 资产定位器：{href}")
    relative = href.removeprefix(IR_ASSET_PREFIX).strip()
    if not relative or relative.startswith(("/", "\\")):
        raise IrError(f"无效的 IR 资产路径：{href}")
    base = assets_dir.resolve()
    candidate = (base / relative).resolve()
    if candidate != base and base not in candidate.parents:
        raise IrError(f"IR 资产路径越界：{href}")
    return candidate


def _detect_source_format(data: bytes, filename: str) -> str:
    suffix = Path(filename).suffix.casefold()
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".epub":
        return "epub"
    if b"%PDF-" in data[:1024]:
        return "pdf"
    if data.startswith(b"PK"):
        return "epub"
    raise IrError("只支持 EPUB 或带文字层的 PDF")


def _parse_locator(raw: Any, block_id: str) -> SourceLocator:
    if not isinstance(raw, Mapping):
        raise IrError(f"块 {block_id} 缺少 locator 对象")
    bbox_raw = raw.get("bbox")
    bbox: tuple[float, float, float, float] | None = None
    if bbox_raw is not None:
        if not isinstance(bbox_raw, list) or len(bbox_raw) != 4:
            raise IrError(f"块 {block_id} 的 locator.bbox 无效")
        bbox = (
            float(bbox_raw[0]),
            float(bbox_raw[1]),
            float(bbox_raw[2]),
            float(bbox_raw[3]),
        )
    page_index = int(raw["page_index"]) if raw.get("page_index") is not None else None
    return SourceLocator(
        href=_require_str(raw, "href", f"blocks[{block_id}].locator.href"),
        anchor=str(raw["anchor"]) if raw.get("anchor") is not None else None,
        structural_index=str(raw.get("structural_index") or "0"),
        kind=str(raw.get("kind") or "epub"),
        page_index=page_index,
        bbox=bbox,
    )


def _require_str(mapping: Mapping[str, Any], key: str, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise IrError(f"缺少非空字符串字段：{label}")
    return value


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        handle.write(data)
        temp_path = Path(handle.name)
    temp_path.replace(target)
