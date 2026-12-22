"""对已有译文和交付文件做只读验收，保留人工复核入口。"""

from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .audit_content import ContentAudit, anchor, read_source_asset
from .audit_content import resolve as _resolve
from .storage import Storage, StorageError
from .translation import (
    TranslationValidationError,
    build_context_pack,
    validate_stored_translations,
)

_XHTML = "{http://www.w3.org/1999/xhtml}"
_OPF = "{http://www.idpf.org/2007/opf}"
_DC = "{http://purl.org/dc/elements/1.1/}"


class _SnapshotStorage(Storage):
    """所有 Storage 读取复用同一个只读事务，不迁移数据库。"""

    def __init__(self, path: Path, connection: sqlite3.Connection) -> None:
        super().__init__(path)
        self.connection = connection

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        yield self.connection


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalized(value: str) -> str:
    return " ".join(value.split())


def audit_book(data_directory: Path, book_id: str, epub_path: Path | None = None) -> dict[str, Any]:
    """只读取业务数据；返回值可由调用方另存，不调用模型或导出器。"""
    database = (data_directory / "yushu.sqlite3").resolve()
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        storage = _SnapshotStorage(database, connection)
        book = storage.get_book(book_id)
        sections = storage.list_sections(book_id)
        for section in sections:
            section["blocks"] = storage.get_section_blocks(str(section["id"]))
            section["analysis"] = storage.get_section(str(section["id"]))["analysis"]
        analysis = storage.latest_book_analysis(book_id)
        terms = storage.list_terms(book_id)
        assets: dict[str, tuple[bytes | None, str]] = {}
        for section in sections:
            for block in section["blocks"]:
                asset_id = block.get("asset_id")
                if asset_id and asset_id not in assets:
                    try:
                        assets[asset_id] = read_source_asset(storage.get_asset(asset_id))
                    except (OSError, ValueError, StorageError):
                        assets[asset_id] = (None, "source_unreadable")
        asset_evidence = {key: {"sha256": _sha(value[0]) if value[0] is not None else None,
                                "origin": value[1]} for key, value in assets.items()}
        source_row = connection.execute(
            "SELECT source_path, source_sha256 FROM books WHERE id=?", (book_id,)
        ).fetchone()
        wrong_revisions = connection.execute(
            "SELECT b.id FROM source_blocks b JOIN sections s ON s.id=b.section_id "
            "JOIN translation_revisions r ON r.id=b.current_translation_id "
            "WHERE s.book_id=? AND r.source_block_id != b.id", (book_id,)
        ).fetchall()
        report: dict[str, Any] = {
            "schema_version": 1,
            "book_id": book_id,
            "title": book["title"],
            "checked_at": datetime.now(UTC).isoformat(),
            "snapshot_sha256": _digest(
                {"book": book, "sections": sections, "analysis": analysis, "terms": terms,
                 "assets": asset_evidence}
            ),
            "asset_sources": asset_evidence,
            "issues": [],
            "counts": {},
            "checks": {},
            "limits": [
                "来源页覆盖不证明逐页内容完整；代码逐字一致不证明原书抽取正确。",
                "PDF 图片字节核对相对于缓存；裁切完整性仍需对照原书。SVG 另需视觉检查。",
                "语义、原书版面和最终 EPUB 阅读器排版仍须基于本快照复核。",
            ],
        }
        for row in wrong_revisions:
            _issue(report, "revision_owner", "failure", row["id"], "当前修订属于另一原文块")
        _source_checks(report, Path(source_row["source_path"]), source_row["source_sha256"],
                       book, sections)
        for section in sections:
            sid = str(section["id"])
            translations = [
                {"source_block_id": b["id"], "translated_text": b["translated_text"]}
                for b in section["blocks"] if b["translatable"]
            ]
            try:
                validate_stored_translations(build_context_pack(storage, sid), translations)
            except TranslationValidationError as exc:
                _issue(report, "translation_contract", "failure", sid, str(exc))
        _collect_risks(report, sections, analysis)
    finally:
        connection.close()

    blocks = [block for section in sections for block in section["blocks"]]
    report["counts"].update({
        "sections": len(sections), "blocks": len(blocks),
        "translatable": sum(bool(b["translatable"]) for b in blocks),
        "block_kinds": dict(Counter(b["kind"] for b in blocks)),
    })
    if epub_path is None:
        _issue(report, "delivery_missing", "review", book_id, "尚未指定实际交付 EPUB")
    else:
        _epub_checks(report, epub_path, book, sections, assets)
    for category, message in [
        ("source_review", "对照原书复核章节、跨行标题、行内代码及特殊内容"),
        ("semantic_review", "抽查译文的论证、条件、否定、术语和标题跨位置一致性"),
        ("visual_review", "在阅读器中打开本次交付 EPUB 并记录代表性样页与跳转证据"),
    ]:
        _issue(report, category, "review", book_id, message)
    failures = sum(issue["level"] == "failure" for issue in report["issues"])
    report["counts"]["failures"] = failures
    report["counts"]["review_items"] = len(report["issues"]) - failures
    report["status"] = "failed" if failures else "needs_review"
    return report


def _issue(report: dict[str, Any], category: str, level: str, location: str,
           message: str, **evidence: Any) -> None:
    identity = {"category": category, "location": location, "message": message}
    item = {"id": _digest(identity)[:24], **identity, "level": level, "evidence": evidence}
    if not any(previous["id"] == item["id"] for previous in report["issues"]):
        report["issues"].append(item)


def _source_checks(report: dict[str, Any], source: Path, imported_sha: str,
                   book: dict[str, Any], sections: list[dict[str, Any]]) -> None:
    try:
        data = source.read_bytes()
    except OSError as exc:
        _issue(report, "source_unreadable", "failure", str(source), str(exc))
        return
    report["source"] = {"path": str(source), "sha256": _sha(data)}
    if _sha(data) != imported_sha:
        _issue(report, "source_changed", "failure", str(source), "源文件与导入摘要不同")
    if book.get("source_format") != "pdf":
        return
    try:
        pages = len(PdfReader(io.BytesIO(data)).pages)
    except (PdfReadError, ValueError) as exc:
        _issue(report, "source_unreadable", "failure", str(source), str(exc))
        return
    covered: set[int] = set()
    for section in sections:
        for block in section["blocks"]:
            locations = [block["locator"], *block["metadata"].get("source_fragments", [])]
            covered.update(loc["page_index"] for loc in locations
                           if isinstance(loc.get("page_index"), int))
    missing = sorted(set(range(pages)) - covered)
    report["checks"]["pdf_page_presence"] = {
        "pages": pages, "represented": len(covered & set(range(pages))),
        "unrepresented_pages_1based": [page + 1 for page in missing],
    }
    if missing:
        _issue(report, "source_pages_unrepresented", "review", report["book_id"],
               "未覆盖页需要区分空白页与漏内容", pages_1based=[p + 1 for p in missing])
    if covered - set(range(pages)):
        _issue(report, "invalid_source_page", "failure", report["book_id"],
               "来源位置超出 PDF 页数", indices=sorted(covered - set(range(pages))))


def _collect_risks(report: dict[str, Any], sections: list[dict[str, Any]],
                   analysis: dict[str, Any] | None) -> None:
    for risk in (analysis or {}).get("risks", []):
        _issue(report, "book_analysis", "review", report["book_id"], str(risk))
    for section in sections:
        for question in (section.get("analysis") or {}).get("open_questions", []):
            _issue(report, "section_analysis", "review", section["id"], str(question))
        blocks = section["blocks"]
        for index, block in enumerate(blocks):
            if (block["kind"] == "table" and block["metadata"].get("table_caption")
                    and not block["metadata"].get("caption_block_id")):
                _issue(report, "legacy_table_caption", "review", block["id"],
                       "表题尚未纳入可译块；需升级结构并补译，或有原文证据说明应保持原样")
            for risk in block.get("risk", []):
                _issue(report, "block_risk", "review", block["id"], str(risk),
                       locator=block["locator"])
            if block["translatable"] and not str(block.get("translated_text") or "").strip():
                _issue(report, "translation_missing", "failure", block["id"], "当前译文为空")
            source = block["source_text"].strip()
            if block["kind"] == "heading" and re.search(r"(?:[,：:]|\band)$", source):
                _issue(report, "heading_boundary", "review", block["id"],
                       "标题以连接词或标点结束；对照下一块检查跨行标题", locator=block["locator"])
            if (block["kind"] == "code" and 0 < index < len(blocks) - 1
                    and len(source) < 100 and blocks[index - 1]["kind"] == "paragraph"
                    and blocks[index + 1]["kind"] == "paragraph"
                    and re.fullmatch(r"[A-Za-z_$][\w$]*(?:\s+[A-Za-z_$][\w$]*)*", source)
                    and not blocks[index - 1]["source_text"].rstrip().endswith(
                        (".", "!", "?", ":", ";"))):
                _issue(report, "inline_code_boundary", "review", block["id"],
                       "短代码位于正文块之间；核对是否应属于行内代码", locator=block["locator"])


def _epub_checks(report: dict[str, Any], path: Path, book: dict[str, Any],
                 sections: list[dict[str, Any]],
                 assets: dict[str, tuple[bytes | None, str]]) -> None:
    try:
        data = path.read_bytes()
        report["delivery"] = {"path": str(path.resolve()), "sha256": _sha(data)}
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            _check_archive(report, archive, book, sections, assets)
    except (OSError, ValueError, KeyError, StopIteration, zipfile.BadZipFile,
            ElementTree.ParseError, DefusedXmlException) as exc:
        _issue(report, "epub_unreadable", "failure", str(path), str(exc))


def _check_archive(report: dict[str, Any], archive: zipfile.ZipFile, book: dict[str, Any],
                   sections: list[dict[str, Any]],
                   assets: dict[str, tuple[bytes | None, str]]) -> None:
    names = archive.namelist()
    if archive.testzip() is not None:
        _issue(report, "epub_crc", "failure", "epub", "ZIP 校验失败")
    if len(names) != len(set(names)):
        _issue(report, "epub_duplicate_file", "failure", "epub", "ZIP 中存在重名文件")
    if (not names or names[0] != "mimetype"
            or archive.getinfo("mimetype").compress_type != zipfile.ZIP_STORED
            or archive.read("mimetype") != b"application/epub+zip"):
        _issue(report, "epub_mimetype", "failure", "epub", "mimetype 内容或存储方式错误")
    roots = {name: ElementTree.fromstring(archive.read(name)) for name in names
             if name.endswith((".xml", ".xhtml", ".opf", ".ncx", ".svg"))}
    ids: dict[str, dict[str, Element]] = {}
    for name, root in roots.items():
        ids[name] = {}
        for element in root.iter():
            element_id = element.get("id")
            if element_id:
                if element_id in ids[name]:
                    _issue(report, "epub_duplicate_id", "failure", name, element_id)
                ids[name][element_id] = element
    container = roots["META-INF/container.xml"]
    package = next(node.attrib["full-path"] for node in container.iter()
                   if node.tag.endswith("}rootfile"))
    opf = roots[package]
    if opf.findtext(f".//{_DC}language") != "zh-CN":
        _issue(report, "epub_language", "failure", package, "交付语言不是 zh-CN")
    if opf.findtext(f".//{_DC}title") != book["title"]:
        _issue(report, "epub_title", "failure", package, "交付书名与当前书籍不符")
    manifest: dict[str, str] = {}
    nav_path: str | None = None
    for item in opf.findall(f".//{_OPF}item"):
        target = _resolve(package, item.attrib["href"])
        if target is None or target[0] not in names:
            _issue(report, "epub_manifest", "failure", package, item.attrib["href"])
            continue
        manifest[item.attrib["id"]] = target[0]
        if "nav" in item.get("properties", "").split():
            nav_path = target[0]
    spine = [manifest[node.attrib["idref"]] for node in opf.findall(f".//{_OPF}itemref")]
    if len(spine) != len(sections) or len(set(spine)) != len(spine):
        _issue(report, "epub_spine", "failure", package, "spine 数量或唯一性与章节不符")
    if nav_path is None:
        _issue(report, "epub_navigation", "failure", package, "缺少 EPUB 导航")
    else:
        links = list(roots[nav_path].iter(f"{_XHTML}a"))
        targets = [_resolve(nav_path, node.get("href", "")) for node in links]
        if [target[0] if target else None for target in targets] != spine:
            _issue(report, "epub_navigation", "failure", nav_path, "导航顺序与 spine 不符")
        for section, node in zip(sections, links, strict=False):
            title = section.get("translated_title")
            if title and _normalized("".join(node.itertext())) != _normalized(title):
                _issue(report, "epub_navigation_title", "failure", section["id"],
                       "导航标题与当前译名不符")
    spine_element = opf.find(f"{_OPF}spine")
    ncx_id = spine_element.get("toc") if spine_element is not None else None
    if ncx_id:
        ncx_path = manifest[ncx_id]
        ncx_namespace = "{http://www.daisy.org/z3986/2005/ncx/}"
        ncx_root = roots[ncx_path]
        ncx_targets = [_resolve(ncx_path, node.get("src", ""))
                       for node in ncx_root.iter(ncx_namespace + "content")]
        if [target[0] if target else None for target in ncx_targets] != spine:
            _issue(report, "epub_ncx", "failure", ncx_path, "NCX 顺序与 spine 不符")
        if nav_path:
            ncx_titles = ["".join(node.itertext()) for node in ncx_root.findall(
                f".//{ncx_namespace}navLabel/{ncx_namespace}text")]
            nav_titles = ["".join(node.itertext())
                          for node in roots[nav_path].iter(_XHTML + "a")]
            if ncx_titles != nav_titles:
                _issue(report, "epub_ncx", "failure", ncx_path, "NCX 标题与导航不符")
    checked_links = 0
    for name, root in roots.items():
        if re.search(r"\[\[(?:code|fnref|math):[^\]]+\]\]", "".join(root.itertext())):
            _issue(report, "epub_unresolved_token", "failure", name, "交付内容残留结构占位符")
        for element in root.iter():
            for attribute in ("href", "src"):
                href = element.get(attribute)
                if href is None:
                    continue
                target = _resolve(name, href)
                if target is None:
                    continue
                checked_links += 1
                if (target[0] not in names
                        or target[1] and target[1] not in ids.get(target[0], {})):
                    _issue(report, "epub_link", "failure", name, href)
    report["checks"]["epub_package"] = {"xml_documents": len(roots),
                                         "internal_links": checked_links}
    locations = {block["id"]: (document, anchor(block["id"], block["kind"]))
                 for section, document in zip(sections, spine, strict=False)
                 for block in section["blocks"]}
    content = ContentAudit(
        archive, roots, locations, [b for section in sections for b in section["blocks"]],
        assets, report["counts"], lambda *args, **kwargs: _issue(report, *args, **kwargs),
    )
    for section, document in zip(sections, spine, strict=False):
        expected_order = [anchor(b["id"], b["kind"]) for b in section["blocks"]
                          if b["translatable"] or b["source_text"].strip() or b["asset_id"]]
        actual_order = [node.get("id") for node in roots[document].iter()
                        if node.get("id", "").startswith(("block-", "note-"))]
        if actual_order != expected_order:
            _issue(report, "epub_block_order", "failure", section["id"],
                   "章节内原文块锚点的顺序、数量或唯一性不符")
        for block in section["blocks"]:
            block_element = ids.get(document, {}).get(anchor(block["id"], block["kind"]))
            if block_element is None:
                if block["translatable"] or block["source_text"].strip() or block["asset_id"]:
                    _issue(report, "epub_block_missing", "failure", block["id"],
                           "预期章节中找不到原文块锚点", document=document)
                continue
            content.check(block, block_element, document)
