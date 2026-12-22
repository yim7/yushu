from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from yushu.web import Application

from .epub_factory import make_css_monospace_code_epub, make_epub, make_mathml_epub
from .export_helpers import translate_all_sections


class RevisionTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = Application(Path(temp.name))
        self.addCleanup(self.app.close)
        self.import_book(make_epub())

    def import_book(self, data: bytes) -> None:
        self.book = self.app.library.import_bytes(data, "book.epub")
        self.bid = self.book["book"]["id"]
        self.sid = self.book["sections"][0]["id"]
        self.app.storage.confirm_structure(self.bid)
        translate_all_sections(self.app.storage, self.book)
        self.blocks = self.app.storage.get_section_blocks(self.sid)
        self.text = next(b for b in self.blocks if b["kind"] == "paragraph")

    def edit(self, block: dict, **values) -> dict:
        return {
            "source_block_id": block["id"],
            "expected_revision_id": block["translation_revision_id"],
            **values,
        }

    def post(self, edits: list) -> tuple[int, dict]:
        response = self.app.dispatch(
            "POST",
            f"/api/books/{self.bid}/revisions",
            body=json.dumps({"reason": "校对修订", "edits": edits}).encode(),
        )
        return response.status, json.loads(response.body)

    def test_edit_export_history_and_rollback_preserve_unselected_revisions(self) -> None:
        before_epub = self.app.library.export_epub(self.bid)
        old = self.text
        status, result = self.post([self.edit(old, translated_text="一个包含强调内容的段落。")])
        self.assertEqual(200, status, result)
        changed = result["changes"][0]
        after = self.app.storage.get_section_blocks(self.sid)
        for b in after:
            original = next(x for x in self.blocks if x["id"] == b["id"])
            if b["id"] != old["id"]:
                self.assertEqual(original, b)
        self.assertNotEqual(before_epub, self.app.library.export_epub(self.bid))
        history = self.app.storage.get_block_revisions(old["id"])
        self.assertEqual(changed["revision_id"], history[0]["id"])
        self.assertEqual("manual-correction: 校对修订", history[0]["source"])
        status, result = self.post(
            [
                {
                    "source_block_id": old["id"],
                    "expected_revision_id": changed["revision_id"],
                    "restore_revision_id": old["translation_revision_id"],
                }
            ]
        )
        self.assertEqual(200, status, result)
        current = next(
            b for b in self.app.storage.get_section_blocks(self.sid) if b["id"] == old["id"]
        )
        self.assertEqual(old["translated_text"], current["translated_text"])
        self.assertNotEqual(old["translation_revision_id"], current["translation_revision_id"])
        self.assertEqual(3, len(self.app.storage.get_block_revisions(old["id"])))
        with self.app.storage._connect() as c:
            self.assertEqual(0, c.execute("SELECT count(*) FROM model_calls").fetchone()[0])

    def test_contract_failure_is_atomic_and_stale_edit_is_rejected(self) -> None:
        table = next(b for b in self.blocks if b["kind"] == "table")
        status, _ = self.post(
            [
                self.edit(self.text, translated_text="校对正文"),
                self.edit(table, translated_text="破坏表格"),
            ]
        )
        self.assertEqual(409, status)
        self.assertEqual(self.blocks, self.app.storage.get_section_blocks(self.sid))
        status, _ = self.post([self.edit(self.text, translated_text="校对正文")])
        self.assertEqual(200, status)
        self.assertEqual(409, self.post([self.edit(self.text, translated_text="过期覆盖")])[0])
        self.assertEqual(2, len(self.app.storage.get_block_revisions(self.text["id"])))

    def test_noop_and_foreign_rollback_and_duplicate_requests(self) -> None:
        self.assertEqual(
            [],
            self.post([self.edit(self.text, translated_text=self.text["translated_text"])])[1][
                "changes"
            ],
        )
        other = next(b for b in self.blocks if b["translatable"] and b["id"] != self.text["id"])
        self.assertEqual(
            400,
            self.post([self.edit(self.text, restore_revision_id=other["translation_revision_id"])])[
                0
            ],
        )
        edit = self.edit(self.text, translated_text="新译文")
        self.assertEqual(400, self.post([edit, edit])[0])
        self.assertEqual(self.blocks, self.app.storage.get_section_blocks(self.sid))

    def test_active_job_and_unconfirmed_structure_refuse_writes(self) -> None:
        self.app.storage.create_job(self.sid)
        self.assertEqual(409, self.post([self.edit(self.text, translated_text="新译文")])[0])
        with self.app.storage._connect() as c:
            c.execute("UPDATE jobs SET status='failed'")
            c.execute("UPDATE books SET structure_confirmed_at=NULL WHERE id=?", (self.bid,))
        self.assertEqual(409, self.post([self.edit(self.text, translated_text="新译文")])[0])
        self.assertEqual(self.blocks, self.app.storage.get_section_blocks(self.sid))

    def test_stored_inline_code_passes_and_code_removal_fails(self) -> None:
        self.import_book(make_css_monospace_code_epub())
        inline = next(
            b for b in self.blocks if b["translatable"] and b["metadata"].get("inline_code_spans")
        )
        status, response = self.post(
            [self.edit(inline, translated_text="校对：" + inline["translated_text"])]
        )
        self.assertEqual(200, status, response)
        current = next(
            b for b in self.app.storage.get_section_blocks(self.sid) if b["id"] == inline["id"]
        )
        self.assertEqual(409, self.post([self.edit(current, translated_text="删除代码")])[0])

    def test_math_removal_is_rejected(self) -> None:
        self.import_book(make_mathml_epub())
        math = next(b for b in self.blocks if b["metadata"].get("inline_math_spans"))
        self.assertEqual(409, self.post([self.edit(math, translated_text="删除公式")])[0])
        self.assertEqual(self.blocks, self.app.storage.get_section_blocks(self.sid))

    def test_whole_section_terms_and_rollback_use_current_contract(self) -> None:
        self.app.storage.add_term(self.bid, "paragraph", "段落")
        heading = next(b for b in self.blocks if b["kind"] == "heading")
        # 未编辑的正文违反新术语时，改标题也必须拒绝。
        self.assertEqual(409, self.post([self.edit(heading, translated_text="示例标题")])[0])
        status, result = self.post(
            [
                self.edit(heading, translated_text="示例标题"),
                self.edit(self.text, translated_text="一个带有强调内容的段落（paragraph）。"),
            ]
        )
        self.assertEqual(200, status, result)
        new = next(c for c in result["changes"] if c["source_block_id"] == self.text["id"])
        status, _ = self.post(
            [
                {
                    "source_block_id": self.text["id"],
                    "expected_revision_id": new["revision_id"],
                    "restore_revision_id": self.text["translation_revision_id"],
                }
            ]
        )
        self.assertEqual(409, status)

    def test_failed_job_cannot_resume_over_later_correction(self) -> None:
        job_id = self.app.storage.create_job(self.sid)
        with self.app.storage._connect() as c:
            c.execute(
                "UPDATE jobs SET status='failed',updated_at='2000-01-01' WHERE id=?", (job_id,)
            )
        self.assertEqual(200, self.post([self.edit(self.text, translated_text="校对正文")])[0])
        response = self.app.dispatch("POST", f"/api/jobs/{job_id}/resume")
        self.assertEqual(409, response.status)
        self.assertIn("定向修订", json.loads(response.body)["error"])
        self.assertEqual("failed", self.app.storage.get_job(job_id)["status"])

    def test_book_resume_protects_pending_but_not_completed_sections(self) -> None:
        job_id = self.app.storage.create_job(self.sid)
        with self.app.storage._connect() as c:
            c.execute(
                "UPDATE jobs SET kind='translate_book',target_id=?,status='failed',"
                "updated_at='2000-01-01',state_json=? WHERE id=?",
                (self.bid, json.dumps({"section_ids": [self.sid], "next_index": 0}), job_id),
            )
        self.assertEqual(200, self.post([self.edit(self.text, translated_text="校对正文")])[0])
        self.assertEqual(409, self.app.dispatch("POST", f"/api/jobs/{job_id}/resume").status)
        with self.app.storage._connect() as c:
            c.execute(
                "UPDATE jobs SET state_json=? WHERE id=?",
                (json.dumps({"section_ids": [self.sid], "next_index": 1}), job_id),
            )
        self.assertEqual(200, self.app.dispatch("POST", f"/api/jobs/{job_id}/resume").status)
