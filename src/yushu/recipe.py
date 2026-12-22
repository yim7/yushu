from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .domain import (
    TRANSLATABLE_KINDS,
    BlockKind,
    ImportedBlock,
    ImportedBook,
    ImportedSection,
    SectionRole,
    SourceLocator,
)
from .epub import EpubParseOptions
from .pdf import PdfOverrideBlock, PdfPageOverride, PdfParseOptions


class RecipeError(ValueError):
    """单书 recipe、page-overrides、patches 或 transform 钩子配置无效。"""


@dataclass(frozen=True, slots=True)
class BookRecipe:
    """一本电子书的独立适配配置，完全与 Yushu 稳定内核源码隔离。"""

    source_dir: Path | None = None
    epub: EpubParseOptions = field(default_factory=EpubParseOptions)
    pdf_backend: str = "builtin"
    pdf_options: PdfParseOptions = field(default_factory=PdfParseOptions)
    metadata_overrides: Mapping[str, str] = field(default_factory=dict)
    patches: tuple[dict[str, Any], ...] = ()
    transform_path: Path | None = None
    theme_css_path: Path | None = None


def load_recipe(path: Path) -> BookRecipe:
    """从单书目录或单个 recipe.json 文件加载单书定制配置。"""

    resolved = path.expanduser().resolve()
    if not resolved.exists():
        raise RecipeError(f"recipe 路径不存在：{resolved}")

    if resolved.is_file():
        recipe_dir = resolved.parent
        raw = _read_json_object(resolved, "recipe")
        explicit_file = True
    else:
        recipe_dir = resolved
        recipe_file = recipe_dir / "recipe.json"
        raw = _read_json_object(recipe_file, "recipe") if recipe_file.is_file() else {}
        explicit_file = False

    epub_raw = raw.get("epub") or {}
    if not isinstance(epub_raw, Mapping):
        raise RecipeError("recipe.epub 必须是对象")
    epub_options = EpubParseOptions.normalised(
        code_classes=_string_tuple(epub_raw.get("code_classes"), "epub.code_classes"),
        heading_classes=_string_tuple(epub_raw.get("heading_classes"), "epub.heading_classes"),
        caption_classes=_string_tuple(epub_raw.get("caption_classes"), "epub.caption_classes"),
        ignore_classes=_string_tuple(epub_raw.get("ignore_classes"), "epub.ignore_classes"),
        drop_cap_classes=_string_tuple(epub_raw.get("drop_cap_classes"), "epub.drop_cap_classes"),
    )

    pdf_raw = raw.get("pdf") or {}
    if not isinstance(pdf_raw, Mapping):
        raise RecipeError("recipe.pdf 必须是对象")
    pdf_backend = str(pdf_raw.get("backend") or "builtin").strip() or "builtin"
    ignore_pages = frozenset(_int_list(pdf_raw.get("ignore_pages"), "pdf.ignore_pages", minimum=1))
    section_roles = _parse_section_roles(pdf_raw.get("section_roles"))

    page_overrides: dict[int, PdfPageOverride] = {}
    if not explicit_file:
        overrides_dir = recipe_dir / "page-overrides"
        if overrides_dir.is_dir():
            for file in sorted(overrides_dir.glob("*.json")):
                override = _load_page_override(file)
                if override.page in page_overrides:
                    raise RecipeError(f"第 {override.page} 页存在重复的 page-override")
                page_overrides[override.page] = override
    inline_overrides = pdf_raw.get("page_overrides")
    if inline_overrides is not None:
        if not isinstance(inline_overrides, list):
            raise RecipeError("pdf.page_overrides 必须是数组")
        for item in inline_overrides:
            override = _parse_page_override_mapping(item, "pdf.page_overrides")
            page_overrides[override.page] = override

    metadata_raw = raw.get("metadata_overrides") or {}
    if not isinstance(metadata_raw, Mapping):
        raise RecipeError("metadata_overrides 必须是对象")
    metadata_overrides: dict[str, str] = {}
    for key in ("title", "author", "language"):
        if key in metadata_raw and metadata_raw[key] is not None:
            value = str(metadata_raw[key]).strip()
            if not value:
                raise RecipeError(f"metadata_overrides.{key} 不能为空")
            metadata_overrides[key] = value

    patches: list[dict[str, Any]] = []
    inline_patches = raw.get("patches")
    if inline_patches is not None:
        patches.extend(_parse_patch_list(inline_patches, "recipe.patches"))
    if not explicit_file:
        patches_file = recipe_dir / "patches.json"
        if patches_file.is_file():
            loaded = json.loads(patches_file.read_text(encoding="utf-8"))
            items = loaded.get("patches") if isinstance(loaded, Mapping) else loaded
            patches.extend(_parse_patch_list(items, str(patches_file)))

    transform_path = _resolve_optional_path(
        recipe_dir,
        raw.get("transform"),
        default_name=None if explicit_file else "transform.py",
        label="transform",
    )
    export_raw = raw.get("export") or {}
    if not isinstance(export_raw, Mapping):
        raise RecipeError("recipe.export 必须是对象")
    theme_css_path = _resolve_optional_path(
        recipe_dir,
        export_raw.get("theme_css"),
        default_name=None if explicit_file else "theme.css",
        label="export.theme_css",
    )

    return BookRecipe(
        source_dir=recipe_dir,
        epub=epub_options,
        pdf_backend=pdf_backend,
        pdf_options=PdfParseOptions(
            page_overrides=page_overrides,
            ignore_pages=ignore_pages,
            section_roles=section_roles,
        ),
        metadata_overrides=metadata_overrides,
        patches=tuple(patches),
        transform_path=transform_path,
        theme_css_path=theme_css_path,
    )


def apply_recipe_postprocessing(book: ImportedBook, recipe: BookRecipe) -> ImportedBook:
    """依次应用 metadata_overrides、声明式 patches 与可选 transform.py 钩子。"""

    current = book
    if recipe.metadata_overrides:
        current = replace(
            current,
            title=recipe.metadata_overrides.get("title", current.title),
            author=recipe.metadata_overrides.get("author", current.author),
            language=recipe.metadata_overrides.get("language", current.language),
        )
    if recipe.patches:
        current = apply_patches(current, recipe.patches)
    if recipe.transform_path is not None:
        current = apply_transform_hook(current, recipe.transform_path)
    return normalise_book_ordinals(current)


def apply_patches(book: ImportedBook, patches: Sequence[Mapping[str, Any]]) -> ImportedBook:
    """对 Book IR 执行确定性、可审计的声明式修补操作。"""

    current = book
    for index, patch in enumerate(patches, start=1):
        op = str(patch.get("op") or "").strip()
        if not op:
            raise RecipeError(f"第 {index} 条 patch 缺少 op")
        if op == "set_book_metadata":
            current = _patch_book_metadata(current, patch)
        elif op == "set_section_title":
            current = _patch_section_title(current, patch)
        elif op == "set_section_role":
            current = _patch_section_role(current, patch)
        elif op == "merge_sections":
            current = _patch_merge_sections(current, patch)
        elif op == "drop_section":
            current = _patch_drop_section(current, patch)
        elif op == "replace_block_text":
            current = _patch_replace_block_text(current, patch)
        elif op == "set_block_kind":
            current = _patch_set_block_kind(current, patch)
        elif op == "merge_blocks":
            current = _patch_merge_blocks(current, patch)
        elif op == "drop_block":
            current = _patch_drop_block(current, patch)
        elif op == "insert_block":
            current = _patch_insert_block(current, patch)
        else:
            raise RecipeError(f"第 {index} 条 patch 不支持 op={op!r}")
    return normalise_book_ordinals(current)


def apply_transform_hook(book: ImportedBook, hook_path: Path) -> ImportedBook:
    """运行单书目录中的 transform.py::transform(book) 钩子。"""

    resolved = hook_path.expanduser().resolve()
    if not resolved.is_file():
        raise RecipeError(f"transform 钩子文件不存在：{resolved}")
    module_name = f"yushu_book_transform_{hashlib.sha256(str(resolved).encode()).hexdigest()[:12]}"
    spec = importlib.util.spec_from_file_location(module_name, resolved)
    if spec is None or spec.loader is None:
        raise RecipeError(f"无法加载 transform 钩子：{resolved}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fn = getattr(module, "transform", None)
    if not callable(fn):
        raise RecipeError(f"{resolved} 必须定义可调用函数 transform(book)")
    result = fn(book)
    if not isinstance(result, ImportedBook):
        raise RecipeError("transform(book) 必须返回 ImportedBook 实例")
    return normalise_book_ordinals(result)


def normalise_book_ordinals(book: ImportedBook) -> ImportedBook:
    """重排章节/块序号并重算字数，确保修补后仍满足内核不变量。"""

    sections: list[ImportedSection] = []
    for section_ordinal, section in enumerate(book.sections):
        blocks = tuple(
            replace(
                block,
                section_id=section.id,
                ordinal=block_ordinal,
                translatable=(
                    block.translatable
                    and block.kind in TRANSLATABLE_KINDS
                    and bool(block.source_text.strip())
                    and not bool(block.metadata.get("verbatim"))
                ),
            )
            for block_ordinal, block in enumerate(section.blocks)
        )
        sections.append(
            replace(
                section,
                book_id=book.id,
                ordinal=section_ordinal,
                word_count=sum(_word_count(block.source_text) for block in blocks),
                blocks=blocks,
            )
        )
    if not sections:
        raise RecipeError("修补后的书籍至少需要保留一个章节")
    return replace(book, sections=tuple(sections))


def _patch_book_metadata(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    return replace(
        book,
        title=str(patch["title"]).strip() if "title" in patch else book.title,
        author=str(patch["author"]).strip() if "author" in patch else book.author,
        language=str(patch["language"]).strip() if "language" in patch else book.language,
    )


def _patch_section_title(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    index = _find_section_index(book, patch)
    title = str(patch.get("title") or "").strip()
    if not title:
        raise RecipeError("set_section_title 需要非空 title")
    sections = list(book.sections)
    sections[index] = replace(sections[index], title=title)
    return replace(book, sections=tuple(sections))


def _patch_section_role(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    index = _find_section_index(book, patch)
    role = _parse_role(patch.get("role"))
    sections = list(book.sections)
    sections[index] = replace(sections[index], role=role)
    return replace(book, sections=tuple(sections))


def _patch_merge_sections(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    target_index = _find_section_index(book, {"section_id": patch.get("into_section_id"),
                                              "section_ordinal": patch.get("into_section_ordinal")})
    source_index = _find_section_index(book, {"section_id": patch.get("from_section_id"),
                                              "section_ordinal": patch.get("from_section_ordinal")})
    if target_index == source_index:
        raise RecipeError("merge_sections 的目标与来源章节不能相同")
    sections = list(book.sections)
    target = sections[target_index]
    source = sections[source_index]
    merged_blocks = tuple(
        replace(block, section_id=target.id)
        for block in (*target.blocks, *source.blocks)
    )
    sections[target_index] = replace(target, blocks=merged_blocks)
    del sections[source_index]
    return replace(book, sections=tuple(sections))


def _patch_drop_section(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    index = _find_section_index(book, patch)
    sections = list(book.sections)
    del sections[index]
    return replace(book, sections=tuple(sections))


def _patch_replace_block_text(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    section_index, block_index = _find_block_position(book, patch)
    text = str(patch.get("text", ""))
    sections = list(book.sections)
    blocks = list(sections[section_index].blocks)
    block = blocks[block_index]
    blocks[block_index] = replace(
        block,
        source_text=text,
        translatable=(
            block.kind in TRANSLATABLE_KINDS
            and bool(text.strip())
            and not bool(block.metadata.get("verbatim"))
        ),
    )
    sections[section_index] = replace(sections[section_index], blocks=tuple(blocks))
    return replace(book, sections=tuple(sections))


def _patch_set_block_kind(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    section_index, block_index = _find_block_position(book, patch)
    kind = _parse_block_kind(patch.get("kind"))
    sections = list(book.sections)
    blocks = list(sections[section_index].blocks)
    block = blocks[block_index]
    metadata = dict(block.metadata)
    if kind is BlockKind.CODE:
        metadata["verbatim"] = True
        metadata["verbatim_kind"] = "code"
    else:
        metadata.pop("verbatim", None)
        metadata.pop("verbatim_kind", None)
    if kind is BlockKind.HEADING and "heading_level" in patch:
        metadata["heading_level"] = int(patch["heading_level"])
    blocks[block_index] = replace(
        block,
        kind=kind,
        translatable=(kind in TRANSLATABLE_KINDS and bool(block.source_text.strip())),
        metadata=metadata,
    )
    sections[section_index] = replace(sections[section_index], blocks=tuple(blocks))
    return replace(book, sections=tuple(sections))


def _patch_merge_blocks(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    block_ids = patch.get("block_ids")
    if not isinstance(block_ids, list) or len(block_ids) < 2:
        raise RecipeError("merge_blocks 需要至少两个 block_ids")
    separator = str(patch.get("separator", " "))
    positions = [_find_block_position(book, {"block_id": str(bid)}) for bid in block_ids]
    section_indices = {sec for sec, _ in positions}
    if len(section_indices) != 1:
        raise RecipeError("merge_blocks 只能合并同一章节内的块")
    section_index = next(iter(section_indices))
    block_indices = [idx for _, idx in positions]
    if len(set(block_indices)) != len(block_indices):
        raise RecipeError("merge_blocks 包含重复的 block_id")

    sections = list(book.sections)
    blocks = list(sections[section_index].blocks)
    first_index = block_indices[0]
    first = blocks[first_index]
    merged_text = separator.join(
        blocks[idx].source_text for idx in block_indices if blocks[idx].source_text
    )
    blocks[first_index] = replace(
        first,
        source_text=merged_text,
        translatable=(
            first.kind in TRANSLATABLE_KINDS
            and bool(merged_text.strip())
            and not bool(first.metadata.get("verbatim"))
        ),
    )
    for idx in sorted(block_indices[1:], reverse=True):
        del blocks[idx]
    sections[section_index] = replace(sections[section_index], blocks=tuple(blocks))
    return replace(book, sections=tuple(sections))


def _patch_drop_block(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    section_index, block_index = _find_block_position(book, patch)
    sections = list(book.sections)
    blocks = list(sections[section_index].blocks)
    del blocks[block_index]
    sections[section_index] = replace(sections[section_index], blocks=tuple(blocks))
    return replace(book, sections=tuple(sections))


def _patch_insert_block(book: ImportedBook, patch: Mapping[str, Any]) -> ImportedBook:
    section_index = _find_section_index(book, patch)
    sections = list(book.sections)
    section = sections[section_index]
    blocks = list(section.blocks)
    kind = _parse_block_kind(patch.get("kind"))
    text = str(patch.get("text") or "")
    if kind is not BlockKind.IMAGE and not text.strip():
        raise RecipeError("insert_block 非图片块需要非空 text")
    position = int(patch.get("ordinal", len(blocks)))
    position = max(0, min(position, len(blocks)))
    metadata = dict(patch.get("metadata") or {})
    if kind is BlockKind.HEADING:
        metadata.setdefault("heading_level", int(patch.get("heading_level", 2)))
    if kind is BlockKind.CODE:
        metadata["verbatim"] = True
        metadata["verbatim_kind"] = "code"
    metadata.setdefault("patch_inserted", True)
    block_id = str(
        patch.get("block_id")
        or uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"yushu:patch:{book.source_sha256}:{section.id}:{position}:{kind.value}:{text}",
        ).hex
    )
    new_block = ImportedBlock(
        id=block_id,
        section_id=section.id,
        ordinal=position,
        kind=kind,
        source_text=text,
        translatable=(kind in TRANSLATABLE_KINDS and bool(text.strip())),
        locator=SourceLocator(
            href=section.source_href,
            anchor=None,
            structural_index=f"patch:{position}",
            kind=book.source_format,
            page_index=int(patch["page_index"]) if "page_index" in patch else None,
        ),
        asset_id=str(patch["asset_id"]) if patch.get("asset_id") else None,
        metadata=metadata,
    )
    blocks.insert(position, new_block)
    sections[section_index] = replace(section, blocks=tuple(blocks))
    return replace(book, sections=tuple(sections))


def _find_section_index(book: ImportedBook, selector: Mapping[str, Any]) -> int:
    section_id = selector.get("section_id")
    if section_id:
        for index, section in enumerate(book.sections):
            if section.id == str(section_id):
                return index
        raise RecipeError(f"找不到章节 section_id={section_id!r}")
    if selector.get("section_ordinal") is not None:
        ordinal = int(selector["section_ordinal"])
        if 0 <= ordinal < len(book.sections):
            return ordinal
        raise RecipeError(f"章节序号越界：section_ordinal={ordinal}")
    section_title = selector.get("section_title")
    if section_title:
        target = str(section_title).strip().casefold()
        for index, section in enumerate(book.sections):
            if section.title.strip().casefold() == target:
                return index
        raise RecipeError(f"找不到章节 section_title={section_title!r}")
    raise RecipeError("patch 必须提供 section_id、section_ordinal 或 section_title")


def _find_block_position(book: ImportedBook, selector: Mapping[str, Any]) -> tuple[int, int]:
    block_id = selector.get("block_id")
    if block_id:
        for section_index, section in enumerate(book.sections):
            for block_index, block in enumerate(section.blocks):
                if block.id == str(block_id):
                    return section_index, block_index
        raise RecipeError(f"找不到内容块 block_id={block_id!r}")
    if selector.get("block_ordinal") is not None:
        section_index = _find_section_index(book, selector)
        block_ordinal = int(selector["block_ordinal"])
        if 0 <= block_ordinal < len(book.sections[section_index].blocks):
            return section_index, block_ordinal
        raise RecipeError(f"内容块序号越界：block_ordinal={block_ordinal}")
    raise RecipeError("patch 必须提供 block_id 或 (section + block_ordinal)")


def _load_page_override(path: Path) -> PdfPageOverride:
    raw = _read_json_object(path, str(path))
    return _parse_page_override_mapping(raw, str(path))


def _parse_page_override_mapping(raw: Any, label: str) -> PdfPageOverride:
    if not isinstance(raw, Mapping):
        raise RecipeError(f"{label} 必须是 JSON 对象")
    page = int(raw.get("page", 0))
    if page < 1:
        raise RecipeError(f"{label} 的 page 必须是 >= 1 的整数")
    raw_blocks = raw.get("blocks")
    if not isinstance(raw_blocks, list):
        raise RecipeError(f"{label} 的 blocks 必须是数组")
    blocks: list[PdfOverrideBlock] = []
    for item in raw_blocks:
        if not isinstance(item, Mapping):
            raise RecipeError(f"{label}.blocks 的每一项必须是对象")
        kind = _parse_block_kind(item.get("kind"))
        text = str(item.get("text") or "")
        bbox = _parse_bbox(item.get("bbox"), f"{label}.bbox")
        crop_bbox = _parse_bbox(item.get("crop_bbox"), f"{label}.crop_bbox")
        metadata = dict(item.get("metadata") or {})
        if kind is BlockKind.HEADING and "level" in item:
            metadata.setdefault("heading_level", int(item["level"]))
        if "alt" in item:
            metadata.setdefault("alt", str(item["alt"]))
        blocks.append(
            PdfOverrideBlock(
                kind=kind,
                text=text,
                bbox=bbox,
                crop_bbox=crop_bbox,
                metadata=metadata,
            )
        )
    return PdfPageOverride(
        page=page,
        blocks=tuple(blocks),
        source=str(raw.get("source") or "page-override"),
    )


def _parse_bbox(raw: Any, label: str) -> tuple[float, float, float, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) != 4:
        raise RecipeError(f"{label} 必须是 4 个数字 [x0, top, x1, bottom]")
    values = tuple(float(item) for item in raw)
    if values[2] <= values[0] or values[3] <= values[1]:
        raise RecipeError(f"{label} 坐标范围无效")
    return (values[0], values[1], values[2], values[3])


def _parse_block_kind(raw: Any) -> BlockKind:
    try:
        return BlockKind(str(raw or "").strip())
    except ValueError as exc:
        raise RecipeError(f"不支持的块类型：{raw!r}") from exc


def _parse_role(raw: Any) -> SectionRole:
    try:
        return SectionRole(str(raw or "").strip())
    except ValueError as exc:
        raise RecipeError(f"不支持的章节角色：{raw!r}") from exc


def _parse_section_roles(raw: Any) -> dict[str, SectionRole]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise RecipeError("pdf.section_roles 必须是对象")
    return {str(key).strip().casefold(): _parse_role(value) for key, value in raw.items()}


def _parse_patch_list(raw: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise RecipeError(f"{label} 必须是数组")
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise RecipeError(f"{label} 的每一项必须是对象")
        result.append(dict(item))
    return result


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RecipeError(f"无法解析 {label} JSON ({path})：{exc}") from exc
    if not isinstance(loaded, Mapping):
        raise RecipeError(f"{label} 根节点必须是 JSON 对象")
    return dict(loaded)


def _string_tuple(raw: Any, label: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise RecipeError(f"{label} 必须是字符串数组")
    return tuple(item.strip() for item in raw if item.strip())


def _int_list(raw: Any, label: str, *, minimum: int = 0) -> list[int]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise RecipeError(f"{label} 必须是整数数组")
    result: list[int] = []
    for item in raw:
        if not isinstance(item, int) or isinstance(item, bool) or item < minimum:
            raise RecipeError(f"{label} 必须包含 >= {minimum} 的整数")
        result.append(item)
    return result


def _resolve_optional_path(
    base_dir: Path,
    configured: Any,
    *,
    default_name: str | None,
    label: str,
) -> Path | None:
    if configured is not None:
        candidate = (base_dir / str(configured)).resolve()
        if not candidate.is_file():
            raise RecipeError(f"{label} 指定的文件不存在：{candidate}")
        return candidate
    if default_name is not None:
        candidate = (base_dir / default_name).resolve()
        if candidate.is_file():
            return candidate
    return None


def _word_count(value: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", value, flags=re.UNICODE))
