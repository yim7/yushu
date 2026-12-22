from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from yushu.domain import BlockKind
from yushu.epub import parse_epub
from yushu.library import Library
from yushu.pdf import parse_pdf
from yushu.storage import ConflictError, NotFoundError, Storage

from .epub_factory import (
    make_css_monospace_code_epub,
    make_epub,
    make_fragmented_toc_epub,
    make_inline_image_epub,
    make_mathml_epub,
    make_mixed_mathml_media_epub,
)
from .pdf_factory import make_pdf


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_directory = Path(self.temporary.name)
        self.storage = Storage(self.data_directory / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, self.data_directory)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    @staticmethod
    def annotation_segment(
        source_block_id: str,
        translation_revision_id: int,
        start_offset: int,
        end_offset: int,
        selected_text: str,
    ) -> dict[str, object]:
        return {
            "source_block_id": source_block_id,
            "translation_revision_id": translation_revision_id,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "selected_text": selected_text,
        }

    def test_import_is_idempotent_and_recommends_a_sample(self) -> None:
        first = self.library.import_bytes(make_epub(), "example.epub")
        second = self.library.import_bytes(make_epub(), "example.epub")

        self.assertEqual(first["book"]["id"], second["book"]["id"])
        self.assertEqual(1, len(self.storage.list_books()))
        self.assertEqual(1, len(first["sections"]))

        recommendation = self.library.recommend_sample(first["book"]["id"])
        self.assertEqual(first["sections"][0]["id"], recommendation["section_id"])
        confirmed = self.storage.confirm_structure(first["book"]["id"])
        self.assertTrue(confirmed["structure_confirmed"])

    def test_initialise_does_not_requeue_running_jobs_without_worker_ownership(self) -> None:
        imported = self.library.import_bytes(make_epub(), "running-job.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        job_id = self.storage.create_job(imported["sections"][0]["id"])
        self.storage.claim_job(job_id)

        Storage(self.data_directory / "yushu.sqlite3").initialise()

        self.assertEqual("running", self.storage.get_job(job_id)["status"])
        self.assertEqual(1, self.storage.recover_interrupted_jobs())
        self.assertEqual("queued", self.storage.get_job(job_id)["status"])

    def test_connection_context_closes_the_database_handle(self) -> None:
        with self.storage._connect() as connection:
            self.assertEqual(1, connection.execute("SELECT 1").fetchone()[0])

        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed database"):
            connection.execute("SELECT 1")

    def test_annotation_lifecycle_is_scoped_to_its_book_and_block(self) -> None:
        imported = self.library.import_bytes(make_epub(), "annotations.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        block_id = next(
            block["id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["translatable"]
        )
        self.storage.add_translation_batch(
            section_id,
            [{"source_block_id": block_id, "translated_text": "An Example reader passage."}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        translation_revision_id = next(
            block["translation_revision_id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["id"] == block_id
        )

        annotation = self.storage.add_annotation(
            book_id,
            segments=[self.annotation_segment(block_id, translation_revision_id, 3, 10, "Example")],
            note="这里是核心定义。",
        )

        self.assertEqual("Example", annotation["selected_text"])
        self.assertEqual("这里是核心定义。", annotation["note"])
        self.assertEqual(section_id, annotation["section_id"])
        self.assertEqual([annotation], self.storage.list_annotations(book_id))
        self.assertEqual(
            [annotation],
            self.storage.list_section_annotations(section_id),
        )

        self.storage.add_translation_batch(
            section_id,
            [{"source_block_id": block_id, "translated_text": "An Example revised passage."}],
            source="test",
            profile_version="v2",
            require_complete=False,
        )
        self.assertFalse(
            self.storage.list_annotations(book_id)[0]["anchored_to_current_translation"]
        )
        with self.assertRaisesRegex(ConflictError, "译文已经更新"):
            self.storage.add_annotation(
                book_id,
                segments=[
                    self.annotation_segment(block_id, translation_revision_id, 3, 10, "Example")
                ],
                note="旧页面提交的标记",
            )
        current_revision_id = next(
            block["translation_revision_id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["id"] == block_id
        )
        current_annotation = self.storage.add_annotation(
            book_id,
            segments=[self.annotation_segment(block_id, current_revision_id, 3, 10, "Example")],
            note="新版译文上的标记",
        )
        self.storage.delete_annotation(current_annotation["id"])

        updated = self.storage.update_annotation(annotation["id"], "补充后的笔记。")
        self.assertEqual("补充后的笔记。", updated["note"])
        self.storage.delete_annotation(annotation["id"])
        self.assertEqual([], self.storage.list_annotations(book_id))
        with self.assertRaises(NotFoundError):
            self.storage.delete_annotation(annotation["id"])

    def test_annotation_rejects_invalid_ranges_and_allows_overlapping_ranges(self) -> None:
        imported = self.library.import_bytes(make_epub(), "annotation-ranges.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        block_id = next(
            block["id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["translatable"]
        )
        self.storage.add_translation_batch(
            section_id,
            [{"source_block_id": block_id, "translated_text": "A first overlap example."}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        translation_revision_id = next(
            block["translation_revision_id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["id"] == block_id
        )
        other = self.library.import_bytes(make_epub(toc_title="2 Another Chapter"), "other.epub")

        with self.assertRaisesRegex(ValueError, "选择范围"):
            self.storage.add_annotation(
                book_id,
                segments=[self.annotation_segment(block_id, translation_revision_id, 5, 5, "X")],
                note="",
            )
        with self.assertRaisesRegex(ValueError, "所选文字"):
            self.storage.add_annotation(
                book_id,
                segments=[self.annotation_segment(block_id, translation_revision_id, 0, 1, " ")],
                note="",
            )
        with self.assertRaises(NotFoundError):
            self.storage.add_annotation(
                other["book"]["id"],
                segments=[self.annotation_segment(block_id, translation_revision_id, 0, 1, "A")],
                note="",
            )

        with self.assertRaisesRegex(ValueError, "选择范围与当前译文"):
            self.storage.add_annotation(
                book_id,
                segments=[
                    self.annotation_segment(block_id, translation_revision_id, 0, 1, "first")
                ],
                note="",
            )

        first = self.storage.add_annotation(
            book_id,
            segments=[self.annotation_segment(block_id, translation_revision_id, 2, 7, "first")],
            note="",
        )
        overlapping = self.storage.add_annotation(
            book_id,
            segments=[
                self.annotation_segment(block_id, translation_revision_id, 6, 15, "t overlap")
            ],
            note="",
        )
        self.assertEqual([first, overlapping], self.storage.list_annotations(book_id))
        with self.assertRaisesRegex(ConflictError, "完全相同"):
            self.storage.add_annotation(
                book_id,
                segments=[
                    self.annotation_segment(block_id, translation_revision_id, 2, 7, "first")
                ],
                note="",
            )

    def test_multisegment_annotation_is_one_atomic_record_and_cascades_on_delete(
        self,
    ) -> None:
        imported = self.library.import_bytes(make_epub(), "multisegment-annotation.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        blocks = [
            block for block in self.storage.get_section_blocks(section_id) if block["translatable"]
        ][:2]
        first_text = "第一段包含核心定义。"
        second_text = "第二段补充必要条件。"
        self.storage.add_translation_batch(
            section_id,
            [
                {"source_block_id": blocks[0]["id"], "translated_text": first_text},
                {"source_block_id": blocks[1]["id"], "translated_text": second_text},
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        current = {block["id"]: block for block in self.storage.get_section_blocks(section_id)}
        segments = [
            self.annotation_segment(
                blocks[0]["id"],
                current[blocks[0]["id"]]["translation_revision_id"],
                0,
                len(first_text),
                first_text,
            ),
            self.annotation_segment(
                blocks[1]["id"],
                current[blocks[1]["id"]]["translation_revision_id"],
                0,
                len(second_text),
                second_text,
            ),
        ]

        annotation = self.storage.add_annotation(
            book_id,
            segments=segments,
            note="上下两段共同构成一个论证。",
        )

        self.assertEqual(f"{first_text}\n\n{second_text}", annotation["selected_text"])
        self.assertEqual(segments, annotation["segments"])
        self.assertTrue(annotation["anchored_to_current_translation"])
        self.assertEqual([annotation], self.storage.list_annotations(book_id))
        with self.storage._connect() as connection:
            segment_count = connection.execute(
                "SELECT COUNT(*) FROM annotation_segments WHERE annotation_id = ?",
                (annotation["id"],),
            ).fetchone()[0]
        self.assertEqual(2, segment_count)

        with self.assertRaises(sqlite3.IntegrityError):
            with self.storage._connect() as connection:
                connection.execute("DELETE FROM source_blocks WHERE id = ?", (blocks[1]["id"],))
        self.assertEqual(segments, self.storage.list_annotations(book_id)[0]["segments"])

        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": blocks[1]["id"],
                    "translated_text": "第二段已有新版译文。",
                }
            ],
            source="test",
            profile_version="v2",
            require_complete=False,
        )
        self.assertFalse(
            self.storage.list_annotations(book_id)[0]["anchored_to_current_translation"]
        )

        self.storage.delete_annotation(annotation["id"])
        self.assertEqual([], self.storage.list_annotations(book_id))
        with self.storage._connect() as connection:
            remaining_segments = connection.execute(
                "SELECT COUNT(*) FROM annotation_segments WHERE annotation_id = ?",
                (annotation["id"],),
            ).fetchone()[0]
        self.assertEqual(0, remaining_segments)

    def test_multisegment_annotation_rolls_back_when_second_segment_is_invalid(
        self,
    ) -> None:
        imported = self.library.import_bytes(make_epub(), "invalid-multisegment.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        blocks = [
            block for block in self.storage.get_section_blocks(section_id) if block["translatable"]
        ][:2]
        first_text = "第一段有效。"
        second_text = "第二段有效。"
        self.storage.add_translation_batch(
            section_id,
            [
                {"source_block_id": blocks[0]["id"], "translated_text": first_text},
                {"source_block_id": blocks[1]["id"], "translated_text": second_text},
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        current = {block["id"]: block for block in self.storage.get_section_blocks(section_id)}

        with self.assertRaisesRegex(ValueError, "选择范围与当前译文"):
            self.storage.add_annotation(
                book_id,
                segments=[
                    self.annotation_segment(
                        blocks[0]["id"],
                        current[blocks[0]["id"]]["translation_revision_id"],
                        0,
                        len(first_text),
                        first_text,
                    ),
                    self.annotation_segment(
                        blocks[1]["id"],
                        current[blocks[1]["id"]]["translation_revision_id"],
                        0,
                        len(second_text),
                        "第二段错误。",
                    ),
                ],
                note="不应部分保存",
            )

        self.assertEqual([], self.storage.list_annotations(book_id))
        with self.storage._connect() as connection:
            annotation_count = connection.execute("SELECT COUNT(*) FROM annotations").fetchone()[0]
            segment_count = connection.execute(
                "SELECT COUNT(*) FROM annotation_segments"
            ).fetchone()[0]
        self.assertEqual(0, annotation_count)
        self.assertEqual(0, segment_count)

    def test_initialise_migrates_v7_annotations_without_losing_identity_or_content(
        self,
    ) -> None:
        imported = self.library.import_bytes(make_epub(), "legacy-annotation.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        block_id = next(
            block["id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["translatable"]
        )
        target_text = "旧版标记仍应完整保留。"
        self.storage.add_translation_batch(
            section_id,
            [{"source_block_id": block_id, "translated_text": target_text}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        translation_revision_id = next(
            block["translation_revision_id"]
            for block in self.storage.get_section_blocks(section_id)
            if block["id"] == block_id
        )
        annotation_id = "a" * 32
        created_at = "2026-08-01T01:02:03+00:00"
        updated_at = "2026-08-02T04:05:06+00:00"
        selected_text = "旧版标记"
        with self.storage._connect() as connection:
            connection.execute("DROP TABLE annotation_segments")
            connection.execute("DROP TABLE annotations")
            connection.execute(
                """
                CREATE TABLE annotations (
                    id TEXT PRIMARY KEY,
                    source_block_id TEXT NOT NULL REFERENCES source_blocks(id)
                        ON DELETE CASCADE,
                    translation_revision_id INTEGER REFERENCES translation_revisions(id)
                        ON DELETE SET NULL,
                    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
                    end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
                    selected_text TEXT NOT NULL CHECK (length(selected_text) > 0),
                    note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (
                        source_block_id, translation_revision_id,
                        start_offset, end_offset
                    )
                )
                """
            )
            connection.execute(
                """
                INSERT INTO annotations (
                    id, source_block_id, translation_revision_id,
                    start_offset, end_offset, selected_text, note,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    annotation_id,
                    block_id,
                    translation_revision_id,
                    len(selected_text),
                    selected_text,
                    "旧笔记",
                    created_at,
                    updated_at,
                ),
            )
            connection.execute("PRAGMA user_version = 7")

        Storage(self.storage.database_path).initialise()

        migrated = self.storage.list_annotations(book_id)
        self.assertEqual(1, len(migrated))
        self.assertEqual(annotation_id, migrated[0]["id"])
        self.assertEqual(selected_text, migrated[0]["selected_text"])
        self.assertEqual("旧笔记", migrated[0]["note"])
        self.assertEqual(created_at, migrated[0]["created_at"])
        self.assertEqual(updated_at, migrated[0]["updated_at"])
        self.assertEqual(
            [
                self.annotation_segment(
                    block_id,
                    translation_revision_id,
                    0,
                    len(selected_text),
                    selected_text,
                )
            ],
            migrated[0]["segments"],
        )
        with self.storage._connect() as connection:
            user_version = connection.execute("PRAGMA user_version").fetchone()[0]
            legacy_table = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'legacy_annotations'
                """
            ).fetchone()
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(8, user_version)
        self.assertIsNone(legacy_table)
        self.assertEqual([], foreign_key_errors)

    def test_v7_annotation_schema_rename_rolls_back_if_migration_is_interrupted(
        self,
    ) -> None:
        with self.storage._connect() as connection:
            connection.execute("DROP TABLE annotation_segments")
            connection.execute("DROP TABLE annotations")
            connection.execute(
                """
                CREATE TABLE annotations (
                    id TEXT PRIMARY KEY,
                    source_block_id TEXT NOT NULL REFERENCES source_blocks(id)
                        ON DELETE CASCADE,
                    translation_revision_id INTEGER REFERENCES translation_revisions(id)
                        ON DELETE SET NULL,
                    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
                    end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
                    selected_text TEXT NOT NULL CHECK (length(selected_text) > 0),
                    note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (
                        source_block_id, translation_revision_id,
                        start_offset, end_offset
                    )
                )
                """
            )
            connection.execute("PRAGMA user_version = 7")

        with patch(
            "yushu.storage._create_annotation_tables",
            side_effect=RuntimeError("migration interrupted"),
        ):
            with self.assertRaisesRegex(RuntimeError, "migration interrupted"):
                Storage(self.storage.database_path).initialise()

        with self.storage._connect() as connection:
            annotation_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(annotations)").fetchall()
            }
            legacy_table = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'legacy_annotations'
                """
            ).fetchone()
        self.assertIn("source_block_id", annotation_columns)
        self.assertIsNone(legacy_table)

    def test_checkpoint_migration_has_valid_foreign_keys_and_truncates_bad_prefix(
        self,
    ) -> None:
        imported = self.library.import_bytes(make_epub(), "checkpoint-schema.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        section_id = imported["sections"][0]["id"]
        job_id = self.storage.create_job(section_id)
        self.storage.claim_job(job_id)
        payload = {
            "translations": [],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }
        for index in range(2):
            self.storage.save_translation_chunk_checkpoint(
                job_id=job_id,
                section_id=section_id,
                chunk_index=index,
                chunk_count=2,
                request_fingerprint=str(index) * 64,
                payload=payload,
                accepted_model="fake:model",
                input_tokens=1,
                output_tokens=1,
                duration_ms=1,
            )
        with self.storage._connect() as connection:
            connection.execute(
                """
                UPDATE translation_chunk_checkpoints
                SET payload_sha256 = ?
                WHERE job_id = ? AND section_id = ? AND chunk_index = 0
                """,
                ("f" * 64, job_id, section_id),
            )

        self.assertEqual(
            [],
            self.storage.load_translation_chunk_checkpoints(job_id, section_id),
        )
        with self.storage._connect() as connection:
            remaining = connection.execute(
                """
                SELECT COUNT(*) FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ?
                """,
                (job_id, section_id),
            ).fetchone()[0]
            user_version = connection.execute("PRAGMA user_version").fetchone()[0]
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(0, remaining)
        self.assertEqual(8, user_version)
        self.assertEqual([], foreign_key_errors)

    def test_checkpoint_loader_discards_a_prefix_hole(self) -> None:
        imported = self.library.import_bytes(make_epub(), "checkpoint-hole.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        section_id = imported["sections"][0]["id"]
        job_id = self.storage.create_job(section_id)
        self.storage.claim_job(job_id)
        payload = {"translations": [], "chapter_summary": "摘要"}
        for index in range(2):
            self.storage.save_translation_chunk_checkpoint(
                job_id=job_id,
                section_id=section_id,
                chunk_index=index,
                chunk_count=2,
                request_fingerprint=str(index) * 64,
                payload=payload,
                accepted_model="fake:model",
                input_tokens=1,
                output_tokens=1,
                duration_ms=1,
            )
        with self.storage._connect() as connection:
            connection.execute(
                """
                DELETE FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ? AND chunk_index = 0
                """,
                (job_id, section_id),
            )

        self.assertEqual(
            [],
            self.storage.load_translation_chunk_checkpoints(job_id, section_id),
        )
        with self.storage._connect() as connection:
            remaining = connection.execute(
                "SELECT COUNT(*) FROM translation_chunk_checkpoints WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
        self.assertEqual(0, remaining)

    def test_pdf_import_is_idempotent_and_preserves_source_locations(self) -> None:
        data = make_pdf()

        first = self.library.import_bytes(data, "example.pdf")
        second = self.library.import_bytes(data, "renamed.pdf")

        self.assertEqual(first["book"]["id"], second["book"]["id"])
        self.assertEqual("pdf", first["book"]["source_format"])
        source_path = self.data_directory / "books" / first["book"]["id"] / "source.pdf"
        self.assertEqual(data, source_path.read_bytes())
        blocks = self.storage.get_section_blocks(first["sections"][0]["id"])
        self.assertTrue(all(block["locator"]["kind"] == "pdf" for block in blocks))
        self.assertTrue(all(isinstance(block["locator"]["page_index"], int) for block in blocks))
        image = next(block for block in blocks if block["kind"] == "image")
        rendered, media_type = self.library.read_asset(image["asset_id"])
        self.assertEqual("image/png", media_type)
        self.assertTrue(rendered.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_initialise_migrates_empty_translatable_blocks_without_deleting_history(
        self,
    ) -> None:
        parsed = parse_pdf(make_pdf(), "example.pdf")
        section = parsed.sections[0]
        translatable = [block for block in section.blocks if block.translatable]
        original = translatable[0]
        inline_source = translatable[1]
        empty = replace(original, source_text="\t\n", translatable=True)
        inline_empty = replace(
            inline_source,
            source_text="",
            translatable=True,
            metadata={"inline_source_text": "仍有可翻译的行内原文"},
        )
        legacy = replace(
            parsed,
            sections=(
                replace(
                    section,
                    blocks=tuple(
                        empty
                        if block.id == original.id
                        else inline_empty
                        if block.id == inline_source.id
                        else block
                        for block in section.blocks
                    ),
                ),
                *parsed.sections[1:],
            ),
        )
        self.storage.import_book(legacy, self.data_directory / "source.pdf")
        self.storage.add_translation_batch(
            section.id,
            [{"source_block_id": empty.id, "translated_text": "旧解析器留下的译文"}],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        self.storage.initialise()

        migrated = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == empty.id
        )
        self.assertFalse(migrated["translatable"])
        self.assertIsNone(migrated["translated_text"])
        preserved = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == inline_empty.id
        )
        self.assertTrue(preserved["translatable"])
        self.assertEqual(
            ["旧解析器留下的译文"],
            [revision["target_text"] for revision in self.storage.get_block_revisions(empty.id)],
        )

    def test_repeat_pdf_import_reconciles_only_images_without_losing_user_work(
        self,
    ) -> None:
        data = make_pdf()
        parsed = parse_pdf(data, "example.pdf")
        section = parsed.sections[0]
        image = next(block for block in section.blocks if block.kind is BlockKind.IMAGE)
        asset = next(asset for asset in parsed.assets if asset.id == image.asset_id)
        stale_assets = (
            replace(asset, id="stale-asset-a", href=f"{asset.href}:stale-a"),
            replace(asset, id="stale-asset-b", href=f"{asset.href}:stale-b"),
        )
        stale_images = (
            replace(image, id="stale-image-a", asset_id=stale_assets[0].id),
            replace(
                image,
                id="stale-image-b",
                ordinal=image.ordinal + 1,
                asset_id=stale_assets[1].id,
            ),
        )
        stale_blocks = tuple(
            block
            for original in section.blocks
            for block in (
                stale_images
                if original.id == image.id
                else (
                    replace(original, ordinal=original.ordinal + 1)
                    if original.ordinal > image.ordinal
                    else original,
                )
            )
        )
        stale = replace(
            parsed,
            sections=(replace(section, blocks=stale_blocks), *parsed.sections[1:]),
            assets=stale_assets,
        )
        source_path = self.data_directory / "source.pdf"
        self.storage.import_book(stale, source_path)
        self.storage.confirm_structure(parsed.id)
        translated = next(
            block for block in stale_blocks if block.translatable and block.ordinal > image.ordinal
        )
        evidence = next(
            block
            for parsed_section in stale.sections
            for block in parsed_section.blocks
            if "reliable" in block.source_text.casefold()
        )
        self.storage.add_translation_batch(
            section.id,
            [{"source_block_id": translated.id, "translated_text": "已有译文"}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        self.storage.add_book_analysis(
            parsed.id,
            {"summary": "仍然有效的整书分析"},
            [
                {
                    "source_term": "reliable",
                    "target_term": "可靠",
                    "evidence_block_id": evidence.id,
                    "rationale": "测试术语候选",
                    "priority": "high",
                }
            ],
            source="test",
            profile_version="v1",
        )
        term = self.storage.add_term(parsed.id, "reliable", "可靠")

        self.storage.import_book(parsed, source_path)

        refreshed = self.storage.get_section_blocks(section.id)
        self.assertEqual(
            [block.id for block in section.blocks],
            [block["id"] for block in refreshed],
        )
        current = next(block for block in refreshed if block["id"] == translated.id)
        self.assertEqual("已有译文", current["translated_text"])
        self.assertEqual(
            ["已有译文"],
            [
                revision["target_text"]
                for revision in self.storage.get_block_revisions(translated.id)
            ],
        )
        self.assertEqual(
            "仍然有效的整书分析",
            self.storage.latest_book_analysis(parsed.id)["summary"],
        )
        candidate = self.storage.list_term_candidates(parsed.id)[0]
        self.assertEqual(evidence.id, candidate["evidence_block_id"])
        refreshed_term = next(
            item for item in self.storage.list_terms(parsed.id) if item["id"] == term["id"]
        )
        self.assertEqual(term["first_source_block_id"], refreshed_term["first_source_block_id"])
        self.assertFalse(self.storage.get_book(parsed.id)["structure_confirmed"])
        with self.storage._connect() as connection:
            stored_asset_ids = {
                str(row["id"])
                for row in connection.execute(
                    "SELECT id FROM assets WHERE book_id = ?",
                    (parsed.id,),
                )
            }
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual({asset.id for asset in parsed.assets}, stored_asset_ids)
        self.assertEqual([], foreign_key_errors)

    def test_repeat_pdf_import_rejects_a_non_image_structure_change(self) -> None:
        data = make_pdf()
        parsed = parse_pdf(data, "example.pdf")
        section = parsed.sections[0]
        paragraph = next(block for block in section.blocks if block.translatable)
        changed = replace(
            parsed,
            sections=(
                replace(
                    section,
                    blocks=tuple(
                        replace(
                            block,
                            id="changed-paragraph",
                            source_text="Changed source text.",
                        )
                        if block.id == paragraph.id
                        else block
                        for block in section.blocks
                    ),
                ),
                *parsed.sections[1:],
            ),
        )
        source_path = self.data_directory / "source.pdf"
        self.storage.import_book(parsed, source_path)

        with self.assertRaisesRegex(ConflictError, "正文结构已变化"):
            self.storage.import_book(changed, source_path)

    def test_repeat_import_migrates_verbatim_blocks_without_discarding_history(
        self,
    ) -> None:
        raw_epub = make_css_monospace_code_epub()
        imported = self.library.import_bytes(raw_epub, "css-code.epub")
        section_id = imported["sections"][0]["id"]
        code = next(
            block
            for block in self.storage.get_section_blocks(section_id)
            if block["metadata"].get("verbatim")
        )
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE source_blocks SET translatable = 1 WHERE id = ?",
                (code["id"],),
            )
        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": str(code["id"]),
                    "translated_text": "被旧解析器改动的代码",
                }
            ],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        self.library.import_bytes(raw_epub, "css-code.epub")

        refreshed = next(
            block
            for block in self.storage.get_section_blocks(section_id)
            if block["id"] == code["id"]
        )
        self.assertFalse(refreshed["translatable"])
        self.assertIsNone(refreshed["translated_text"])
        self.assertEqual(
            "被旧解析器改动的代码",
            self.storage.get_block_revisions(str(code["id"]))[0]["target_text"],
        )

    def test_repeat_import_upgrades_mathml_without_discarding_translation_history(
        self,
    ) -> None:
        raw_epub = make_mathml_epub()
        parsed = parse_epub(raw_epub, "mathml.epub")
        section = parsed.sections[0]
        display_blocks = tuple(
            block
            for block in section.blocks
            if block.metadata.get("display_group", {}).get("kind") == "mathml"
        )
        display_block_ids = {block.id for block in display_blocks}
        inline = next(
            block
            for block in section.blocks
            if block.source_text == "The rank ri(D) remains stable."
        )
        legacy_blocks = tuple(
            replace(block, translatable=True, metadata={})
            if block.id in display_block_ids
            else replace(
                block,
                metadata={
                    key: value
                    for key, value in block.metadata.items()
                    if key not in {"inline_source_text", "inline_math_spans"}
                },
            )
            if block.id == inline.id
            else block
            for block in section.blocks
        )
        legacy = replace(
            parsed,
            sections=(replace(section, blocks=legacy_blocks), *parsed.sections[1:]),
        )
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(legacy, source_path)
        self.storage.add_translation_batch(
            section.id,
            [
                {
                    "source_block_id": block.id,
                    "translated_text": f"旧公式碎片译文 {index}",
                }
                for index, block in enumerate(display_blocks, start=1)
            ]
            + [
                {
                    "source_block_id": inline.id,
                    "translated_text": "排名 ri(D) 保持稳定。",
                }
            ],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )
        with self.storage._connect() as connection:
            legacy_current_ids = {
                str(row["id"]): int(row["current_translation_id"])
                for row in connection.execute(
                    """
                    SELECT id, current_translation_id
                    FROM source_blocks
                    WHERE section_id = ?
                    """,
                    (section.id,),
                ).fetchall()
                if str(row["id"]) in display_block_ids | {inline.id}
            }

        self.storage.import_book(parsed, source_path)

        refreshed = {block["id"]: block for block in self.storage.get_section_blocks(section.id)}
        for index, block in enumerate(display_blocks, start=1):
            current = refreshed[block.id]
            self.assertFalse(current["translatable"])
            self.assertIsNone(current["translated_text"])
            self.assertEqual(
                [f"旧公式碎片译文 {index}"],
                [
                    revision["target_text"]
                    for revision in self.storage.get_block_revisions(block.id)
                ],
            )
            self.assertEqual("mathml", current["metadata"]["display_group"]["kind"])
        refreshed_inline = refreshed[inline.id]
        self.assertEqual(
            "The rank [[math:m1]] remains stable.",
            refreshed_inline["metadata"]["inline_source_text"],
        )
        self.assertEqual(
            "排名 ri(D) 保持稳定。",
            refreshed_inline["translated_text"],
        )
        self.assertEqual(
            ["排名 ri(D) 保持稳定。"],
            [revision["target_text"] for revision in self.storage.get_block_revisions(inline.id)],
        )
        with self.storage._connect() as connection:
            refreshed_current_ids = {
                str(row["id"]): row["current_translation_id"]
                for row in connection.execute(
                    """
                    SELECT id, current_translation_id
                    FROM source_blocks
                    WHERE section_id = ?
                    """,
                    (section.id,),
                ).fetchall()
                if str(row["id"]) in display_block_ids | {inline.id}
            }
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        for block in display_blocks:
            self.assertIsNone(refreshed_current_ids[block.id])
            self.assertIsNotNone(legacy_current_ids[block.id])
        self.assertEqual(legacy_current_ids[inline.id], refreshed_current_ids[inline.id])
        self.assertEqual([], foreign_key_errors)

    def test_repeat_import_refuses_math_structure_refresh_during_active_jobs(
        self,
    ) -> None:
        raw_epub = make_mathml_epub()
        parsed = parse_epub(raw_epub, "mathml-active-job.epub")
        section = parsed.sections[0]
        display_block_ids = {
            block.id
            for block in section.blocks
            if block.metadata.get("display_group", {}).get("kind") == "mathml"
        }
        legacy = replace(
            parsed,
            sections=(
                replace(
                    section,
                    blocks=tuple(
                        replace(block, translatable=True, metadata={})
                        if block.id in display_block_ids
                        else block
                        for block in section.blocks
                    ),
                ),
                *parsed.sections[1:],
            ),
        )
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(legacy, source_path)
        self.storage.confirm_structure(parsed.id)

        for job_kind in ("translate_section", "analyse_book"):
            for status in ("queued", "running", "paused"):
                with self.subTest(job_kind=job_kind, status=status):
                    with self.storage._connect() as connection:
                        connection.executemany(
                            """
                            UPDATE source_blocks
                            SET metadata_json = '{}', translatable = 1
                            WHERE id = ?
                            """,
                            [(block_id,) for block_id in display_block_ids],
                        )
                    job_id = (
                        self.storage.create_job(section.id)
                        if job_kind == "translate_section"
                        else self.storage.create_book_analysis_job(parsed.id)
                    )
                    with self.storage._connect() as connection:
                        connection.execute(
                            "UPDATE jobs SET status = ? WHERE id = ?",
                            (status, job_id),
                        )
                    try:
                        with self.assertRaisesRegex(
                            ConflictError,
                            "尚未结束的任务.*刷新解析结构",
                        ):
                            self.storage.import_book(parsed, source_path)
                    finally:
                        with self.storage._connect() as connection:
                            connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

                    refreshed = {
                        block["id"]: block for block in self.storage.get_section_blocks(section.id)
                    }
                    for block_id in display_block_ids:
                        self.assertEqual({}, refreshed[block_id]["metadata"])
                        self.assertTrue(refreshed[block_id]["translatable"])

    def test_repeat_import_allows_noop_refresh_during_an_active_job(self) -> None:
        raw_epub = make_mathml_epub()
        parsed = parse_epub(raw_epub, "mathml-noop.epub")
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(parsed, source_path)
        self.storage.confirm_structure(parsed.id)
        job_id = self.storage.create_job(parsed.sections[0].id)

        imported_id = self.storage.import_book(parsed, source_path)

        self.assertEqual(parsed.id, imported_id)
        self.assertEqual("queued", self.storage.get_job(job_id)["status"])

    def test_reader_flags_a_legacy_inline_math_translation_without_tokens(self) -> None:
        raw_epub = make_mathml_epub()
        parsed = parse_epub(raw_epub, "mathml.epub")
        section = parsed.sections[0]
        inline = next(block for block in section.blocks if block.metadata.get("inline_math_spans"))
        self.storage.import_book(parsed, self.data_directory / "source.epub")
        self.storage.add_translation_batch(
            section.id,
            [{"source_block_id": inline.id, "translated_text": "旧译文仍是 ri(D)。"}],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        refreshed = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == inline.id
        )

        self.assertIn(
            "历史译文尚未结构化公式位置；请重新翻译本段",
            refreshed["risk"],
        )

    def test_reader_flags_a_table_math_translation_without_cell_tokens(self) -> None:
        parsed = parse_epub(make_mathml_epub(), "mathml-table.epub")
        section = parsed.sections[0]
        table = next(block for block in section.blocks if block.kind is BlockKind.TABLE)
        self.storage.import_book(parsed, self.data_directory / "source.epub")
        self.storage.add_translation_batch(
            section.id,
            [
                {
                    "source_block_id": table.id,
                    "translated_text": table.source_text,
                }
            ],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        refreshed = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == table.id
        )

        self.assertIn(
            "历史译文尚未结构化表格公式位置；请重新翻译本表格",
            refreshed["risk"],
        )

    def test_reader_accepts_a_table_math_translation_with_all_cell_tokens(self) -> None:
        parsed = parse_epub(make_mathml_epub(), "mathml-table.epub")
        section = parsed.sections[0]
        table = next(block for block in section.blocks if block.kind is BlockKind.TABLE)
        translated_text = "\n".join(
            "\t".join(str(cell) for cell in row) for row in table.metadata["rows"]
        )
        self.storage.import_book(parsed, self.data_directory / "source.epub")
        self.storage.add_translation_batch(
            section.id,
            [{"source_block_id": table.id, "translated_text": translated_text}],
            source="token-parser",
            profile_version="v1",
            require_complete=False,
        )

        refreshed = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == table.id
        )

        self.assertNotIn(
            "历史译文尚未结构化表格公式位置；请重新翻译本表格",
            refreshed["risk"],
        )

    def test_repeat_import_adds_table_math_without_changing_legacy_block_or_revision(
        self,
    ) -> None:
        raw_epub = make_mathml_epub()
        parsed = parse_epub(raw_epub, "mathml-table.epub")
        section = parsed.sections[0]
        table = next(block for block in section.blocks if block.kind is BlockKind.TABLE)
        legacy_rows = [row.split("\t") for row in table.source_text.splitlines()]
        legacy_metadata = {
            key: value
            for key, value in table.metadata.items()
            if key not in {"table_caption", "table_math_spans"}
        }
        legacy_metadata["rows"] = legacy_rows
        legacy_table = replace(table, metadata=legacy_metadata)
        legacy = replace(
            parsed,
            sections=(
                replace(
                    section,
                    blocks=tuple(
                        legacy_table if block.id == table.id else block for block in section.blocks
                    ),
                ),
                *parsed.sections[1:],
            ),
        )
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(legacy, source_path)
        self.storage.add_translation_batch(
            section.id,
            [
                {
                    "source_block_id": table.id,
                    "translated_text": table.source_text,
                }
            ],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        self.storage.import_book(parsed, source_path)

        refreshed = next(
            block
            for block in self.storage.get_section_blocks(section.id)
            if block["id"] == table.id
        )
        self.assertEqual(table.source_text, refreshed["source_text"])
        self.assertEqual(table.source_text, refreshed["translated_text"])
        self.assertEqual(table.metadata["table_caption"], refreshed["metadata"]["table_caption"])
        self.assertEqual(6, len(refreshed["metadata"]["table_math_spans"]))
        self.assertEqual(
            [table.source_text],
            [revision["target_text"] for revision in self.storage.get_block_revisions(table.id)],
        )
        with self.storage._connect() as connection:
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual([], foreign_key_errors)

    def test_repeat_import_preserves_mixed_mathml_media_structure_and_history(
        self,
    ) -> None:
        raw_epub = make_mixed_mathml_media_epub()
        imported = self.library.import_bytes(
            raw_epub,
            "mixed-mathml-media.epub",
        )
        section_id = imported["sections"][0]["id"]
        before = self.storage.get_section_blocks(section_id)
        translated = [block for block in before if block["translatable"] and block["source_text"]]
        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": block["id"],
                    "translated_text": f"译文：{block['source_text']}",
                }
                for block in translated
            ],
            source="legacy-parser",
            profile_version="v0",
            require_complete=False,
        )

        self.library.import_bytes(raw_epub, "mixed-mathml-media.epub")

        after = self.storage.get_section_blocks(section_id)
        self.assertEqual(
            [(block["id"], block["ordinal"]) for block in before],
            [(block["id"], block["ordinal"]) for block in after],
        )
        self.assertEqual(
            {block["id"]: f"译文：{block['source_text']}" for block in translated},
            {
                block["id"]: block["translated_text"]
                for block in after
                if block["id"] in {candidate["id"] for candidate in translated}
            },
        )
        with self.storage._connect() as connection:
            self.assertEqual([], connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_repeat_import_adds_media_text_groups_without_losing_translation(
        self,
    ) -> None:
        raw_epub = make_inline_image_epub()
        imported = self.library.import_bytes(raw_epub, "inline-image.epub")
        section_id = imported["sections"][0]["id"]
        blocks = self.storage.get_section_blocks(section_id)
        image = next(block for block in blocks if block["metadata"].get("alt") == "example icon")
        note = next(block for block in blocks if block["metadata"].get("alt") == "note icon")
        label = next(block for block in blocks if block["source_text"] == "Example 1.1")
        callout = next(block for block in blocks if block["source_text"] == "Callout explanation.")
        with self.storage._connect() as connection:
            connection.execute(
                "UPDATE source_blocks SET metadata_json = ? WHERE id = ?",
                ('{"alt":"example icon"}', image["id"]),
            )
            connection.execute(
                "UPDATE source_blocks SET metadata_json = ? WHERE id = ?",
                ('{"alt":"note icon"}', note["id"]),
            )
            connection.execute(
                "UPDATE source_blocks SET metadata_json = '{}' WHERE id = ?",
                (callout["id"],),
            )
        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": label["id"],
                    "translated_text": "例 1.1",
                },
                {
                    "source_block_id": callout["id"],
                    "translated_text": "提示说明。",
                },
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )

        self.library.import_bytes(raw_epub, "inline-image.epub")

        refreshed = {block["id"]: block for block in self.storage.get_section_blocks(section_id)}
        self.assertEqual(
            "media_text",
            refreshed[image["id"]]["metadata"]["display_group"]["kind"],
        )
        self.assertEqual(
            refreshed[note["id"]]["metadata"]["display_group"],
            refreshed[callout["id"]]["metadata"]["display_group"],
        )
        self.assertEqual("例 1.1", refreshed[label["id"]]["translated_text"])
        self.assertEqual("提示说明。", refreshed[callout["id"]]["translated_text"])
        self.assertEqual(
            "例 1.1",
            self.storage.get_block_revisions(str(label["id"]))[0]["target_text"],
        )

    def test_term_placement_ignores_protected_inline_code(self) -> None:
        imported = self.library.import_bytes(
            make_css_monospace_code_epub(),
            "css-code.epub",
        )
        book_id = imported["book"]["id"]

        with self.assertRaisesRegex(ConflictError, "原文中找不到术语"):
            self.storage.add_term(
                book_id,
                "DrawIndexedInstanced",
                "绘制索引实例",
            )

        term = self.storage.add_term(book_id, "carefully", "谨慎地")

        self.assertEqual("carefully", term["source_term"])
        self.assertIn(
            "carefully",
            str(term["first_source_text"]),
        )

    def test_translation_revisions_are_append_only(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        section_id = imported["sections"][0]["id"]
        blocks = self.storage.get_section_blocks(section_id)
        first_block = next(block for block in blocks if block["translatable"])

        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": first_block["id"],
                    "translated_text": "第一版译文",
                }
            ],
            source="test",
            profile_version="v1",
            require_complete=False,
        )
        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": first_block["id"],
                    "translated_text": "第二版译文",
                }
            ],
            source="feedback",
            profile_version="v2",
            require_complete=False,
        )

        revisions = self.storage.get_block_revisions(first_block["id"])
        self.assertEqual([2, 1], [revision["revision"] for revision in revisions])
        current = self.storage.get_section_blocks(section_id)[0]
        self.assertEqual("第二版译文", current["translated_text"])

    def test_complete_batch_rejects_missing_blocks(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        section_id = imported["sections"][0]["id"]
        block = next(
            block for block in self.storage.get_section_blocks(section_id) if block["translatable"]
        )

        with self.assertRaises(ConflictError):
            self.storage.add_translation_batch(
                section_id,
                [{"source_block_id": block["id"], "translated_text": "不完整"}],
                source="test",
                profile_version="v1",
            )

    def test_complete_translation_job_commits_content_analysis_and_job_together(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        self.storage.confirm_structure(book_id)
        job_id = self.storage.create_job(section_id)
        self.storage.claim_job(job_id)
        blocks = [
            block for block in self.storage.get_section_blocks(section_id) if block["translatable"]
        ]
        translations = [
            {
                "source_block_id": str(block["id"]),
                "translated_text": f"译文 {index}",
            }
            for index, block in enumerate(blocks, start=1)
        ]
        analysis = {"summary": "本章摘要", "key_points": ["关键点"]}

        revisions = self.storage.complete_translation_job(
            job_id,
            translations,
            analysis=analysis,
            source="test",
            profile_version="v1",
            risks={str(blocks[0]["id"]): [{"type": "review", "message": "复核"}]},
        )

        self.assertEqual(
            {str(block["id"]): 1 for block in blocks},
            revisions,
        )
        self.assertEqual(analysis, self.storage.get_section(section_id)["analysis"])
        job = self.storage.get_job(job_id)
        self.assertEqual("completed", job["status"])
        self.assertEqual(100, job["progress"])
        self.assertIsNone(job["error"])
        translated = self.storage.get_section_blocks(section_id)
        self.assertEqual(
            [item["translated_text"] for item in translations],
            [block["translated_text"] for block in translated if block["translatable"]],
        )
        self.assertEqual(
            [{"type": "review", "message": "复核"}],
            self.storage.get_block_revisions(str(blocks[0]["id"]))[0]["risk"],
        )

    def test_complete_translation_job_rolls_back_every_write_on_invalid_translation(
        self,
    ) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        self.storage.confirm_structure(book_id)
        job_id = self.storage.create_job(section_id)
        self.storage.claim_job(job_id)
        blocks = [
            block for block in self.storage.get_section_blocks(section_id) if block["translatable"]
        ]
        translations = [
            {
                "source_block_id": str(block["id"]),
                "translated_text": f"译文 {index}",
            }
            for index, block in enumerate(blocks, start=1)
        ]
        translations[-1]["translated_text"] = "   "

        with self.assertRaisesRegex(ConflictError, "译文为空"):
            self.storage.complete_translation_job(
                job_id,
                translations,
                analysis={"summary": "不应写入"},
                source="test",
                profile_version="v1",
            )

        self.assertIsNone(self.storage.get_section(section_id)["analysis"])
        job = self.storage.get_job(job_id)
        self.assertEqual("running", job["status"])
        self.assertEqual(0, job["progress"])
        self.assertIsNone(job["error"])
        for block in blocks:
            self.assertEqual([], self.storage.get_block_revisions(str(block["id"])))
        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(section_id)
                if block["translatable"]
            )
        )

    def test_complete_translation_job_requires_running_translation_job(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        book_id = imported["book"]["id"]
        section_id = imported["sections"][0]["id"]
        self.storage.confirm_structure(book_id)
        translations = [
            {
                "source_block_id": str(block["id"]),
                "translated_text": "译文",
            }
            for block in self.storage.get_section_blocks(section_id)
            if block["translatable"]
        ]
        queued_job_id = self.storage.create_job(section_id)

        with self.assertRaisesRegex(ConflictError, "运行中"):
            self.storage.complete_translation_job(
                queued_job_id,
                translations,
                analysis={"summary": "不应写入"},
                source="test",
                profile_version="v1",
            )

        wrong_kind_job_id = self.storage.create_job(section_id, kind="analyse_book")
        self.storage.claim_job(wrong_kind_job_id)
        with self.assertRaisesRegex(ConflictError, "翻译任务"):
            self.storage.complete_translation_job(
                wrong_kind_job_id,
                translations,
                analysis={"summary": "不应写入"},
                source="test",
                profile_version="v1",
            )

        self.assertIsNone(self.storage.get_section(section_id)["analysis"])
        self.assertTrue(
            all(
                block["translated_text"] is None
                for block in self.storage.get_section_blocks(section_id)
                if block["translatable"]
            )
        )

    def test_model_calls_with_same_timestamp_keep_insertion_order(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        job_id = self.storage.create_job(imported["sections"][0]["id"])

        with patch("yushu.storage._now", return_value="2026-07-24T00:00:00+00:00"):
            for model in ("first", "second", "third"):
                self.storage.record_model_call(
                    job_id=job_id,
                    model=model,
                    input_tokens=1,
                    output_tokens=1,
                    duration_ms=1,
                    error=None,
                )

        self.assertEqual(
            ["first", "second", "third"],
            [call["model"] for call in self.storage.list_model_calls(job_id)],
        )

    def test_running_model_request_cannot_pretend_to_pause(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        job_id = self.storage.create_job(imported["sections"][0]["id"])
        self.storage.claim_job(job_id)

        with self.assertRaisesRegex(ConflictError, "无法安全中断"):
            self.storage.request_pause(job_id)

    def test_queued_pause_and_claim_are_one_atomic_state_transition(self) -> None:
        imported = self.library.import_bytes(make_epub(), "pause-claim-race.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        job_id = self.storage.create_job(imported["sections"][0]["id"])
        pause_at_update = threading.Event()
        allow_pause_update = threading.Event()
        outcomes: list[str] = []

        def controlled_now() -> str:
            if threading.current_thread().name == "pause-job":
                pause_at_update.set()
                allow_pause_update.wait(timeout=2)
            return "2026-08-13T00:00:00+00:00"

        def pause() -> None:
            try:
                self.storage.request_pause(job_id)
                outcomes.append("pause")
            except ConflictError:
                outcomes.append("pause-conflict")

        def claim() -> None:
            try:
                self.storage.claim_job(job_id)
                outcomes.append("claim")
            except ConflictError:
                outcomes.append("claim-conflict")

        with patch("yushu.storage._now", side_effect=controlled_now):
            pause_thread = threading.Thread(target=pause, name="pause-job")
            claim_thread = threading.Thread(target=claim, name="claim-job")
            pause_thread.start()
            self.assertTrue(pause_at_update.wait(timeout=2))
            claim_thread.start()
            allow_pause_update.set()
            pause_thread.join(timeout=2)
            claim_thread.join(timeout=2)

        self.assertEqual(["claim-conflict", "pause"], sorted(outcomes))
        self.assertEqual("paused", self.storage.get_job(job_id)["status"])

    def test_resuming_a_running_job_never_moves_it_back_to_queued(self) -> None:
        imported = self.library.import_bytes(make_epub(), "resume-running-race.epub")
        self.storage.confirm_structure(imported["book"]["id"])
        job_id = self.storage.create_job(imported["sections"][0]["id"])
        self.storage.request_pause(job_id)
        self.storage.resume_job(job_id)
        self.storage.claim_job(job_id)

        with self.assertRaisesRegex(ConflictError, "只有暂停或失败"):
            self.storage.resume_job(job_id)

        self.assertEqual("running", self.storage.get_job(job_id)["status"])

    def test_translation_job_requires_confirmed_structure(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")

        with self.assertRaisesRegex(ConflictError, "先确认目录结构"):
            self.storage.create_job(imported["sections"][0]["id"])

    def test_book_allows_only_one_active_analysis_job(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        book_id = imported["book"]["id"]
        self.storage.confirm_structure(book_id)
        self.storage.create_book_analysis_job(book_id)

        with self.assertRaisesRegex(ConflictError, "已经有一个整书分析任务"):
            self.storage.create_book_analysis_job(book_id)

    def test_explicit_rebuild_replaces_stale_structure_and_derived_analysis(self) -> None:
        data = make_fragmented_toc_epub()
        parsed = parse_epub(data, "fragmented.epub")
        first_section = parsed.sections[0]
        collapsed_blocks = tuple(
            replace(block, section_id=first_section.id, ordinal=ordinal)
            for ordinal, block in enumerate(
                block for section in parsed.sections for block in section.blocks
            )
        )
        collapsed = replace(
            parsed,
            sections=(
                replace(
                    first_section,
                    title="About the Authors",
                    word_count=sum(section.word_count for section in parsed.sections),
                    blocks=collapsed_blocks,
                ),
            ),
        )
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(collapsed, source_path)
        self.storage.confirm_structure(parsed.id)
        self.storage.add_book_analysis(
            parsed.id,
            {"summary": "stale"},
            [],
            source="test",
            profile_version="v1",
        )

        with self.assertRaisesRegex(ConflictError, "显式重建"):
            self.storage.import_book(parsed, source_path)

        self.storage.rebuild_imported_book(parsed, source_path)

        self.assertEqual(5, len(self.storage.list_sections(parsed.id)))
        self.assertFalse(self.storage.get_book(parsed.id)["structure_confirmed"])
        self.assertIsNone(self.storage.latest_book_analysis(parsed.id))

    def test_explicit_rebuild_refuses_to_discard_translation_revisions(self) -> None:
        data = make_epub()
        parsed = parse_epub(data, "example.epub")
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(parsed, source_path)
        block = next(block for block in parsed.sections[0].blocks if block.translatable)
        self.storage.add_translation_batch(
            parsed.sections[0].id,
            [{"source_block_id": block.id, "translated_text": "已有译文"}],
            source="test",
            profile_version="v1",
            require_complete=False,
        )

        with self.assertRaisesRegex(ConflictError, "译文或术语"):
            self.storage.rebuild_imported_book(parsed, source_path)

    def test_explicit_rebuild_refuses_a_paused_job(self) -> None:
        data = make_epub()
        parsed = parse_epub(data, "example.epub")
        source_path = self.data_directory / "source.epub"
        self.storage.import_book(parsed, source_path)
        self.storage.confirm_structure(parsed.id)
        job_id = self.storage.create_book_analysis_job(parsed.id)
        self.storage.request_pause(job_id)

        with self.assertRaisesRegex(ConflictError, "任务"):
            self.storage.rebuild_imported_book(parsed, source_path)


if __name__ == "__main__":
    unittest.main()
