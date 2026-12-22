from __future__ import annotations

import http.client
import json
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from yushu.book_analysis import apply_book_analysis, build_book_analysis_pack
from yushu.epub import parse_epub
from yushu.jobs import WorkerOwnershipError
from yushu.web import Application, YushuHTTPServer

from .epub_factory import make_css_monospace_code_epub, make_epub
from .export_helpers import translate_all_sections
from .pdf_factory import make_pdf


class _ExplodingApplication:
    def dispatch(self, method: str, target: str, **_: object) -> None:
        raise ImportError(f"simulated dependency mismatch: {method} {target}")


class WebServerBoundaryTests(unittest.TestCase):
    def test_returns_json_500_when_application_raises_an_unexpected_exception(self) -> None:
        server = YushuHTTPServer(
            ("127.0.0.1", 0),
            _ExplodingApplication(),  # type: ignore[arg-type]
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        connection = http.client.HTTPConnection(host, port, timeout=2)

        try:
            with self.assertLogs("yushu.web", level="ERROR") as captured:
                connection.request("GET", "/api/assets/deadbeef")
                response = connection.getresponse()
                body = json.loads(response.read())
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(500, response.status)
        self.assertEqual({"error": "服务器内部错误"}, body)
        self.assertIn("GET /api/assets/deadbeef", "\n".join(captured.output))


class WebApplicationTests(unittest.TestCase):
    def test_book_title_update_checks_old_value_and_can_be_reversed(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "title.epub")
        book_id = imported["book"]["id"]
        source = (Path(self.temporary.name) / "books" / book_id / "source.epub").read_bytes()
        translate_all_sections(self.application.storage, imported)
        revisions = self.application.storage.get_section_blocks(imported["sections"][0]["id"])

        def update(title, expected):
            return self.application.dispatch(
                "PATCH", f"/api/books/{book_id}",
                body=json.dumps({"title": title, "expected_title": expected}).encode(),
            )

        self.assertEqual(200, update("示例书", "Example Book").status)
        current = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)
        self.assertEqual("示例书", current["book"]["title"])
        self.assertEqual(409, update("覆盖", "Example Book").status)
        self.assertEqual(400, update("", "示例书").status)
        exported = self.application.library.export_epub(book_id)
        self.assertEqual("示例书", parse_epub(exported, "delivery.epub").title)
        self.application.library.import_bytes(source, "title.epub")
        self.assertEqual("示例书", self.application.storage.get_book(book_id)["title"])
        self.assertEqual(revisions, self.application.storage.get_section_blocks(
            imported["sections"][0]["id"]))
        self.assertEqual(200, update("Example Book", "示例书").status)
        self.assertEqual(source, (Path(self.temporary.name) / "books" / book_id
                                  / "source.epub").read_bytes())

    def test_book_title_update_refuses_active_job(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "active-title.epub")
        book_id = imported["book"]["id"]
        self.application.storage.confirm_structure(book_id)
        job = self.application.storage.create_job(imported["sections"][0]["id"])
        for status in ["queued", "paused"]:
            if status == "paused":
                self.application.storage.request_pause(job)
            response = self.application.dispatch(
                "PATCH", f"/api/books/{book_id}",
                body=json.dumps({"title": "新书名", "expected_title": "Example Book"}).encode(),
            )
            self.assertEqual(409, response.status)

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.application = Application(Path(self.temporary.name))

    def tearDown(self) -> None:
        self.application.close()
        self.temporary.cleanup()

    def test_import_confirm_recommend_and_read(self) -> None:
        imported = self.application.dispatch(
            "POST",
            "/api/books",
            headers={
                "content-type": "application/epub+zip",
                "x-filename": "example.epub",
            },
            body=make_epub(),
        )
        self.assertEqual(201, imported.status)
        imported_payload = json.loads(imported.body)
        book_id = imported_payload["book"]["id"]
        section_id = imported_payload["sections"][0]["id"]

        confirmed = self.application.dispatch("POST", f"/api/books/{book_id}/confirm")
        recommended = self.application.dispatch("POST", f"/api/books/{book_id}/recommend")
        reader = self.application.dispatch("GET", f"/api/sections/{section_id}")

        self.assertEqual(200, confirmed.status)
        self.assertEqual(section_id, json.loads(recommended.body)["section_id"])
        reader_payload = json.loads(reader.body)
        self.assertEqual("1 Example Chapter", reader_payload["section"]["title"])
        image = next(block for block in reader_payload["blocks"] if block["kind"] == "image")
        asset = self.application.dispatch("GET", image["asset_url"])
        self.assertEqual("image/png", asset.content_type)

    def test_annotation_api_creates_lists_updates_and_deletes_notes(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "notes.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        block_id = next(
            block["id"]
            for block in self.application.storage.get_section_blocks(section_id)
            if block["translatable"]
        )
        self.application.storage.add_translation_batch(
            section_id,
            [{"source_block_id": block_id, "translated_text": "A reader passage."}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        translation_revision_id = next(
            block["translation_revision_id"]
            for block in self.application.storage.get_section_blocks(section_id)
            if block["id"] == block_id
        )
        created = self.application.dispatch(
            "POST",
            f"/api/books/{book_id}/annotations",
            body=json.dumps(
                {
                    "source_block_id": block_id,
                    "start_offset": 2,
                    "end_offset": 8,
                    "selected_text": "reader",
                    "translation_revision_id": translation_revision_id,
                    "note": "值得回看",
                }
            ).encode(),
        )

        self.assertEqual(201, created.status)
        annotation = json.loads(created.body)["annotation"]
        reader = self.application.dispatch("GET", f"/api/sections/{section_id}")
        listed = self.application.dispatch("GET", f"/api/books/{book_id}/annotations")
        self.assertEqual([annotation], json.loads(reader.body)["annotations"])
        self.assertEqual([annotation], json.loads(listed.body)["annotations"])

        updated = self.application.dispatch(
            "PATCH",
            f"/api/annotations/{annotation['id']}",
            body=json.dumps({"note": "更新后的笔记"}).encode(),
        )
        self.assertEqual("更新后的笔记", json.loads(updated.body)["annotation"]["note"])

        deleted = self.application.dispatch("DELETE", f"/api/annotations/{annotation['id']}")
        self.assertEqual(204, deleted.status)
        self.assertEqual(b"", deleted.body)
        self.assertEqual(
            [],
            json.loads(self.application.dispatch("GET", f"/api/books/{book_id}/annotations").body)[
                "annotations"
            ],
        )

    def test_annotation_api_saves_a_multi_block_selection_as_one_record(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "multi-block-note.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        source_blocks = [
            block
            for block in self.application.storage.get_section_blocks(section_id)
            if block["translatable"]
        ][:2]
        translated_texts = ["第一段完整语义。", "第二段继续说明。"]
        self.application.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": block["id"],
                    "translated_text": translated_text,
                }
                for block, translated_text in zip(source_blocks, translated_texts, strict=True)
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        translated_blocks = {
            block["id"]: block for block in self.application.storage.get_section_blocks(section_id)
        }
        segments = [
            {
                "source_block_id": block["id"],
                "start_offset": 0,
                "end_offset": len(translated_text),
                "selected_text": translated_text,
                "translation_revision_id": translated_blocks[block["id"]][
                    "translation_revision_id"
                ],
            }
            for block, translated_text in zip(source_blocks, translated_texts, strict=True)
        ]

        created = self.application.dispatch(
            "POST",
            f"/api/books/{book_id}/annotations",
            body=json.dumps({"segments": segments, "note": "这两段共同构成一个论点。"}).encode(),
        )

        self.assertEqual(201, created.status)
        annotation = json.loads(created.body)["annotation"]
        self.assertEqual(segments, annotation["segments"])
        self.assertEqual("第一段完整语义。\n\n第二段继续说明。", annotation["selected_text"])
        self.assertEqual("这两段共同构成一个论点。", annotation["note"])
        listed = json.loads(
            self.application.dispatch("GET", f"/api/books/{book_id}/annotations").body
        )["annotations"]
        self.assertEqual([annotation], listed)

        updated = self.application.dispatch(
            "PATCH",
            f"/api/annotations/{annotation['id']}",
            body=json.dumps(
                {"note": "\u4fee\u6539\u540e\u4ecd\u662f\u4e00\u6761\u6458\u5f55\u3002"}
            ).encode(),
        )
        self.assertEqual(200, updated.status)
        updated_annotation = json.loads(updated.body)["annotation"]
        self.assertEqual(segments, updated_annotation["segments"])
        self.assertEqual(
            "\u4fee\u6539\u540e\u4ecd\u662f\u4e00\u6761\u6458\u5f55\u3002",
            updated_annotation["note"],
        )

        deleted = self.application.dispatch("DELETE", f"/api/annotations/{annotation['id']}")
        self.assertEqual(204, deleted.status)
        self.assertEqual(
            [],
            json.loads(self.application.dispatch("GET", f"/api/books/{book_id}/annotations").body)[
                "annotations"
            ],
        )

    def test_application_delegates_recovery_to_the_worker_owner(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "recover.epub")
        self.application.storage.confirm_structure(imported["book"]["id"])
        job_id = self.application.storage.create_job(imported["sections"][0]["id"])
        self.application.storage.claim_job(job_id)

        with patch.object(self.application.worker, "start") as worker_start:
            self.application.start()

        worker_start.assert_called_once_with()
        self.assertEqual("running", self.application.storage.get_job(job_id)["status"])

    def test_second_application_cannot_start_a_worker_for_the_same_database(self) -> None:
        self.application.worker.poll_seconds = 60
        self.application.start()
        second = Application(Path(self.temporary.name))
        try:
            with self.assertRaisesRegex(WorkerOwnershipError, "已有 worker"):
                second.start()
        finally:
            second.close()

    def test_imports_a_text_pdf_and_exposes_page_locators(self) -> None:
        imported = self.application.dispatch(
            "POST",
            "/api/books",
            headers={"content-type": "application/pdf"},
            body=make_pdf(),
        )

        self.assertEqual(201, imported.status)
        imported_payload = json.loads(imported.body)
        self.assertEqual("upload.pdf", imported_payload["book"]["filename"])
        readers = [
            self.application.dispatch("GET", f"/api/sections/{section['id']}")
            for section in imported_payload["sections"]
        ]

        self.assertTrue(all(reader.status == 200 for reader in readers))
        blocks = [block for reader in readers for block in json.loads(reader.body)["blocks"]]
        self.assertTrue(blocks)
        self.assertTrue(all(block["locator"]["kind"] == "pdf" for block in blocks))
        self.assertTrue(all(isinstance(block["locator"]["page_index"], int) for block in blocks))
        image = next(block for block in blocks if block["kind"] == "image")
        cache_path = (
            Path(self.temporary.name)
            / "books"
            / imported_payload["book"]["id"]
            / "assets"
            / f"{image['asset_id']}.png"
        )
        self.assertFalse(cache_path.exists())
        asset = self.application.dispatch("GET", image["asset_url"])
        self.assertEqual("image/png", asset.content_type)
        self.assertTrue(asset.body.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(cache_path.is_file())

    def test_decodes_a_non_ascii_upload_filename(self) -> None:
        imported = self.application.dispatch(
            "POST",
            "/api/books",
            headers={
                "content-type": "application/pdf",
                "x-filename": "%E5%9B%BE%E5%BD%A2%E5%AD%A6.pdf",
            },
            body=make_pdf(),
        )

        self.assertEqual(201, imported.status)
        self.assertEqual("图形学.pdf", json.loads(imported.body)["book"]["filename"])

    def test_pdf_upload_reports_invalid_content_as_bad_request(self) -> None:
        response = self.application.dispatch(
            "POST",
            "/api/books",
            headers={
                "content-type": "application/pdf",
                "x-filename": "broken.pdf",
            },
            body=b"%PDF-1.7\nnot a valid document",
        )

        self.assertEqual(400, response.status)
        self.assertTrue(json.loads(response.body)["error"])

    def test_pdf_upload_reports_a_corrupt_lazy_page_tree_as_bad_request(self) -> None:
        data = bytearray(make_pdf())
        marker = b"/Root 3 0 R"
        generation_offset = data.rindex(marker) + len(b"/Root 3 ")
        data[generation_offset] = 0xFA

        response = self.application.dispatch(
            "POST",
            "/api/books",
            headers={
                "content-type": "application/pdf",
                "x-filename": "broken-pages.pdf",
            },
            body=bytes(data),
        )

        self.assertEqual(400, response.status)
        self.assertTrue(json.loads(response.body)["error"])

    def test_serves_built_spa_index_and_hashed_assets_and_blocks_traversal(self) -> None:
        index_response = self.application.dispatch("GET", "/")
        self.assertEqual(200, index_response.status)
        self.assertIn("text/html", index_response.content_type)
        html = index_response.body.decode("utf-8")
        self.assertIn('<div id="root"></div>', html)

        asset_paths = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
        self.assertTrue(asset_paths, "built index.html 应引用 /assets/ 打包资源")
        for asset_path in asset_paths:
            asset_response = self.application.dispatch("GET", asset_path)
            self.assertEqual(200, asset_response.status)
            self.assertIn("immutable", asset_response.headers.get("Cache-Control", ""))

        traversal = self.application.dispatch("GET", "/../web.py")
        self.assertEqual(404, traversal.status)

        manifest = self.application.dispatch("GET", "/manifest.webmanifest")
        self.assertEqual(200, manifest.status)
        self.assertIn("application/manifest+json", manifest.content_type)

    def test_saves_and_reads_cross_device_reading_progress(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "progress.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]

        initial = self.application.dispatch("GET", f"/api/books/{book_id}/progress")
        self.assertEqual(200, initial.status)
        self.assertIsNone(json.loads(initial.body)["progress"])

        saved = self.application.dispatch(
            "PUT",
            f"/api/books/{book_id}/progress",
            body=json.dumps(
                {"section_id": section_id, "block_id": "blk-42", "scroll_ratio": 0.42}
            ).encode("utf-8"),
        )
        self.assertEqual(200, saved.status)
        reloaded = json.loads(
            self.application.dispatch("GET", f"/api/books/{book_id}/progress").body
        )["progress"]
        self.assertEqual(section_id, reloaded["section_id"])
        self.assertEqual("blk-42", reloaded["block_id"])
        self.assertAlmostEqual(0.42, reloaded["scroll_ratio"], places=3)

    def test_downloads_a_complete_translation_as_an_epub_attachment(self) -> None:
        imported = self.application.library.import_bytes(make_epub(), "example.epub")
        book_id = imported["book"]["id"]

        incomplete = self.application.dispatch("GET", f"/api/books/{book_id}")
        incomplete_payload = json.loads(incomplete.body)
        self.assertFalse(incomplete_payload["epub_export"]["ready"])
        self.assertIn("未完成翻译", incomplete_payload["epub_export"]["reason"])

        translate_all_sections(self.application.storage, imported)

        complete = self.application.dispatch("GET", f"/api/books/{book_id}")
        complete_payload = json.loads(complete.body)
        self.assertTrue(complete_payload["epub_export"]["ready"])
        self.assertIsNone(complete_payload["epub_export"]["reason"])

        response = self.application.dispatch("GET", f"/api/books/{book_id}/export.epub")

        self.assertEqual(200, response.status)
        self.assertEqual("application/epub+zip", response.content_type)
        disposition = response.headers.get("Content-Disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn(".epub", disposition)
        self.assertTrue(parse_epub(response.body, "download.epub").title)

    def test_reader_uses_translated_chapter_title_instead_of_subsection_heading(
        self,
    ) -> None:
        imported = json.loads(
            self.application.dispatch(
                "POST",
                "/api/books",
                headers={
                    "content-type": "application/epub+zip",
                    "x-filename": "css-code.epub",
                },
                body=make_css_monospace_code_epub(),
            ).body
        )
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        blocks = self.application.storage.get_section_blocks(section_id)
        chapter_title = next(
            block for block in blocks if block["source_text"] == "Chapter 4 Rendering"
        )
        subsection_title = next(
            block for block in blocks if block["source_text"] == "4.1 PRELIMINARIES"
        )
        self.assertEqual("paragraph", chapter_title["kind"])
        self.assertEqual("heading", subsection_title["metadata"]["structural_role"])
        self.application.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": chapter_title["id"],
                    "translated_text": "第 4 章 渲染",
                },
                {
                    "source_block_id": subsection_title["id"],
                    "translated_text": "4.1 预备知识",
                },
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )

        book = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)
        reader = json.loads(self.application.dispatch("GET", f"/api/sections/{section_id}").body)

        self.assertEqual("第 4 章 渲染", book["sections"][0]["translated_title"])
        self.assertEqual("第 4 章 渲染", reader["section"]["translated_title"])

    def test_term_feedback_is_saved(self) -> None:
        imported = json.loads(
            self.application.dispatch(
                "POST",
                "/api/books",
                headers={
                    "content-type": "application/epub+zip",
                    "x-filename": "example.epub",
                },
                body=make_epub(),
            ).body
        )
        book_id = imported["book"]["id"]

        created = self.application.dispatch(
            "POST",
            f"/api/books/{book_id}/terms",
            body=json.dumps(
                {
                    "source_term": "Example Chapter",
                    "target_term": "示例章节",
                    "note": "测试术语",
                }
            ).encode(),
        )
        listed = self.application.dispatch("GET", f"/api/books/{book_id}/terms")

        self.assertEqual(201, created.status)
        self.assertEqual("示例章节", json.loads(listed.body)["terms"][0]["target_term"])

    def test_upload_rejects_unsupported_media_type(self) -> None:
        response = self.application.dispatch(
            "POST",
            "/api/books",
            headers={"content-type": "text/plain", "x-filename": "example.epub"},
            body=make_epub(),
        )

        self.assertEqual(415, response.status)
        self.assertIn("PDF", json.loads(response.body)["error"])

    def test_web_can_create_a_book_analysis_job(self) -> None:
        book_id = self._import_confirmed_book()

        response = self.application.dispatch("POST", f"/api/books/{book_id}/analysis/jobs")

        self.assertEqual(202, response.status)
        job = json.loads(response.body)["job"]
        self.assertEqual("analyse_book", job["kind"])
        self.assertEqual(book_id, job["target_id"])
        self.assertEqual("queued", job["status"])

    def test_web_can_confirm_a_pending_term_candidate(self) -> None:
        book_id, candidate_id = self._create_pending_term_candidate()
        detail = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)
        self.assertIn(
            "Example Chapter",
            detail["analysis"]["candidates"][0]["evidence_source_text"],
        )

        response = self.application.dispatch("POST", f"/api/term-candidates/{candidate_id}/confirm")

        self.assertEqual(200, response.status)
        term = json.loads(response.body)["term"]
        self.assertEqual("示例章节", term["target_term"])
        self.assertIsNotNone(term["first_source_block_id"])
        confirmed = self.application.storage.list_term_candidates(book_id)[0]
        self.assertEqual("confirmed", confirmed["status"])

    def test_web_can_edit_a_pending_candidate_and_refresh_book_detail(self) -> None:
        book_id, candidate_id = self._create_pending_term_candidate()

        response = self.application.dispatch(
            "PATCH",
            f"/api/term-candidates/{candidate_id}",
            body=json.dumps({"target_term": "示例章标题"}).encode(),
        )
        refreshed = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)

        self.assertEqual(200, response.status)
        self.assertEqual("示例章标题", json.loads(response.body)["candidate"]["target_term"])
        candidate = refreshed["analysis"]["candidates"][0]
        self.assertEqual(("pending", "示例章标题"), (candidate["status"], candidate["target_term"]))

    def test_web_confirmation_atomically_uses_the_submitted_target_term(self) -> None:
        book_id, candidate_id = self._create_pending_term_candidate()

        response = self.application.dispatch(
            "POST",
            f"/api/term-candidates/{candidate_id}/confirm",
            body=json.dumps({"target_term": "示例章标题"}).encode(),
        )
        detail = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)
        terms = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}/terms").body)

        self.assertEqual(200, response.status)
        self.assertEqual("示例章标题", json.loads(response.body)["term"]["target_term"])
        candidate = detail["analysis"]["candidates"][0]
        self.assertEqual(
            ("confirmed", "示例章标题"),
            (candidate["status"], candidate["target_term"]),
        )
        self.assertEqual("示例章标题", terms["terms"][0]["target_term"])

    def test_web_can_confirm_all_pending_terms_with_current_edits(self) -> None:
        book_id = self._import_confirmed_book()
        pack = build_book_analysis_pack(self.application.storage, book_id)
        chapter_evidence = next(
            block for block in pack["evidence_blocks"] if "Example Chapter" in block["source_text"]
        )
        paragraph_evidence = next(
            block for block in pack["evidence_blocks"] if "paragraph" in block["source_text"]
        )
        apply_book_analysis(
            self.application.storage,
            book_id,
            {
                "summary": "示例书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
                "term_candidates": [
                    {
                        "source_term": "Example Chapter",
                        "target_term": "示例章节",
                        "evidence_block_id": chapter_evidence["source_block_id"],
                        "note": "章节名称",
                        "priority": "high",
                    },
                    {
                        "source_term": "paragraph",
                        "target_term": "段",
                        "evidence_block_id": paragraph_evidence["source_block_id"],
                        "note": "文本结构",
                        "priority": "high",
                    },
                ],
            },
            source="test-analysis",
            profile_version="analysis-v1",
        )
        candidates = self.application.storage.list_term_candidates(book_id)

        response = self.application.dispatch(
            "POST",
            f"/api/books/{book_id}/term-candidates/confirm",
            body=json.dumps(
                {
                    "candidates": [
                        {"id": candidate["id"], "target_term": f"定稿{index}"}
                        for index, candidate in enumerate(candidates, start=1)
                    ]
                }
            ).encode(),
        )

        self.assertEqual(200, response.status)
        self.assertEqual(2, len(json.loads(response.body)["terms"]))
        refreshed = self.application.storage.list_term_candidates(book_id)
        self.assertTrue(all(candidate["status"] == "confirmed" for candidate in refreshed))
        self.assertEqual(
            ["定稿1", "定稿2"],
            [candidate["target_term"] for candidate in refreshed],
        )

    def test_web_creates_a_persistent_book_translation_job_after_sample(self) -> None:
        book_id = self._import_confirmed_book()
        self.application.storage.add_book_analysis(
            book_id,
            {
                "summary": "示例书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        recommendation = self.application.library.recommend_sample(book_id)
        section_id = recommendation["section_id"]
        blocks = [
            block
            for block in self.application.storage.get_section_blocks(section_id)
            if block["translatable"]
        ]
        self.application.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": str(block["id"]),
                    "translated_text": f"样章译文 {index}",
                }
                for index, block in enumerate(blocks, start=1)
            ],
            source="sample",
            profile_version="v1",
        )

        response = self.application.dispatch("POST", f"/api/books/{book_id}/translation/jobs")
        detail = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)

        self.assertEqual(202, response.status)
        job = json.loads(response.body)["job"]
        self.assertEqual(("translate_book", "queued"), (job["kind"], job["status"]))
        self.assertEqual(job["id"], detail["translation_job"]["id"])
        self.assertEqual(1, job["state"]["total_sections"])

    def test_web_cannot_edit_a_confirmed_term_candidate(self) -> None:
        book_id, candidate_id = self._create_pending_term_candidate()
        confirmed = self.application.dispatch(
            "POST", f"/api/term-candidates/{candidate_id}/confirm"
        )
        self.assertEqual(200, confirmed.status)

        response = self.application.dispatch(
            "PATCH",
            f"/api/term-candidates/{candidate_id}",
            body=json.dumps({"target_term": "确认后不应采用"}).encode(),
        )
        detail = json.loads(self.application.dispatch("GET", f"/api/books/{book_id}").body)

        self.assertEqual(409, response.status)
        candidate = detail["analysis"]["candidates"][0]
        self.assertEqual(("confirmed", "示例章节"), (candidate["status"], candidate["target_term"]))

    def test_web_rejects_non_string_candidate_target_terms(self) -> None:
        book_id, candidate_id = self._create_pending_term_candidate()
        endpoints = (
            ("PATCH", f"/api/term-candidates/{candidate_id}"),
            ("POST", f"/api/term-candidates/{candidate_id}/confirm"),
        )

        for method, endpoint in endpoints:
            for invalid_target in (None, ["示例章标题"], {"text": "示例章标题"}):
                with self.subTest(method=method, invalid_target=invalid_target):
                    response = self.application.dispatch(
                        method,
                        endpoint,
                        body=json.dumps({"target_term": invalid_target}).encode(),
                    )
                    self.assertEqual(400, response.status)
                    self.assertIn("必须是字符串", json.loads(response.body)["error"])

        candidate = self.application.storage.list_term_candidates(book_id)[0]
        self.assertEqual(("pending", "示例章节"), (candidate["status"], candidate["target_term"]))

    def _create_pending_term_candidate(self) -> tuple[str, str]:
        book_id = self._import_confirmed_book()
        pack = build_book_analysis_pack(self.application.storage, book_id)
        evidence = next(
            block for block in pack["evidence_blocks"] if "Example Chapter" in block["source_text"]
        )
        apply_book_analysis(
            self.application.storage,
            book_id,
            {
                "summary": "示例书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
                "term_candidates": [
                    {
                        "source_term": "Example Chapter",
                        "target_term": "示例章节",
                        "evidence_block_id": evidence["source_block_id"],
                        "note": "章节核心名称",
                        "priority": "high",
                    }
                ],
            },
            source="test-analysis",
            profile_version="analysis-v1",
        )
        candidate = self.application.storage.list_term_candidates(book_id)[0]
        return book_id, str(candidate["id"])

    def _import_confirmed_book(self) -> str:
        imported = json.loads(
            self.application.dispatch(
                "POST",
                "/api/books",
                headers={
                    "content-type": "application/epub+zip",
                    "x-filename": "example.epub",
                },
                body=make_epub(),
            ).body
        )
        book_id = str(imported["book"]["id"])
        confirmed = self.application.dispatch("POST", f"/api/books/{book_id}/confirm")
        self.assertEqual(200, confirmed.status)
        return book_id


if __name__ == "__main__":
    unittest.main()
