from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from defusedxml import ElementTree
from PIL import Image

from yushu.audit import audit_book
from yushu.audit_review import apply_review
from yushu.cli import main
from yushu.library import Library
from yushu.storage import Storage

from .export_helpers import translate_all_sections
from .test_epub_export import _rich_epub

XHTML = "{http://www.w3.org/1999/xhtml}"
MATHML = "{http://www.w3.org/1998/Math/MathML}"


class AuditTests(unittest.TestCase):
    def test_persisted_inline_code_is_valid_but_changed_code_is_rejected(self) -> None:
        self.assertNotIn("translation_contract", self.failures())
        section = self.storage.list_sections(self.book_id)[0]
        blocks = self.storage.get_section_blocks(section["id"])
        code = next(b for b in blocks if b["metadata"].get("inline_code_spans")
                    and "draw()" in b["source_text"])
        self.assertIn("draw()", code["translated_text"])
        self.assertNotIn("[[code:", code["translated_text"])
        self.storage.add_translation_batch(section["id"], [{
            "source_block_id": code["id"],
            "translated_text": code["translated_text"].replace("draw()", "draw2()"),
        }], source="test-corruption", profile_version="test", require_complete=False)
        self.assertIn("translation_contract", self.failures())

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.storage = Storage(self.directory / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, self.directory)
        image = io.BytesIO()
        Image.new("RGB", (2, 2), "blue").save(image, format="PNG")
        source = io.BytesIO()
        with (zipfile.ZipFile(io.BytesIO(_rich_epub())) as archive,
              zipfile.ZipFile(source, "w") as rebuilt):
            for info in archive.infolist():
                data = archive.read(info.filename)
                if info.filename.endswith(".png"):
                    data = image.getvalue()
                elif info.filename == "OPS/text/chapter.xhtml":
                    data = data.replace(b"</body>",
                                        b"<p>Keep <code>draw()</code> unchanged.</p></body>")
                rebuilt.writestr(info, data)
        self.book = self.library.import_bytes(source.getvalue(), "rich.epub")
        self.book_id = self.book["book"]["id"]
        translate_all_sections(self.storage, self.book)
        self.epub = self.directory / "delivery.epub"
        self.epub.write_bytes(self.library.export_epub(self.book_id))

    def rewrite(self, filename: str, old: bytes, new: bytes) -> None:
        output = io.BytesIO()
        with (zipfile.ZipFile(self.epub) as source,
              zipfile.ZipFile(output, "w") as target):
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == filename:
                    self.assertIn(old, data)
                    data = data.replace(old, new)
                target.writestr(info, data)
        self.epub.write_bytes(output.getvalue())

    def mutate_chapter(self, mutate) -> None:
        output = io.BytesIO()
        with (zipfile.ZipFile(self.epub) as source,
              zipfile.ZipFile(output, "w") as target):
            chapter = next(name for name in source.namelist() if name.startswith("EPUB/text/"))
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == chapter:
                    root = ElementTree.fromstring(data)
                    mutate(root)
                    data = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
                target.writestr(info, data)
        self.epub.write_bytes(output.getvalue())

    def failures(self) -> set[str]:
        return {i["category"] for i in audit_book(self.directory, self.book_id, self.epub)["issues"]
                if i["level"] == "failure"}

    def test_detects_decodable_but_wrong_image_and_truncated_image(self) -> None:
        original = self.epub.read_bytes()
        with zipfile.ZipFile(self.epub) as archive:
            name = next(n for n in archive.namelist() if n.endswith(".png"))
            data = archive.read(name)
        replacement = io.BytesIO()
        Image.new("RGB", (2, 2), "red").save(replacement, format="PNG")
        self.rewrite(name, data, replacement.getvalue())
        self.assertIn("epub_image_content", self.failures())
        self.assertNotIn("epub_image_decode", self.failures())
        self.epub.write_bytes(original)
        self.rewrite(name, data, data[:8])
        self.assertIn("epub_image_decode", self.failures())

    def test_detects_table_shape_span_cell_and_caption_changes(self) -> None:
        original = self.epub.read_bytes()
        def delete_cell(root):
            row = next(root.iter(XHTML + "tr"))
            row.remove(row[-1])
        for category, mutation in [
            ("epub_table_shape", delete_cell),
            ("epub_table_span", lambda root: next(root.iter(XHTML + "td")).set("colspan", "99")),
            ("epub_text_mismatch", lambda root: setattr(next(root.iter(XHTML + "td")),
                                                       "text", "changed")),
            ("epub_text_mismatch", lambda root: setattr(next(root.iter(XHTML + "caption")),
                                                       "text", "changed caption")),
        ]:
            with self.subTest(category=category):
                self.epub.write_bytes(original)
                self.mutate_chapter(mutation)
                self.assertIn(category, self.failures())

    def test_detects_formula_and_inline_code_changes(self) -> None:
        original = self.epub.read_bytes()
        def change_math(root, css):
            wrapper = next(n for n in root.iter() if n.get("class") == css)
            next(wrapper.iter(MATHML + "mi")).text = "changed"
        for css, category in [("math-display", "epub_math_content"),
                              ("math-inline", "epub_text_mismatch")]:
            with self.subTest(css=css):
                self.epub.write_bytes(original)
                self.mutate_chapter(lambda root: change_math(root, css))
                self.assertIn(category, self.failures())
        self.epub.write_bytes(original)
        self.mutate_chapter(lambda root: setattr(next(n for n in root.iter(XHTML + "code")
                                                     if n.text == "draw()"), "text", "draw2()"))
        self.assertIn("epub_inline_code", self.failures())

    def test_detects_footnote_links_to_valid_but_wrong_anchor(self) -> None:
        original = self.epub.read_bytes()
        def wrong_link(root, css):
            unrelated = next(n.get("id") for n in root.iter()
                             if n.get("id", "").startswith("block-"))
            next(n for n in root.iter() if n.get("class") == css).set("href", "#" + unrelated)
        for css, category in [("footnote-ref", "epub_footnote_reference"),
                              ("footnote-backlink", "epub_footnote_backlink")]:
            with self.subTest(css=css):
                self.epub.write_bytes(original)
                self.mutate_chapter(lambda root: wrong_link(root, css))
                self.assertIn(category, self.failures())
                self.assertNotIn("epub_link", self.failures())

    def test_detects_block_reordering_and_ncx_title_divergence(self) -> None:
        def reorder(root):
            body = next(root.iter(XHTML + "main"))
            first, second = [n for n in body if n.get("id")][:2]
            position = list(body).index(first)
            body.remove(second)
            body.insert(position, second)
            self.assertIs(first, body[position + 1])
        self.mutate_chapter(reorder)
        self.assertIn("epub_block_order", self.failures())
        with zipfile.ZipFile(self.epub) as archive:
            ncx = archive.read("EPUB/toc.ncx")
        self.rewrite("EPUB/toc.ncx", ncx, ncx.replace(b"<text>", b"<text>changed "))
        self.assertIn("epub_ncx", self.failures())

    def test_reads_existing_rich_export_without_writing_or_loading_model_config(self) -> None:
        before = self.storage.database_path.read_bytes()
        report_before = audit_book(self.directory, self.book_id, self.epub)
        output = io.StringIO()
        with (patch.object(sys, "argv", [
            "yushu", "--data-dir", str(self.directory), "audit-book", self.book_id,
            "--epub", str(self.epub),
        ]), patch("yushu.cli.load_env_file") as env,
              patch("yushu.cli.Storage.initialise") as initialise,
              patch("yushu.cli.GeminiClient.from_environment") as client,
              redirect_stdout(output), self.assertRaises(SystemExit) as exit_context):
            main()
        self.assertEqual(2, exit_context.exception.code)
        env.assert_not_called()
        initialise.assert_not_called()
        client.assert_not_called()
        self.assertEqual(before, self.storage.database_path.read_bytes())
        report = json.loads(output.getvalue())
        self.assertEqual("needs_review", report["status"])
        self.assertEqual(0, report["counts"]["failures"])
        self.assertEqual(report_before["snapshot_sha256"], report["snapshot_sha256"])
        self.assertEqual(report_before["issues"], report["issues"])
        self.assertNotIn("epub_special_content", [i["category"] for i in report["issues"]])
        self.assertGreater(report["counts"]["images_decoded"], 0)
        self.assertGreater(report["counts"]["tables_checked"], 0)
        self.assertGreater(report["counts"]["display_math_matches"], 0)

    def test_detects_changed_delivery_text_and_broken_link(self) -> None:
        with zipfile.ZipFile(self.epub) as archive:
            chapter = next(name for name in archive.namelist()
                           if name.startswith("EPUB/text/"))
        self.rewrite(chapter, b'print("hello")', b'print("changed")')
        self.rewrite("EPUB/nav.xhtml", b"section-0001.xhtml", b"absent.xhtml")
        report = audit_book(self.directory, self.book_id, self.epub)
        self.assertEqual("failed", report["status"])
        categories = {item["category"] for item in report["issues"]}
        self.assertIn("epub_text_mismatch", categories)
        self.assertIn("epub_link", categories)
        self.assertIn("epub_navigation", categories)

    def test_missing_database_is_not_created(self) -> None:
        missing = self.directory / "missing"
        missing.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            audit_book(missing, self.book_id)
        self.assertFalse((missing / "yushu.sqlite3").exists())

    def test_missing_translation_and_changed_source_are_failures(self) -> None:
        with self.storage._connect() as connection:
            connection.execute("UPDATE source_blocks SET current_translation_id=NULL "
                               "WHERE translatable=1")
            source = connection.execute("SELECT source_path FROM books WHERE id=?",
                                        (self.book_id,)).fetchone()[0]
        Path(source).write_bytes(b"changed")
        report = audit_book(self.directory, self.book_id)
        self.assertEqual("failed", report["status"])
        categories = {item["category"] for item in report["issues"]}
        self.assertIn("translation_missing", categories)
        self.assertIn("translation_contract", categories)
        self.assertIn("source_changed", categories)

    def test_invalid_zip_is_reported(self) -> None:
        self.epub.write_bytes(b"not a zip")
        report = audit_book(self.directory, self.book_id, self.epub)
        self.assertEqual("failed", report["status"])
        self.assertIn("epub_unreadable", {i["category"] for i in report["issues"]})

    def review(self, report: dict) -> Path:
        evidence = self.directory / "evidence.txt"
        evidence.write_text("测试用复核证据；不代表真实译文质量。", encoding="utf-8")
        path = self.directory / "review.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "book_id": self.book_id,
            "snapshot_sha256": report["snapshot_sha256"],
            "source_sha256": report["source"]["sha256"],
            "delivery_sha256": report.get("delivery", {}).get("sha256"),
            "decisions": [{
                "issue_ids": [i["id"] for i in report["issues"] if i["level"] == "review"],
                "outcome": "verified", "note": "测试复核，不调用模型",
                "evidence": [{"path": evidence.name,
                              "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest()}],
            }],
        }), encoding="utf-8")
        return path

    def test_review_is_bound_to_snapshot_delivery_and_evidence(self) -> None:
        report = audit_book(self.directory, self.book_id, self.epub)
        path = self.review(report)
        apply_review(report, path)
        self.assertEqual("passed", report["status"])
        fresh = audit_book(self.directory, self.book_id, self.epub)
        fresh["snapshot_sha256"] = "new snapshot"
        apply_review(fresh, path)
        self.assertEqual("failed", fresh["status"])
        self.assertIn("快照", fresh["review"]["error"])
        fresh = audit_book(self.directory, self.book_id, self.epub)
        fresh["delivery"]["sha256"] = "changed delivery"
        apply_review(fresh, path)
        self.assertEqual("failed", fresh["status"])
        (self.directory / "evidence.txt").write_text("changed")
        fresh = audit_book(self.directory, self.book_id, self.epub)
        apply_review(fresh, path)
        self.assertEqual("failed", fresh["status"])
        self.assertIn("证据文件已变化", fresh["review"]["error"])

    def test_confirmed_manual_defect_blocks_acceptance(self) -> None:
        report = audit_book(self.directory, self.book_id, self.epub)
        path = self.review(report)
        review = json.loads(path.read_text())
        review["findings"] = [{"id": "F1", "outcome": "defect", "note": "对照原书发现误译",
                               "evidence": review["decisions"][0]["evidence"]}]
        path.write_text(json.dumps(review))
        apply_review(report, path)
        self.assertEqual("failed", report["status"])
        self.assertEqual(1, report["counts"]["confirmed_defects"])

    def test_review_cannot_waive_machine_failure_or_missing_delivery(self) -> None:
        report = audit_book(self.directory, self.book_id)
        path = self.review(report)
        apply_review(report, path)
        self.assertEqual("needs_review", report["status"])
        self.epub.write_bytes(b"broken")
        report = audit_book(self.directory, self.book_id, self.epub)
        path = self.review(report)
        review = json.loads(path.read_text())
        review["decisions"][0]["issue_ids"] += [
            i["id"] for i in report["issues"] if i["level"] == "failure"]
        path.write_text(json.dumps(review))
        apply_review(report, path)
        self.assertEqual("failed", report["status"])
        self.assertIn("不能通过复核记录豁免", report["review"]["error"])


if __name__ == "__main__":
    unittest.main()
