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
from yushu.storage import ConflictError, Storage
from yushu.structure import reparse_book

from .export_helpers import translate_all_sections
from .pdf_factory import make_pdf_with_caption_reference_prose


class ReparseBookTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.storage = Storage(self.root / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, self.root)
        self.data = make_pdf_with_caption_reference_prose("Figure")
        self.sha = hashlib.sha256(self.data).hexdigest()
        old = re.compile(r"^figure\s*\d+(?:\.\d+)*(?=\s*(?:$|[.:]))", re.I)
        with patch("yushu.pdf._CAPTION", old):
            self.book = self.library.import_bytes(self.data, "reference.pdf")
        self.bid = self.book["book"]["id"]
        self.sid = self.book["sections"][0]["id"]
        self.old = self.storage.get_section_blocks(self.sid)
        self.backup = self.root / "before-reparse.sqlite3"

    def run_reparse(self) -> dict:
        return reparse_book(
            self.root, self.bid, expected_source_sha256=self.sha, backup_path=self.backup
        )

    def test_cli_rebuilds_source_and_actual_backup_restores_previous_structure(self) -> None:
        self.storage.confirm_structure(self.bid)
        self.storage.update_book_title(self.bid, "检查图注", self.book["book"]["title"])
        command = [
            sys.executable,
            "-m",
            "yushu",
            "--data-dir",
            str(self.root),
            "reparse-book",
            self.bid,
            "--expected-source-sha256",
            self.sha,
            "--backup",
            str(self.backup),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
        report = json.loads(result.stdout)
        self.assertEqual(self.sha, report["source_sha256"])
        self.assertEqual("检查图注", self.storage.get_book(self.bid)["title"])
        self.assertEqual("reference.pdf", self.storage.get_book(self.bid)["filename"])
        self.assertFalse(self.storage.get_book(self.bid)["structure_confirmed"])
        blocks = self.storage.get_section_blocks(self.sid)
        paragraph = next(b for b in blocks if "shows the first stage" in b["source_text"])
        self.assertEqual("paragraph", paragraph["kind"])
        self.assertEqual(
            ["Figure 1.1. A complete diagram."],
            [b["source_text"] for b in blocks if b["kind"] == "caption"],
        )
        # 真实恢复工作数据库；连接均已退出，没有活动 worker。
        with (
            sqlite3.connect(self.backup) as old,
            sqlite3.connect(self.storage.database_path) as live,
        ):
            old.backup(live)
        self.assertEqual(self.old, self.storage.get_section_blocks(self.sid))
        self.assertTrue(self.storage.get_book(self.bid)["structure_confirmed"])

    def test_existing_backup_rolls_back_every_structure_write(self) -> None:
        self.backup.write_bytes(b"keep previous backup")
        with self.assertRaises(FileExistsError):
            self.run_reparse()
        self.assertEqual(b"keep previous backup", self.backup.read_bytes())
        self.assertEqual(self.old, self.storage.get_section_blocks(self.sid))

    def test_wrong_source_digest_and_saved_translation_are_protected(self) -> None:
        with self.assertRaisesRegex(ConflictError, "摘要"):
            reparse_book(
                self.root, self.bid, expected_source_sha256="0" * 64, backup_path=self.backup
            )
        translate_all_sections(self.storage, self.book)
        before = self.storage.get_section_blocks(self.sid)
        with self.assertRaisesRegex(ConflictError, "译文"):
            self.run_reparse()
        self.assertEqual(before, self.storage.get_section_blocks(self.sid))
        self.assertFalse(self.backup.exists())

    def test_backup_failure_rolls_back_rebuild(self) -> None:
        with patch("yushu.structure._structure_summary", side_effect=[{"sections": 1}, {}, {}]):
            with self.assertRaisesRegex(ConflictError, "备份与重建前"):
                self.run_reparse()
        self.assertEqual(self.old, self.storage.get_section_blocks(self.sid))
