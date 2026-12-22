from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from yushu.jobs import JobWorker, WorkerOwnershipError, _translation_chunk_fingerprint
from yushu.library import Library
from yushu.llm import ModelResult
from yushu.storage import Storage
from yushu.translation import (
    TranslationCapacityError,
    TranslationValidationError,
    apply_translation_result,
    build_chunk_context,
    build_context_pack,
    ensure_translation_capacity,
    estimate_translation_tokens,
    merge_chunk_payloads,
    plan_translation_chunks,
    restore_chunk_payload,
    validate_translation_result,
)

from .epub_factory import (
    make_css_monospace_code_epub,
    make_epub,
    make_mathml_epub,
    make_multi_spine_chapter_epub,
)


class FakeClient:
    provider = "fake"
    model = "fake-model"
    max_output_tokens = 16_384
    context_window_tokens = 65_536

    def __init__(self) -> None:
        self.calls = 0

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.calls += 1
        blocks = context_pack["blocks"]
        assert isinstance(blocks, list)
        return ModelResult(
            payload={
                "translations": [
                    {
                        "source_block_id": block["source_block_id"],
                        "translated_text": f"译文：{block['source_text']}",
                    }
                    for block in blocks
                ],
                "chapter_summary": "本章摘要",
                "glossary_candidates": [],
                "open_questions": [],
            },
            model=self.model,
            input_tokens=100,
            output_tokens=80,
            duration_ms=10,
        )


class CapturingClient(FakeClient):
    def __init__(self, *, fail_on_call: int | None = None) -> None:
        super().__init__()
        self.fail_on_call = fail_on_call
        self.contexts: list[dict[str, object]] = []

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.contexts.append(context_pack)
        result = super().translate(context_pack)
        if self.calls == self.fail_on_call:
            translations = result.payload["translations"]
            assert isinstance(translations, list)
            translations[0]["source_block_id"] = "b9999"
        result.payload["chapter_summary"] = f"累计摘要 {self.calls}"
        return result


class StopAfterSuccessfulResultClient(CapturingClient):
    def __init__(self) -> None:
        super().__init__()
        self.worker: JobWorker | None = None

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        result = super().translate(context_pack)
        if self.calls == 1:
            assert self.worker is not None
            self.worker.stop()
        return result


class RepairingTermLeakClient(FakeClient):
    def __init__(self, *, repair_succeeds: bool = True) -> None:
        super().__init__()
        self.repair_succeeds = repair_succeeds
        self.contexts: list[dict[str, object]] = []

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.calls += 1
        self.contexts.append(context_pack)
        blocks = context_pack["blocks"]
        assert isinstance(blocks, list)
        is_repair = "translation_repair" in context_pack
        return ModelResult(
            payload={
                "translations": [
                    {
                        "source_block_id": block["source_block_id"],
                        "translated_text": (
                            str(block["source_text"])
                            .replace("Chapter 2", "第 2 章")
                            .replace("Chapter two", "第二章")
                            if is_repair and self.repair_succeeds
                            else f"译文：{block['source_text']}"
                        ),
                    }
                    for block in blocks
                ],
                "chapter_summary": "修订摘要" if is_repair else "初译摘要",
                "glossary_candidates": [],
                "open_questions": [],
            },
            model=self.model,
            input_tokens=100,
            output_tokens=80,
            duration_ms=10,
        )


class CrossChunkTermRepairClient(FakeClient):
    def __init__(self) -> None:
        super().__init__()
        self.contexts: list[dict[str, object]] = []

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.calls += 1
        self.contexts.append(context_pack)
        blocks = context_pack["blocks"]
        assert isinstance(blocks, list)
        is_repair = "translation_repair" in context_pack
        translations: list[dict[str, str]] = []
        for block in blocks:
            source_text = str(block["source_text"])
            if source_text.startswith("First maximum segment lifetime"):
                translated_text = "最大报文段生存期（maximum segment lifetime）首先定义。"
            elif source_text.startswith("Later maximum segment lifetime"):
                translated_text = (
                    "最大报文段生存期再次出现。"
                    if is_repair
                    else "最大报文段生存期（MSL）再次出现。"
                )
            else:
                translated_text = source_text
            translations.append(
                {
                    "source_block_id": str(block["source_block_id"]),
                    "translated_text": translated_text,
                }
            )
        return ModelResult(
            payload={
                "translations": translations,
                "chapter_summary": "本章摘要",
                "glossary_candidates": [],
                "open_questions": [],
            },
            model=self.model,
            input_tokens=100,
            output_tokens=80,
            duration_ms=10,
        )


class RepairingEmptyTranslationClient(FakeClient):
    def __init__(self, *, empty_count: int = 1, duplicate_repair: bool = False) -> None:
        super().__init__()
        self.empty_count = empty_count
        self.duplicate_repair = duplicate_repair
        self.contexts: list[dict[str, object]] = []

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.calls += 1
        self.contexts.append(context_pack)
        blocks = context_pack["blocks"]
        assert isinstance(blocks, list)
        is_repair = "translation_repair" in context_pack
        translations = [
            {
                "source_block_id": block["source_block_id"],
                "translated_text": (
                    f"修订译文：{block['source_text']}"
                    if is_repair or index >= self.empty_count
                    else ""
                ),
            }
            for index, block in enumerate(blocks)
        ]
        if is_repair and self.duplicate_repair:
            translations.insert(
                0,
                {
                    "source_block_id": translations[0]["source_block_id"],
                    "translated_text": "",
                },
            )
        return ModelResult(
            payload={
                "translations": translations,
                "chapter_summary": "摘要",
                "glossary_candidates": [],
                "open_questions": [],
            },
            model=self.model,
            input_tokens=100,
            output_tokens=80,
            duration_ms=10,
        )


class StopAfterInvalidResultClient(RepairingEmptyTranslationClient):
    def __init__(self) -> None:
        super().__init__(empty_count=1)
        self.worker: JobWorker | None = None

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        result = super().translate(context_pack)
        if self.calls == 1:
            assert self.worker is not None
            self.worker.stop()
        return result


class StopBeforeAnalysisClient(FakeClient):
    def analyse_book(self, context_pack: dict[str, object]) -> ModelResult:
        raise AssertionError("停止后的 worker 不应发送整书分析请求")


class RepairingBlockContractClient(FakeClient):
    def __init__(self, violation: str) -> None:
        super().__init__()
        self.violation = violation

    def translate(self, context_pack: dict[str, object]) -> ModelResult:
        self.calls += 1
        blocks = context_pack["blocks"]
        assert isinstance(blocks, list)
        is_repair = "translation_repair" in context_pack
        translations: list[dict[str, object]] = []
        for block in blocks:
            target = str(block["source_text"])
            if not is_repair and self.violation == "table" and block.get("kind") == "table":
                target = "合并后的表格"
            if (
                not is_repair
                and self.violation == "token"
                and isinstance(block.get("required_tokens"), list)
            ):
                target = target.replace(str(block["required_tokens"][0]), "", 1)
            translations.append(
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": target,
                }
            )
        return ModelResult(
            payload={
                "translations": translations,
                "chapter_summary": "摘要",
                "glossary_candidates": [],
                "open_questions": [],
            },
            model=self.model,
            input_tokens=100,
            output_tokens=80,
            duration_ms=10,
        )


class TranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chunk_cooldown_environment = patch.dict(
            os.environ, {"YUSHU_CHUNK_COOLDOWN_SECONDS": "0"}
        )
        self.chunk_cooldown_environment.start()
        self.temporary = tempfile.TemporaryDirectory()
        data_directory = Path(self.temporary.name)
        self.database_path = data_directory / "yushu.sqlite3"
        self.storage = Storage(self.database_path)
        self.storage.initialise()
        imported = Library(self.storage, data_directory).import_bytes(make_epub(), "example.epub")
        self.book_id = imported["book"]["id"]
        self.storage.confirm_structure(self.book_id)
        self.section_id = imported["sections"][0]["id"]

    def tearDown(self) -> None:
        self.temporary.cleanup()
        self.chunk_cooldown_environment.stop()

    def test_context_excludes_code_and_images(self) -> None:
        context = build_context_pack(self.storage, self.section_id)
        kinds = {block["kind"] for block in context["blocks"]}
        self.assertNotIn("code", kinds)
        self.assertNotIn("image", kinds)
        self.assertIn("footnote", kinds)
        table = next(block for block in context["blocks"] if block["kind"] == "table")
        self.assertEqual([2, 2, 1], table["table_shape"])

    def test_reference_section_does_not_apply_book_term_markers(self) -> None:
        self.storage.add_term(self.book_id, "paragraph", "段落")
        with sqlite3.connect(self.database_path) as connection:
            connection.execute(
                "UPDATE sections SET title = 'References', role = 'backmatter' WHERE id = ?",
                (self.section_id,),
            )

        context = build_context_pack(self.storage, self.section_id)

        self.assertEqual([], context["term_decisions"])

    def test_table_shape_matches_the_source_sent_to_the_model(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_epub(
                trailing_empty_table_row=True,
                trailing_empty_table_cell=True,
                middle_empty_table_row=True,
                leading_empty_table_row=True,
            ),
            "empty-table-row.epub",
        )
        self.storage.confirm_structure(imported["book"]["id"])

        context = build_context_pack(self.storage, imported["sections"][0]["id"])
        table = next(block for block in context["blocks"] if block["kind"] == "table")

        self.assertTrue(table["source_text"].startswith("\n"))
        self.assertEqual(6, len(table["source_text"].splitlines()))
        self.assertEqual("\t", table["source_text"].splitlines()[3])
        self.assertTrue(table["source_text"].splitlines()[4].endswith("\t"))
        self.assertEqual([1, 2, 2, 2, 2, 1], table["table_shape"])

        stored_table = next(
            block
            for block in self.storage.get_section_blocks(imported["sections"][0]["id"])
            if block["kind"] == "table"
        )
        self.assertEqual(2, stored_table["metadata"]["spans"][5][0]["colspan"])

        payload = {
            "translations": [
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": (
                        block["source_text"] if block["kind"] == "table" else "译文"
                    ),
                }
                for block in context["blocks"]
            ],
            "chapter_summary": "表格所在章节摘要",
        }
        validate_translation_result(context, payload)
        apply_translation_result(
            self.storage,
            imported["sections"][0]["id"],
            context,
            payload,
            source="test",
            profile_version="test-v1",
        )
        persisted_table = next(
            block
            for block in self.storage.get_section_blocks(imported["sections"][0]["id"])
            if block["kind"] == "table"
        )
        self.assertEqual(table["source_text"], persisted_table["translated_text"])

    def test_rejects_missing_or_reordered_blocks(self) -> None:
        context = build_context_pack(self.storage, self.section_id)
        blocks = context["blocks"]
        payload = {
            "translations": [
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": "译文",
                }
                for block in reversed(blocks[:-1])
            ]
        }
        with self.assertRaises(TranslationValidationError):
            validate_translation_result(context, payload)

    def test_applies_a_complete_result_and_analysis(self) -> None:
        context = build_context_pack(self.storage, self.section_id)
        result = FakeClient().translate(context)
        revisions = apply_translation_result(
            self.storage,
            self.section_id,
            context,
            result.payload,
            source="fake",
            profile_version="v1",
        )
        self.assertEqual(len(context["blocks"]), len(revisions))
        self.assertEqual(
            "本章摘要", self.storage.get_section(self.section_id)["analysis"]["chapter_summary"]
        )

    def test_rejects_an_empty_chapter_summary_without_writing_translations(self) -> None:
        context = build_context_pack(self.storage, self.section_id)
        payload = FakeClient().translate(context).payload
        payload["chapter_summary"] = " \n "

        with self.assertRaisesRegex(TranslationValidationError, "chapter_summary"):
            validate_translation_result(context, payload)
        with self.assertRaisesRegex(TranslationValidationError, "chapter_summary"):
            apply_translation_result(
                self.storage,
                self.section_id,
                context,
                payload,
                source="fake",
                profile_version="v1",
            )

        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(self.section_id)
            )
        )
        self.assertIsNone(self.storage.get_section(self.section_id)["analysis"])

    def test_context_truncates_each_prior_summary_without_dropping_entries(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "multi-spine.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        sections = self.storage.list_sections(book_id)
        current = sections[-1]
        long_summary = "甲" * 1_500
        for section in sections[:-1]:
            self.storage.set_section_analysis(
                section["id"],
                {"chapter_summary": long_summary},
            )

        context = build_context_pack(self.storage, current["id"])
        summaries = context["continuity"]["previous_section_summaries"]

        self.assertEqual(len(sections) - 1, len(summaries))
        self.assertTrue(all(len(item["summary"]) == 1_200 for item in summaries))
        self.assertTrue(all(item["summary"].endswith("…") for item in summaries))
        self.assertEqual(
            long_summary,
            self.storage.get_section(sections[0]["id"])["analysis"]["chapter_summary"],
        )

    def test_worker_completes_a_translation_job(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        worker = JobWorker(self.storage, lambda: FakeClient())

        self.assertTrue(worker.process_next_job())

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])

    def test_second_worker_cannot_recover_jobs_owned_by_the_first_worker(self) -> None:
        first = JobWorker(self.storage, lambda: FakeClient(), poll_seconds=60)
        second = JobWorker(self.storage, lambda: FakeClient(), poll_seconds=60)
        self._start_idle_worker(first)
        try:
            job_id = self.storage.create_job(self.section_id)
            self.storage.claim_job(job_id)

            with self.assertRaisesRegex(WorkerOwnershipError, "已有 worker"):
                second.start()

            self.assertEqual("running", self.storage.get_job(job_id)["status"])
        finally:
            first.stop()

    def test_direct_processing_releases_ownership_for_the_next_worker(self) -> None:
        first_job = self.storage.create_job(self.section_id)
        JobWorker(self.storage, lambda: FakeClient()).process_job(first_job)
        second_job = self.storage.create_job(self.section_id)

        JobWorker(self.storage, lambda: FakeClient()).process_job(second_job)

        self.assertEqual("completed", self.storage.get_job(second_job)["status"])

    def test_direct_processing_cannot_run_while_background_worker_owns_database(self) -> None:
        background = JobWorker(self.storage, lambda: FakeClient(), poll_seconds=60)
        self._start_idle_worker(background)
        try:
            job_id = self.storage.create_job(self.section_id)
            with self.assertRaisesRegex(WorkerOwnershipError, "已有 worker"):
                JobWorker(self.storage, lambda: FakeClient()).process_job(job_id)
            self.assertEqual("queued", self.storage.get_job(job_id)["status"])
        finally:
            background.stop()

    def _start_idle_worker(self, worker: JobWorker) -> None:
        # 确认首次空队列轮询结束后再入队，避免后台线程先领取了测试任务。
        idle = threading.Event()
        claim = self.storage.claim_next_job

        def observed_claim():
            result = claim()
            if result is None:
                idle.set()
            return result

        with patch.object(self.storage, "claim_next_job", side_effect=observed_claim):
            worker.start()
            if not idle.wait(5):
                worker.stop()
                self.fail("后台 worker 未进入空队列等待")

    def test_worker_ownership_lock_is_visible_to_another_process(self) -> None:
        background = JobWorker(self.storage, lambda: FakeClient(), poll_seconds=60)
        background.start()
        script = """
import sys
from pathlib import Path
from yushu.jobs import JobWorker, WorkerOwnershipError
from yushu.storage import Storage

try:
    JobWorker(Storage(Path(sys.argv[1]))).process_next_job()
except WorkerOwnershipError:
    raise SystemExit(0)
raise SystemExit(1)
"""
        try:
            result = subprocess.run(  # noqa: S603 - 仅执行当前测试解释器与固定脚本
                [sys.executable, "-c", script, str(self.database_path)],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(0, result.returncode, result.stderr)
        finally:
            background.stop()

    def test_stop_keeps_ownership_until_an_inflight_request_returns(self) -> None:
        request_started = threading.Event()
        allow_result = threading.Event()

        class BlockingClient(FakeClient):
            def translate(self, context_pack: dict[str, object]) -> ModelResult:
                request_started.set()
                allow_result.wait(timeout=2)
                return super().translate(context_pack)

        self.storage.create_job(self.section_id)
        owner = JobWorker(self.storage, lambda: BlockingClient(), poll_seconds=60)
        owner.start()
        owner.notify()
        self.assertTrue(request_started.wait(timeout=2))
        stop_thread = threading.Thread(target=owner.stop)
        stop_thread.start()
        time.sleep(0.01)
        try:
            with self.assertRaisesRegex(WorkerOwnershipError, "已有 worker"):
                JobWorker(self.storage, lambda: FakeClient()).process_next_job()
        finally:
            allow_result.set()
            stop_thread.join(timeout=2)

        self.assertFalse(stop_thread.is_alive())

    def test_direct_stop_keeps_ownership_until_process_job_returns(self) -> None:
        stop_reached = threading.Event()
        allow_result = threading.Event()
        worker: JobWorker

        class BlockingDirectClient(FakeClient):
            def translate(self, context_pack: dict[str, object]) -> ModelResult:
                result = super().translate(context_pack)
                worker.stop()
                stop_reached.set()
                allow_result.wait(timeout=2)
                return result

        job_id = self.storage.create_job(self.section_id)
        worker = JobWorker(self.storage, lambda: BlockingDirectClient())
        process_thread = threading.Thread(target=worker.process_job, args=(job_id,))
        process_thread.start()
        self.assertTrue(stop_reached.wait(timeout=2))
        try:
            with self.assertRaisesRegex(WorkerOwnershipError, "已有 worker"):
                JobWorker(self.storage, lambda: FakeClient()).process_next_job()
        finally:
            allow_result.set()
            process_thread.join(timeout=2)

        self.assertFalse(process_thread.is_alive())

    def test_worker_translates_a_whole_book_in_order_and_retranslates_sample(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "whole-book.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_book_analysis(
            book_id,
            {
                "summary": "整书分析。",
                "translation_principles": ["保持术语一致"],
                "risks": [],
                "section_cards": [],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        recommendation = Library(self.storage, Path(self.temporary.name)).recommend_sample(book_id)
        sample_id = recommendation["section_id"]
        sample_job_id = self.storage.create_job(sample_id)
        JobWorker(self.storage, lambda: FakeClient()).process_job(sample_job_id)
        sample_block = next(
            block for block in self.storage.get_section_blocks(sample_id) if block["translatable"]
        )
        self.assertEqual(1, len(self.storage.get_block_revisions(sample_block["id"])))

        client = CapturingClient()
        book_job_id = self.storage.create_book_translation_job(book_id)
        JobWorker(self.storage, lambda: client).process_job(book_job_id)

        job = self.storage.get_job(book_job_id)
        sections = [
            section
            for section in self.storage.list_sections(book_id)
            if section["translatable_count"]
        ]
        self.assertEqual("completed", job["status"])
        self.assertEqual(100, job["progress"])
        self.assertEqual(
            [section["id"] for section in sections],
            job["state"]["completed_section_ids"],
        )
        self.assertTrue(all(section["translation_status"] == "translated" for section in sections))
        self.assertEqual(2, len(self.storage.get_block_revisions(sample_block["id"])))
        self.assertEqual(len(client.contexts), len(self.storage.list_model_calls(book_job_id)))

    def test_book_cooldown_continues_across_section_boundaries(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "book-cooldown.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_book_analysis(
            book_id,
            {
                "summary": "整书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        sample_id = Library(self.storage, Path(self.temporary.name)).recommend_sample(book_id)[
            "section_id"
        ]
        JobWorker(self.storage, lambda: FakeClient()).process_job(
            self.storage.create_job(sample_id)
        )
        waits: list[float] = []
        client = CapturingClient()
        job_id = self.storage.create_book_translation_job(book_id)

        JobWorker(
            self.storage,
            lambda: client,
            chunk_cooldown_seconds=7,
            cooldown_waiter=lambda seconds: waits.append(seconds),
        ).process_job(job_id)

        self.assertEqual(5, client.calls)
        self.assertEqual([7, 7, 7, 7], waits)
        self.assertEqual("completed", self.storage.get_job(job_id)["status"])

    def test_book_worker_stop_during_chunk_cooldown_keeps_running_checkpoint(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "cooldown-stop-book.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_book_analysis(
            book_id,
            {
                "summary": "整书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        library = Library(self.storage, Path(self.temporary.name))
        sample_id = library.recommend_sample(book_id)["section_id"]
        JobWorker(self.storage, lambda: FakeClient(), chunk_cooldown_seconds=0).process_job(
            self.storage.create_job(sample_id)
        )
        job_id = self.storage.create_book_translation_job(book_id)

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 1):
            JobWorker(
                self.storage,
                lambda: CapturingClient(),
                chunk_cooldown_seconds=7,
                cooldown_waiter=lambda _seconds: True,
            ).process_job(job_id)

        job = self.storage.get_job(job_id)
        self.assertEqual("running", job["status"])
        self.assertIsNone(job["error"])
        self.assertEqual(0, job["state"]["next_index"])
        with sqlite3.connect(self.database_path) as connection:
            checkpoint_count = connection.execute(
                "SELECT COUNT(*) FROM translation_chunk_checkpoints WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
        self.assertEqual(1, checkpoint_count)

    def test_stop_after_first_result_checkpoints_without_a_second_request(self) -> None:
        client = StopAfterSuccessfulResultClient()
        worker = JobWorker(self.storage, lambda: client, chunk_cooldown_seconds=0)
        client.worker = worker
        job_id = self.storage.create_job(self.section_id)

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            worker.process_job(job_id)

        self.assertEqual(1, client.calls)
        self.assertEqual("running", self.storage.get_job(job_id)["status"])
        with sqlite3.connect(self.database_path) as connection:
            checkpoints = connection.execute(
                """
                SELECT chunk_index FROM translation_chunk_checkpoints
                WHERE job_id = ? ORDER BY chunk_index
                """,
                (job_id,),
            ).fetchall()
        self.assertEqual([(0,)], checkpoints)

    def test_stop_after_invalid_result_does_not_send_a_repair_request(self) -> None:
        client = StopAfterInvalidResultClient()
        worker = JobWorker(self.storage, lambda: client, chunk_cooldown_seconds=0)
        client.worker = worker
        job_id = self.storage.create_job(self.section_id)

        worker.process_job(job_id)

        self.assertEqual(1, client.calls)
        self.assertEqual("running", self.storage.get_job(job_id)["status"])
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual(1, len(calls))
        self.assertIn("初译校验失败", calls[0]["error"])

    def test_stop_before_analysis_keeps_the_job_running_without_a_request(self) -> None:
        job_id = self.storage.create_book_analysis_job(self.book_id)
        worker: JobWorker

        def client_factory() -> StopBeforeAnalysisClient:
            worker.stop()
            return StopBeforeAnalysisClient()

        worker = JobWorker(self.storage, client_factory)

        worker.process_job(job_id)

        self.assertEqual("running", self.storage.get_job(job_id)["status"])
        self.assertEqual([], self.storage.list_model_calls(job_id))

    def test_failed_whole_book_job_resumes_from_the_failed_section(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "resume-book.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_book_analysis(
            book_id,
            {
                "summary": "整书分析。",
                "translation_principles": [],
                "risks": [],
                "section_cards": [],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        library = Library(self.storage, Path(self.temporary.name))
        sample_id = library.recommend_sample(book_id)["section_id"]
        JobWorker(self.storage, lambda: FakeClient()).process_job(
            self.storage.create_job(sample_id)
        )
        job_id = self.storage.create_book_translation_job(book_id)

        JobWorker(self.storage, lambda: CapturingClient(fail_on_call=2)).process_job(job_id)

        failed = self.storage.get_job(job_id)
        self.assertEqual("failed", failed["status"])
        self.assertEqual(1, failed["state"]["next_index"])
        first_section_id = failed["state"]["completed_section_ids"][0]
        first_block = next(
            block
            for block in self.storage.get_section_blocks(first_section_id)
            if block["translatable"]
        )
        first_revision_count = len(self.storage.get_block_revisions(first_block["id"]))

        self.storage.resume_job(job_id)
        JobWorker(self.storage, lambda: FakeClient()).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(
            first_revision_count,
            len(self.storage.get_block_revisions(first_block["id"])),
        )

    def test_plans_balanced_continuous_chunks_at_numbered_headings(self) -> None:
        blocks = [
            {
                "source_block_id": f"stable-{index}",
                "kind": "paragraph",
                "source_text": ("4.3 RESOURCE CREATION" if index == 182 else f"Paragraph {index}"),
            }
            for index in range(408)
        ]
        context = {
            "translation_contract": "契约",
            "term_decisions": [],
            "blocks": blocks,
        }

        chunks = plan_translation_chunks(
            context,
            max_output_tokens=None,
            context_window_tokens=272_000,
        )

        self.assertEqual([82, 100, 75, 76, 75], [len(chunk) for chunk in chunks])
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))
        self.assertEqual("stable-181", chunks[1][-1]["source_block_id"])
        self.assertEqual("stable-182", chunks[2][0]["source_block_id"])

    def test_api_planner_caps_estimated_output_work_per_call(self) -> None:
        context = {
            "translation_contract": "契约",
            "term_decisions": [],
            "blocks": [
                {
                    "source_block_id": f"stable-{index}",
                    "kind": "paragraph",
                    "source_text": " ".join(["word"] * 100),
                }
                for index in range(360)
            ],
        }

        api_chunks = plan_translation_chunks(
            context,
            max_output_tokens=128_000,
            context_window_tokens=272_000,
        )
        codex_chunks = plan_translation_chunks(
            context,
            max_output_tokens=None,
            context_window_tokens=272_000,
        )

        self.assertEqual([90, 90, 90, 90], [len(chunk) for chunk in api_chunks])
        for index, chunk in enumerate(api_chunks):
            chunk_context, _aliases = build_chunk_context(
                context,
                chunk,
                chunk_index=index,
                chunk_count=len(api_chunks),
                previous_chunk_summary=("摘" * 1_200 if index else ""),
            )
            self.assertLessEqual(
                estimate_translation_tokens(chunk_context)["output_tokens"],
                24_000,
            )

        self.assertEqual([90, 90, 90, 90], [len(chunk) for chunk in codex_chunks])

    def test_many_short_index_entries_are_split_before_upstream_timeout(self) -> None:
        context = {
            "translation_contract": "契约",
            "term_decisions": [],
            "blocks": [
                {
                    "source_block_id": f"index-{index}",
                    "kind": "paragraph",
                    "source_text": f"Index entry {index}, 1, 2, 3",
                }
                for index in range(119)
            ],
        }

        chunks = plan_translation_chunks(
            context,
            max_output_tokens=128_000,
            context_window_tokens=272_000,
        )

        self.assertEqual([60, 59], [len(chunk) for chunk in chunks])

    def test_chunk_context_uses_short_aliases_and_restores_evidence_ids(self) -> None:
        context = {
            "translation_contract": "契约",
            "term_decisions": [
                {
                    "source_term": "rendering pipeline",
                    "target_term": "渲染管线",
                    "first_source_block_id": "stable-2",
                    "marker_policy": "mark_first_occurrence",
                    "required_first_rendering": "渲染管线（rendering pipeline）",
                }
            ],
            "blocks": [
                {
                    "source_block_id": "stable-1",
                    "kind": "paragraph",
                    "source_text": "First.",
                },
                {
                    "source_block_id": "stable-2",
                    "kind": "paragraph",
                    "source_text": "A rendering pipeline.",
                },
            ],
        }

        wire, aliases = build_chunk_context(
            context,
            context["blocks"],
            chunk_index=0,
            chunk_count=1,
            previous_chunk_summary="",
        )
        self.assertEqual(["b0001", "b0002"], [block["source_block_id"] for block in wire["blocks"]])
        self.assertEqual("b0002", wire["term_decisions"][0]["first_source_block_id"])
        payload = {
            "translations": [
                {"source_block_id": "b0001", "translated_text": "第一段。"},
                {
                    "source_block_id": "b0002",
                    "translated_text": "渲染管线（rendering pipeline）。",
                },
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [
                {
                    "source_term": "resource",
                    "target_term": "资源",
                    "evidence_block_id": "b0002",
                    "note": "候选",
                }
            ],
        }
        validate_translation_result(wire, payload)

        restored = restore_chunk_payload(payload, aliases)

        self.assertEqual(
            ["stable-1", "stable-2"],
            [item["source_block_id"] for item in restored["translations"]],
        )
        self.assertEqual(
            "stable-2",
            restored["glossary_candidates"][0]["evidence_block_id"],
        )

    def test_worker_chunks_a_section_and_atomically_commits_all_results(self) -> None:
        client = CapturingClient()
        job_id = self.storage.create_job(self.section_id)

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertGreater(client.calls, 1)
        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(client.calls, len(self.storage.list_model_calls(job_id)))
        self.assertTrue(
            all(
                str(block["source_block_id"]).startswith("b")
                and len(str(block["source_block_id"])) == 5
                for context in client.contexts
                for block in context["blocks"]
            )
        )
        translated = [
            block
            for block in self.storage.get_section_blocks(self.section_id)
            if block["translatable"]
        ]
        self.assertTrue(all(block["translated_text"] for block in translated))
        self.assertEqual(
            f"累计摘要 {client.calls}",
            self.storage.get_section(self.section_id)["analysis"]["chapter_summary"],
        )

    def test_second_chunk_failure_keeps_the_entire_section_untranslated(self) -> None:
        client = CapturingClient(fail_on_call=2)
        job_id = self.storage.create_job(self.section_id)

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual(2, client.calls)
        self.assertEqual("failed", self.storage.get_job(job_id)["status"])
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual(2, len(calls))
        self.assertIsNone(calls[0]["error"])
        self.assertIn("第 2/", calls[1]["error"])
        self.assertIn("模型返回的块序列不匹配", self.storage.get_job(job_id)["error"])
        self.assertNotIn("没有可定向修订", self.storage.get_job(job_id)["error"])
        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(self.section_id)
            )
        )
        self.assertIsNone(self.storage.get_section(self.section_id)["analysis"])
        with sqlite3.connect(self.database_path) as connection:
            checkpoints = connection.execute(
                """
                SELECT chunk_index, chunk_count
                FROM translation_chunk_checkpoints
                WHERE job_id = ? ORDER BY chunk_index
                """,
                (job_id,),
            ).fetchall()
        self.assertEqual([(0, 3)], checkpoints)

    def test_failed_chunk_resume_reuses_prefix_and_continuity_summary(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        first_client = CapturingClient(fail_on_call=2)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: first_client,
                chunk_cooldown_seconds=0,
            ).process_job(job_id)

        self.storage.resume_job(job_id)
        resumed_client = CapturingClient()
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: resumed_client,
                chunk_cooldown_seconds=0,
            ).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(2, resumed_client.calls)
        self.assertEqual(
            "累计摘要 1",
            resumed_client.contexts[0]["section_progress"]["previous_chunk_summary"],
        )
        with sqlite3.connect(self.database_path) as connection:
            checkpoint_count = connection.execute(
                "SELECT COUNT(*) FROM translation_chunk_checkpoints WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
        self.assertEqual(0, checkpoint_count)
        self.assertNotIn("payload", self.storage.get_job(job_id))

    def test_model_change_invalidates_the_saved_chunk_prefix(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: CapturingClient(fail_on_call=2),
                chunk_cooldown_seconds=0,
            ).process_job(job_id)
        self.storage.resume_job(job_id)
        changed_client = CapturingClient()
        changed_client.model = "changed-model"

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: changed_client,
                chunk_cooldown_seconds=0,
            ).process_job(job_id)

        self.assertEqual(3, changed_client.calls)
        self.assertEqual("completed", self.storage.get_job(job_id)["status"])

    def test_semantically_invalid_checkpoint_payload_discards_its_suffix(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: CapturingClient(fail_on_call=2),
                chunk_cooldown_seconds=0,
            ).process_job(job_id)
        invalid_payload_json = json.dumps(
            {"translations": [], "chapter_summary": "损坏"},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        with sqlite3.connect(self.database_path) as connection:
            connection.execute(
                """
                UPDATE translation_chunk_checkpoints
                SET payload_json = ?, payload_sha256 = ?
                WHERE job_id = ? AND chunk_index = 0
                """,
                (
                    invalid_payload_json,
                    hashlib.sha256(invalid_payload_json.encode("utf-8")).hexdigest(),
                    job_id,
                ),
            )
        self.storage.resume_job(job_id)
        resumed_client = CapturingClient()

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: resumed_client,
                chunk_cooldown_seconds=0,
            ).process_job(job_id)

        self.assertEqual(3, resumed_client.calls)
        self.assertEqual("completed", self.storage.get_job(job_id)["status"])

    def test_chunk_fingerprint_covers_context_terms_plan_and_execution_identity(self) -> None:
        client = FakeClient()
        base = {
            "translation_contract": "契约",
            "translation_plan": {"principles": ["忠实"]},
            "term_decisions": [],
            "blocks": [{"source_block_id": "b0001", "source_text": "Source."}],
        }
        baseline = _translation_chunk_fingerprint(client, base)
        variants = [
            {**base, "translation_contract": "新契约"},
            {**base, "translation_plan": {"principles": ["简洁"]}},
            {**base, "term_decisions": [{"source_term": "API", "target_term": "接口"}]},
        ]
        changed_model = FakeClient()
        changed_model.model = "changed-model"

        self.assertTrue(
            all(_translation_chunk_fingerprint(client, variant) != baseline for variant in variants)
        )
        self.assertNotEqual(
            baseline,
            _translation_chunk_fingerprint(changed_model, base),
        )

    def test_chunk_cooldown_waits_between_real_requests_only(self) -> None:
        waits: list[float] = []
        job_id = self.storage.create_job(self.section_id)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: CapturingClient(),
                chunk_cooldown_seconds=7,
                cooldown_waiter=lambda seconds: waits.append(seconds),
            ).process_job(job_id)
        self.assertEqual([7, 7], waits)

        two_chunk_waits: list[float] = []
        two_chunk_job = self.storage.create_job(self.section_id)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 5):
            JobWorker(
                self.storage,
                lambda: CapturingClient(),
                chunk_cooldown_seconds=7,
                cooldown_waiter=lambda seconds: two_chunk_waits.append(seconds),
            ).process_job(two_chunk_job)
        self.assertEqual([7], two_chunk_waits)

    def test_chunk_cooldown_waits_before_a_semantic_repair(self) -> None:
        waits: list[float] = []
        client = RepairingEmptyTranslationClient(empty_count=3)
        job_id = self.storage.create_job(self.section_id)

        JobWorker(
            self.storage,
            lambda: client,
            chunk_cooldown_seconds=7,
            cooldown_waiter=lambda seconds: waits.append(seconds),
        ).process_job(job_id)

        self.assertEqual(2, client.calls)
        self.assertEqual([7], waits)
        self.assertEqual("completed", self.storage.get_job(job_id)["status"])

    def test_stop_during_repair_cooldown_audits_initial_result(self) -> None:
        client = RepairingEmptyTranslationClient(empty_count=3)
        job_id = self.storage.create_job(self.section_id)

        JobWorker(
            self.storage,
            lambda: client,
            chunk_cooldown_seconds=7,
            cooldown_waiter=lambda _seconds: True,
        ).process_job(job_id)

        self.assertEqual(1, client.calls)
        self.assertEqual("running", self.storage.get_job(job_id)["status"])
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual(1, len(calls))
        self.assertIn("初译校验失败", calls[0]["error"])

    def test_cached_chunk_does_not_count_towards_cooldown(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: CapturingClient(fail_on_call=2),
                chunk_cooldown_seconds=0,
            ).process_job(job_id)
        self.storage.resume_job(job_id)
        waits: list[float] = []
        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3):
            JobWorker(
                self.storage,
                lambda: CapturingClient(),
                chunk_cooldown_seconds=7,
                cooldown_waiter=lambda seconds: waits.append(seconds),
            ).process_job(job_id)
        self.assertEqual([7], waits)

    def test_final_commit_failure_keeps_checkpoints_for_resume(self) -> None:
        job_id = self.storage.create_job(self.section_id)
        with (
            patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 3),
            patch.object(
                self.storage,
                "complete_translation_job",
                side_effect=RuntimeError("commit failed"),
            ),
        ):
            JobWorker(
                self.storage,
                lambda: CapturingClient(),
                chunk_cooldown_seconds=0,
            ).process_job(job_id)

        self.assertEqual("failed", self.storage.get_job(job_id)["status"])
        with sqlite3.connect(self.database_path) as connection:
            checkpoint_count = connection.execute(
                "SELECT COUNT(*) FROM translation_chunk_checkpoints WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
        self.assertEqual(3, checkpoint_count)

    def test_worker_repairs_term_validation_failure_with_model_feedback(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "term-repair.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_term(book_id, "Chapter", "章")
        section = next(
            item
            for item in self.storage.list_sections(book_id)
            if item["title"].startswith("Chapter 2")
        )
        client = RepairingTermLeakClient()
        job_id = self.storage.create_job(section["id"])

        JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(2, client.calls)
        repair_context = client.contexts[1]
        self.assertIn("translation_repair", repair_context)
        self.assertTrue(
            all("previous_translated_text" in block for block in repair_context["blocks"])
        )
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual(2, len(calls))
        self.assertIn("术语英文标注", calls[0]["error"])
        self.assertIsNone(calls[1]["error"])

    def test_worker_repairs_a_term_violation_only_visible_after_chunks_merge(
        self,
    ) -> None:
        blocks = [
            block
            for block in self.storage.get_section_blocks(self.section_id)
            if block["translatable"]
        ]
        first_block_id = blocks[0]["id"]
        later_block_id = blocks[1]["id"]
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE source_blocks SET source_text = ? WHERE id = ?",
                (
                    "First maximum segment lifetime (MSL) definition.",
                    first_block_id,
                ),
            )
            connection.execute(
                "UPDATE source_blocks SET source_text = ? WHERE id = ?",
                ("Later maximum segment lifetime (MSL) use.", later_block_id),
            )
        self.storage.add_term(
            self.book_id,
            "maximum segment lifetime",
            "最大报文段生存期",
            "缩写为 MSL。",
        )
        client = CrossChunkTermRepairClient()
        job_id = self.storage.create_job(self.section_id)

        with patch("yushu.translation.MAX_STRUCTURED_BLOCKS_PER_CALL", 1):
            JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        repair_contexts = [
            context for context in client.contexts if "translation_repair" in context
        ]
        self.assertEqual(1, len(repair_contexts))
        repaired_ids = {block["source_block_id"] for block in repair_contexts[0]["blocks"]}
        self.assertEqual({first_block_id, later_block_id}, repaired_ids)
        translated = {
            block["id"]: block["translated_text"]
            for block in self.storage.get_section_blocks(self.section_id)
        }
        self.assertEqual(
            "最大报文段生存期（maximum segment lifetime）首先定义。",
            translated[first_block_id],
        )
        self.assertEqual("最大报文段生存期再次出现。", translated[later_block_id])
        self.assertEqual(len(blocks) + 1, len(self.storage.list_model_calls(job_id)))

    def test_worker_repairs_an_empty_translation_with_model_feedback(self) -> None:
        client = RepairingEmptyTranslationClient(empty_count=3)
        job_id = self.storage.create_job(self.section_id)

        JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(2, client.calls)
        repair = client.contexts[1]
        self.assertEqual("empty_translation", repair["translation_repair"]["error_code"])
        self.assertEqual(3, len(repair["blocks"]))
        self.assertTrue(all(block["previous_translated_text"] == "" for block in repair["blocks"]))
        self.assertTrue(
            all(
                block["translated_text"]
                for block in self.storage.get_section_blocks(self.section_id)
                if block["translatable"]
            )
        )

    def test_worker_rejects_and_audits_duplicate_ids_in_a_repair(self) -> None:
        client = RepairingEmptyTranslationClient(duplicate_repair=True)
        job_id = self.storage.create_job(self.section_id)

        JobWorker(self.storage, lambda: client).process_job(job_id)

        job = self.storage.get_job(job_id)
        self.assertEqual("failed", job["status"])
        self.assertIn("重复返回", job["error"])
        self.assertEqual(2, client.calls)
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual(2, len(calls))
        self.assertIn("重复返回", calls[-1]["error"])
        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(self.section_id)
            )
        )

    def test_worker_repairs_table_shape_with_model_feedback(self) -> None:
        client = RepairingBlockContractClient("table")
        job_id = self.storage.create_job(self.section_id)

        JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(2, client.calls)
        calls = self.storage.list_model_calls(job_id)
        self.assertIn("表格行列形状", calls[0]["error"])
        self.assertIsNone(calls[1]["error"])

    def test_worker_repairs_inline_tokens_with_model_feedback(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_css_monospace_code_epub(),
            "inline-token-repair.epub",
        )
        self.storage.confirm_structure(imported["book"]["id"])
        section_id = imported["sections"][0]["id"]
        client = RepairingBlockContractClient("token")
        job_id = self.storage.create_job(section_id)

        JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("completed", self.storage.get_job(job_id)["status"])
        self.assertEqual(2, client.calls)
        calls = self.storage.list_model_calls(job_id)
        self.assertIn("token 必须原样保留", calls[0]["error"])
        self.assertIsNone(calls[1]["error"])

    def test_worker_stops_after_bounded_semantic_repairs(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_multi_spine_chapter_epub(),
            "bounded-term-repair.epub",
        )
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.add_term(book_id, "Chapter", "章")
        section = next(
            item
            for item in self.storage.list_sections(book_id)
            if item["title"].startswith("Chapter 2")
        )
        client = RepairingTermLeakClient(repair_succeeds=False)
        job_id = self.storage.create_job(section["id"])

        JobWorker(self.storage, lambda: client).process_job(job_id)

        job = self.storage.get_job(job_id)
        self.assertEqual("failed", job["status"])
        self.assertIn("语义修订 2 次后仍未通过", job["error"])
        self.assertEqual(3, client.calls)
        self.assertEqual(
            [1, 2],
            [context["translation_repair"]["attempt"] for context in client.contexts[1:]],
        )
        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(section["id"])
            )
        )

    def test_term_validation_reports_all_affected_blocks_together(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "paragraph",
                    "source_text": "Alpha concept.",
                },
                {
                    "source_block_id": "block-2",
                    "kind": "paragraph",
                    "source_text": "Beta concept.",
                },
            ],
            "term_decisions": [
                {
                    "source_term": "Alpha",
                    "target_term": "阿尔法",
                    "marker_policy": "chinese_only",
                },
                {
                    "source_term": "Beta",
                    "target_term": "贝塔",
                    "marker_policy": "chinese_only",
                },
            ],
        }
        payload = {
            "translations": [
                {"source_block_id": "block-1", "translated_text": "Alpha 概念。"},
                {"source_block_id": "block-2", "translated_text": "Beta 概念。"},
            ],
            "chapter_summary": "摘要",
        }

        with self.assertRaises(TranslationValidationError) as raised:
            validate_translation_result(context, payload)

        self.assertEqual("term_marker_policy", raised.exception.code)
        self.assertEqual(
            ("block-1", "block-2"),
            raised.exception.block_ids,
        )
        self.assertIn("Alpha", str(raised.exception))
        self.assertIn("Beta", str(raised.exception))

    def test_required_first_rendering_error_is_repairable(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "paragraph",
                    "source_text": "Alpha concept.",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Alpha",
                    "target_term": "阿尔法",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "required_first_rendering": "阿尔法（Alpha）",
                }
            ],
        }
        payload = {
            "translations": [{"source_block_id": "block-1", "translated_text": "阿尔法概念。"}],
            "chapter_summary": "摘要",
        }

        with self.assertRaises(TranslationValidationError) as raised:
            validate_translation_result(context, payload)

        self.assertEqual("term_marker_policy", raised.exception.code)
        self.assertEqual(("block-1",), raised.exception.block_ids)

    def test_merge_uses_last_cumulative_summary_and_deduplicates_metadata(self) -> None:
        candidate = {
            "source_term": "resource",
            "target_term": "资源",
            "evidence_block_id": "stable-1",
            "note": "候选",
        }
        merged = merge_chunk_payloads(
            [
                {
                    "translations": [{"source_block_id": "stable-1", "translated_text": "一"}],
                    "chapter_summary": "前半章",
                    "glossary_candidates": [candidate],
                    "open_questions": ["问题"],
                },
                {
                    "translations": [{"source_block_id": "stable-2", "translated_text": "二"}],
                    "chapter_summary": "全章",
                    "glossary_candidates": [candidate],
                    "open_questions": ["问题"],
                },
            ]
        )

        self.assertEqual("全章", merged["chapter_summary"])
        self.assertEqual([candidate], merged["glossary_candidates"])
        self.assertEqual(["问题"], merged["open_questions"])

    def test_capacity_guard_rejects_output_larger_than_safe_budget(self) -> None:
        context = build_context_pack(self.storage, self.section_id)

        with self.assertRaisesRegex(TranslationCapacityError, "需要按小节或连续段落分块"):
            ensure_translation_capacity(
                context,
                max_output_tokens=100,
                context_window_tokens=65_536,
            )

    def test_capacity_guard_allows_codex_chapter_within_272k_context(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": f"block-{index}",
                    "kind": "paragraph",
                    "source_text": " ".join(["word"] * 67),
                }
                for index in range(187)
            ]
        }

        estimate = ensure_translation_capacity(
            context,
            max_output_tokens=None,
            context_window_tokens=272_000,
        )

        self.assertGreater(estimate["output_tokens"], 26_214)

    def test_capacity_guard_rejects_codex_chapter_over_272k_context(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "oversized-block",
                    "kind": "paragraph",
                    "source_text": " ".join(["word"] * 100_000),
                }
            ]
        }

        with self.assertRaisesRegex(TranslationCapacityError, "272000 tokens 上下文"):
            ensure_translation_capacity(
                context,
                max_output_tokens=None,
                context_window_tokens=272_000,
            )

    def test_capacity_failure_does_not_call_or_record_model(self) -> None:
        client = FakeClient()
        client.max_output_tokens = 100
        job_id = self.storage.create_job(self.section_id)

        JobWorker(self.storage, lambda: client).process_job(job_id)

        self.assertEqual("failed", self.storage.get_job(job_id)["status"])
        self.assertEqual(0, client.calls)
        self.assertEqual([], self.storage.list_model_calls(job_id))

    def test_rejects_table_translation_that_changes_shape(self) -> None:
        context = build_context_pack(self.storage, self.section_id)
        payload = FakeClient().translate(context).payload
        table = next(item for item in payload["translations"] if "\t" in item["translated_text"])
        table["translated_text"] = "合并后的单元格"

        with self.assertRaisesRegex(TranslationValidationError, "表格行列形状发生变化") as raised:
            validate_translation_result(context, payload)

        self.assertEqual("table_shape", raised.exception.code)
        self.assertEqual((table["source_block_id"],), raised.exception.block_ids)

    def test_inline_code_is_hidden_from_model_and_restored_before_storage(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_css_monospace_code_epub(),
            "css-monospace-code.epub",
        )
        self.storage.confirm_structure(imported["book"]["id"])
        section_id = imported["sections"][0]["id"]
        context = build_context_pack(self.storage, section_id)
        block = next(
            item
            for item in context["blocks"]
            if item["source_text"].startswith("Returns a raw pointer.")
        )
        code_texts = [
            "// SetGraphicsRootSignature expects ID3D12RootSignature* argument.",
            "mCommandList->SetGraphicsRootSignature(mRootSignature.Get());",
        ]
        code_tokens = [token for token in block["required_tokens"] if token.startswith("[[code:")]

        self.assertEqual(2, len(code_tokens))
        self.assertTrue(all(code not in block["source_text"] for code in code_texts))
        wire, _aliases = build_chunk_context(
            context,
            [block],
            chunk_index=0,
            chunk_count=1,
            previous_chunk_summary="",
        )
        wire_block = wire["blocks"][0]
        self.assertNotIn("_code_replacements", wire_block)
        self.assertTrue(all(code not in str(wire_block) for code in code_texts))

        target = "返回原始指针。例如：" + "；".join(code_tokens)
        payload = {
            "translations": [
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": target,
                }
            ],
            "chapter_summary": "摘要",
        }
        restored = validate_translation_result(
            {**context, "blocks": [block]},
            payload,
        )
        self.assertTrue(all(code in restored[0]["translated_text"] for code in code_texts))
        self.assertNotIn("[[code:", restored[0]["translated_text"])

        full_payload = {
            "translations": [
                {
                    "source_block_id": item["source_block_id"],
                    "translated_text": (
                        "返回原始指针。例如：" + "；".join(code_tokens)
                        if item["source_block_id"] == block["source_block_id"]
                        else item["source_text"]
                    ),
                }
                for item in context["blocks"]
            ],
            "chapter_summary": "代码保护摘要",
        }
        apply_translation_result(
            self.storage,
            section_id,
            context,
            full_payload,
            source="test",
            profile_version="test-v1",
        )
        stored = next(
            item
            for item in self.storage.get_section_blocks(section_id)
            if item["id"] == block["source_block_id"]
        )
        self.assertTrue(all(code in stored["translated_text"] for code in code_texts))
        self.assertNotIn("[[code:", stored["translated_text"])

    def test_rejects_missing_changed_or_unknown_code_tokens(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_css_monospace_code_epub(),
            "css-monospace-code.epub",
        )
        self.storage.confirm_structure(imported["book"]["id"])
        context = build_context_pack(self.storage, imported["sections"][0]["id"])
        block = next(
            item
            for item in context["blocks"]
            if item["source_text"].startswith("Returns a raw pointer.")
        )
        token = next(item for item in block["required_tokens"] if item.startswith("[[code:"))
        valid_target = block["source_text"]

        for label, replacement in (
            ("missing", ""),
            ("changed", token.replace("[[code:", "[[代码:")),
            ("duplicated", token + token),
            ("unknown", token + "[[code:unknown]]"),
        ):
            with self.subTest(label=label):
                payload = {
                    "translations": [
                        {
                            "source_block_id": block["source_block_id"],
                            "translated_text": valid_target.replace(token, replacement),
                        }
                    ],
                    "chapter_summary": "摘要",
                }
                with self.assertRaises(TranslationValidationError) as raised:
                    validate_translation_result(
                        {**context, "blocks": [block]},
                        payload,
                    )
                self.assertEqual("inline_token_policy", raised.exception.code)
                self.assertEqual(
                    (block["source_block_id"],),
                    raised.exception.block_ids,
                )

    def test_inline_code_and_footnote_tokens_coexist(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_css_monospace_code_epub(),
            "css-monospace-code.epub",
        )
        self.storage.confirm_structure(imported["book"]["id"])
        section_id = imported["sections"][0]["id"]
        context = build_context_pack(self.storage, section_id)
        block = next(
            item
            for item in context["blocks"]
            if item["source_text"].startswith("Use [[code:") and "carefully" in item["source_text"]
        )

        self.assertEqual(
            {"code", "fnref"},
            {token.removeprefix("[[").split(":", 1)[0] for token in block["required_tokens"]},
        )
        payload = {
            "translations": [
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": block["source_text"],
                }
            ],
            "chapter_summary": "摘要",
        }

        restored = validate_translation_result(
            {**context, "blocks": [block]},
            payload,
        )

        self.assertIn("DrawIndexedInstanced()", restored[0]["translated_text"])
        self.assertIn("[[fnref:", restored[0]["translated_text"])
        self.assertNotIn("[[code:", restored[0]["translated_text"])

    def test_inline_math_token_is_required_and_preserved_for_rendering(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "math-block",
                    "kind": "paragraph",
                    "source_text": "温度调整为 [[math:m1]]。",
                    "required_tokens": ["[[math:m1]]"],
                }
            ],
            "term_decisions": [],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "math-block",
                    "translated_text": "温度调整为 [[math:m1]]。",
                }
            ],
            "chapter_summary": "保留行内公式。",
        }

        translated = validate_translation_result(context, payload)

        self.assertEqual("温度调整为 [[math:m1]]。", translated[0]["translated_text"])
        for invalid in (
            "温度调整为 x_i / T。",
            "温度调整为 [[math:m1]][[math:m1]]。",
            "温度调整为 [[math:unknown]]。",
        ):
            with self.subTest(invalid=invalid):
                changed = deepcopy(payload)
                changed["translations"][0]["translated_text"] = invalid
                with self.assertRaises(TranslationValidationError) as raised:
                    validate_translation_result(context, changed)
                self.assertEqual("inline_token_policy", raised.exception.code)

    def test_context_exposes_inline_math_as_a_required_rendering_token(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_mathml_epub(),
            "mathml.epub",
        )
        context = build_context_pack(self.storage, imported["sections"][0]["id"])

        block = next(
            item for item in context["blocks"] if "temperature" in item["source_text"].casefold()
        )

        self.assertIn("[[math:m1]]", block["source_text"])
        self.assertIn("[[math:m1]]", block["required_tokens"])
        self.assertNotIn("_math_replacements", block)

    def test_context_tokenizes_table_math_without_changing_shape(self) -> None:
        imported = Library(self.storage, Path(self.temporary.name)).import_bytes(
            make_mathml_epub(),
            "mathml-table.epub",
        )
        context = build_context_pack(self.storage, imported["sections"][0]["id"])
        table = next(item for item in context["blocks"] if item["kind"] == "table")

        self.assertEqual([2, 2, 2, 2], table["table_shape"])
        self.assertEqual(
            "Exposure [[math:m1]], [[math:m2]], and [[math:m3]].",
            table["table_caption"],
        )
        self.assertEqual(
            {"[[math:m4]]", "[[math:m5]]", "[[math:m6]]"},
            set(table["required_tokens"]),
        )
        self.assertNotIn("[[math:m1]]", table["required_tokens"])

        payload = {
            "translations": [
                {
                    "source_block_id": table["source_block_id"],
                    "translated_text": (
                        "分组\t分数\n"
                        "人类 [[math:m4]]\t76.5\n"
                        "人类 [[math:m5]]\t84.4\n"
                        "人类 [[math:m6]]\t100.0"
                    ),
                }
            ],
            "chapter_summary": "表格公式保持原样。",
        }

        translated = validate_translation_result(
            {**context, "blocks": [table]},
            payload,
        )

        self.assertEqual(payload["translations"], translated)

    def test_term_validation_ignores_source_terms_inside_protected_code(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "stable-1",
                    "kind": "paragraph",
                    "source_text": "调用 [[code:c1]]。",
                    "required_tokens": ["[[code:c1]]"],
                    "_code_replacements": {"[[code:c1]]": "// configure rendering pipeline"},
                }
            ],
            "term_decisions": [
                {
                    "source_term": "rendering pipeline",
                    "target_term": "渲染管线",
                    "marker_policy": "chinese_only",
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "stable-1",
                    "translated_text": "调用 [[code:c1]]。",
                }
            ],
            "chapter_summary": "摘要",
        }

        translations = validate_translation_result(context, payload)

        self.assertEqual(
            "调用 // configure rendering pipeline。",
            translations[0]["translated_text"],
        )


if __name__ == "__main__":
    unittest.main()
