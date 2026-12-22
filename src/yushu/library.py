from __future__ import annotations

import math
import shutil
import statistics
import tempfile
from pathlib import Path
from typing import Any

from .domain import ImportedBook
from .epub import parse_epub, read_epub_asset
from .epub_export import export_epub as build_epub
from .ir import IR_ASSET_PREFIX, THEME_CSS_FILENAME, load_ir_bundle, safe_ir_asset_path
from .pdf import parse_pdf, read_pdf_asset
from .storage import ConflictError, Storage


class Library:
    def __init__(self, storage: Storage, data_directory: Path) -> None:
        self.storage = storage
        self.data_directory = data_directory

    def import_bytes(self, data: bytes, filename: str) -> dict[str, Any]:
        imported = parse_source(data, filename)
        book_directory = self.data_directory / "books" / imported.id
        book_directory.mkdir(parents=True, exist_ok=True)
        source_path = book_directory / f"source.{imported.source_format}"
        if not source_path.exists():
            with tempfile.NamedTemporaryFile(dir=book_directory, delete=False) as temporary:
                temporary.write(data)
                temporary_path = Path(temporary.name)
            temporary_path.replace(source_path)
        book_id = self.storage.import_book(imported, source_path)
        return self.get_book(book_id)

    def import_path(self, path: Path) -> dict[str, Any]:
        return self.import_bytes(path.read_bytes(), path.name)

    def import_ir(self, ir_directory: Path) -> dict[str, Any]:
        """将审定后的 Book IR 目录冻结导入稳定内核。"""

        bundle = load_ir_bundle(ir_directory)
        imported = bundle.book
        book_directory = self.data_directory / "books" / imported.id
        book_directory.mkdir(parents=True, exist_ok=True)
        source_path = book_directory / f"source.{imported.source_format}"
        if not source_path.exists():
            with tempfile.NamedTemporaryFile(dir=book_directory, delete=False) as temporary:
                temporary.write(bundle.source_path.read_bytes())
                temporary_path = Path(temporary.name)
            temporary_path.replace(source_path)

        if bundle.assets_dir.is_dir():
            target_assets = book_directory / "assets"
            target_assets.mkdir(parents=True, exist_ok=True)
            for item in bundle.assets_dir.iterdir():
                if item.is_file():
                    shutil.copy2(item, target_assets / item.name)

        theme_target = book_directory / THEME_CSS_FILENAME
        if bundle.theme_css is not None:
            with tempfile.NamedTemporaryFile(dir=book_directory, delete=False) as temporary:
                temporary.write(bundle.theme_css.encode("utf-8"))
                temporary_path = Path(temporary.name)
            temporary_path.replace(theme_target)

        book_id = self.storage.import_book(imported, source_path)
        return self.get_book(book_id)

    def get_book(self, book_id: str) -> dict[str, Any]:
        book = self.storage.get_book(book_id)
        sections = self.storage.list_sections(book_id)
        sample_section_id = book.get("sample_section_id")
        for section in sections:
            section["is_recommended"] = section["id"] == sample_section_id
        return {
            "book": book,
            "sections": sections,
            "analysis": self.storage.latest_book_analysis(book_id),
            "translation_job": self.storage.latest_book_translation_job(book_id),
            "epub_export": self._epub_export_capability(sections),
        }

    @staticmethod
    def _epub_export_capability(sections: list[dict[str, Any]]) -> dict[str, Any]:
        translatable_sections = [
            section for section in sections if int(section.get("translatable_count") or 0) > 0
        ]
        if not translatable_sections:
            return {"ready": False, "reason": "当前书籍没有可导出的译文"}
        incomplete_count = sum(
            1
            for section in translatable_sections
            if str(section.get("translation_status") or "").casefold() != "translated"
        )
        if incomplete_count:
            return {
                "ready": False,
                "reason": f"还有 {incomplete_count} 个章节未完成翻译",
            }
        return {"ready": True, "reason": None}

    def recommend_sample(self, book_id: str) -> dict[str, str]:
        sections = [
            section
            for section in self.storage.list_sections(book_id)
            if section["role"] == "body" and section["word_count"] >= 800
        ]
        if not sections:
            sections = self.storage.list_sections(book_id)
        median_words = statistics.median(section["word_count"] for section in sections)
        maximum = median_words * 2.2
        candidates = [section for section in sections if section["word_count"] <= maximum]
        if not candidates:
            candidates = sections

        special_kinds = {"code", "image", "caption", "footnote", "list_item", "table"}

        def score(section: dict[str, Any]) -> tuple[float, int]:
            ratio = max(float(section["word_count"]) / float(median_words), 0.01)
            length_score = 1.0 - min(abs(math.log(ratio)), 1.0)
            kinds = set(section["block_counts"]) & special_kinds
            feature_score = len(kinds) / len(special_kinds)
            return (length_score * 0.45 + feature_score * 0.55, -int(section["ordinal"]))

        selected = max(candidates, key=score)
        self.storage.set_sample_section(book_id, str(selected["id"]))
        kinds = sorted(set(selected["block_counts"]) & special_kinds)
        details = "、".join(kinds) if kinds else "普通正文结构"
        return {
            "section_id": str(selected["id"]),
            "reason": (
                f"长度接近正文中位数（约 {selected['word_count']} 词），同时覆盖 {details}。"
            ),
        }

    def read_asset(self, asset_id: str) -> tuple[bytes, str]:
        asset = self.storage.get_asset(asset_id)
        source_path = Path(asset["source_path"])
        href = str(asset["href"])
        if href.startswith(IR_ASSET_PREFIX):
            asset_file = safe_ir_asset_path(source_path.parent / "assets", href)
            return asset_file.read_bytes(), asset["media_type"]
        if source_path.suffix.casefold() == ".pdf":
            cache_directory = source_path.parent / "assets"
            cache_path = cache_directory / f"{asset_id}.png"
            if cache_path.is_file():
                return cache_path.read_bytes(), asset["media_type"]
            data = read_pdf_asset(source_path, href)
            cache_directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache_directory, delete=False) as temporary:
                temporary.write(data)
                temporary_path = Path(temporary.name)
            temporary_path.replace(cache_path)
            return data, asset["media_type"]
        return read_epub_asset(str(source_path), href), asset["media_type"]

    def export_epub(self, book_id: str) -> bytes:
        """将完整译文按统一阅读模型导出为全新的中文 EPUB 3。"""

        book = self.storage.get_book(book_id)
        sections: list[dict[str, Any]] = []
        missing_blocks = 0
        missing_images = 0
        for stored_section in self.storage.list_sections(book_id):
            section = dict(stored_section)
            blocks = self.storage.get_section_blocks(str(section["id"]))
            missing_blocks += sum(
                1
                for block in blocks
                if block["translatable"]
                and (
                    not isinstance(block.get("translated_text"), str)
                    or not str(block["translated_text"]).strip()
                )
            )
            missing_images += sum(
                1
                for block in blocks
                if block.get("kind") == "image" and not str(block.get("asset_id") or "")
            )
            section["blocks"] = blocks
            sections.append(section)
        if missing_blocks:
            raise ConflictError(f"全书仍有 {missing_blocks} 个可翻译内容块没有译文，暂不能导出")
        if missing_images:
            raise ConflictError(f"全书仍有 {missing_images} 个图片块缺少资产，暂不能导出")
        theme_path = self.data_directory / "books" / book_id / THEME_CSS_FILENAME
        theme_css = theme_path.read_text(encoding="utf-8") if theme_path.is_file() else None
        return build_epub(book, sections, self.read_asset, theme_css=theme_css)


def parse_source(data: bytes, filename: str) -> ImportedBook:
    """按文件名选择解析器，并由具体解析器验证真实文件内容。"""

    suffix = Path(filename).suffix.casefold()
    if suffix == ".pdf":
        return parse_pdf(data, filename)
    if suffix == ".epub":
        return parse_epub(data, filename)
    if b"%PDF-" in data[:1024]:
        return parse_pdf(data, filename)
    if data.startswith(b"PK"):
        return parse_epub(data, filename)
    raise ValueError("只支持 EPUB 或带文字层的 PDF")
