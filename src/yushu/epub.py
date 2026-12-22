from __future__ import annotations

import hashlib
import io
import posixpath
import re
import unicodedata
import uuid
import zipfile
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from html import escape as escape_markup
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring as safe_fromstring

from .captions import with_table_captions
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

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_ENTRY_COUNT = 5_000
MAX_ENTRY_BYTES = 50 * 1024 * 1024
MAX_EXPANDED_BYTES = 250 * 1024 * 1024
_EPUB_TYPE_ATTRIBUTE = "{http://www.idpf.org/2007/ops}type"

_CODE_CLASSES = frozenset({"code"})
_HEADING_CLASSES: frozenset[str] = frozenset()
_CAPTION_CLASSES = frozenset({"caption"})
_DROP_CAP_ASSET_ATTR = "data-yushu-dropcap-asset"
_INLINE_TAGS = {
    "a",
    "abbr",
    "b",
    "big",
    "br",
    "cite",
    "del",
    "em",
    "i",
    "ins",
    "kbd",
    "mark",
    "q",
    "s",
    "samp",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "time",
    "tt",
    "u",
    "var",
}
_FRONTMATTER_TITLES = {"title page", "copyright", "contents", "preface"}
_BACKMATTER_PREFIXES = (
    "index",
    "notes",
    "summary of",
    "about the author",
    "bibliography",
    "references",
    "appendix",
    "glossary",
)
_MAJOR_BODY_TOC_TITLE = re.compile(
    r"^(?:chapter\s+(?:\d+|[A-Za-z]+)\b|\d+\.(?:\s|$)|"
    r"part\s+(?:[IVXLCDM]+|\d+)\b)",
    flags=re.IGNORECASE,
)
_MAJOR_TOC_TITLE = re.compile(
    r"^(?:chapter\s+(?:\d+|[A-Za-z]+)\b|\d+\.(?:\s|$)|"
    r"appendix\s+[A-Z0-9]+\b|part\s+(?:[IVXLCDM]+|\d+)\b|"
    r"notes\s*$|index\s*$)",
    flags=re.IGNORECASE,
)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", flags=re.DOTALL)
_CSS_RULE = re.compile(r"(?P<selectors>[^{}]+)\{(?P<declarations>[^{}]*)\}")
_FONT_FAMILY_DECLARATION = re.compile(
    r"(?:^|;)\s*font-family\s*:\s*(?P<value>[^;}]+)",
    flags=re.IGNORECASE,
)
_MONOSPACE_FONT_FAMILY = re.compile(
    r"(?<![\w-])(?:courier(?:\s+new)?|monospace|consolas|menlo|monaco)(?![\w-])",
    flags=re.IGNORECASE,
)
_SIMPLE_CLASS_SELECTOR = re.compile(
    r"^\s*(?:[A-Za-z][\w-]*)?\.([A-Za-z_-][\w-]*)"
    r"(?:\s*:[A-Za-z_-][\w-]*(?:\([^)]*\))?)*\s*$"
)
_NUMBERED_SECTION_HEADING = re.compile(
    r"^(?P<number>\d+\.\d+(?:\.\d+)*)\s+"
)
_MATHML_NAMESPACE = "http://www.w3.org/1998/Math/MathML"
_MATHML_TAGS = {
    "math",
    "mfrac",
    "mi",
    "mn",
    "mo",
    "mrow",
    "mspace",
    "msqrt",
    "msub",
    "msubsup",
    "msup",
    "mtext",
}
_MATHML_INLINE_CONTAINERS = {
    "blockquote",
    "caption",
    "dd",
    "dt",
    "figcaption",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "p",
    "td",
    "th",
}
_MATHML_SANITIZER_VERSION = 1


@dataclass(frozen=True, slots=True)
class EpubParseOptions:
    """单书 EPUB 解析适配项；默认仅识别标准 HTML/EPUB 语义。"""

    code_classes: frozenset[str] = frozenset()
    heading_classes: frozenset[str] = frozenset()
    caption_classes: frozenset[str] = frozenset()
    ignore_classes: frozenset[str] = frozenset()
    drop_cap_classes: frozenset[str] = frozenset()

    @classmethod
    def normalised(
        cls,
        *,
        code_classes: tuple[str, ...] | set[str] | frozenset[str] = (),
        heading_classes: tuple[str, ...] | set[str] | frozenset[str] = (),
        caption_classes: tuple[str, ...] | set[str] | frozenset[str] = (),
        ignore_classes: tuple[str, ...] | set[str] | frozenset[str] = (),
        drop_cap_classes: tuple[str, ...] | set[str] | frozenset[str] = (),
    ) -> EpubParseOptions:
        return cls(
            code_classes=frozenset(
                item.strip().casefold() for item in code_classes if item.strip()
            ),
            heading_classes=frozenset(
                item.strip().casefold() for item in heading_classes if item.strip()
            ),
            caption_classes=frozenset(
                item.strip().casefold() for item in caption_classes if item.strip()
            ),
            ignore_classes=frozenset(
                item.strip().casefold() for item in ignore_classes if item.strip()
            ),
            drop_cap_classes=frozenset(
                item.strip().casefold() for item in drop_cap_classes if item.strip()
            ),
        )


@dataclass(frozen=True, slots=True)
class _TocEntry:
    title: str
    document_href: str
    fragment: str | None


@dataclass(slots=True)
class _BlockCandidate:
    kind: BlockKind
    text: str
    asset_id: str | None
    metadata: dict[str, object]
    anchor: str
    fingerprint_text: str
    start_index: int
    end_index: int
    identity_kind: BlockKind | None = None


@dataclass(frozen=True, slots=True)
class _SectionSlice:
    title: str
    source_href: str
    fragment: str | None
    start: int
    end: int


class EpubError(ValueError):
    """EPUB 文件无法安全、可靠地导入。"""


class EncryptedContentError(EpubError):
    """EPUB 的正文结构被加密，原型不会绕过 DRM。"""


def parse_epub(
    data: bytes,
    filename: str,
    *,
    options: EpubParseOptions | None = None,
) -> ImportedBook:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise EpubError("EPUB 文件超过原型允许的 100 MiB")

    active_options = options or EpubParseOptions()
    source_sha = hashlib.sha256(data).hexdigest()
    book_id = source_sha[:24]

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise EpubError("文件不是有效的 EPUB/ZIP") from exc

    with archive:
        names = _validate_archive(archive)
        if "META-INF/container.xml" not in names:
            raise EpubError("EPUB 缺少 META-INF/container.xml")
        _reject_encrypted_content(archive, names)

        container = _parse_xml(archive.read("META-INF/container.xml"), "container.xml")
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.attrib.get("full-path"):
            raise EpubError("container.xml 没有有效 rootfile")
        opf_path = _normalise_member(rootfile.attrib["full-path"])
        if opf_path not in names:
            raise EpubError(f"OPF 不存在：{opf_path}")

        opf = _parse_xml(archive.read(opf_path), opf_path)
        opf_dir = posixpath.dirname(opf_path)
        metadata = _read_metadata(opf)
        manifest = _read_manifest(opf, opf_dir)
        spine = _read_spine(opf, manifest)
        monospace_classes = _read_monospace_classes(archive, manifest, names)
        toc_entries = _read_toc_entries(archive, opf, manifest, names)
        major_toc_entries = _major_toc_entries(
            _read_toc_entries(archive, opf, manifest, names, recursive=True),
            spine,
        )

        image_assets = _read_image_assets(book_id, manifest)
        assets_by_href = {asset.href: asset for asset in image_assets}
        sections: list[ImportedSection] = []
        for href in spine:
            if href not in names:
                raise EpubError(f"spine 文档不存在：{href}")
            root = _parse_xml(archive.read(href), href)
            _apply_dom_options(
                root,
                active_options,
                base_dir=posixpath.dirname(href),
                assets_by_href=assets_by_href,
            )
            document_entries = [entry for entry in toc_entries if entry.document_href == href]
            extracted_sections = _extract_sections(
                root=root,
                book_sha=source_sha,
                book_id=book_id,
                document_href=href,
                toc_entries=document_entries,
                fallback_title=(
                    _first_heading(root, heading_classes=active_options.heading_classes)
                    or metadata.get("title")
                    or PurePosixPath(href).stem
                ),
                start_ordinal=len(sections),
                assets_by_href=assets_by_href,
                monospace_classes=monospace_classes,
                options=active_options,
            )
            sections.extend(extracted_sections)

        sections = _group_sections_by_major_toc(
            sections,
            major_toc_entries,
            book_sha=source_sha,
            book_id=book_id,
        )
        if not sections:
            raise EpubError("EPUB 没有可读取的正文块")

        return ImportedBook(
            id=book_id,
            source_sha256=source_sha,
            filename=filename,
            title=metadata.get("title") or filename,
            author=metadata.get("creator") or "未知作者",
            language=metadata.get("language") or "und",
            publisher=metadata.get("publisher"),
            published_at=metadata.get("date"),
            sections=tuple(with_table_captions(section) for section in sections),
            assets=tuple(image_assets),
            source_format="epub",
        )


def _validate_archive(archive: zipfile.ZipFile) -> set[str]:
    infos = archive.infolist()
    if len(infos) > MAX_ENTRY_COUNT:
        raise EpubError("EPUB 压缩项过多")

    total = 0
    names: set[str] = set()
    for info in infos:
        name = _normalise_member(info.filename)
        if name in names and not info.is_dir():
            raise EpubError(f"EPUB 包含重复路径：{name}")
        names.add(name)
        if info.file_size > MAX_ENTRY_BYTES:
            raise EpubError(f"EPUB 单个资源过大：{name}")
        total += info.file_size
        if total > MAX_EXPANDED_BYTES:
            raise EpubError("EPUB 解压后总大小超过原型限制")
    return names


def _normalise_member(path: str) -> str:
    path = path.replace("\\", "/")
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        raise EpubError(f"EPUB 包含不安全路径：{path}")
    normalised = posixpath.normpath(path)
    if normalised in {"", "."}:
        raise EpubError("EPUB 包含空路径")
    return normalised


def _resolve_member(base_dir: str, href: str) -> str:
    href = href.split("#", 1)[0]
    return _normalise_member(posixpath.normpath(posixpath.join(base_dir, href)))


def _parse_xml(data: bytes, label: str) -> ET.Element:
    try:
        return safe_fromstring(data)
    except ET.ParseError as exc:
        raise EpubError(f"XML 解析失败：{label}") from exc


def _reject_encrypted_content(archive: zipfile.ZipFile, names: set[str]) -> None:
    path = "META-INF/encryption.xml"
    if path not in names:
        return
    root = _parse_xml(archive.read(path), path)
    for reference in root.findall(".//{*}CipherReference"):
        uri = reference.attrib.get("URI", "")
        suffix = PurePosixPath(uri).suffix.lower()
        if suffix not in {".ttf", ".otf", ".woff", ".woff2"}:
            raise EncryptedContentError(f"EPUB 内容被加密：{uri or '未知资源'}")


def _read_metadata(opf: ET.Element) -> dict[str, str]:
    result: dict[str, str] = {}
    for key in ("title", "creator", "language", "publisher", "date"):
        element = opf.find(f".//{{http://purl.org/dc/elements/1.1/}}{key}")
        if element is not None and element.text:
            result[key] = _normalise_text(element.text)
    return result


def _read_manifest(opf: ET.Element, opf_dir: str) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for item in opf.findall(".//{*}manifest/{*}item"):
        item_id = item.attrib.get("id")
        href = item.attrib.get("href")
        if not item_id or not href:
            continue
        result[item_id] = {
            "href": _resolve_member(opf_dir, href),
            "media_type": item.attrib.get("media-type", "application/octet-stream"),
            "properties": item.attrib.get("properties", ""),
        }
    if not result:
        raise EpubError("OPF manifest 为空")
    return result


def _read_spine(opf: ET.Element, manifest: dict[str, dict[str, str]]) -> list[str]:
    result: list[str] = []
    for itemref in opf.findall(".//{*}spine/{*}itemref"):
        item_id = itemref.attrib.get("idref")
        if not item_id or item_id not in manifest:
            raise EpubError(f"spine 引用了未知 manifest 项：{item_id}")
        item = manifest[item_id]
        if item["media_type"] in {"application/xhtml+xml", "text/html"}:
            result.append(item["href"])
    if not result:
        raise EpubError("OPF spine 为空")
    return result


def _read_monospace_classes(
    archive: zipfile.ZipFile,
    manifest: dict[str, dict[str, str]],
    names: set[str],
) -> set[str]:
    classes: set[str] = set()
    for item in manifest.values():
        href = item["href"]
        if item["media_type"] != "text/css" or href not in names:
            continue
        stylesheet = archive.read(href).decode("utf-8-sig", errors="replace")
        stylesheet = _CSS_COMMENT.sub("", stylesheet)
        for rule in _CSS_RULE.finditer(stylesheet):
            declarations = rule.group("declarations")
            families = [
                declaration.group("value")
                for declaration in _FONT_FAMILY_DECLARATION.finditer(declarations)
            ]
            if not any(_MONOSPACE_FONT_FAMILY.search(family) for family in families):
                continue
            for selector in rule.group("selectors").split(","):
                match = _SIMPLE_CLASS_SELECTOR.fullmatch(selector)
                if match:
                    classes.add(match.group(1).casefold())
    return classes


def _read_toc_entries(
    archive: zipfile.ZipFile,
    opf: ET.Element,
    manifest: dict[str, dict[str, str]],
    names: set[str],
    *,
    recursive: bool = False,
) -> list[_TocEntry]:
    spine_element = opf.find(".//{*}spine")
    toc_id = spine_element.attrib.get("toc") if spine_element is not None else None
    candidates: list[str] = []
    if toc_id and toc_id in manifest:
        candidates.append(manifest[toc_id]["href"])
    candidates.extend(
        item["href"]
        for item in manifest.values()
        if item["media_type"] == "application/x-dtbncx+xml"
    )
    for toc_path in dict.fromkeys(candidates):
        if toc_path not in names:
            continue
        root = _parse_xml(archive.read(toc_path), toc_path)
        toc_dir = posixpath.dirname(toc_path)
        entries: list[_TocEntry] = []
        nav_map = root.find(".//{*}navMap")
        if nav_map is None:
            continue
        nav_points = nav_map.iter() if recursive else iter(list(nav_map))
        for nav_point in nav_points:
            if _local_name(nav_point.tag) != "navPoint":
                continue
            label = nav_point.find("./{*}navLabel/{*}text")
            content = nav_point.find("./{*}content")
            if label is None or content is None or not content.attrib.get("src"):
                continue
            raw_target = content.attrib["src"]
            raw_href, separator, raw_fragment = raw_target.partition("#")
            if not raw_href:
                continue
            entries.append(
                _TocEntry(
                    title=_normalise_text("".join(label.itertext())),
                    document_href=_resolve_member(toc_dir, raw_href),
                    fragment=unquote(raw_fragment) if separator and raw_fragment else None,
                )
            )
        return entries
    return []


def _major_toc_entries(entries: list[_TocEntry], spine: list[str]) -> list[_TocEntry]:
    """从不可靠的 NCX 层级中恢复明确的大章边界；证据不足时保持原解析行为。"""

    candidates = [
        entry
        for entry in entries
        if entry.document_href in set(spine)
        and _MAJOR_TOC_TITLE.match(entry.title)
    ]
    if sum(bool(_MAJOR_BODY_TOC_TITLE.match(entry.title)) for entry in candidates) < 2:
        return []

    by_target: dict[tuple[str, str | None], _TocEntry] = {}
    for entry in candidates:
        target = (entry.document_href, entry.fragment)
        if target in by_target:
            return []
        by_target[target] = entry
    return candidates


def _group_sections_by_major_toc(
    sections: list[ImportedSection],
    major_entries: list[_TocEntry],
    *,
    book_sha: str,
    book_id: str,
) -> list[ImportedSection]:
    if not sections or len(major_entries) < 2:
        return sections

    first_section_by_document: dict[str, int] = {}
    last_section_by_document: dict[str, int] = {}
    section_by_source_href: dict[str, int] = {}
    for index, section in enumerate(sections):
        document_href = section.source_href.partition("#")[0]
        first_section_by_document.setdefault(document_href, index)
        last_section_by_document[document_href] = index
        section_by_source_href.setdefault(section.source_href, index)

    boundaries: list[tuple[int, _TocEntry]] = []
    for entry in major_entries:
        section_index: int | None
        if entry.fragment is None:
            section_index = first_section_by_document.get(entry.document_href)
        else:
            target = f"{entry.document_href}#{entry.fragment}"
            section_index = section_by_source_href.get(target)
            if section_index is not None and _is_boundary_marker_section(
                sections[section_index]
            ):
                section_index += 1
            elif section_index is None:
                last_document_section = last_section_by_document.get(
                    entry.document_href
                )
                section_index = (
                    last_document_section + 1
                    if last_document_section is not None
                    else None
                )
        if section_index is None:
            return sections
        if section_index >= len(sections):
            return sections
        boundaries.append((section_index, entry))
    if any(
        current[0] <= previous[0]
        for previous, current in zip(boundaries, boundaries[1:])
    ):
        return sections

    grouped: list[ImportedSection] = []
    first_boundary = boundaries[0][0]
    if first_boundary:
        grouped.append(
            _combine_sections(
                sections[:first_boundary],
                title="Front Matter",
                role=SectionRole.FRONTMATTER,
                source_href=sections[0].source_href.partition("#")[0],
                book_sha=book_sha,
                book_id=book_id,
                ordinal=0,
            )
        )

    for index, (start, entry) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(sections)
        grouped.append(
            _combine_sections(
                sections[start:end],
                title=entry.title,
                role=_section_role(entry.title),
                source_href=(
                    f"{entry.document_href}#{entry.fragment}"
                    if entry.fragment
                    else entry.document_href
                ),
                book_sha=book_sha,
                book_id=book_id,
                ordinal=len(grouped),
            )
        )
    return grouped


def _is_boundary_marker_section(section: ImportedSection) -> bool:
    """判断 fragment 是否只落在上一页末尾的图片或分页标记上。"""

    return bool(section.blocks) and all(
        block.kind is BlockKind.IMAGE and not block.source_text.strip()
        for block in section.blocks
    )


def _combine_sections(
    sections: list[ImportedSection],
    *,
    title: str,
    role: SectionRole,
    source_href: str,
    book_sha: str,
    book_id: str,
    ordinal: int,
) -> ImportedSection:
    section_id = _stable_id(book_sha, "section", source_href)
    blocks: list[ImportedBlock] = []
    for section in sections:
        for block in section.blocks:
            blocks.append(
                ImportedBlock(
                    id=block.id,
                    section_id=section_id,
                    ordinal=len(blocks),
                    kind=block.kind,
                    source_text=block.source_text,
                    translatable=block.translatable,
                    locator=block.locator,
                    asset_id=block.asset_id,
                    metadata=block.metadata,
                )
            )
    return ImportedSection(
        id=section_id,
        book_id=book_id,
        ordinal=ordinal,
        title=title,
        role=role,
        source_href=source_href,
        word_count=sum(section.word_count for section in sections),
        blocks=tuple(blocks),
    )


def _read_image_assets(book_id: str, manifest: dict[str, dict[str, str]]) -> list[ImportedAsset]:
    assets: list[ImportedAsset] = []
    for item in manifest.values():
        if not item["media_type"].startswith("image/"):
            continue
        href = item["href"]
        assets.append(
            ImportedAsset(
                id=_stable_id(book_id, "asset", href),
                href=href,
                media_type=item["media_type"],
            )
        )
    return assets


def _extract_sections(
    *,
    root: ET.Element,
    book_sha: str,
    book_id: str,
    document_href: str,
    toc_entries: list[_TocEntry],
    fallback_title: str,
    start_ordinal: int,
    assets_by_href: dict[str, ImportedAsset],
    monospace_classes: set[str],
    options: EpubParseOptions,
) -> list[ImportedSection]:
    code_classes = _CODE_CLASSES | options.code_classes
    heading_classes = _HEADING_CLASSES | options.heading_classes
    caption_classes = _CAPTION_CLASSES | options.caption_classes
    elements = list(root.iter())
    parent_elements = {
        child: parent for parent in elements for child in parent
    }
    element_positions = {element: index * 2 for index, element in enumerate(elements)}
    element_ends: dict[ET.Element, int] = {}
    for element in reversed(elements):
        element_ends[element] = max(
            [element_positions[element], *(element_ends[child] for child in element)]
        )
    candidates: list[_BlockCandidate] = []
    base_dir = posixpath.dirname(document_href)
    toc_fragments = {entry.fragment for entry in toc_entries if entry.fragment}

    def emit(
        kind: BlockKind,
        text: str,
        element: ET.Element,
        *,
        asset_id: str | None = None,
        metadata: dict[str, object] | None = None,
        preserve_whitespace: bool = False,
        fingerprint_text: str | None = None,
        anchor: str | None = None,
        start_index: int | None = None,
        end_index: int | None = None,
        identity_kind: BlockKind | None = None,
    ) -> None:
        value = _normalise_code(text) if preserve_whitespace else _normalise_text(text)
        if kind is not BlockKind.IMAGE and not value:
            return
        block_metadata = dict(metadata or {})
        if kind in TRANSLATABLE_KINDS and (
            _all_text_is_monospace(
                element,
                monospace_classes,
                parent_elements,
            )
            or _is_standalone_code_comment(value)
        ):
            block_metadata["verbatim"] = True
            block_metadata["verbatim_kind"] = "code"
        drop_cap_asset = element.attrib.get(_DROP_CAP_ASSET_ATTR)
        if drop_cap_asset:
            block_metadata["drop_cap_asset_id"] = drop_cap_asset
        if kind is BlockKind.PARAGRAPH and not block_metadata.get("verbatim"):
            heading_match = _NUMBERED_SECTION_HEADING.match(value)
            if heading_match:
                block_metadata.setdefault("structural_role", "heading")
                block_metadata.setdefault(
                    "heading_level",
                    heading_match.group("number").count(".") + 1,
                )
        fingerprint_value = (
            _normalise_code(fingerprint_text)
            if preserve_whitespace and fingerprint_text is not None
            else _normalise_text(fingerprint_text)
            if fingerprint_text is not None
            else value
        )
        candidates.append(
            _BlockCandidate(
                kind=kind,
                text=value,
                asset_id=asset_id,
                metadata=block_metadata,
                anchor=(
                    anchor
                    if anchor is not None
                    else element.attrib.get("id") or element.attrib.get("name", "")
                ),
                fingerprint_text=fingerprint_value,
                start_index=(
                    element_positions[element] if start_index is None else start_index
                ),
                end_index=element_ends[element] if end_index is None else end_index,
                identity_kind=identity_kind,
            )
        )

    def contains_legacy_fragment_owner(element: ET.Element) -> bool:
        for descendant in element.iter():
            if descendant is element:
                continue
            tag = _local_name(descendant.tag)
            classes = {
                value.casefold() for value in descendant.attrib.get("class", "").split()
            }
            if tag in {"img", "pre"}:
                return True
            if tag == "div" and classes & code_classes:
                return True
            if tag == "figcaption" or (tag == "p" and classes & caption_classes):
                return True
        return False

    def contains_nested_owned_block(element: ET.Element) -> bool:
        return contains_legacy_fragment_owner(element) or any(
            descendant is not element
            and _is_mathml_root(descendant)
            and not _is_inline_mathml(descendant, parent_elements)
            for descendant in element.iter()
        )

    def contains_toc_anchor(element: ET.Element) -> bool:
        return any(
            (node.attrib.get("id") in toc_fragments)
            or (node.attrib.get("name") in toc_fragments)
            for node in element.iter()
        )

    def is_inline_tree(element: ET.Element) -> bool:
        if _is_mathml_root(element):
            return _is_inline_mathml(element, parent_elements)
        return _local_name(element.tag) in _INLINE_TAGS and all(
            is_inline_tree(child) for child in element
        )

    def contains_inline_mathml(element: ET.Element) -> bool:
        return any(
            _is_mathml_root(node) and _is_inline_mathml(node, parent_elements)
            for node in element.iter()
        )

    def is_inline_media_container(element: ET.Element) -> bool:
        return (
            _local_name(element.tag)
            in {"blockquote", "dd", "dt", "figcaption", "li", "p"}
            and all(
                _local_name(node.tag) in _INLINE_TAGS | {"img"}
                for node in element.iter()
                if node is not element
            )
        )

    def is_callout_media_table(element: ET.Element) -> bool:
        if _local_name(element.tag) != "table":
            return False
        if any(
            node is not element and _local_name(node.tag) == "table"
            for node in element.iter()
        ):
            return False
        rows = [
            node for node in element.iter() if _local_name(node.tag) == "tr"
        ]
        if len(rows) != 1:
            return False
        cells = [
            child
            for child in rows[0]
            if _local_name(child.tag) in {"td", "th"}
        ]
        if len(cells) != 3 or any(_local_name(cell.tag) == "th" for cell in cells):
            return False

        first_has_image = any(
            _local_name(node.tag) == "img" for node in cells[0].iter()
        )
        first_has_text = bool(_normalise_text("".join(cells[0].itertext())))
        spacer_has_content = any(
            _local_name(node.tag) == "img" for node in cells[1].iter()
        ) or bool(_normalise_text("".join(cells[1].itertext())))
        last_has_image = any(
            _local_name(node.tag) == "img" for node in cells[2].iter()
        )
        last_has_text = bool(_normalise_text("".join(cells[2].itertext())))
        return (
            first_has_image
            and not first_has_text
            and not spacer_has_content
            and not last_has_image
            and last_has_text
        )

    def display_group(
        element: ET.Element,
        container_candidates: list[_BlockCandidate],
    ) -> dict[str, str] | None:
        if any(
            candidate.metadata.get("display_group") is not None
            for candidate in container_candidates
        ):
            return None
        text_kinds = {
            BlockKind.HEADING,
            BlockKind.LIST_ITEM,
            BlockKind.PARAGRAPH,
            BlockKind.QUOTE,
        }
        image_indexes = [
            index
            for index, candidate in enumerate(container_candidates)
            if candidate.kind is BlockKind.IMAGE
        ]
        text_indexes = [
            index
            for index, candidate in enumerate(container_candidates)
            if candidate.kind in text_kinds
            and candidate.metadata.get("verbatim") is not True
        ]
        if (
            not image_indexes
            or not text_indexes
            or len(image_indexes) + len(text_indexes) != len(container_candidates)
        ):
            return None
        if max(image_indexes) >= min(text_indexes):
            return None

        if is_inline_media_container(element):
            pass
        elif not is_callout_media_table(element):
            return None
        return {
            "id": _stable_id(
                book_sha,
                "display-group",
                document_href,
                str(element_positions[element]),
            ),
            "kind": "media_text",
        }

    def walk_container(
        element: ET.Element,
        *,
        mixed_kind: BlockKind = BlockKind.PARAGRAPH,
        mixed_metadata: dict[str, object] | None = None,
        preserve_legacy_inline_math_fragments: bool = False,
    ) -> None:
        parts: list[str] = []
        inline_refs: list[dict[str, str]] = []
        inline_code_spans: list[dict[str, str]] = []
        inline_math_spans: list[dict[str, object]] = []
        first_index: int | None = None
        last_index: int | None = None
        buffer_anchor = ""
        pending_anchor = element.attrib.get("id") or element.attrib.get("name", "")
        container_candidate_start = len(candidates)

        def append_text(
            raw_text: str | None,
            start: int,
            end: int,
            *,
            anchor_hint: str = "",
        ) -> None:
            nonlocal first_index, last_index, buffer_anchor, pending_anchor
            if not raw_text:
                return
            parts.append(raw_text)
            if not _normalise_text(raw_text):
                return
            if first_index is None:
                first_index = start
                buffer_anchor = anchor_hint or pending_anchor
                pending_anchor = ""
            last_index = end

        def flush() -> None:
            nonlocal parts, inline_refs, inline_code_spans, inline_math_spans
            nonlocal first_index, last_index, buffer_anchor
            nonlocal pending_anchor
            inline_source_text = _normalise_text("".join(parts))
            if inline_source_text and first_index is not None and last_index is not None:
                clean_text = inline_source_text
                fingerprint_text = inline_source_text
                for span in inline_code_spans:
                    clean_text = clean_text.replace(span["token"], span["text"])
                    fingerprint_text = fingerprint_text.replace(
                        span["token"], span["text"]
                    )
                for math_span in inline_math_spans:
                    token = str(math_span["token"])
                    fallback_text = str(math_span["fallback_text"])
                    clean_text = clean_text.replace(token, fallback_text)
                    fingerprint_text = fingerprint_text.replace(
                        token,
                        fallback_text,
                    )
                for ref in inline_refs:
                    clean_text = clean_text.replace(ref["token"], "")
                    fingerprint_text = fingerprint_text.replace(
                        ref["token"], ref.get("label", "")
                    )
                metadata = dict(mixed_metadata or {})
                if inline_refs or inline_code_spans or inline_math_spans:
                    metadata["inline_source_text"] = inline_source_text
                if inline_refs:
                    metadata["inline_refs"] = list(inline_refs)
                if inline_code_spans:
                    metadata["inline_code_spans"] = list(inline_code_spans)
                if inline_math_spans:
                    metadata["inline_math_spans"] = list(inline_math_spans)
                emit(
                    mixed_kind,
                    clean_text,
                    element,
                    metadata=metadata,
                    fingerprint_text=fingerprint_text,
                    anchor=buffer_anchor,
                    start_index=first_index,
                    end_index=last_index,
                )
            parts = []
            inline_refs = []
            inline_code_spans = []
            inline_math_spans = []
            first_index = None
            last_index = None
            buffer_anchor = ""
            pending_anchor = ""

        append_text(
            element.text,
            element_positions[element],
            element_positions[element],
        )
        for child in element:
            child_anchor = child.attrib.get("id") or child.attrib.get("name", "")
            preserve_math_fragments = (
                preserve_legacy_inline_math_fragments
                and contains_inline_mathml(child)
            )
            if (
                is_inline_tree(child)
                and not contains_toc_anchor(child)
                and not preserve_math_fragments
            ):
                rendered = _render_inline_node(
                    child,
                    inline_refs,
                    inline_code_spans=inline_code_spans,
                    inline_math_spans=inline_math_spans,
                    monospace_classes=monospace_classes,
                    parent_elements=parent_elements,
                )
                if rendered:
                    append_text(
                        rendered,
                        element_positions[child],
                        element_ends[child],
                        anchor_hint=child_anchor,
                    )
                elif child_anchor:
                    pending_anchor = pending_anchor or child_anchor
            else:
                flush()
                walk(
                    child,
                    preserve_legacy_inline_math_fragments=(
                        preserve_legacy_inline_math_fragments
                    ),
                )
            append_text(
                child.tail,
                element_ends[child] + 1,
                element_ends[child] + 1,
            )
        flush()
        container_candidates = candidates[container_candidate_start:]
        group = display_group(element, container_candidates)
        if group is not None:
            for candidate in container_candidates:
                candidate.metadata["display_group"] = dict(group)

    def annotate_mathml_group(
        element: ET.Element,
        candidate_start: int,
    ) -> None:
        math_candidates = candidates[candidate_start:]
        mathml = _sanitized_mathml(element)
        if not math_candidates or mathml is None:
            return
        group_id = _stable_id(
            book_sha,
            "display-group",
            document_href,
            str(element_positions[element]),
        )
        group_size = len(math_candidates)
        for index, candidate in enumerate(math_candidates):
            candidate.metadata["verbatim"] = True
            candidate.metadata["verbatim_kind"] = "mathml"
            candidate.metadata["display_group"] = {
                "id": group_id,
                "kind": "mathml",
                "index": index,
                "size": group_size,
            }
        math_candidates[0].metadata["mathml"] = {
            key: value for key, value in mathml.items() if key != "fallback_text"
        }

    def walk(
        element: ET.Element,
        *,
        preserve_legacy_inline_math_fragments: bool = False,
    ) -> None:
        tag = _local_name(element.tag)
        classes = {value.casefold() for value in element.attrib.get("class", "").split()}

        if tag in {"script", "style", "svg"}:
            return
        if (
            _is_mathml_root(element)
            and _is_inline_mathml(element, parent_elements)
            and preserve_legacy_inline_math_fragments
        ):
            candidate_start = len(candidates)
            walk_container(element)
            annotate_mathml_group(element, candidate_start)
            return
        if _is_mathml_root(element) and not _is_inline_mathml(
            element,
            parent_elements,
        ):
            candidate_start = len(candidates)
            walk_container(element)
            annotate_mathml_group(element, candidate_start)
            return
        if tag == "div" and classes & code_classes:
            emit(
                BlockKind.CODE,
                _text_with_breaks(element),
                element,
                preserve_whitespace=True,
            )
            return
        if tag in {"pre", "code"}:
            emit(
                BlockKind.CODE,
                _text_with_breaks(element),
                element,
                preserve_whitespace=True,
            )
            return
        if tag == "img":
            src = element.attrib.get("src", "")
            asset = assets_by_href.get(_resolve_member(base_dir, src)) if src else None
            emit(
                BlockKind.IMAGE,
                "",
                element,
                asset_id=asset.id if asset else None,
                metadata={"alt": element.attrib.get("alt", "")},
            )
            return
        if tag == "table":
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            rows: list[list[str]] = []
            spans = []
            risks: list[str] = []
            table_math_spans: list[dict[str, object]] = []
            caption = element.find("./{*}caption")
            table_caption = ""
            if caption is not None:
                table_caption = _table_text_with_math_tokens(
                    caption,
                    table_math_spans,
                    scope="caption",
                )
            for row in element.findall(".//{*}tr"):
                row_cells = list(row)
                row_index = len(rows)
                cells = []
                for cell_index, cell in enumerate(row_cells):
                    visible_text = _normalise_text("".join(cell.itertext()))
                    tokenized_text = _table_text_with_math_tokens(
                        cell,
                        table_math_spans,
                        scope="cell",
                        row_index=row_index,
                        cell_index=cell_index,
                    )
                    cells.append(
                        tokenized_text
                        if "[[math:" in tokenized_text
                        else visible_text
                    )
                rows.append(cells)
                spans.append(
                    [
                        {
                            "colspan": _table_span(cell, "colspan", risks),
                            "rowspan": _table_span(cell, "rowspan", risks),
                        }
                        for cell in row_cells
                    ]
                )
            metadata: dict[str, object] = {"rows": rows, "spans": spans}
            if table_caption:
                metadata["table_caption"] = table_caption
            if table_math_spans:
                metadata["table_math_spans"] = table_math_spans
            if risks:
                metadata["risks"] = risks
            visible_rows = [
                [_normalise_text("".join(cell.itertext())) for cell in list(row)]
                for row in element.findall(".//{*}tr")
            ]
            emit(
                BlockKind.TABLE,
                "\n".join("\t".join(cells) for cells in visible_rows),
                element,
                metadata=metadata,
                preserve_whitespace=True,
            )
            return
        if tag == "blockquote":
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_kind=BlockKind.QUOTE,
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            (
                text,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            ) = (
                _inline_protected_text(
                    element,
                    monospace_classes,
                    parent_elements,
                )
            )
            quote_metadata: dict[str, object] = {}
            _add_inline_metadata(
                quote_metadata,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            )
            emit(
                BlockKind.QUOTE,
                text,
                element,
                metadata=quote_metadata,
                fingerprint_text="".join(element.itertext()),
            )
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_kind=BlockKind.HEADING,
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            flattened_text = "".join(element.itertext())
            (
                text,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            ) = _inline_protected_text(
                element,
                monospace_classes,
                parent_elements,
            )
            heading_metadata: dict[str, object] = {}
            _add_inline_metadata(
                heading_metadata,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            )
            emit(
                BlockKind.HEADING,
                text,
                element,
                metadata=heading_metadata,
                fingerprint_text=flattened_text,
            )
            return
        if tag == "li":
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_kind=BlockKind.LIST_ITEM,
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            (
                text,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            ) = (
                _inline_protected_text(
                    element,
                    monospace_classes,
                    parent_elements,
                )
            )
            item_metadata: dict[str, object] = {}
            _add_inline_metadata(
                item_metadata,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            )
            emit(
                BlockKind.LIST_ITEM,
                text,
                element,
                metadata=item_metadata,
                fingerprint_text="".join(element.itertext()),
            )
            return
        if tag == "dt":
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_kind=BlockKind.HEADING,
                    mixed_metadata={"definition_role": "term"},
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            flattened_text = "".join(element.itertext())
            (
                text,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            ) = _inline_protected_text(
                element,
                monospace_classes,
                parent_elements,
            )
            term_metadata: dict[str, object] = {"definition_role": "term"}
            _add_inline_metadata(
                term_metadata,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            )
            emit(
                BlockKind.HEADING,
                text,
                element,
                metadata=term_metadata,
                fingerprint_text=flattened_text,
            )
            return
        if tag == "dd":
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_metadata={"definition_role": "description"},
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            flattened_text = "".join(element.itertext())
            (
                text,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            ) = (
                _inline_protected_text(
                    element,
                    monospace_classes,
                    parent_elements,
                )
            )
            definition_metadata: dict[str, object] = {
                "definition_role": "description"
            }
            _add_inline_metadata(
                definition_metadata,
                inline_source_text,
                inline_refs,
                inline_code_spans,
                inline_math_spans,
            )
            emit(
                BlockKind.PARAGRAPH,
                text,
                element,
                metadata=definition_metadata,
                fingerprint_text=flattened_text,
            )
            return
        if tag == "p" or tag == "figcaption":
            flattened_text = "".join(element.itertext())
            text = flattened_text
            if classes & heading_classes:
                legacy_kind = BlockKind.HEADING
            elif "foot" in classes:
                legacy_kind = BlockKind.FOOTNOTE
            elif tag == "figcaption" or classes & caption_classes:
                legacy_kind = BlockKind.CAPTION
            else:
                legacy_kind = BlockKind.PARAGRAPH
            footnote_container = _nearest_epub_type_ancestor(
                element,
                "footnote",
                parent_elements,
            )
            kind = (
                BlockKind.FOOTNOTE
                if footnote_container is not None
                else legacy_kind
            )
            if contains_nested_owned_block(element):
                walk_container(
                    element,
                    mixed_kind=kind,
                    preserve_legacy_inline_math_fragments=(
                        contains_legacy_fragment_owner(element)
                    ),
                )
                return
            paragraph_metadata: dict[str, object] = {}
            if kind is BlockKind.FOOTNOTE:
                text, footnote_metadata = _footnote_body(element)
                paragraph_metadata.update(footnote_metadata)
            else:
                (
                    text,
                    inline_source_text,
                    inline_refs,
                    inline_code_spans,
                    inline_math_spans,
                ) = (
                    _inline_protected_text(
                        element,
                        monospace_classes,
                        parent_elements,
                    )
                )
                _add_inline_metadata(
                    paragraph_metadata,
                    inline_source_text,
                    inline_refs,
                    inline_code_spans,
                    inline_math_spans,
                )
            emit(
                kind,
                text,
                element,
                metadata=paragraph_metadata,
                fingerprint_text=flattened_text,
                anchor=(
                    footnote_container.attrib.get("id")
                    or footnote_container.attrib.get("name", "")
                    if footnote_container is not None
                    else None
                ),
                identity_kind=(
                    legacy_kind if footnote_container is not None else None
                ),
            )
            return

        walk_container(
            element,
            preserve_legacy_inline_math_fragments=(
                preserve_legacy_inline_math_fragments
            ),
        )

    body = root if _local_name(root.tag) == "body" else root.find(".//{*}body")
    walk(body if body is not None else root)
    if not candidates:
        return []

    slices = _section_slices(
        elements=elements,
        element_positions=element_positions,
        candidates=candidates,
        toc_entries=toc_entries,
        document_href=document_href,
        fallback_title=fallback_title,
    )

    prepared: list[tuple[str, _BlockCandidate]] = []
    for ordinal, candidate in enumerate(candidates):
        identity_kind = candidate.identity_kind or candidate.kind
        fingerprint = hashlib.sha256(
            f"{identity_kind}:{candidate.fingerprint_text}".encode()
        ).hexdigest()[:16]
        block_id = _stable_id(
            book_sha, "block", document_href, str(ordinal), fingerprint
        )
        prepared.append((block_id, candidate))

    anchor_to_block: dict[str, str] = {}
    for block_id, candidate in prepared:
        if candidate.anchor:
            anchor_to_block.setdefault(candidate.anchor, block_id)
        refs = candidate.metadata.get("inline_refs")
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, dict) and ref.get("backref_anchor"):
                    anchor_to_block[str(ref["backref_anchor"])] = block_id
        if candidate.metadata.get("label_anchor"):
            anchor_to_block[str(candidate.metadata["label_anchor"])] = block_id
    for section_slice in slices:
        if section_slice.fragment:
            anchor_to_block[section_slice.fragment] = prepared[section_slice.start][0]

    resolved_metadata: list[dict[str, object]] = []
    for _block_id, candidate in prepared:
        metadata = dict(candidate.metadata)
        refs = metadata.get("inline_refs")
        if isinstance(refs, list):
            resolved_refs: list[dict[str, object]] = []
            for raw_ref in refs:
                ref = dict(raw_ref) if isinstance(raw_ref, dict) else {}
                target_anchor = str(ref.get("target_anchor") or "")
                note_block_id = anchor_to_block.get(target_anchor)
                if note_block_id is None:
                    risks = metadata.setdefault("risks", [])
                    if isinstance(risks, list):
                        risks.append(
                            f"脚注引用无法解析：{target_anchor or ref.get('label') or '?'}"
                        )
                else:
                    ref["note_block_id"] = note_block_id
                resolved_refs.append(ref)
            metadata["inline_refs"] = resolved_refs
        backref_anchor = metadata.get("backref_anchor")
        if backref_anchor:
            backref_block_id = anchor_to_block.get(str(backref_anchor))
            if backref_block_id is None:
                risks = metadata.setdefault("risks", [])
                if isinstance(risks, list):
                    risks.append(f"脚注回链无法解析：{backref_anchor}")
            else:
                metadata["backref_block_id"] = backref_block_id
        resolved_metadata.append(metadata)

    sections: list[ImportedSection] = []
    for slice_ordinal, section_slice in enumerate(slices):
        section_id = _stable_id(book_sha, "section", section_slice.source_href)
        blocks: list[ImportedBlock] = []
        for global_ordinal in range(section_slice.start, section_slice.end):
            block_id, candidate = prepared[global_ordinal]
            locator_anchor = candidate.anchor
            if global_ordinal == section_slice.start and section_slice.fragment:
                locator_anchor = locator_anchor or section_slice.fragment
            blocks.append(
                ImportedBlock(
                    id=block_id,
                    section_id=section_id,
                    ordinal=global_ordinal - section_slice.start,
                    kind=candidate.kind,
                    source_text=candidate.text,
                    translatable=(
                        candidate.kind in TRANSLATABLE_KINDS
                        and candidate.metadata.get("verbatim") is not True
                    ),
                    locator=SourceLocator(
                        href=document_href,
                        anchor=locator_anchor or None,
                        structural_index=str(global_ordinal),
                    ),
                    asset_id=candidate.asset_id,
                    metadata=resolved_metadata[global_ordinal],
                )
            )
        sections.append(
            ImportedSection(
                id=section_id,
                book_id=book_id,
                ordinal=start_ordinal + slice_ordinal,
                title=section_slice.title,
                role=_section_role(section_slice.title),
                source_href=section_slice.source_href,
                word_count=sum(_word_count(block.source_text) for block in blocks),
                blocks=tuple(blocks),
            )
        )
    return sections


def _all_text_is_monospace(
    element: ET.Element,
    monospace_classes: set[str],
    parent_elements: dict[ET.Element, ET.Element],
) -> bool:
    fragments = _monospace_text_fragments(
        element,
        monospace_classes,
        parent_elements,
    )
    return bool(fragments) and all(is_monospace for _text, is_monospace in fragments)


def _is_standalone_code_comment(value: str) -> bool:
    stripped = value.strip()
    if stripped.startswith("//"):
        return True
    return stripped.startswith("/*") and stripped.endswith("*/")


def _monospace_text_fragments(
    element: ET.Element,
    monospace_classes: set[str],
    parent_elements: dict[ET.Element, ET.Element],
) -> list[tuple[str, bool]]:
    fragments: list[tuple[str, bool]] = []
    inherited_monospace = False
    ancestor = parent_elements.get(element)
    while ancestor is not None:
        if _element_uses_monospace_font(ancestor, monospace_classes):
            inherited_monospace = True
            break
        ancestor = parent_elements.get(ancestor)

    def visit(node: ET.Element, inherited: bool) -> None:
        is_monospace = inherited or _element_uses_monospace_font(
            node,
            monospace_classes,
        )
        if node.text and _normalise_text(node.text):
            fragments.append((node.text, is_monospace))
        for child in node:
            visit(child, is_monospace)
            if child.tail and _normalise_text(child.tail):
                fragments.append((child.tail, is_monospace))

    visit(element, inherited_monospace)
    return fragments


def _element_uses_monospace_font(
    element: ET.Element,
    monospace_classes: set[str],
) -> bool:
    # EPUB 的语义 code 标签无需额外 CSS 也应保持原样。
    if _local_name(element.tag) == "code":
        return True
    classes = {
        value.casefold() for value in element.attrib.get("class", "").split()
    }
    if classes & monospace_classes:
        return True
    inline_style = element.attrib.get("style", "")
    return any(
        _MONOSPACE_FONT_FAMILY.search(declaration.group("value"))
        for declaration in _FONT_FAMILY_DECLARATION.finditer(inline_style)
    )


def _section_slices(
    *,
    elements: list[ET.Element],
    element_positions: dict[ET.Element, int],
    candidates: list[_BlockCandidate],
    toc_entries: list[_TocEntry],
    document_href: str,
    fallback_title: str,
) -> list[_SectionSlice]:
    anchor_positions: dict[str, int] = {}
    for element in elements:
        for attribute in ("id", "name"):
            anchor = element.attrib.get(attribute)
            if anchor:
                anchor_positions.setdefault(anchor, element_positions[element])

    candidate_starts = [candidate.start_index for candidate in candidates]
    boundaries: list[tuple[int, _TocEntry]] = []
    seen_boundaries: set[int] = set()
    unresolved_boundary = False
    for entry in toc_entries:
        candidate_index: int | None
        if entry.fragment is None:
            candidate_index = 0
        else:
            anchor_position = anchor_positions.get(entry.fragment)
            if anchor_position is None:
                unresolved_boundary = True
                continue
            candidate_index = _candidate_index_at_or_after(
                candidates, candidate_starts, anchor_position
            )
            if candidate_index is None:
                unresolved_boundary = True
                continue
        if candidate_index in seen_boundaries:
            continue
        seen_boundaries.add(candidate_index)
        boundaries.append((candidate_index, entry))

    boundaries.sort(key=lambda boundary: boundary[0])
    if unresolved_boundary or not boundaries or any(
        current[0] <= previous[0]
        for previous, current in zip(boundaries, boundaries[1:])
    ):
        return [_whole_document_slice(document_href, fallback_title, toc_entries, candidates)]

    if len(boundaries) == 1 and boundaries[0][0] == 0:
        return [
            _SectionSlice(
                title=boundaries[0][1].title or fallback_title,
                source_href=document_href,
                fragment=boundaries[0][1].fragment,
                start=0,
                end=len(candidates),
            )
        ]

    slices: list[_SectionSlice] = []
    first_boundary = boundaries[0][0]
    if first_boundary > 0:
        prefix_title = next(
            (
                candidate.text
                for candidate in candidates[:first_boundary]
                if candidate.kind is BlockKind.HEADING
            ),
            "Front Matter",
        )
        slices.append(
            _SectionSlice(
                title=prefix_title,
                source_href=document_href,
                fragment=None,
                start=0,
                end=first_boundary,
            )
        )

    for index, (start, entry) in enumerate(boundaries):
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(candidates)
        source_href = (
            f"{document_href}#{entry.fragment}" if entry.fragment else document_href
        )
        slices.append(
            _SectionSlice(
                title=entry.title or fallback_title,
                source_href=source_href,
                fragment=entry.fragment,
                start=start,
                end=end,
            )
        )
    return slices


def _candidate_index_at_or_after(
    candidates: list[_BlockCandidate], starts: list[int], position: int
) -> int | None:
    previous = bisect_right(starts, position) - 1
    if previous >= 0 and candidates[previous].end_index >= position:
        return previous
    following = previous + 1
    return following if following < len(candidates) else None


def _whole_document_slice(
    document_href: str,
    fallback_title: str,
    toc_entries: list[_TocEntry],
    candidates: list[_BlockCandidate],
) -> _SectionSlice:
    title = toc_entries[0].title if toc_entries and toc_entries[0].title else fallback_title
    return _SectionSlice(
        title=title,
        source_href=document_href,
        fragment=None,
        start=0,
        end=len(candidates),
    )


def _epub_type_tokens(element: ET.Element) -> set[str]:
    for name, value in element.attrib.items():
        if name == _EPUB_TYPE_ATTRIBUTE or name.casefold() == "epub:type":
            return {token.casefold() for token in value.split()}
    return set()


def _nearest_epub_type_ancestor(
    element: ET.Element,
    semantic_type: str,
    parent_elements: dict[ET.Element, ET.Element],
) -> ET.Element | None:
    ancestor = parent_elements.get(element)
    while ancestor is not None:
        if semantic_type.casefold() in _epub_type_tokens(ancestor):
            return ancestor
        ancestor = parent_elements.get(ancestor)
    return None


def _footnote_reference_anchor(element: ET.Element) -> ET.Element | None:
    classes = {
        value.casefold() for value in element.attrib.get("class", "").split()
    }
    is_reference_wrapper = (
        _local_name(element.tag) == "sup"
        or "footnote-reference" in classes
        or "noteref" in _epub_type_tokens(element)
    )
    if not is_reference_wrapper:
        return None
    for descendant in element.iter():
        if _local_name(descendant.tag) != "a":
            continue
        href = descendant.attrib.get("href", "")
        label = _normalise_text("".join(descendant.itertext()))
        if label and "#" in href and href.rsplit("#", 1)[-1]:
            return descendant
    return None


def _html_script_math(element: ET.Element) -> dict[str, object] | None:
    """把普通 HTML 上下标复用为受保护的内联 MathML 占位。"""

    source_tag = _local_name(element.tag)
    if source_tag not in {"sub", "sup"}:
        return None
    text = _normalise_text("".join(element.itertext()))
    if not text:
        return None
    math_tag = "msup" if source_tag == "sup" else "msub"
    label = "上标" if source_tag == "sup" else "下标"
    markup = (
        f'<math xmlns="{_MATHML_NAMESPACE}">'
        f"<{math_tag}><mrow></mrow><mtext>"
        f"{escape_markup(text, quote=False)}"
        f"</mtext></{math_tag}></math>"
    )
    return {
        "markup": markup,
        "alttext": f"{label} {text}",
        "fallback_text": text,
        "sanitizer_version": _MATHML_SANITIZER_VERSION,
        "source_markup": source_tag,
    }


def _reference_backlink_anchor(
    element: ET.Element,
    anchor: ET.Element,
) -> str:
    direct = anchor.attrib.get("id") or anchor.attrib.get("name", "")
    if direct:
        return direct
    fallback = ""
    for descendant in element.iter():
        candidate = descendant.attrib.get("id") or descendant.attrib.get("name", "")
        if not candidate:
            continue
        if candidate.casefold().endswith("-backlink"):
            return candidate
        fallback = fallback or candidate
    return fallback


def _render_inline_node(
    element: ET.Element,
    refs: list[dict[str, str]],
    *,
    inline_code_spans: list[dict[str, str]] | None = None,
    inline_math_spans: list[dict[str, object]] | None = None,
    monospace_classes: set[str] | None = None,
    parent_elements: dict[ET.Element, ET.Element] | None = None,
    include_footnote_refs: bool = True,
) -> str:
    mathml = (
        _sanitized_mathml(element)
        if parent_elements is not None
        and _is_inline_mathml(element, parent_elements)
        else None
    )
    if mathml is not None and inline_math_spans is not None:
        token = f"[[math:m{len(inline_math_spans) + 1}]]"
        inline_math_spans.append({"token": token, **mathml})
        return token

    if (
        inline_code_spans is not None
        and monospace_classes is not None
        and parent_elements is not None
        and _all_text_is_monospace(
            element,
            monospace_classes,
            parent_elements,
        )
    ):
        raw_text = "".join(element.itertext())
        exact_text = _normalise_text(raw_text)
        if exact_text:
            token = f"[[code:c{len(inline_code_spans) + 1}]]"
            inline_code_spans.append({"token": token, "text": exact_text})
            leading_space = " " if raw_text[:1].isspace() else ""
            trailing_space = " " if raw_text[-1:].isspace() else ""
            return f"{leading_space}{token}{trailing_space}"

    if _local_name(element.tag) == "br":
        return "\n"
    if include_footnote_refs:
        anchor = _footnote_reference_anchor(element)
        if anchor is not None:
            href = anchor.attrib.get("href", "")
            label = _normalise_text("".join(anchor.itertext()))
            backref_anchor = _reference_backlink_anchor(element, anchor)
            target_anchor = href.rsplit("#", 1)[-1]
            token_key = backref_anchor or f"{label}-{len(refs) + 1}"
            token = f"[[fnref:{token_key}]]"
            refs.append(
                {
                    "label": label,
                    "token": token,
                    "target_anchor": target_anchor,
                    "backref_anchor": backref_anchor,
                }
            )
            return token

    script_math = _html_script_math(element)
    if script_math is not None and inline_math_spans is not None:
        token = f"[[math:m{len(inline_math_spans) + 1}]]"
        inline_math_spans.append({"token": token, **script_math})
        return token

    parts = [element.text or ""]
    for child in element:
        parts.append(
            _render_inline_node(
                child,
                refs,
                inline_code_spans=inline_code_spans,
                inline_math_spans=inline_math_spans,
                monospace_classes=monospace_classes,
                parent_elements=parent_elements,
                include_footnote_refs=include_footnote_refs,
            )
        )
        parts.append(child.tail or "")
    return "".join(parts)


def _inline_protected_text(
    element: ET.Element,
    monospace_classes: set[str],
    parent_elements: dict[ET.Element, ET.Element],
    *,
    include_footnote_refs: bool = True,
) -> tuple[
    str,
    str,
    list[dict[str, str]],
    list[dict[str, str]],
    list[dict[str, object]],
]:
    refs: list[dict[str, str]] = []
    inline_code_spans: list[dict[str, str]] = []
    inline_math_spans: list[dict[str, object]] = []
    parts = [element.text or ""]
    for child in element:
        parts.append(
            _render_inline_node(
                child,
                refs,
                inline_code_spans=inline_code_spans,
                inline_math_spans=inline_math_spans,
                monospace_classes=monospace_classes,
                parent_elements=parent_elements,
                include_footnote_refs=include_footnote_refs,
            )
        )
        parts.append(child.tail or "")
    inline_source_text = _normalise_text("".join(parts))
    clean_text = inline_source_text
    for span in inline_code_spans:
        clean_text = clean_text.replace(span["token"], span["text"])
    for math_span in inline_math_spans:
        clean_text = clean_text.replace(
            str(math_span["token"]),
            str(math_span["fallback_text"]),
        )
    for ref in refs:
        clean_text = clean_text.replace(ref["token"], "")
    return (
        _normalise_text(clean_text),
        inline_source_text,
        refs,
        inline_code_spans,
        inline_math_spans,
    )


def _add_inline_metadata(
    metadata: dict[str, object],
    inline_source_text: str,
    inline_refs: list[dict[str, str]],
    inline_code_spans: list[dict[str, str]],
    inline_math_spans: list[dict[str, object]],
) -> None:
    if not inline_refs and not inline_code_spans and not inline_math_spans:
        return
    metadata["inline_source_text"] = inline_source_text
    if inline_refs:
        metadata["inline_refs"] = inline_refs
    if inline_code_spans:
        metadata["inline_code_spans"] = inline_code_spans
    if inline_math_spans:
        metadata["inline_math_spans"] = inline_math_spans


def _footnote_label_anchor(element: ET.Element) -> ET.Element | None:
    legacy_anchor = element.find("./{*}sup/{*}a")
    if legacy_anchor is not None:
        return legacy_anchor
    for descendant in element.iter():
        if _local_name(descendant.tag) != "a":
            continue
        href = descendant.attrib.get("href", "")
        fragment = href.rsplit("#", 1)[-1] if "#" in href else ""
        classes = {
            value.casefold()
            for value in descendant.attrib.get("class", "").split()
        }
        roles = {
            value.casefold() for value in descendant.attrib.get("role", "").split()
        }
        is_backlink = (
            "_idfootnoteanchor" in classes
            or "backlink" in _epub_type_tokens(descendant)
            or "doc-backlink" in roles
            or fragment.casefold().endswith("-backlink")
        )
        if is_backlink and _normalise_text("".join(descendant.itertext())):
            return descendant
    return None


def _footnote_body(element: ET.Element) -> tuple[str, dict[str, object]]:
    anchor = _footnote_label_anchor(element)
    if anchor is None:
        return "".join(element.itertext()), {}
    source_label = _normalise_text("".join(anchor.itertext()))
    label = re.sub(r"[.)]$", "", source_label)
    href = anchor.attrib.get("href", "")
    metadata: dict[str, object] = {
        "label": label,
        "label_anchor": anchor.attrib.get("id", ""),
    }
    if source_label != label:
        metadata["source_label"] = source_label
    if "#" in href:
        metadata["backref_anchor"] = href.rsplit("#", 1)[-1]

    def text_without_label(node: ET.Element) -> str:
        parts = [node.text or ""]
        for child in node:
            if child is not anchor:
                parts.append(text_without_label(child))
            parts.append(child.tail or "")
        return "".join(parts)

    return _normalise_text(text_without_label(element)), metadata


def _first_heading(
    root: ET.Element,
    *,
    heading_classes: frozenset[str] = frozenset(),
) -> str | None:
    active_headings = _HEADING_CLASSES | heading_classes
    for element in root.iter():
        tag = _local_name(element.tag)
        classes = {value.casefold() for value in element.attrib.get("class", "").split()}
        if tag in {"h1", "h2", "h3"} or (tag == "p" and classes & active_headings):
            text = _normalise_text("".join(element.itertext()))
            if text:
                return text
    return None


def _section_role(title: str) -> SectionRole:
    normalised = title.strip().casefold()
    if normalised in _FRONTMATTER_TITLES:
        return SectionRole.FRONTMATTER
    if normalised.startswith(_BACKMATTER_PREFIXES):
        return SectionRole.BACKMATTER
    if re.match(
        r"^(?:\d+\b|chapter\b|part\b)",
        normalised,
    ):
        return SectionRole.BODY
    return SectionRole.FRONTMATTER


def _text_with_breaks(element: ET.Element) -> str:
    parts: list[str] = []

    def visit(node: ET.Element) -> None:
        if node.text:
            parts.append(node.text)
        for child in list(node):
            visit(child)
            if _local_name(child.tag) in {"br", "p", "div"}:
                parts.append("\n")
            if child.tail:
                parts.append(child.tail)

    visit(element)
    return "".join(parts)


def _normalise_text(value: str) -> str:
    value = unicodedata.normalize("NFC", value).replace("\u00a0", " ")
    return " ".join(value.split())


def _table_span(element: ET.Element, name: str, risks: list[str]) -> int:
    raw = element.attrib.get(name, "1")
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0 or value > 100:
        risks.append(f"表格 {name} 值无效：{raw!r}，已按 1 处理")
        return 1
    return value


def _normalise_code(value: str) -> str:
    value = unicodedata.normalize("NFC", value).replace("\u00a0", " ")
    lines = [line.rstrip() for line in value.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _is_mathml_root(element: ET.Element) -> bool:
    return element.tag == f"{{{_MATHML_NAMESPACE}}}math"


def _is_inline_mathml(
    element: ET.Element,
    parent_elements: dict[ET.Element, ET.Element],
) -> bool:
    if element.attrib.get("display", "").casefold() == "block":
        return False
    parent = parent_elements.get(element)
    while parent is not None and _local_name(parent.tag) in _INLINE_TAGS:
        parent = parent_elements.get(parent)
    return (
        parent is not None
        and _local_name(parent.tag) in _MATHML_INLINE_CONTAINERS
    )


def _sanitized_mathml(element: ET.Element) -> dict[str, object] | None:
    """将可信的 MathML 子集序列化，不保留链接、事件或样式入口。"""

    if not _is_mathml_root(element):
        return None

    def serialize(node: ET.Element, *, root: bool = False) -> str | None:
        prefix = f"{{{_MATHML_NAMESPACE}}}"
        if not node.tag.startswith(prefix):
            return None
        tag = node.tag.removeprefix(prefix)
        if tag not in _MATHML_TAGS:
            return None

        attributes = []
        if root:
            attributes.append(f'xmlns="{_MATHML_NAMESPACE}"')
            alttext = node.attrib.get("alttext")
            if alttext is not None:
                attributes.append(
                    f'alttext="{escape_markup(alttext, quote=True)}"'
                )
        else:
            for name in ("form", "width", "mathvariant"):
                value = node.attrib.get(name)
                if value is not None:
                    attributes.append(
                        f'{name}="{escape_markup(value, quote=True)}"'
                    )

        opening = f"<{tag}{' ' if attributes else ''}{' '.join(attributes)}>"
        content = []
        if node.text and not node.text.isspace():
            content.append(escape_markup(node.text, quote=False))
        for child in node:
            serialized_child = serialize(child)
            if serialized_child is None:
                return None
            content.append(serialized_child)
            if child.tail and not child.tail.isspace():
                content.append(escape_markup(child.tail, quote=False))
        return f"{opening}{''.join(content)}</{tag}>"

    fallback_text = _normalise_text("".join(element.itertext()))
    alttext = _normalise_text(element.attrib.get("alttext", ""))
    return {
        "markup": serialize(element, root=True) or "",
        "alttext": alttext or fallback_text,
        "fallback_text": fallback_text,
        "sanitizer_version": _MATHML_SANITIZER_VERSION,
    }


def _table_text_with_math_tokens(
    element: ET.Element,
    math_spans: list[dict[str, object]],
    *,
    scope: str,
    row_index: int | None = None,
    cell_index: int | None = None,
) -> str:
    """按旧表格的纯文本顺序展开内容，把数学标记替换为稳定 token。"""

    def render(node: ET.Element) -> str:
        parts = [node.text or ""]
        for child in node:
            mathml = _sanitized_mathml(child)
            if mathml is None and _footnote_reference_anchor(child) is None:
                mathml = _html_script_math(child)
            if mathml is None:
                parts.append(render(child))
            else:
                token = f"[[math:m{len(math_spans) + 1}]]"
                descriptor: dict[str, object] = {
                    "token": token,
                    "scope": scope,
                    **mathml,
                }
                if scope == "cell" and row_index is not None and cell_index is not None:
                    descriptor["row_index"] = row_index
                    descriptor["cell_index"] = cell_index
                math_spans.append(descriptor)
                parts.append(token)
            parts.append(child.tail or "")
        return "".join(parts)

    return _normalise_text(render(element))


def _word_count(value: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", value, flags=re.UNICODE))


def _stable_id(*parts: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "yushu:" + ":".join(parts)).hex


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _apply_dom_options(
    root: ET.Element,
    options: EpubParseOptions,
    *,
    base_dir: str,
    assets_by_href: dict[str, ImportedAsset],
) -> None:
    """按单书 recipe 预处理 DOM：移除装饰元素、还原首字母大 Logo 图片。"""

    if not options.ignore_classes and not options.drop_cap_classes:
        return

    def remove_child_preserving_text(parent: ET.Element, index: int, replacement: str = "") -> None:
        child = parent[index]
        merged = replacement + (child.tail or "")
        if index == 0:
            parent.text = (parent.text or "") + merged
        else:
            previous = parent[index - 1]
            previous.tail = (previous.tail or "") + merged
        parent.remove(child)

    def extract_drop_cap(node: ET.Element) -> tuple[str, str | None] | None:
        node_classes = {value.casefold() for value in node.attrib.get("class", "").split()}
        tag = _local_name(node.tag)
        if tag == "img":
            if not (node_classes & options.drop_cap_classes):
                return None
            alt = node.attrib.get("alt", "").strip()
            src = node.attrib.get("src", "")
            asset = assets_by_href.get(_resolve_member(base_dir, src)) if src else None
            return alt, (asset.id if asset else None)
        if node_classes & options.drop_cap_classes:
            images = [item for item in node.iter() if _local_name(item.tag) == "img"]
            if len(images) == 1:
                alt = images[0].attrib.get("alt", "").strip() or "".join(node.itertext()).strip()
                src = images[0].attrib.get("src", "")
                asset = assets_by_href.get(_resolve_member(base_dir, src)) if src else None
                return alt, (asset.id if asset else None)
        return None

    def visit(parent: ET.Element) -> None:
        index = 0
        while index < len(parent):
            child = parent[index]
            child_classes = {value.casefold() for value in child.attrib.get("class", "").split()}
            if options.ignore_classes and (child_classes & options.ignore_classes):
                remove_child_preserving_text(parent, index)
                continue
            if options.drop_cap_classes and index == 0 and not (parent.text or "").strip():
                drop_cap = extract_drop_cap(child)
                if drop_cap is not None:
                    alt_text, asset_id = drop_cap
                    if asset_id:
                        parent.attrib[_DROP_CAP_ASSET_ATTR] = asset_id
                    remove_child_preserving_text(parent, index, replacement=alt_text)
                    continue
            visit(child)
            index += 1

    visit(root)


def inspect_epub_diagnostics(data: bytes) -> dict[str, Any]:
    """扫描 EPUB 的 CSS class 分布和疑似首字大 Logo 图片，辅助编写单书 recipe。"""

    if len(data) > MAX_ARCHIVE_BYTES:
        raise EpubError("EPUB 文件超过原型允许的 100 MiB")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise EpubError("文件不是有效的 EPUB/ZIP") from exc

    class_counts: Counter[tuple[str, str]] = Counter()
    class_samples: dict[tuple[str, str], str] = {}
    suspected_drop_caps: list[dict[str, Any]] = []

    with archive:
        names = _validate_archive(archive)
        if "META-INF/container.xml" not in names:
            raise EpubError("EPUB 缺少 META-INF/container.xml")
        _reject_encrypted_content(archive, names)
        container = _parse_xml(archive.read("META-INF/container.xml"), "container.xml")
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.attrib.get("full-path"):
            raise EpubError("container.xml 没有有效 rootfile")
        opf_path = _normalise_member(rootfile.attrib["full-path"])
        opf = _parse_xml(archive.read(opf_path), opf_path)
        manifest = _read_manifest(opf, posixpath.dirname(opf_path))
        spine = _read_spine(opf, manifest)

        for href in spine:
            if href not in names:
                continue
            root = _parse_xml(archive.read(href), href)
            for element in root.iter():
                tag = _local_name(element.tag)
                classes = [value.casefold() for value in element.attrib.get("class", "").split()]
                if tag in {"p", "div", "span", "img", "blockquote"} and classes:
                    sample = _normalise_text("".join(element.itertext()))[:80]
                    for css_class in classes:
                        key = (tag, css_class)
                        class_counts[key] += 1
                        if key not in class_samples and sample:
                            class_samples[key] = sample
                if tag == "p" and len(element) > 0 and not (element.text or "").strip():
                    first = element[0]
                    first_img = (
                        first
                        if _local_name(first.tag) == "img"
                        else next((n for n in first.iter() if _local_name(n.tag) == "img"), None)
                    )
                    if first_img is not None:
                        rest_text = "".join("".join(c.itertext()) for c in list(element)[1:])
                        tail_text = _normalise_text((first.tail or "") + rest_text)
                        alt = first_img.attrib.get("alt", "").strip()
                        if tail_text and (len(alt) == 1 or tail_text[0].islower()):
                            suspected_drop_caps.append(
                                {
                                    "href": href,
                                    "img_src": first_img.attrib.get("src", ""),
                                    "img_alt": alt,
                                    "img_class": first_img.attrib.get("class", ""),
                                    "wrapper_class": first.attrib.get("class", ""),
                                    "following_text": tail_text[:60],
                                }
                            )

    top_classes = [
        {
            "tag": tag,
            "class": css_class,
            "count": count,
            "sample": class_samples.get((tag, css_class), ""),
        }
        for (tag, css_class), count in class_counts.most_common(30)
    ]
    return {
        "top_classes": top_classes,
        "suspected_drop_caps": suspected_drop_caps[:20],
    }


def read_epub_asset(epub_path: str, href: str) -> bytes:
    """读取已由 manifest 验证过的 EPUB 资产。"""
    safe_href = _normalise_member(href)
    try:
        with zipfile.ZipFile(epub_path) as archive:
            return archive.read(safe_href)
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        raise EpubError(f"无法读取 EPUB 资产：{safe_href}") from exc
