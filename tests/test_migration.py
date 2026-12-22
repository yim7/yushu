from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yushu.library import Library
from yushu.migration import migrate_book
from yushu.storage import ConflictError, Storage

from .export_helpers import translate_all_sections
from .pdf_factory import make_pdf_with_caption_reference_prose


def business_digest(path: Path) -> str:
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        tables = [
            r[0]
            for r in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        values = {
            t: connection.execute(f'SELECT * FROM "{t}" ORDER BY rowid').fetchall()  # noqa: S608
            for t in tables
        }
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / "original"
        self.destination = self.root / "migrated"
        self.storage = Storage(self.original / "yushu.sqlite3")
        self.storage.initialise()
        self.data = make_pdf_with_caption_reference_prose("Figure")
        self.sha = hashlib.sha256(self.data).hexdigest()
        old = re.compile(r"^figure\s*\d+(?:\.\d+)*(?=\s*(?:$|[.:]))", re.I)
        with patch("yushu.pdf._CAPTION", old):
            self.book = Library(self.storage, self.original).import_bytes(self.data, "sample.pdf")
        self.bid = self.book["book"]["id"]
        self.sid = self.book["sections"][0]["id"]
        self.storage.confirm_structure(self.bid)
        translate_all_sections(self.storage, self.book)
        self.blocks = self.storage.get_section_blocks(self.sid)

    def migrate(self) -> dict:
        return migrate_book(
            self.original, self.bid, expected_source_sha256=self.sha, destination=self.destination
        )

    def annotate(self, block: dict) -> str:
        return self.storage.add_annotation(
            self.bid,
            segments=[
                {
                    "source_block_id": block["id"],
                    "translation_revision_id": block["translation_revision_id"],
                    "start_offset": 0,
                    "end_offset": 2,
                    "selected_text": block["translated_text"][:2],
                }
            ],
            note="保留审阅标记",
        )["id"]

    def test_cli_repairs_old_parse_preserves_history_and_original_is_rollback(self) -> None:
        unchanged = next(b for b in self.blocks if b["translatable"] and b["kind"] == "heading")
        changed = next(b for b in self.blocks if b["kind"] == "caption")
        keep = self.annotate(unchanged)
        defer = self.annotate(changed)
        # 保留历史标记，不把旧版本强行重定向为当前版本。
        self.storage.add_translation_batch(
            self.sid,
            [
                {
                    "source_block_id": unchanged["id"],
                    "translated_text": "修订：" + unchanged["source_text"],
                }
            ],
            source="manual-correction: test",
            profile_version="test",
            require_complete=False,
        )
        before = business_digest(self.storage.database_path)
        result = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "yushu",
                "--data-dir",
                str(self.original),
                "migrate-book",
                self.bid,
                "--expected-source-sha256",
                self.sha,
                "--destination",
                str(self.destination),
            ],
            capture_output=True,
            text=True,
            check=True,
        )  # noqa: S603
        report = json.loads(result.stdout)
        migrated = Storage(self.destination / "yushu.sqlite3")
        migrated.initialise()
        self.assertEqual(before, business_digest(self.storage.database_path))
        self.assertEqual(before, business_digest(self.destination / "archive/original.sqlite3"))
        self.assertIn(unchanged["id"], report["reused_translations"])
        self.assertEqual(
            self.storage.get_block_revisions(unchanged["id"]),
            migrated.get_block_revisions(unchanged["id"]),
        )
        self.assertIn(keep, report["preserved_annotation_ids"])
        self.assertIn(defer, [a["id"] for a in report["deferred_annotations"]])
        self.assertFalse(migrated.list_annotations(self.bid)[0]["anchored_to_current_translation"])
        self.assertFalse(migrated.get_book(self.bid)["structure_confirmed"])
        self.assertTrue(report["changed_blocks"])
        self.assertTrue(report["missing_translations"])
        after = migrated.get_section_blocks(self.sid)
        self.assertEqual(
            ["Figure 1.1. A complete diagram."],
            [b["source_text"] for b in after if b["kind"] == "caption"],
        )
        self.assertEqual(
            self.data, (self.destination / "books" / self.bid / "source.pdf").read_bytes()
        )
        # 新库只为缺失块创建任务；切回原 data-dir 后仍能读取完整的原译文/标记。
        migrated.confirm_structure(self.bid)
        job_id = migrated.create_missing_translation_job(self.sid)
        job = migrated.get_job(job_id)
        self.assertEqual(
            {b["block_id"] for b in report["missing_translations"]},
            set(job["state"]["missing_block_ids"]),
        )
        original_book = Library(self.storage, self.original).get_book(self.bid)
        self.assertTrue(original_book["epub_export"]["ready"])
        self.assertEqual(2, len(self.storage.list_annotations(self.bid)))
        self.assertEqual(before, business_digest(self.storage.database_path))

    def test_identical_id_with_changed_metadata_is_not_reused(self) -> None:
        block = next(b for b in self.blocks if b["translatable"] and b["kind"] == "heading")
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE source_blocks SET metadata_json=? WHERE id=?",
                ('{"inline_code":["lost()"]}', block["id"]),
            )
        report = self.migrate()
        self.assertNotIn(block["id"], report["reused_translations"])
        self.assertIn(block["id"], [b["block_id"] for b in report["changed_blocks"]])

    def test_reused_translation_must_pass_current_term_contract(self) -> None:
        block = next(b for b in self.blocks if b["translatable"] and b["kind"] == "heading")
        self.storage.add_term(self.bid, block["source_text"], "测试标题")
        report = self.migrate()
        self.assertNotIn(block["id"], report["reused_translations"])
        self.assertIn(block["id"], [b["block_id"] for b in report["invalidated_translations"]])
        migrated = Storage(self.destination / "yushu.sqlite3")
        self.assertTrue(migrated.get_block_revisions(block["id"]))

    def test_changed_term_first_position_and_old_analysis_are_explicit(self) -> None:
        term = self.storage.add_term(self.bid, "Figure 1.1", "图 1.1")
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE sections SET analysis_json=? WHERE id=?",
                ('{"summary":"旧结构摘要","open_questions":["核对图示"]}', self.sid),
            )
        report = self.migrate()
        change = next(t for t in report["term_changes"] if t["id"] == term["id"])
        self.assertNotEqual(change["old_first_block_id"], change["first_source_block_id"])
        self.assertIn(
            change["first_source_block_id"], [b["block_id"] for b in report["missing_translations"]]
        )
        with sqlite3.connect(self.destination / "archive/original.sqlite3") as archive:
            self.assertIn(
                "旧结构摘要",
                archive.execute(
                    "SELECT analysis_json FROM sections WHERE id=?", (self.sid,)
                ).fetchone()[0],
            )
        with sqlite3.connect(self.destination / "yushu.sqlite3") as current:
            self.assertIsNone(
                current.execute(
                    "SELECT analysis_json FROM sections WHERE id=?", (self.sid,)
                ).fetchone()[0]
            )
        self.assertIn("整书与章节分析", report["archived_only"])

    def test_annotation_with_invalid_saved_selection_is_deferred(self) -> None:
        block = next(b for b in self.blocks if b["translatable"] and b["kind"] == "heading")
        annotation = self.annotate(block)
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE annotation_segments SET selected_text='错位' WHERE annotation_id=?",
                (annotation,),
            )
        report = self.migrate()
        self.assertNotIn(annotation, report["preserved_annotation_ids"])
        self.assertIn(annotation, [a["id"] for a in report["deferred_annotations"]])

    def test_failure_preserves_original_and_cannot_open_partial_destination(self) -> None:
        before = business_digest(self.storage.database_path)
        with patch("yushu.migration._reuse", side_effect=RuntimeError("injected interruption")):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.migrate()
        self.assertEqual(before, business_digest(self.storage.database_path))
        self.assertEqual(
            "failed", json.loads((self.destination / "migration.json").read_text())["status"]
        )
        with self.assertRaisesRegex(ConflictError, "尚未完成"):
            Storage(self.destination / "yushu.sqlite3").initialise()
        with self.assertRaisesRegex(ConflictError, "新目录"):
            self.migrate()

    def test_active_job_wrong_hash_and_existing_destination_are_rejected(self) -> None:
        with self.assertRaisesRegex(ConflictError, "摘要"):
            migrate_book(
                self.original,
                self.bid,
                expected_source_sha256="0" * 64,
                destination=self.destination,
            )
        self.assertFalse(self.destination.exists())
        self.storage.create_job(self.sid)
        with self.assertRaisesRegex(ConflictError, "未结束任务"):
            self.migrate()
        self.assertFalse(self.destination.exists())
