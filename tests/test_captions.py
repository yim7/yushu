from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from defusedxml import ElementTree

from yushu.epub import parse_epub
from yushu.jobs import JobWorker
from yushu.library import Library
from yushu.storage import ConflictError, Storage

from .epub_factory import make_epub
from .export_helpers import translate_all_sections
from .test_translation import CapturingClient


def caption_epub() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(make_epub())) as old, zipfile.ZipFile(output, "w") as new:
        for info in old.infolist():
            data = old.read(info.filename)
            if info.filename.endswith("chapter.xhtml"):
                data = data.replace(b"<table>", b'<table><caption>Total '
                                    b'<math xmlns="http://www.w3.org/1998/Math/MathML" '
                                    b'alttext="x squared"><msup><mi>x</mi><mn>2</mn></msup>'
                                    b'</math> values</caption>')
            new.writestr(info, data)
    return output.getvalue()


class CaptionWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.storage = Storage(self.directory / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, self.directory)
        self.source = caption_epub()
        with patch("yushu.epub.with_table_captions", lambda section: section):
            self.old = self.library.import_bytes(self.source, "book.epub")
        translate_all_sections(self.storage, self.old)
        self.book_id = self.old["book"]["id"]
        self.section_id = self.old["sections"][0]["id"]
        self.before = self.storage.get_section_blocks(self.section_id)

    def upgrade(self) -> dict:
        upgraded = self.library.import_bytes(self.source, "book.epub")
        self.assertFalse(upgraded["book"]["structure_confirmed"])
        blocks = self.storage.get_section_blocks(self.section_id)
        by_id = {b["id"]: b for b in blocks}
        for old in self.before:
            for key in ("source_text", "translation_revision_id", "translated_text"):
                self.assertEqual(old[key], by_id[old["id"]][key])
        captions = [b for b in blocks if b["metadata"].get("table_caption_for")]
        self.assertEqual(1, len(captions))
        self.assertIsNone(captions[0]["translated_text"])
        self.assertEqual(len(self.before) + 1, len(blocks))
        self.storage.confirm_structure(self.book_id)
        return captions[0]

    def test_upgrade_and_missing_job_preserve_existing_work_and_export_caption_math(self) -> None:
        caption = self.upgrade()
        self.library.import_bytes(self.source, "book.epub")
        self.storage.set_section_analysis(self.section_id, {"chapter_summary": "原整章摘要"})
        client = CapturingClient()
        job = self.storage.create_missing_translation_job(self.section_id)
        worker = JobWorker(self.storage, client_factory=lambda: client, chunk_cooldown_seconds=0)
        worker.process_job(job)
        self.assertEqual("completed", self.storage.get_job(job)["status"])
        self.assertEqual(1, len(client.contexts[0]["blocks"]))
        self.assertEqual("caption", client.contexts[0]["blocks"][0]["kind"])
        self.assertEqual({"chapter_summary": "原整章摘要"},
                         self.storage.get_section(self.section_id)["analysis"])
        after = {b["id"]: b for b in self.storage.get_section_blocks(self.section_id)}
        for old in self.before:
            self.assertEqual(old["translation_revision_id"],
                             after[old["id"]]["translation_revision_id"])
        exported = self.library.export_epub(self.book_id)
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            root = ElementTree.fromstring(archive.read("EPUB/text/section-0001.xhtml"))
        nodes = list(root.iter("{http://www.w3.org/1999/xhtml}caption"))
        self.assertEqual(1, len(nodes))
        self.assertEqual("block-" + caption["id"], nodes[0].get("id"))
        self.assertTrue("".join(nodes[0].itertext()).startswith("译文：Total"))
        self.assertEqual(1, len(list(nodes[0].iter("{http://www.w3.org/1998/Math/MathML}math"))))
        self.assertEqual(1, sum(b.metadata.get("table_caption_for") is not None
                               for s in parse_epub(exported, "out.epub").sections
                               for b in s.blocks))
        with self.assertRaisesRegex(ConflictError, "没有缺失"):
            self.storage.create_missing_translation_job(self.section_id)

    def test_failed_missing_job_resumes_same_id_and_rejects_overlap(self) -> None:
        self.upgrade()
        client = CapturingClient(fail_on_call=1)
        job = self.storage.create_missing_translation_job(self.section_id)
        with self.assertRaises(ConflictError):
            self.storage.create_missing_translation_job(self.section_id)
        with self.assertRaises(ConflictError):
            self.storage.create_job(self.section_id)
        worker = JobWorker(self.storage, client_factory=lambda: client, chunk_cooldown_seconds=0)
        worker.process_job(job)
        self.assertEqual("failed", self.storage.get_job(job)["status"])
        state = self.storage.get_job(job)["state"]
        self.storage.resume_job(job)
        worker.process_job(job)
        self.assertEqual("completed", self.storage.get_job(job)["status"])
        self.assertEqual(state, self.storage.get_job(job)["state"])

    def test_missing_job_will_not_overwrite_a_new_revision(self) -> None:
        caption = self.upgrade()
        job = self.storage.create_missing_translation_job(self.section_id)
        self.storage.add_translation_batch(self.section_id, [{
            "source_block_id": caption["id"], "translated_text": "新人工译文",
        }], source="test", profile_version="test", require_complete=False)
        client = CapturingClient()
        JobWorker(self.storage, client_factory=lambda: client).process_job(job)
        self.assertEqual("failed", self.storage.get_job(job)["status"])
        self.assertEqual(0, client.calls)
        after = next(b for b in self.storage.get_section_blocks(self.section_id)
                     if b["id"] == caption["id"])
        self.assertEqual("新人工译文", after["translated_text"])

    def test_missing_job_preserves_new_risks_without_replacing_chapter_summary(self) -> None:
        self.upgrade()
        self.storage.set_section_analysis(self.section_id, {
            "chapter_summary": "原整章摘要", "open_questions": ["原疑点"],
        })
        client = CapturingClient()
        original = client.translate

        def translate(context):
            result = original(context)
            result.payload["open_questions"] = ["表题歧义待复核"]
            return result

        job = self.storage.create_missing_translation_job(self.section_id)
        with patch.object(client, "translate", translate):
            JobWorker(self.storage, client_factory=lambda: client).process_job(job)
        analysis = self.storage.get_section(self.section_id)["analysis"]
        self.assertEqual("原整章摘要", analysis["chapter_summary"])
        self.assertEqual(["原疑点", "表题歧义待复核"], analysis["open_questions"])

    def test_missing_commit_rechecks_revision_after_model_response(self) -> None:
        caption = self.upgrade()
        client = CapturingClient()
        original = client.translate

        def translate(context):
            result = original(context)
            self.storage.add_translation_batch(self.section_id, [{
                "source_block_id": caption["id"], "translated_text": "并发保存的译文",
            }], source="test", profile_version="test", require_complete=False)
            return result

        job = self.storage.create_missing_translation_job(self.section_id)
        with patch.object(client, "translate", translate):
            JobWorker(self.storage, client_factory=lambda: client).process_job(job)
        self.assertEqual("failed", self.storage.get_job(job)["status"])
        revisions = self.storage.get_block_revisions(caption["id"])
        self.assertEqual(1, len(revisions))
        self.assertEqual("并发保存的译文", revisions[0]["target_text"])

    def test_caption_upgrade_refuses_active_jobs_and_unrelated_structure_changes(self) -> None:
        self.storage.confirm_structure(self.book_id)
        job = self.storage.create_job(self.section_id)
        with self.assertRaises(ConflictError):
            self.library.import_bytes(self.source, "book.epub")
        self.storage.fail_job(job, "test stopped")
        with self.storage._connect() as connection:
            connection.execute("UPDATE source_blocks SET source_text = ? WHERE id = ?",
                               ("different source", self.before[0]["id"]))
        with self.assertRaises(ConflictError):
            self.library.import_bytes(self.source, "book.epub")
        with self.storage._connect() as connection:
            count = connection.execute("SELECT COUNT(*) FROM source_blocks").fetchone()[0]
        self.assertEqual(len(self.before), count)

    def test_http_missing_job_records_mode_and_caption_id(self) -> None:
        from yushu.web import Application

        caption = self.upgrade()
        app = Application(self.directory)
        response = app.dispatch("POST", f"/api/sections/{self.section_id}/missing/jobs")
        self.assertEqual(202, response.status)
        self.assertEqual({"mode": "missing", "missing_block_ids": [caption["id"]]},
                         json.loads(response.body)["job"]["state"])
