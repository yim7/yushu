from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .captions import caption_id
from .domain import BlockKind, ImportedBook
from .term_matching import MATCHER_VERSION, source_term_pattern


class StorageError(RuntimeError):
    """持久化操作失败。"""


class NotFoundError(StorageError):
    """请求的持久化对象不存在。"""


class ConflictError(StorageError):
    """请求与当前持久化状态冲突。"""


class Storage:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def initialise(self) -> None:
        if (self.database_path.parent / ".migration-incomplete").exists():
            raise ConflictError("此目录的结构迁移尚未完成；查看 migration.json 并返回原书库")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            self._migrate_annotation_passages(connection)
            connection.executescript(_SCHEMA)
            job_columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "state_json" not in job_columns:
                connection.execute(
                    "ALTER TABLE jobs ADD COLUMN state_json TEXT NOT NULL DEFAULT '{}'"
                )
            model_call_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(model_calls)").fetchall()
            }
            if "attempt_count" not in model_call_columns:
                connection.execute(
                    "ALTER TABLE model_calls ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 1"
                )
            if "http_status" not in model_call_columns:
                connection.execute("ALTER TABLE model_calls ADD COLUMN http_status INTEGER")
            if "request_id" not in model_call_columns:
                connection.execute("ALTER TABLE model_calls ADD COLUMN request_id TEXT")
            self._normalise_empty_translatable_blocks(connection)
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS reading_progress (
                    book_id TEXT PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
                    section_id TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
                    block_id TEXT,
                    scroll_ratio REAL NOT NULL DEFAULT 0.0,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute("PRAGMA user_version = 8")
            self._backfill_term_placements(connection)

    @staticmethod
    def _migrate_annotation_passages(connection: sqlite3.Connection) -> None:
        """把旧的一段一记录升级为摘录根记录与有序锚点。"""

        table_names = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        annotations_exist = "annotations" in table_names
        legacy_exists = "legacy_annotations" in table_names
        annotation_columns = (
            {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(annotations)").fetchall()
            }
            if annotations_exist
            else set()
        )
        annotations_are_legacy = "source_block_id" in annotation_columns
        if not annotations_are_legacy and not legacy_exists:
            return
        if annotations_are_legacy and legacy_exists:
            raise StorageError("标记数据库同时存在两份旧表，无法自动迁移")
        if annotations_exist and not annotations_are_legacy:
            required_columns = {
                "id",
                "section_id",
                "selected_text",
                "selection_fingerprint",
                "note",
                "created_at",
                "updated_at",
            }
            if not required_columns.issubset(annotation_columns):
                raise StorageError("标记数据库处于无法识别的迁移状态")

        connection.execute("BEGIN IMMEDIATE")
        if annotations_are_legacy:
            connection.execute("ALTER TABLE annotations RENAME TO legacy_annotations")
        _create_annotation_tables(connection)
        legacy_columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(legacy_annotations)").fetchall()
        }
        if "source_block_id" not in legacy_columns:
            raise StorageError("旧标记表缺少段落锚点，无法自动迁移")
        rows = connection.execute(
            """
            SELECT a.*, b.section_id
            FROM legacy_annotations a
            LEFT JOIN source_blocks b ON b.id = a.source_block_id
            ORDER BY a.created_at, a.id
            """
        ).fetchall()
        for row in rows:
            if row["section_id"] is None:
                raise StorageError("旧标记引用的段落不存在，已停止迁移以保留原始数据")
            segment = {
                "source_block_id": str(row["source_block_id"]),
                "translation_revision_id": row["translation_revision_id"],
                "start_offset": int(row["start_offset"]),
                "end_offset": int(row["end_offset"]),
                "selected_text": str(row["selected_text"]),
            }
            connection.execute(
                """
                INSERT INTO annotations (
                    id, section_id, selected_text, selection_fingerprint,
                    note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (
                    row["id"],
                    row["section_id"],
                    row["selected_text"],
                    _annotation_selection_fingerprint([segment]),
                    row["note"],
                    row["created_at"],
                    row["updated_at"],
                ),
            )
            migrated_annotation = connection.execute(
                """
                SELECT section_id, selected_text, selection_fingerprint,
                       note, created_at, updated_at
                FROM annotations WHERE id = ?
                """,
                (row["id"],),
            ).fetchone()
            expected_annotation = (
                row["section_id"],
                row["selected_text"],
                _annotation_selection_fingerprint([segment]),
                row["note"],
                row["created_at"],
                row["updated_at"],
            )
            if migrated_annotation is None or tuple(migrated_annotation) != expected_annotation:
                raise StorageError("标记迁移遇到冲突的根记录")
            connection.execute(
                """
                INSERT INTO annotation_segments (
                    annotation_id, ordinal, source_block_id,
                    translation_revision_id, start_offset, end_offset, selected_text
                ) VALUES (?, 0, ?, ?, ?, ?, ?)
                ON CONFLICT(annotation_id, ordinal) DO NOTHING
                """,
                (
                    row["id"],
                    row["source_block_id"],
                    row["translation_revision_id"],
                    row["start_offset"],
                    row["end_offset"],
                    row["selected_text"],
                ),
            )
            migrated_segment = connection.execute(
                """
                SELECT source_block_id, translation_revision_id,
                       start_offset, end_offset, selected_text
                FROM annotation_segments
                WHERE annotation_id = ? AND ordinal = 0
                """,
                (row["id"],),
            ).fetchone()
            expected_segment = (
                row["source_block_id"],
                row["translation_revision_id"],
                row["start_offset"],
                row["end_offset"],
                row["selected_text"],
            )
            if migrated_segment is None or tuple(migrated_segment) != expected_segment:
                raise StorageError("标记迁移遇到冲突的锚点记录")
        connection.execute("DROP TABLE legacy_annotations")

    def recover_interrupted_jobs(self) -> int:
        """由唯一 worker 所有者显式恢复上次进程遗留的运行中任务。"""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = 'queued', error = NULL, updated_at = ?
                WHERE status = 'running'
                """,
                (_now(),),
            )
            return cursor.rowcount

    @staticmethod
    def _normalise_empty_translatable_blocks(connection: sqlite3.Connection) -> None:
        """旧解析器产生的空标记块不应进入翻译契约。"""

        rows = connection.execute(
            """
            SELECT id, source_text, metadata_json
            FROM source_blocks
            WHERE translatable = 1
            """
        ).fetchall()
        empty_ids: list[str] = []
        for row in rows:
            if str(row["source_text"]).strip():
                continue
            metadata = _load_json(str(row["metadata_json"]), {})
            inline_source = (
                metadata.get("inline_source_text") if isinstance(metadata, Mapping) else None
            )
            if not isinstance(inline_source, str) or not inline_source.strip():
                empty_ids.append(str(row["id"]))
        connection.executemany(
            """
            UPDATE source_blocks
            SET translatable = 0, current_translation_id = NULL
            WHERE id = ?
            """,
            [(block_id,) for block_id in empty_ids],
        )

    def _backfill_term_placements(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute(
            """
            SELECT t.id, t.book_id, t.source_term
            FROM term_decisions t
            LEFT JOIN term_placements p ON p.term_decision_id = t.id
            WHERE p.term_decision_id IS NULL AND t.status = 'active'
            """
        ).fetchall()
        for row in rows:
            first_block_id = self._first_term_block(
                connection, str(row["book_id"]), str(row["source_term"])
            )
            if first_block_id is None:
                connection.execute(
                    "UPDATE term_decisions SET status = 'needs_review' WHERE id = ?",
                    (row["id"],),
                )
                continue
            connection.execute(
                """
                INSERT INTO term_placements (
                    term_decision_id, first_source_block_id, matcher_version, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (row["id"], first_block_id, MATCHER_VERSION, _now()),
            )

    def import_book(self, book: ImportedBook, source_path: Path) -> str:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT id FROM books WHERE source_sha256 = ?", (book.source_sha256,)
            ).fetchone()
            if existing is not None:
                self._refresh_imported_book(connection, book)
                return str(existing["id"])

            self._insert_imported_book(connection, book, source_path, _now())
            return book.id

    def rebuild_imported_book(self, book: ImportedBook, source_path: Path) -> str:
        """原子替换同一源文件的错误解析结构，不覆盖任何人工成果。"""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._rebuild_imported_book(connection, book, source_path)

    def _rebuild_imported_book(
        self, connection: sqlite3.Connection, book: ImportedBook, source_path: Path
    ) -> str:
        existing = connection.execute(
            """
            SELECT id, imported_at FROM books
            WHERE source_sha256 = ?
            """,
            (book.source_sha256,),
        ).fetchone()
        if existing is None:
            raise NotFoundError(f"待重建书籍不存在：{book.id}")
        if str(existing["id"]) != book.id:
            raise ConflictError("源文件与待重建书籍不一致")

        protected = connection.execute(
            """
            SELECT
                EXISTS (
                    SELECT 1 FROM translation_revisions r
                    JOIN source_blocks b ON b.id = r.source_block_id
                    JOIN sections s ON s.id = b.section_id
                    WHERE s.book_id = ?
                ) AS has_translations,
                EXISTS (
                    SELECT 1 FROM term_decisions WHERE book_id = ?
                ) AS has_terms,
                EXISTS (
                    SELECT 1 FROM annotations a
                    JOIN sections s ON s.id = a.section_id
                    WHERE s.book_id = ?
                ) AS has_annotations
            """,
            (book.id, book.id, book.id),
        ).fetchone()
        if any(protected[key] for key in ("has_translations", "has_terms", "has_annotations")):
            raise ConflictError("书中已有译文或术语决定或阅读标记，不能自动重建解析结构")

        active_job = connection.execute(
            """
            SELECT 1 FROM jobs
            WHERE status IN ('queued', 'running', 'paused')
              AND (
                target_id = ? OR target_id IN (
                    SELECT id FROM sections WHERE book_id = ?
                )
              )
            LIMIT 1
            """,
            (book.id, book.id),
        ).fetchone()
        if active_job is not None:
            raise ConflictError("书中仍有尚未结束的任务，不能重建解析结构")

        connection.execute("DELETE FROM books WHERE id = ?", (book.id,))
        self._insert_imported_book(
            connection,
            book,
            source_path,
            str(existing["imported_at"]),
        )
        return book.id

    @staticmethod
    def _insert_imported_book(
        connection: sqlite3.Connection,
        book: ImportedBook,
        source_path: Path,
        imported_at: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO books (
                id, source_sha256, filename, title, author, language,
                publisher, published_at, source_path, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                book.id,
                book.source_sha256,
                book.filename,
                book.title,
                book.author,
                book.language,
                book.publisher,
                book.published_at,
                str(source_path),
                imported_at,
            ),
        )
        connection.executemany(
            """
            INSERT INTO assets (id, book_id, href, media_type)
            VALUES (?, ?, ?, ?)
            """,
            [(asset.id, book.id, asset.href, asset.media_type) for asset in book.assets],
        )
        for section in book.sections:
            connection.execute(
                """
                INSERT INTO sections (
                    id, book_id, ordinal, title, role, source_href, word_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    section.id,
                    book.id,
                    section.ordinal,
                    section.title,
                    section.role.value,
                    section.source_href,
                    section.word_count,
                ),
            )
            connection.executemany(
                """
                INSERT INTO source_blocks (
                    id, section_id, ordinal, kind, source_text, translatable,
                    locator_json, asset_id, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        block.id,
                        section.id,
                        block.ordinal,
                        block.kind.value,
                        block.source_text,
                        int(block.translatable),
                        _json(block.locator.as_dict()),
                        block.asset_id,
                        _json(block.metadata),
                    )
                    for block in section.blocks
                ],
            )

    def _refresh_imported_book(self, connection: sqlite3.Connection, book: ImportedBook) -> None:
        """同一源文件只升级派生语义；原文事实和稳定 ID 均保持不动。"""

        imported_blocks = {
            block.id: (section, block) for section in book.sections for block in section.blocks
        }
        section_rows = connection.execute(
            """
            SELECT id, ordinal, source_href FROM sections WHERE book_id = ?
            """,
            (book.id,),
        ).fetchall()
        stored_sections = {
            (str(row["id"]), int(row["ordinal"]), str(row["source_href"])) for row in section_rows
        }
        imported_sections = {
            (section.id, section.ordinal, section.source_href) for section in book.sections
        }
        rows = self._stored_block_rows(connection, book.id)
        stored_blocks = {
            str(row["id"]): (str(row["section_id"]), int(row["ordinal"])) for row in rows
        }
        expected_blocks = {
            block_id: (section.id, block.ordinal)
            for block_id, (section, block) in imported_blocks.items()
        }
        if stored_sections != imported_sections:
            raise ConflictError("同一源文件的章节结构已变化，需要显式重建")
        if stored_blocks != expected_blocks:
            self._reconcile_preserving_structure(connection, book, rows)
            rows = self._stored_block_rows(connection, book.id)

        stored_state = {str(row["id"]): row for row in rows}
        changes_structure = any(
            str(stored_state[block.id]["kind"]) != block.kind.value
            or int(stored_state[block.id]["translatable"]) != int(block.translatable)
            or _load_json(stored_state[block.id]["locator_json"], {}) != block.locator.as_dict()
            or _load_json(stored_state[block.id]["metadata_json"], {}) != block.metadata
            for section in book.sections
            for block in section.blocks
        )
        if changes_structure:
            active_job = connection.execute(
                """
                SELECT 1 FROM jobs
                WHERE status IN ('queued', 'running', 'paused')
                  AND (
                    target_id = ? OR target_id IN (
                        SELECT id FROM sections WHERE book_id = ?
                    )
                  )
                LIMIT 1
                """,
                (book.id, book.id),
            ).fetchone()
            if active_job is not None:
                raise ConflictError("书中仍有尚未结束的任务，不能刷新解析结构")

        footnote_translation_migrations: dict[str, list[dict[str, str]]] = {}
        footnote_migration_risks: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for section in book.sections:
            for block in section.blocks:
                row = stored_state[block.id]
                old_metadata = _load_json(str(row["metadata_json"]), {})
                current_target = row["current_target_text"]
                migrated_target = None
                if (
                    isinstance(old_metadata, Mapping)
                    and not old_metadata.get("inline_refs")
                    and isinstance(current_target, str)
                ):
                    migrated_target = _migrate_legacy_inline_reference_tokens(
                        current_target,
                        block.metadata,
                    )
                if migrated_target is not None:
                    footnote_translation_migrations.setdefault(section.id, []).append(
                        {
                            "source_block_id": block.id,
                            "translated_text": migrated_target,
                        }
                    )
                    raw_risks = _load_json(row["current_risk_json"], [])
                    preserved_risks = (
                        [dict(risk) for risk in raw_risks if isinstance(risk, Mapping)]
                        if isinstance(raw_risks, list)
                        else []
                    )
                    footnote_migration_risks.setdefault(section.id, {})[block.id] = preserved_risks
                connection.execute(
                    """
                    UPDATE source_blocks
                    SET kind = ?,
                        locator_json = ?,
                        metadata_json = ?,
                        translatable = ?,
                        current_translation_id = CASE
                            WHEN ? = 1 THEN current_translation_id
                            ELSE NULL
                        END
                    WHERE id = ?
                    """,
                    (
                        block.kind.value,
                        _json(block.locator.as_dict()),
                        _json(block.metadata),
                        int(block.translatable),
                        int(block.translatable),
                        block.id,
                    ),
                )
        for section_id, translations in footnote_translation_migrations.items():
            self._add_translation_batch(
                connection,
                section_id,
                translations,
                source="parser:footnote-structure",
                profile_version="footnote-structure-v1",
                risks=footnote_migration_risks.get(section_id),
                require_complete=False,
            )
        self._refresh_term_placements(connection, book.id)

    @staticmethod
    def _stored_block_rows(connection: sqlite3.Connection, book_id: str) -> list[sqlite3.Row]:
        return connection.execute(
            """
            SELECT b.id, b.section_id, b.ordinal, b.kind, b.source_text,
                   b.translatable, b.locator_json, b.metadata_json,
                   r.target_text AS current_target_text,
                   r.risk_json AS current_risk_json
            FROM source_blocks b
            JOIN sections s ON s.id = b.section_id
            LEFT JOIN translation_revisions r ON r.id = b.current_translation_id
            WHERE s.book_id = ?
            ORDER BY s.ordinal, b.ordinal
            """,
            (book_id,),
        ).fetchall()

    def _reconcile_preserving_structure(
        self,
        connection: sqlite3.Connection,
        book: ImportedBook,
        stored_rows: Sequence[sqlite3.Row],
    ) -> None:
        """仅允许图片重组或从既存表格元数据补入表题；不改既有文字事实。"""

        stored_by_id = {str(row["id"]): row for row in stored_rows}
        caption_additions: set[str] = set()
        for section in book.sections:
            for block in section.blocks:
                parent_id = block.metadata.get("table_caption_for")
                if block.id in stored_by_id or not parent_id:
                    continue
                parent = stored_by_id.get(str(parent_id))
                if (parent is not None and block.kind is BlockKind.CAPTION
                        and block.id == caption_id(str(parent_id))
                        and parent["kind"] == "table"
                        and parent["section_id"] == section.id
                        and _load_json(parent["metadata_json"], {}).get("table_caption")
                        == block.source_text):
                    caption_additions.add(block.id)

        stored_content = [
            (
                str(row["id"]),
                str(row["section_id"]),
                str(row["kind"]),
                str(row["source_text"]),
                int(row["translatable"]),
            )
            for row in stored_rows
            if str(row["kind"]) != BlockKind.IMAGE.value
        ]
        imported_content = [
            (
                block.id,
                section.id,
                block.kind.value,
                block.source_text,
                int(block.translatable),
            )
            for section in book.sections
            for block in section.blocks
            if block.kind is not BlockKind.IMAGE and block.id not in caption_additions
        ]
        if stored_content != imported_content:
            raise ConflictError("同一源文件的正文结构已变化，需要显式重建")

        stored_by_id = {str(row["id"]): row for row in stored_rows}
        imported_by_id = {
            block.id: (section, block) for section in book.sections for block in section.blocks
        }
        removed_ids = set(stored_by_id) - set(imported_by_id)
        added_ids = set(imported_by_id) - set(stored_by_id)
        if any(
            str(stored_by_id[block_id]["kind"]) != BlockKind.IMAGE.value for block_id in removed_ids
        ):
            raise ConflictError("同一源文件的非图片块已被移除，需要显式重建")
        if any(imported_by_id[block_id][1].kind is not BlockKind.IMAGE
               and block_id not in caption_additions for block_id in added_ids):
            raise ConflictError("同一源文件新增了非图片块，需要显式重建")

        active_job = connection.execute(
            """
            SELECT 1 FROM jobs
            WHERE status IN ('queued', 'running', 'paused')
              AND (
                target_id = ? OR target_id IN (
                    SELECT id FROM sections WHERE book_id = ?
                )
              )
            LIMIT 1
            """,
            (book.id, book.id),
        ).fetchone()
        if active_job is not None:
            raise ConflictError("书中仍有尚未结束的任务，不能刷新图片或表题结构")

        for removed_id in removed_ids:
            protected = connection.execute(
                """
                SELECT
                    EXISTS (
                        SELECT 1 FROM translation_revisions
                        WHERE source_block_id = ?
                    ) AS has_translations,
                    EXISTS (
                        SELECT 1 FROM term_placements
                        WHERE first_source_block_id = ?
                    ) AS has_terms,
                    EXISTS (
                        SELECT 1 FROM term_candidates
                        WHERE evidence_block_id = ?
                    ) AS has_candidates
                """,
                (removed_id, removed_id, removed_id),
            ).fetchone()
            if any(int(protected[key]) for key in protected.keys()):
                raise ConflictError("待替换的图片块已有人工成果引用，不能自动刷新")

        connection.executemany(
            """
            INSERT INTO assets (id, book_id, href, media_type)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                href = excluded.href,
                media_type = excluded.media_type
            """,
            [(asset.id, book.id, asset.href, asset.media_type) for asset in book.assets],
        )
        for section in book.sections:
            connection.execute("UPDATE sections SET word_count = ? WHERE id = ?",
                               (section.word_count, section.id))
            connection.execute(
                "UPDATE source_blocks SET ordinal = -ordinal - 1 WHERE section_id = ?",
                (section.id,),
            )
            for block in section.blocks:
                if block.id in stored_by_id:
                    connection.execute(
                        """
                        UPDATE source_blocks
                        SET ordinal = ?, asset_id = ?
                        WHERE id = ?
                        """,
                        (block.ordinal, block.asset_id, block.id),
                    )
                    continue
                connection.execute(
                    """
                    INSERT INTO source_blocks (
                        id, section_id, ordinal, kind, source_text, translatable,
                        locator_json, asset_id, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        block.id,
                        section.id,
                        block.ordinal,
                        block.kind.value,
                        block.source_text,
                        int(block.translatable),
                        _json(block.locator.as_dict()),
                        block.asset_id,
                        _json(block.metadata),
                    ),
                )

        connection.executemany(
            "DELETE FROM source_blocks WHERE id = ?",
            [(block_id,) for block_id in removed_ids],
        )
        connection.execute(
            """
            DELETE FROM assets
            WHERE book_id = ?
              AND id NOT IN (
                SELECT b.asset_id
                FROM source_blocks b
                JOIN sections s ON s.id = b.section_id
                WHERE s.book_id = ? AND b.asset_id IS NOT NULL
              )
            """,
            (book.id, book.id),
        )
        connection.execute(
            "UPDATE books SET structure_confirmed_at = NULL WHERE id = ?",
            (book.id,),
        )

    def _refresh_term_placements(self, connection: sqlite3.Connection, book_id: str) -> None:
        terms = connection.execute(
            """
            SELECT id, source_term FROM term_decisions
            WHERE book_id = ? AND status = 'active'
            """,
            (book_id,),
        ).fetchall()
        for term in terms:
            term_id = str(term["id"])
            first_block_id = self._first_term_block(connection, book_id, str(term["source_term"]))
            if first_block_id is None:
                connection.execute(
                    "DELETE FROM term_placements WHERE term_decision_id = ?",
                    (term_id,),
                )
                connection.execute(
                    "UPDATE term_decisions SET status = 'needs_review' WHERE id = ?",
                    (term_id,),
                )
                continue
            connection.execute(
                """
                INSERT INTO term_placements (
                    term_decision_id, first_source_block_id, matcher_version, created_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(term_decision_id) DO UPDATE SET
                    first_source_block_id = excluded.first_source_block_id,
                    matcher_version = excluded.matcher_version
                """,
                (term_id, first_block_id, MATCHER_VERSION, _now()),
            )

    def list_books(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT b.*, COUNT(s.id) AS sections_count
                FROM books b
                LEFT JOIN sections s ON s.book_id = b.id
                GROUP BY b.id
                ORDER BY b.imported_at DESC
                """
            ).fetchall()
        return [self._book_dict(row) for row in rows]

    def get_book(self, book_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT b.*, COUNT(s.id) AS sections_count
                FROM books b
                LEFT JOIN sections s ON s.book_id = b.id
                WHERE b.id = ?
                GROUP BY b.id
                """,
                (book_id,),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"书籍不存在：{book_id}")
        return self._book_dict(row)

    def update_book_title(self, book_id: str, title: str, expected_title: str) -> dict[str, Any]:
        """有条件地修改显示/导出书名；源文件和原文块保持不变。"""
        title = title.strip()
        if not title or len(title) > 500 or any(ord(char) < 32 for char in title):
            raise ValueError("书名必须为 1–500 个字符，不能含控制字符")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                "SELECT title FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            if current is None:
                raise NotFoundError(f"书籍不存在：{book_id}")
            if str(current["title"]) != expected_title:
                raise ConflictError("书名已经变化，请重新读取后再修改")
            active = connection.execute(
                "SELECT 1 FROM jobs j LEFT JOIN sections s ON s.id = j.target_id "
                "WHERE (j.target_id = ? OR s.book_id = ?) "
                "AND j.status IN ('queued', 'running', 'paused') LIMIT 1",
                (book_id, book_id),
            ).fetchone()
            if active is not None:
                raise ConflictError("书籍仍有未结束任务，请在任务结束后修改书名")
            connection.execute("UPDATE books SET title = ? WHERE id = ?", (title, book_id))
        return self.get_book(book_id)

    def list_sections(self, book_id: str) -> list[dict[str, Any]]:
        self.get_book(book_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT s.*,
                       COUNT(b.id) AS blocks_count,
                       SUM(CASE WHEN b.translatable = 1 THEN 1 ELSE 0 END)
                           AS translatable_count,
                       SUM(CASE WHEN b.current_translation_id IS NOT NULL THEN 1 ELSE 0 END)
                           AS translated_count
                FROM sections s
                LEFT JOIN source_blocks b ON b.section_id = s.id
                WHERE s.book_id = ?
                GROUP BY s.id
                ORDER BY s.ordinal
                """,
                (book_id,),
            ).fetchall()
            kind_rows = connection.execute(
                """
                SELECT b.section_id, b.kind, COUNT(*) AS count
                FROM source_blocks b
                JOIN sections s ON s.id = b.section_id
                WHERE s.book_id = ?
                GROUP BY b.section_id, b.kind
                """,
                (book_id,),
            ).fetchall()
            kinds: dict[str, dict[str, int]] = {}
            for row in kind_rows:
                kinds.setdefault(str(row["section_id"]), {})[str(row["kind"])] = int(row["count"])
            sections = [self._section_dict(row, kinds.get(str(row["id"]), {})) for row in rows]
            for section in sections:
                section["translated_title"] = self._translated_section_title(
                    connection,
                    str(section["id"]),
                    str(section["title"]),
                )
        return sections

    def get_section(self, section_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT s.*, b.title AS book_title, b.author AS book_author,
                       b.sample_section_id
                FROM sections s
                JOIN books b ON b.id = s.book_id
                WHERE s.id = ?
                """,
                (section_id,),
            ).fetchone()
            translated_title = (
                self._translated_section_title(
                    connection,
                    section_id,
                    str(row["title"]),
                )
                if row is not None
                else None
            )
        if row is None:
            raise NotFoundError(f"章节不存在：{section_id}")
        result = dict(row)
        result["is_recommended"] = result["sample_section_id"] == section_id
        result["analysis"] = _load_json(result.pop("analysis_json"), None)
        result["translated_title"] = translated_title
        return result

    @staticmethod
    def _translated_section_title(
        connection: sqlite3.Connection,
        section_id: str,
        section_title: str,
    ) -> str | None:
        rows = connection.execute(
            """
            SELECT b.ordinal, b.source_text, r.target_text
            FROM source_blocks b
            JOIN translation_revisions r ON r.id = b.current_translation_id
            WHERE b.section_id = ?
              AND (
                b.ordinal < 8
                OR b.kind = 'heading'
                OR json_extract(b.metadata_json, '$.structural_role') = 'heading'
              )
            ORDER BY b.ordinal
            """,
            (section_id,),
        ).fetchall()
        normalized_section_title = _normalized_title(section_title)
        matches: list[tuple[int, float, int, str]] = []
        for row in rows:
            source_title = _normalized_title(str(row["source_text"]))
            if not source_title or not normalized_section_title:
                continue
            if source_title == normalized_section_title:
                match_level = 2
            elif (
                source_title in normalized_section_title or normalized_section_title in source_title
            ):
                match_level = 1
            else:
                continue
            translated_title = " ".join(str(row["target_text"]).split())
            if not translated_title:
                continue
            overlap = min(len(source_title), len(normalized_section_title)) / max(
                len(source_title), len(normalized_section_title)
            )
            matches.append((match_level, overlap, -int(row["ordinal"]), translated_title))
        return max(matches)[-1] if matches else None

    def set_section_analysis(self, section_id: str, analysis: Mapping[str, Any]) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE sections SET analysis_json = ? WHERE id = ?",
                (_json(analysis), section_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"章节不存在：{section_id}")

    def get_section_blocks(self, section_id: str) -> list[dict[str, Any]]:
        self.get_section(section_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT b.*, r.target_text, r.revision, r.risk_json,
                       r.source AS translation_source
                FROM source_blocks b
                LEFT JOIN translation_revisions r ON r.id = b.current_translation_id
                WHERE b.section_id = ?
                ORDER BY b.ordinal
                """,
                (section_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            block = dict(row)
            block["translatable"] = bool(block["translatable"])
            block["locator"] = _load_json(block.pop("locator_json"), {})
            block["metadata"] = _load_json(block.pop("metadata_json"), {})
            block["risk"] = _load_json(block.pop("risk_json"), [])
            metadata_risks = block["metadata"].get("risks")
            if isinstance(metadata_risks, list):
                block["risk"].extend(str(risk) for risk in metadata_risks)
            block["translated_text"] = block.pop("target_text")
            inline_refs = block["metadata"].get("inline_refs")
            if inline_refs and block["translated_text"]:
                missing_tokens = [
                    str(ref["token"])
                    for ref in inline_refs
                    if isinstance(ref, Mapping)
                    and ref.get("token")
                    and str(ref["token"]) not in str(block["translated_text"])
                ]
                if missing_tokens:
                    block["risk"].append("历史译文尚未结构化脚注位置；显示时使用兼容模式")
            inline_math_spans = block["metadata"].get("inline_math_spans")
            if inline_math_spans and block["translated_text"]:
                missing_math_tokens = [
                    str(span["token"])
                    for span in inline_math_spans
                    if isinstance(span, Mapping)
                    and span.get("token")
                    and str(span["token"]) not in str(block["translated_text"])
                ]
                if missing_math_tokens:
                    block["risk"].append("历史译文尚未结构化公式位置；请重新翻译本段")
            table_math_spans = block["metadata"].get("table_math_spans")
            if table_math_spans and block["translated_text"]:
                missing_table_math_tokens = [
                    str(span["token"])
                    for span in table_math_spans
                    if isinstance(span, Mapping)
                    and span.get("scope") == "cell"
                    and span.get("token")
                    and str(span["token"]) not in str(block["translated_text"])
                ]
                if missing_table_math_tokens:
                    block["risk"].append("历史译文尚未结构化表格公式位置；请重新翻译本表格")
            block["translation_revision_id"] = block.pop("current_translation_id", None)
            result.append(block)
        return result

    def add_annotation(
        self,
        book_id: str,
        *,
        segments: Sequence[Mapping[str, object]],
        note: str,
    ) -> dict[str, Any]:
        if len(note) > 20_000:
            raise ValueError("笔记不能超过 20000 个字符")

        annotation_id = uuid.uuid4().hex
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            section_id, selected_text, validated = self._validate_annotation_segments(
                connection, book_id, segments
            )
            fingerprint = _annotation_selection_fingerprint(validated)
            duplicate = connection.execute(
                """
                SELECT 1 FROM annotations
                WHERE section_id = ? AND selection_fingerprint = ?
                LIMIT 1
                """,
                (section_id, fingerprint),
            ).fetchone()
            if duplicate is not None:
                raise ConflictError("这段文字已经有完全相同的标记")
            connection.execute(
                """
                INSERT INTO annotations (
                    id, section_id, selected_text, selection_fingerprint,
                    note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    annotation_id,
                    section_id,
                    selected_text,
                    fingerprint,
                    note.strip(),
                    now,
                    now,
                ),
            )
            connection.executemany(
                """
                INSERT INTO annotation_segments (
                    annotation_id, ordinal, source_block_id,
                    translation_revision_id, start_offset, end_offset, selected_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        annotation_id,
                        ordinal,
                        segment["source_block_id"],
                        segment["translation_revision_id"],
                        segment["start_offset"],
                        segment["end_offset"],
                        segment["selected_text"],
                    )
                    for ordinal, segment in enumerate(validated)
                ],
            )
            return self._get_annotation(connection, annotation_id)

    @staticmethod
    def _validate_annotation_segments(
        connection: sqlite3.Connection,
        book_id: str,
        segments: Sequence[Mapping[str, object]],
    ) -> tuple[str, str, list[dict[str, object]]]:
        if not segments:
            raise ValueError("标记至少需要一个文字片段")

        normalized: list[dict[str, object]] = []
        for segment in segments:
            source_block_id = segment.get("source_block_id")
            translation_revision_id = segment.get("translation_revision_id")
            start_offset = segment.get("start_offset")
            end_offset = segment.get("end_offset")
            selected_text = segment.get("selected_text")
            if not isinstance(source_block_id, str) or not source_block_id:
                raise ValueError("source_block_id 必须是非空字符串")
            if isinstance(translation_revision_id, bool) or not isinstance(
                translation_revision_id, int
            ):
                raise ValueError("translation_revision_id 必须是整数")
            if isinstance(start_offset, bool) or not isinstance(start_offset, int):
                raise ValueError("start_offset 必须是整数")
            if isinstance(end_offset, bool) or not isinstance(end_offset, int):
                raise ValueError("end_offset 必须是整数")
            if start_offset < 0 or end_offset <= start_offset:
                raise ValueError("选择范围必须从前向后且不能为空")
            if not isinstance(selected_text, str) or not selected_text.strip():
                raise ValueError("所选文字不能为空")
            normalized.append(
                {
                    "source_block_id": source_block_id,
                    "translation_revision_id": translation_revision_id,
                    "start_offset": start_offset,
                    "end_offset": end_offset,
                    "selected_text": selected_text,
                }
            )

        selected_text = "\n\n".join(str(segment["selected_text"]) for segment in normalized)
        if len(selected_text) > 4_000:
            raise ValueError("所选文字不能超过 4000 个字符")

        block_ids = [str(segment["source_block_id"]) for segment in normalized]
        placeholders = ",".join("?" for _ in block_ids)
        # 只有占位符数量由片段数生成；所有块 ID 仍通过 SQLite 参数绑定。
        block_query = f"""
            SELECT b.id, b.section_id, b.ordinal, b.current_translation_id,
                   r.target_text, s.book_id
            FROM source_blocks b
            JOIN sections s ON s.id = b.section_id
            LEFT JOIN translation_revisions r ON r.id = b.current_translation_id
            WHERE b.id IN ({placeholders})
            """  # noqa: S608
        rows = connection.execute(block_query, block_ids).fetchall()
        blocks = {str(row["id"]): row for row in rows}
        section_id: str | None = None
        previous_ordinal = -1
        for segment in normalized:
            block = blocks.get(str(segment["source_block_id"]))
            if block is None or str(block["book_id"]) != book_id:
                raise NotFoundError("标记的段落不属于这本书")
            current_section_id = str(block["section_id"])
            if section_id is None:
                section_id = current_section_id
            elif current_section_id != section_id:
                raise ValueError("一条标记不能跨越多个章节")
            block_ordinal = int(block["ordinal"])
            if block_ordinal <= previous_ordinal:
                raise ValueError("标记片段必须按正文顺序排列且不能重复")
            previous_ordinal = block_ordinal
            if block["current_translation_id"] is None:
                raise ConflictError("只能标记已有译文")
            if int(block["current_translation_id"]) != cast(
                int, segment["translation_revision_id"]
            ):
                raise ConflictError("译文已经更新，请重新选择要标记的文字")
            if _utf16_slice(
                str(block["target_text"]),
                cast(int, segment["start_offset"]),
                cast(int, segment["end_offset"]),
            ) != str(segment["selected_text"]):
                raise ValueError("选择范围与当前译文不匹配")

        if section_id is None:
            raise ValueError("标记至少需要一个文字片段")
        return section_id, selected_text, normalized

    def list_annotations(self, book_id: str) -> list[dict[str, Any]]:
        self.get_book(book_id)
        with self._connect() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                f"{_ANNOTATION_SELECT} WHERE s.book_id = ? "
                "ORDER BY s.ordinal, first_block.ordinal, first_segment.start_offset",
                (book_id,),
            ).fetchall()
            return [self._annotation_dict(connection, row) for row in rows]

    def list_section_annotations(self, section_id: str) -> list[dict[str, Any]]:
        self.get_section(section_id)
        with self._connect() as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                f"{_ANNOTATION_SELECT} WHERE s.id = ? "
                "ORDER BY first_block.ordinal, first_segment.start_offset",
                (section_id,),
            ).fetchall()
            return [self._annotation_dict(connection, row) for row in rows]

    def update_annotation(self, annotation_id: str, note: str) -> dict[str, Any]:
        if len(note) > 20_000:
            raise ValueError("笔记不能超过 20000 个字符")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE annotations SET note = ?, updated_at = ? WHERE id = ?",
                (note.strip(), _now(), annotation_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"标记不存在：{annotation_id}")
            return self._get_annotation(connection, annotation_id)

    def delete_annotation(self, annotation_id: str) -> None:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
            if cursor.rowcount != 1:
                raise NotFoundError(f"标记不存在：{annotation_id}")

    def get_reading_progress(self, book_id: str) -> dict[str, Any] | None:
        self.get_book(book_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT book_id, section_id, block_id, scroll_ratio, updated_at
                FROM reading_progress
                WHERE book_id = ?
                """,
                (book_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def save_reading_progress(
        self,
        book_id: str,
        section_id: str,
        *,
        block_id: str | None = None,
        scroll_ratio: float = 0.0,
    ) -> dict[str, Any]:
        self.get_book(book_id)
        clamped_ratio = max(0.0, min(1.0, float(scroll_ratio)))
        cleaned_block_id = (
            block_id.strip() if isinstance(block_id, str) and block_id.strip() else None
        )
        now = _now()
        with self._connect() as connection:
            sec = connection.execute(
                "SELECT id FROM sections WHERE id = ? AND book_id = ?",
                (section_id, book_id),
            ).fetchone()
            if sec is None:
                raise NotFoundError(f"章节不属于该书：{section_id}")
            connection.execute(
                """
                INSERT INTO reading_progress (
                    book_id, section_id, block_id, scroll_ratio, updated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    section_id = excluded.section_id,
                    block_id = excluded.block_id,
                    scroll_ratio = excluded.scroll_ratio,
                    updated_at = excluded.updated_at
                """,
                (book_id, section_id, cleaned_block_id, clamped_ratio, now),
            )
            return {
                "book_id": book_id,
                "section_id": section_id,
                "block_id": cleaned_block_id,
                "scroll_ratio": clamped_ratio,
                "updated_at": now,
            }

    @staticmethod
    def _get_annotation(connection: sqlite3.Connection, annotation_id: str) -> dict[str, Any]:
        row = connection.execute(
            f"{_ANNOTATION_SELECT} WHERE a.id = ?", (annotation_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"标记不存在：{annotation_id}")
        return Storage._annotation_dict(connection, row)

    @staticmethod
    def _annotation_dict(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        segment_rows = connection.execute(
            """
            SELECT g.ordinal, g.source_block_id, g.translation_revision_id,
                   g.start_offset, g.end_offset, g.selected_text,
                   b.section_id,
                   (b.current_translation_id = g.translation_revision_id)
                       AS anchored_to_current_translation
            FROM annotation_segments g
            JOIN source_blocks b ON b.id = g.source_block_id
            WHERE g.annotation_id = ?
            ORDER BY g.ordinal
            """,
            (result["id"],),
        ).fetchall()
        if not segment_rows:
            raise StorageError(f"标记缺少锚点：{result['id']}")
        for expected_ordinal, segment in enumerate(segment_rows):
            if int(segment["ordinal"]) != expected_ordinal:
                raise StorageError(f"标记锚点顺序不连续：{result['id']}")
            if str(segment["section_id"]) != str(result["section_id"]):
                raise StorageError(f"标记锚点跨越章节：{result['id']}")
        segments = [
            {
                "source_block_id": str(segment["source_block_id"]),
                "translation_revision_id": segment["translation_revision_id"],
                "start_offset": int(segment["start_offset"]),
                "end_offset": int(segment["end_offset"]),
                "selected_text": str(segment["selected_text"]),
            }
            for segment in segment_rows
        ]
        selected_text = "\n\n".join(segment["selected_text"] for segment in segments)
        if selected_text != result["selected_text"]:
            raise StorageError(f"标记全文与锚点快照不一致：{result['id']}")
        result["segments"] = segments
        result["anchored_to_current_translation"] = bool(segment_rows) and all(
            bool(segment["anchored_to_current_translation"]) for segment in segment_rows
        )
        return result

    def confirm_structure(self, book_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE books SET structure_confirmed_at = ? WHERE id = ?",
                (_now(), book_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"书籍不存在：{book_id}")
        return self.get_book(book_id)

    def set_sample_section(self, book_id: str, section_id: str) -> None:
        with self._connect() as connection:
            belongs = connection.execute(
                "SELECT 1 FROM sections WHERE id = ? AND book_id = ?",
                (section_id, book_id),
            ).fetchone()
            if belongs is None:
                raise ConflictError("推荐样章不属于这本书")
            connection.execute(
                "UPDATE books SET sample_section_id = ? WHERE id = ?",
                (section_id, book_id),
            )

    def add_translation_batch(
        self,
        section_id: str,
        translations: Sequence[Mapping[str, str]],
        *,
        source: str,
        profile_version: str,
        risks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        require_complete: bool = True,
    ) -> dict[str, int]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._add_translation_batch(
                connection,
                section_id,
                translations,
                source=source,
                profile_version=profile_version,
                risks=risks,
                require_complete=require_complete,
            )

    def complete_translation_job(
        self,
        job_id: str,
        translations: Sequence[Mapping[str, str]],
        *,
        analysis: Mapping[str, Any],
        source: str,
        profile_version: str,
        risks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, int]:
        """原子保存完整章节译文、章节分析并完成对应任务。"""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute(
                """
                SELECT kind, target_id, status, state_json
                FROM jobs WHERE id = ?
                """,
                (job_id,),
            ).fetchone()
            if job is None:
                raise NotFoundError(f"任务不存在：{job_id}")
            if job["kind"] != "translate_section":
                raise ConflictError("只有章节翻译任务可以保存章节译文")
            if job["status"] != "running":
                raise ConflictError(f"翻译任务必须处于运行中：{job['status']}")

            section_id = str(job["target_id"])
            state = _load_json(job["state_json"], {})
            missing_only = state.get("mode") == "missing"
            if missing_only:
                selected = state.get("missing_block_ids")
                supplied = [item["source_block_id"] for item in translations]
                if not isinstance(selected, list) or supplied != selected:
                    raise ConflictError("补译结果与原任务的缺失块清单不一致")
                current = connection.execute(
                    "SELECT id FROM source_blocks WHERE section_id = ? "
                    "AND translatable = 1 AND current_translation_id IS NULL ORDER BY ordinal",
                    (section_id,),
                ).fetchall()
                if not set(selected).issubset({str(row["id"]) for row in current}):
                    raise ConflictError("补译块已有新修订，拒绝覆盖；请重新读取状态")
            revisions = self._add_translation_batch(
                connection,
                section_id,
                translations,
                source=source,
                profile_version=profile_version,
                risks=risks,
                require_complete=not missing_only,
            )
            if not missing_only:
                section_cursor = connection.execute(
                    "UPDATE sections SET analysis_json = ? WHERE id = ?",
                    (_json(analysis), section_id),
                )
                if section_cursor.rowcount != 1:
                    raise NotFoundError(f"章节不存在：{section_id}")
            else:
                # 补译摘要不能替代整章摘要，但补译发现的疑点仍必须进入复核。
                row = connection.execute("SELECT analysis_json FROM sections WHERE id = ?",
                                         (section_id,)).fetchone()
                merged = _load_json(row["analysis_json"], {}) if row is not None else {}
                changed = False
                for key in ("open_questions", "glossary_candidates"):
                    additions = analysis.get(key)
                    if isinstance(additions, list) and additions:
                        existing = merged.get(key, [])
                        merged[key] = list(existing) if isinstance(existing, list) else []
                        for item in additions:
                            if item not in merged[key]:
                                merged[key].append(item)
                        changed = True
                if changed:
                    connection.execute("UPDATE sections SET analysis_json = ? WHERE id = ?",
                                       (_json(merged), section_id))
            job_cursor = connection.execute(
                """
                UPDATE jobs
                SET status = 'completed', progress = 100, error = NULL, updated_at = ?
                WHERE id = ? AND kind = 'translate_section' AND status = 'running'
                """,
                (_now(), job_id),
            )
            if job_cursor.rowcount != 1:
                raise ConflictError("翻译任务状态已变化，无法完成")
            connection.execute(
                """
                DELETE FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ?
                """,
                (job_id, section_id),
            )
            return revisions

    @staticmethod
    def _add_translation_batch(
        connection: sqlite3.Connection,
        section_id: str,
        translations: Sequence[Mapping[str, str]],
        *,
        source: str,
        profile_version: str,
        risks: Mapping[str, Sequence[Mapping[str, Any]]] | None,
        require_complete: bool,
    ) -> dict[str, int]:
        block_ids = [item["source_block_id"] for item in translations]
        if len(block_ids) != len(set(block_ids)):
            raise ConflictError("翻译批次包含重复块 ID")

        rows = connection.execute(
            """
            SELECT id, kind FROM source_blocks
            WHERE section_id = ? AND translatable = 1
            ORDER BY ordinal
            """,
            (section_id,),
        ).fetchall()
        expected_kinds = {str(row["id"]): str(row["kind"]) for row in rows}
        expected = set(expected_kinds)
        supplied = set(block_ids)
        if require_complete and supplied != expected:
            missing = sorted(expected - supplied)
            unknown = sorted(supplied - expected)
            raise ConflictError(f"翻译块集合不完整；缺少 {len(missing)}，未知 {len(unknown)}")
        if not supplied.issubset(expected):
            raise ConflictError("翻译批次包含未知或不可翻译的块")

        revisions: dict[str, int] = {}
        for item in translations:
            block_id = item["source_block_id"]
            raw_target = item["translated_text"]
            target_text = (
                raw_target.rstrip("\r\n")
                if expected_kinds[block_id] == "table"
                else raw_target.strip()
            )
            if not target_text.strip():
                raise ConflictError(f"译文为空：{block_id}")
            row = connection.execute(
                """
                SELECT COALESCE(MAX(revision), 0) + 1 AS next_revision
                FROM translation_revisions WHERE source_block_id = ?
                """,
                (block_id,),
            ).fetchone()
            revision = int(row["next_revision"])
            cursor = connection.execute(
                """
                INSERT INTO translation_revisions (
                    source_block_id, revision, target_text, source,
                    profile_version, risk_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    block_id,
                    revision,
                    target_text,
                    source,
                    profile_version,
                    _json(list((risks or {}).get(block_id, []))),
                    _now(),
                ),
            )
            connection.execute(
                "UPDATE source_blocks SET current_translation_id = ? WHERE id = ?",
                (cursor.lastrowid, block_id),
            )
            revisions[block_id] = revision
        return revisions

    def get_block_revisions(self, block_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM source_blocks WHERE id = ?", (block_id,)
            ).fetchone()
            if exists is None:
                raise NotFoundError(f"原文块不存在：{block_id}")
            rows = connection.execute(
                """
                SELECT id, revision, target_text, source, profile_version, risk_json, created_at
                FROM translation_revisions
                WHERE source_block_id = ? ORDER BY revision DESC
                """,
                (block_id,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["risk"] = _load_json(item.pop("risk_json"), [])
            result.append(item)
        return result

    def list_terms(self, book_id: str) -> list[dict[str, Any]]:
        self.get_book(book_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT t.id, t.source_term, t.target_term, t.note, t.version,
                       t.status, t.created_at, p.first_source_block_id,
                       s.id AS first_section_id, s.ordinal AS first_section_ordinal,
                       b.ordinal AS first_block_ordinal,
                       b.source_text AS first_source_text
                FROM term_decisions t
                LEFT JOIN term_placements p ON p.term_decision_id = t.id
                LEFT JOIN source_blocks b ON b.id = p.first_source_block_id
                LEFT JOIN sections s ON s.id = b.section_id
                WHERE t.book_id = ? ORDER BY t.version DESC
                """,
                (book_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_term(
        self, book_id: str, source_term: str, target_term: str, note: str = ""
    ) -> dict[str, Any]:
        self.get_book(book_id)
        source_term = source_term.strip()
        target_term = target_term.strip()
        if not source_term or not target_term:
            raise ConflictError("原术语和目标译法不能为空")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            term_id = self._insert_term_decision(
                connection,
                book_id=book_id,
                source_term=source_term,
                target_term=target_term,
                note=note.strip(),
            )
        return next(term for term in self.list_terms(book_id) if term["id"] == term_id)

    def add_book_analysis(
        self,
        book_id: str,
        analysis: Mapping[str, Any],
        candidates: Sequence[Mapping[str, str]],
        *,
        source: str,
        profile_version: str,
    ) -> dict[str, Any]:
        self.get_book(book_id)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 AS revision "
                "FROM book_analysis_revisions WHERE book_id = ?",
                (book_id,),
            ).fetchone()
            revision = int(row["revision"])
            now = _now()
            cursor = connection.execute(
                """
                INSERT INTO book_analysis_revisions (
                    book_id, revision, analysis_json, source, profile_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (book_id, revision, _json(analysis), source, profile_version, now),
            )
            if cursor.lastrowid is None:
                raise StorageError("整书分析没有生成持久化 ID")
            analysis_id = int(cursor.lastrowid)
            connection.execute(
                "UPDATE term_candidates SET status = 'superseded' "
                "WHERE book_id = ? AND status = 'pending'",
                (book_id,),
            )
            for candidate in candidates:
                evidence_block_id = candidate["evidence_block_id"]
                belongs = connection.execute(
                    """
                    SELECT 1 FROM source_blocks b
                    JOIN sections s ON s.id = b.section_id
                    WHERE b.id = ? AND s.book_id = ?
                    """,
                    (evidence_block_id, book_id),
                ).fetchone()
                if belongs is None:
                    raise ConflictError("术语候选的证据块不属于这本书")
                connection.execute(
                    """
                    INSERT INTO term_candidates (
                        id, book_id, analysis_revision_id, source_term, target_term,
                        evidence_block_id, rationale, priority, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        book_id,
                        analysis_id,
                        candidate["source_term"],
                        candidate["target_term"],
                        evidence_block_id,
                        candidate["rationale"],
                        candidate["priority"],
                        now,
                    ),
                )
        result = self.latest_book_analysis(book_id)
        if result is None:
            raise StorageError("整书分析写入后无法读取")
        return result

    def get_latest_book_analysis(self, book_id: str) -> dict[str, Any] | None:
        self.get_book(book_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, revision, analysis_json, source, profile_version, created_at
                FROM book_analysis_revisions
                WHERE book_id = ? ORDER BY revision DESC LIMIT 1
                """,
                (book_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["analysis"] = _load_json(result.pop("analysis_json"), {})
        result["candidates"] = self.list_term_candidates(
            book_id, analysis_revision_id=int(result["id"])
        )
        return result

    def latest_book_analysis(self, book_id: str) -> dict[str, Any] | None:
        stored = self.get_latest_book_analysis(book_id)
        if stored is None:
            return None
        analysis = stored.pop("analysis")
        result = dict(analysis) if isinstance(analysis, Mapping) else {}
        result.update(stored)
        return result

    def list_term_candidates(
        self,
        book_id: str,
        *,
        status: str | None = None,
        analysis_revision_id: int | None = None,
    ) -> list[dict[str, Any]]:
        self.get_book(book_id)
        clauses = ["c.book_id = ?"]
        parameters: list[object] = [book_id]
        if status is not None:
            clauses.append("c.status = ?")
            parameters.append(status)
        if analysis_revision_id is not None:
            clauses.append("c.analysis_revision_id = ?")
            parameters.append(analysis_revision_id)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT c.*, a.revision AS analysis_revision,
                       s.id AS evidence_section_id, s.title AS evidence_section_title,
                       b.ordinal AS evidence_block_ordinal,
                       b.source_text AS evidence_source_text
                FROM term_candidates c
                JOIN book_analysis_revisions a ON a.id = c.analysis_revision_id
                JOIN source_blocks b ON b.id = c.evidence_block_id
                JOIN sections s ON s.id = b.section_id
                WHERE {" AND ".join(clauses)}
                ORDER BY CASE c.priority WHEN 'high' THEN 0 ELSE 1 END,
                         c.created_at, c.source_term
                """,  # noqa: S608 - clauses 仅由固定字符串组成
                parameters,
            ).fetchall()
        result = []
        for row in rows:
            candidate = dict(row)
            candidate["note"] = candidate["rationale"]
            result.append(candidate)
        return result

    def update_term_candidate(self, candidate_id: str, target_term: str) -> dict[str, Any]:
        target_term = self._candidate_target_term(target_term)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            candidate = connection.execute(
                "SELECT book_id, status FROM term_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            if candidate is None:
                raise NotFoundError(f"术语候选不存在：{candidate_id}")
            if candidate["status"] != "pending":
                raise ConflictError(f"术语候选当前不能修改：{candidate['status']}")
            connection.execute(
                "UPDATE term_candidates SET target_term = ? WHERE id = ?",
                (target_term, candidate_id),
            )
            book_id = str(candidate["book_id"])
        return next(
            candidate
            for candidate in self.list_term_candidates(book_id)
            if candidate["id"] == candidate_id
        )

    def confirm_term_candidate(
        self, candidate_id: str, *, target_term: str | None = None
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            candidate = connection.execute(
                "SELECT * FROM term_candidates WHERE id = ?", (candidate_id,)
            ).fetchone()
            if candidate is None:
                raise NotFoundError(f"术语候选不存在：{candidate_id}")
            if candidate["status"] != "pending":
                raise ConflictError(f"术语候选当前不能确认：{candidate['status']}")
            confirmed_target_term = (
                str(candidate["target_term"])
                if target_term is None
                else self._candidate_target_term(target_term)
            )
            term_id = self._insert_term_decision(
                connection,
                book_id=str(candidate["book_id"]),
                source_term=str(candidate["source_term"]),
                target_term=confirmed_target_term,
                note=str(candidate["rationale"]),
            )
            connection.execute(
                """
                UPDATE term_candidates
                SET target_term = ?, status = 'confirmed',
                    term_decision_id = ?, decided_at = ?
                WHERE id = ?
                """,
                (confirmed_target_term, term_id, _now(), candidate_id),
            )
            book_id = str(candidate["book_id"])
        return next(term for term in self.list_terms(book_id) if term["id"] == term_id)

    def confirm_term_candidates(
        self,
        book_id: str,
        candidates: Sequence[Mapping[str, str]],
    ) -> list[dict[str, Any]]:
        """在一个事务中确认一批候选，并采用调用方当前编辑框中的译法。"""

        self.get_book(book_id)
        candidate_ids = [str(candidate.get("id", "")) for candidate in candidates]
        if not candidate_ids:
            return []
        if any(not candidate_id for candidate_id in candidate_ids):
            raise ConflictError("术语候选 ID 不能为空")
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ConflictError("批量确认包含重复的术语候选")

        target_terms = [
            self._candidate_target_term(str(candidate.get("target_term", "")))
            for candidate in candidates
        ]
        term_ids: list[str] = []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in candidate_ids)
            rows = connection.execute(
                f"SELECT * FROM term_candidates WHERE id IN ({placeholders})",  # noqa: S608
                candidate_ids,
            ).fetchall()
            by_id = {str(row["id"]): row for row in rows}
            if len(by_id) != len(candidate_ids):
                raise NotFoundError("批量确认中包含不存在的术语候选")

            for candidate_id, target_term in zip(candidate_ids, target_terms, strict=True):
                candidate = by_id[candidate_id]
                if str(candidate["book_id"]) != book_id:
                    raise ConflictError("术语候选不属于这本书")
                if candidate["status"] != "pending":
                    raise ConflictError(f"术语候选当前不能确认：{candidate['status']}")
                term_id = self._insert_term_decision(
                    connection,
                    book_id=book_id,
                    source_term=str(candidate["source_term"]),
                    target_term=target_term,
                    note=str(candidate["rationale"]),
                )
                connection.execute(
                    """
                    UPDATE term_candidates
                    SET target_term = ?, status = 'confirmed',
                        term_decision_id = ?, decided_at = ?
                    WHERE id = ?
                    """,
                    (target_term, term_id, _now(), candidate_id),
                )
                term_ids.append(term_id)

        terms_by_id = {term["id"]: term for term in self.list_terms(book_id)}
        return [terms_by_id[term_id] for term_id in term_ids]

    @staticmethod
    def _candidate_target_term(target_term: str) -> str:
        target_term = target_term.strip()
        if not target_term:
            raise ConflictError("候选译法不能为空")
        return target_term

    def _insert_term_decision(
        self,
        connection: sqlite3.Connection,
        *,
        book_id: str,
        source_term: str,
        target_term: str,
        note: str,
    ) -> str:
        first_block_id = self._first_term_block(connection, book_id, source_term)
        if first_block_id is None:
            raise ConflictError(f"原文中找不到术语：{source_term}")
        connection.execute(
            """
            UPDATE term_decisions SET status = 'superseded'
            WHERE book_id = ? AND status = 'active' AND lower(source_term) = lower(?)
            """,
            (book_id, source_term),
        )
        row = connection.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS version FROM term_decisions WHERE book_id = ?",
            (book_id,),
        ).fetchone()
        term_id = uuid.uuid4().hex
        now = _now()
        connection.execute(
            """
            INSERT INTO term_decisions (
                id, book_id, source_term, target_term, note, version, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
            """,
            (term_id, book_id, source_term, target_term, note, int(row["version"]), now),
        )
        connection.execute(
            """
            INSERT INTO term_placements (
                term_decision_id, first_source_block_id, matcher_version, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            (term_id, first_block_id, MATCHER_VERSION, now),
        )
        return term_id

    @staticmethod
    def _first_term_block(
        connection: sqlite3.Connection, book_id: str, source_term: str
    ) -> str | None:
        pattern = source_term_pattern(source_term)
        rows = connection.execute(
            """
            SELECT b.id, b.source_text, b.metadata_json
            FROM source_blocks b JOIN sections s ON s.id = b.section_id
            WHERE s.book_id = ? AND b.translatable = 1
            ORDER BY CASE WHEN s.role = 'body' THEN 0 ELSE 1 END,
                     s.ordinal,
                     b.ordinal
            """,
            (book_id,),
        ).fetchall()
        for row in rows:
            metadata = _load_json(row["metadata_json"], {})
            tokenized_source = (
                metadata.get("inline_source_text") if isinstance(metadata, Mapping) else None
            )
            searchable_text = (
                re.sub(r"\[\[(?:code|math):[^\]]+\]\]", "", tokenized_source)
                if isinstance(tokenized_source, str)
                else str(row["source_text"])
            )
            if pattern.search(searchable_text):
                return str(row["id"])
        return None

    def get_asset(self, asset_id: str) -> dict[str, str]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT a.id, a.href, a.media_type, b.source_path
                FROM assets a JOIN books b ON b.id = a.book_id
                WHERE a.id = ?
                """,
                (asset_id,),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"图片资产不存在：{asset_id}")
        return {key: str(row[key]) for key in row.keys()}

    def create_job(self, section_id: str, kind: str = "translate_section") -> str:
        section = self.get_section(section_id)
        book = self.get_book(str(section["book_id"]))
        if not book["structure_confirmed"]:
            raise ConflictError("请先确认目录结构，再创建翻译任务")
        job_id = uuid.uuid4().hex
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            pending = connection.execute(
                "SELECT state_json FROM jobs WHERE target_id = ? "
                "AND status IN ('queued', 'running', 'paused')", (section_id,),
            ).fetchall()
            if any(_load_json(row["state_json"], {}).get("mode") == "missing" for row in pending):
                raise ConflictError("本章已有补译任务尚未结束")
            if kind == "translate_section":
                active_book_job = connection.execute(
                    """
                    SELECT 1 FROM jobs
                    WHERE kind = 'translate_book' AND target_id = ?
                      AND status IN ('queued', 'running', 'paused')
                    LIMIT 1
                    """,
                    (book["id"],),
                ).fetchone()
                if active_book_job is not None:
                    raise ConflictError("整书翻译正在进行，不能同时单独翻译章节")
            connection.execute(
                """
                INSERT INTO jobs (
                    id, kind, target_id, status, progress, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', 0, ?, ?)
                """,
                (job_id, kind, section_id, now, now),
            )
        return job_id

    def create_missing_translation_job(self, section_id: str) -> str:
        """冻结缺失块清单，恢复时沿用原清单；已有译文永不写入此任务。"""
        section = self.get_section(section_id)
        book_id = str(section["book_id"])
        job_id = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            confirmed = connection.execute(
                "SELECT structure_confirmed_at FROM books WHERE id = ?", (book_id,),
            ).fetchone()
            if confirmed is None or not confirmed[0]:
                raise ConflictError("请先确认目录结构，再补译缺失块")
            active = connection.execute(
                "SELECT 1 FROM jobs WHERE status IN ('queued','running','paused') "
                "AND (target_id = ? OR target_id IN "
                "(SELECT id FROM sections WHERE book_id = ?)) LIMIT 1", (book_id, book_id),
            ).fetchone()
            if active is not None:
                raise ConflictError("书中已有任务尚未结束，优先恢复原任务")
            rows = connection.execute(
                "SELECT id FROM source_blocks WHERE section_id = ? AND translatable = 1 "
                "AND current_translation_id IS NULL ORDER BY ordinal", (section_id,),
            ).fetchall()
            if not rows:
                raise ConflictError("本章没有缺失译文，无需创建补译任务")
            state = {"mode": "missing", "missing_block_ids": [str(row["id"]) for row in rows]}
            now = _now()
            connection.execute(
                "INSERT INTO jobs (id,kind,target_id,status,state_json,created_at,updated_at) "
                "VALUES (?,'translate_section',?,'queued',?,?,?)",
                (job_id, section_id, _json(state), now, now),
            )
        return job_id

    def create_book_analysis_job(self, book_id: str) -> str:
        book = self.get_book(book_id)
        if not book["structure_confirmed"]:
            raise ConflictError("请先确认目录结构，再分析全书")
        job_id = uuid.uuid4().hex
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            running = connection.execute(
                """
                SELECT id FROM jobs
                WHERE kind = 'analyse_book' AND target_id = ?
                  AND status IN ('queued', 'running')
                """,
                (book_id,),
            ).fetchone()
            if running is not None:
                raise ConflictError("这本书已经有一个整书分析任务在运行")
            connection.execute(
                """
                INSERT INTO jobs (
                    id, kind, target_id, status, progress, created_at, updated_at
                ) VALUES (?, 'analyse_book', ?, 'queued', 0, ?, ?)
                """,
                (job_id, book_id, now, now),
            )
        return job_id

    def create_book_translation_job(self, book_id: str) -> str:
        book = self.get_book(book_id)
        if not book["structure_confirmed"]:
            raise ConflictError("请先确认目录结构，再创建整书翻译任务")
        if self.get_latest_book_analysis(book_id) is None:
            raise ConflictError("请先完成整书翻译前分析")
        sample_section_id = book.get("sample_section_id")
        if not sample_section_id:
            raise ConflictError("请先推荐并翻译样章")

        sections = self.list_sections(book_id)
        sample = next(
            (section for section in sections if section["id"] == sample_section_id),
            None,
        )
        if sample is None or sample["translation_status"] != "translated":
            raise ConflictError("请先完成推荐样章的翻译并确认效果")
        pending = self.list_term_candidates(book_id, status="pending")
        if pending:
            raise ConflictError("请先确认全部待确认术语")

        section_ids = [
            str(section["id"])
            for section in sections
            if int(section.get("translatable_count") or 0) > 0
        ]
        if not section_ids:
            raise ConflictError("这本书没有可翻译章节")

        job_id = uuid.uuid4().hex
        now = _now()
        state = {
            "section_ids": section_ids,
            "completed_section_ids": [],
            "next_index": 0,
            "total_sections": len(section_ids),
            "current_section_id": section_ids[0],
        }
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active = connection.execute(
                """
                SELECT j.id FROM jobs j
                WHERE j.status IN ('queued', 'running', 'paused')
                  AND (
                    (j.kind = 'translate_book' AND j.target_id = ?)
                    OR (
                      j.kind = 'translate_section'
                      AND j.target_id IN (SELECT id FROM sections WHERE book_id = ?)
                    )
                  )
                LIMIT 1
                """,
                (book_id, book_id),
            ).fetchone()
            if active is not None:
                raise ConflictError("这本书已经有翻译任务尚未结束")
            connection.execute(
                """
                INSERT INTO jobs (
                    id, kind, target_id, status, progress, state_json,
                    created_at, updated_at
                ) VALUES (?, 'translate_book', ?, 'queued', 0, ?, ?, ?)
                """,
                (job_id, book_id, _json(state), now, now),
            )
        return job_id

    def latest_book_translation_job(self, book_id: str) -> dict[str, Any] | None:
        self.get_book(book_id)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id FROM jobs
                WHERE kind = 'translate_book' AND target_id = ?
                ORDER BY created_at DESC, rowid DESC LIMIT 1
                """,
                (book_id,),
            ).fetchone()
        return self.get_job(str(row["id"])) if row is not None else None

    def complete_book_translation_section(
        self,
        job_id: str,
        section_id: str,
        translations: Sequence[Mapping[str, str]],
        *,
        analysis: Mapping[str, Any],
        source: str,
        profile_version: str,
        risks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """原子保存整书任务的当前章节，并推进可恢复的整书进度。"""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None:
                raise NotFoundError(f"任务不存在：{job_id}")
            if job["kind"] != "translate_book":
                raise ConflictError("只有整书翻译任务可以推进整书进度")
            if job["status"] != "running":
                raise ConflictError(f"整书翻译任务必须处于运行中：{job['status']}")

            state = _load_json(job["state_json"], {})
            section_ids = state.get("section_ids")
            next_index = state.get("next_index")
            if not isinstance(section_ids, list) or not isinstance(next_index, int):
                raise StorageError("整书翻译任务状态损坏")
            if next_index >= len(section_ids) or section_ids[next_index] != section_id:
                raise ConflictError("提交的章节不是整书任务当前等待的章节")

            self._add_translation_batch(
                connection,
                section_id,
                translations,
                source=source,
                profile_version=profile_version,
                risks=risks,
                require_complete=True,
            )
            section_cursor = connection.execute(
                "UPDATE sections SET analysis_json = ? WHERE id = ? AND book_id = ?",
                (_json(analysis), section_id, job["target_id"]),
            )
            if section_cursor.rowcount != 1:
                raise ConflictError("章节不属于当前整书翻译任务")

            completed = state.get("completed_section_ids")
            completed_ids = list(completed) if isinstance(completed, list) else []
            completed_ids.append(section_id)
            next_index += 1
            total = len(section_ids)
            state.update(
                {
                    "completed_section_ids": completed_ids,
                    "next_index": next_index,
                    "total_sections": total,
                    "current_section_id": (section_ids[next_index] if next_index < total else None),
                }
            )
            completed_all = next_index >= total
            pause_after_section = bool(job["pause_requested"]) and not completed_all
            status = (
                "completed" if completed_all else "paused" if pause_after_section else "running"
            )
            progress = 100 if completed_all else int(next_index * 100 / total)
            connection.execute(
                """
                UPDATE jobs
                SET status = ?, progress = ?, state_json = ?,
                    pause_requested = 0, error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (status, progress, _json(state), _now(), job_id),
            )
            connection.execute(
                """
                DELETE FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ?
                """,
                (job_id, section_id),
            )
        return self.get_job(job_id)

    def claim_next_job(self) -> dict[str, Any] | None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            cursor = connection.execute(
                """
                UPDATE jobs SET status = 'running', updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (_now(), row["id"]),
            )
            if cursor.rowcount != 1:
                return None
            result = dict(row)
            result["status"] = "running"
            return result

    def claim_job(self, job_id: str) -> dict[str, Any]:
        """原子领取指定任务，供前台 CLI 精确运行刚创建的任务。"""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"任务不存在：{job_id}")
            if row["status"] != "queued":
                raise ConflictError(f"任务当前不能运行：{row['status']}")
            cursor = connection.execute(
                """
                UPDATE jobs SET status = 'running', updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (_now(), job_id),
            )
            if cursor.rowcount != 1:
                raise ConflictError("任务状态已经变化，请重新读取后再运行")
            result = dict(row)
            result["status"] = "running"
            return result

    def finish_job(self, job_id: str) -> None:
        self._set_job(job_id, status="completed", progress=100, error=None)

    def fail_job(self, job_id: str, error: str) -> None:
        self._set_job(job_id, status="failed", error=error)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"任务不存在：{job_id}")
        result = dict(row)
        result["pause_requested"] = bool(result["pause_requested"])
        result["state"] = _load_json(result.pop("state_json", None), {})
        return result

    def request_pause(self, job_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute(
                "SELECT kind, status FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if job is None:
                raise NotFoundError(f"任务不存在：{job_id}")
            if job["status"] == "queued":
                cursor = connection.execute(
                    """
                    UPDATE jobs SET status = 'paused', updated_at = ?
                    WHERE id = ? AND status = 'queued'
                    """,
                    (_now(), job_id),
                )
                if cursor.rowcount != 1:
                    raise ConflictError("任务状态已经变化，请重新读取后再暂停")
            elif job["status"] == "running":
                if job["kind"] == "translate_book":
                    cursor = connection.execute(
                        """
                        UPDATE jobs SET pause_requested = 1, updated_at = ?
                        WHERE id = ? AND status = 'running'
                        """,
                        (_now(), job_id),
                    )
                    if cursor.rowcount != 1:
                        raise ConflictError("任务状态已经变化，请重新读取后再暂停")
                else:
                    raise ConflictError(
                        "本章模型请求已经发出，无法安全中断；可等待本章完成后停止后续任务"
                    )
            elif job["status"] != "paused":
                raise ConflictError("只有排队中的任务可以暂停")
        return self.get_job(job_id)

    def resume_job(self, job_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None:
                raise NotFoundError(f"任务不存在：{job_id}")
            expected_status = str(job["status"])
            if expected_status not in {"paused", "failed"}:
                raise ConflictError("只有暂停或失败的任务可以恢复")
            state = _load_json(job["state_json"], {})
            remaining = []
            if job["kind"] == "translate_section" and state.get("mode") != "missing":
                remaining = [str(job["target_id"])]
            elif job["kind"] == "translate_book":
                remaining = state.get("section_ids", [])[int(state.get("next_index", 0)):]
            for section_id in remaining:
                revised = connection.execute(
                    "SELECT 1 FROM source_blocks b JOIN translation_revisions r "
                    "ON r.id=b.current_translation_id WHERE b.section_id=? "
                    "AND r.source LIKE 'manual-correction:%' AND r.created_at>? LIMIT 1",
                    (section_id, job["updated_at"]),
                ).fetchone()
                if revised:
                    raise ConflictError(
                        "任务停止后已有定向修订，恢复会覆盖新译文；请先核实剩余范围，"
                        "缺译可走补译流程，不直接恢复旧任务"
                    )
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = 'queued', pause_requested = 0, error = NULL, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (_now(), job_id, expected_status),
            )
            if cursor.rowcount != 1:
                raise ConflictError("任务状态已经变化，请重新读取后再恢复")
        return self.get_job(job_id)

    def load_translation_chunk_checkpoints(
        self, job_id: str, section_id: str
    ) -> list[dict[str, Any]]:
        """读取当前章节的可用连续检查点前缀，并截掉损坏或有空洞的后缀。"""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_current_translation_section(connection, job_id, section_id)
            rows = connection.execute(
                """
                SELECT job_id, section_id, chunk_index, chunk_count,
                       request_fingerprint, payload_json, payload_sha256,
                       accepted_model, model_call_id, created_at
                FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ?
                ORDER BY chunk_index
                """,
                (job_id, section_id),
            ).fetchall()
            checkpoints: list[dict[str, Any]] = []
            expected_index = 0
            expected_count: int | None = None
            for row in rows:
                payload_json = str(row["payload_json"])
                payload_sha256 = str(row["payload_sha256"])
                try:
                    payload = json.loads(payload_json)
                except (json.JSONDecodeError, TypeError):
                    payload = None
                valid = (
                    int(row["chunk_index"]) == expected_index
                    and int(row["chunk_count"]) > expected_index
                    and (expected_count is None or int(row["chunk_count"]) == expected_count)
                    and isinstance(payload, dict)
                    and hashlib.sha256(payload_json.encode("utf-8")).hexdigest() == payload_sha256
                )
                if not valid:
                    connection.execute(
                        """
                        DELETE FROM translation_chunk_checkpoints
                        WHERE job_id = ? AND section_id = ? AND chunk_index >= ?
                        """,
                        (job_id, section_id, expected_index),
                    )
                    break
                checkpoint = dict(row)
                checkpoint.pop("payload_json")
                checkpoint["payload"] = payload
                checkpoints.append(checkpoint)
                expected_count = int(row["chunk_count"])
                expected_index += 1
            return checkpoints

    def save_translation_chunk_checkpoint(
        self,
        *,
        job_id: str,
        section_id: str,
        chunk_index: int,
        chunk_count: int,
        request_fingerprint: str,
        payload: Mapping[str, Any],
        accepted_model: str,
        input_tokens: int,
        output_tokens: int,
        duration_ms: int,
        attempt_count: int = 1,
        http_status: int | None = None,
        request_id: str | None = None,
    ) -> str:
        """原子记录成功模型调用及其已校验、已恢复 ID 的分块结果。"""

        if chunk_index < 0 or chunk_count <= chunk_index:
            raise ValueError("翻译分块序号无效")
        payload_json = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        payload_sha256 = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        model_call_id = uuid.uuid4().hex
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_current_translation_section(connection, job_id, section_id)
            rows = connection.execute(
                """
                SELECT chunk_index, chunk_count
                FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ?
                ORDER BY chunk_index
                """,
                (job_id, section_id),
            ).fetchall()
            indices = [int(row["chunk_index"]) for row in rows]
            if indices != list(range(len(indices))):
                first_gap = next(
                    (expected for expected, actual in enumerate(indices) if expected != actual),
                    len(indices),
                )
                connection.execute(
                    """
                    DELETE FROM translation_chunk_checkpoints
                    WHERE job_id = ? AND section_id = ? AND chunk_index >= ?
                    """,
                    (job_id, section_id, first_gap),
                )
                rows = rows[:first_gap]
            if chunk_index != len(rows):
                raise ConflictError("翻译分块检查点只能按连续顺序保存")
            if rows and any(int(row["chunk_count"]) != chunk_count for row in rows):
                raise ConflictError("翻译分块总数已变化；请先丢弃不匹配的检查点")

            connection.execute(
                """
                INSERT INTO model_calls (
                    id, job_id, model, input_tokens, output_tokens,
                    duration_ms, error, attempt_count, http_status,
                    request_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
                """,
                (
                    model_call_id,
                    job_id,
                    accepted_model,
                    input_tokens,
                    output_tokens,
                    duration_ms,
                    attempt_count,
                    http_status,
                    request_id,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO translation_chunk_checkpoints (
                    job_id, section_id, chunk_index, chunk_count,
                    request_fingerprint, payload_json, payload_sha256,
                    accepted_model, model_call_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    section_id,
                    chunk_index,
                    chunk_count,
                    request_fingerprint,
                    payload_json,
                    payload_sha256,
                    accepted_model,
                    model_call_id,
                    now,
                ),
            )
        return model_call_id

    def discard_translation_chunk_checkpoints(
        self, job_id: str, section_id: str, *, from_chunk_index: int = 0
    ) -> int:
        """丢弃当前章节从指定序号起的检查点后缀。"""

        if from_chunk_index < 0:
            raise ValueError("翻译分块序号不能小于 0")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_current_translation_section(connection, job_id, section_id)
            cursor = connection.execute(
                """
                DELETE FROM translation_chunk_checkpoints
                WHERE job_id = ? AND section_id = ? AND chunk_index >= ?
                """,
                (job_id, section_id, from_chunk_index),
            )
            return cursor.rowcount

    @staticmethod
    def _require_current_translation_section(
        connection: sqlite3.Connection, job_id: str, section_id: str
    ) -> sqlite3.Row:
        job = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise NotFoundError(f"任务不存在：{job_id}")
        if job["status"] != "running":
            raise ConflictError(f"翻译任务必须处于运行中：{job['status']}")
        if job["kind"] == "translate_section":
            current_section_id = str(job["target_id"])
        elif job["kind"] == "translate_book":
            state = _load_json(job["state_json"], {})
            current_section_id = state.get("current_section_id")
            if not isinstance(current_section_id, str):
                raise StorageError("整书翻译任务状态损坏")
        else:
            raise ConflictError("只有翻译任务可以保存分块检查点")
        if current_section_id != section_id:
            raise ConflictError("检查点章节不是翻译任务当前等待的章节")
        return cast(sqlite3.Row, job)

    def record_model_call(
        self,
        *,
        job_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        duration_ms: int,
        error: str | None,
        attempt_count: int = 1,
        http_status: int | None = None,
        request_id: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO model_calls (
                    id, job_id, model, input_tokens, output_tokens,
                    duration_ms, error, attempt_count, http_status,
                    request_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    job_id,
                    model,
                    input_tokens,
                    output_tokens,
                    duration_ms,
                    error,
                    attempt_count,
                    http_status,
                    request_id,
                    _now(),
                ),
            )

    def list_model_calls(self, job_id: str) -> list[dict[str, Any]]:
        self.get_job(job_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, job_id, model, input_tokens, output_tokens,
                       duration_ms, error, attempt_count, http_status,
                       request_id, created_at
                FROM model_calls WHERE job_id = ? ORDER BY created_at, rowid
                """,
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _set_job(
        self,
        job_id: str,
        *,
        status: str,
        progress: int | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET status = ?, progress = COALESCE(?, progress),
                                error = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, progress, error, _now(), job_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError(f"任务不存在：{job_id}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=30)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _book_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["structure_confirmed"] = bool(result.pop("structure_confirmed_at"))
        result["source_format"] = Path(str(result["source_path"])).suffix.lstrip(".").casefold()
        result.pop("source_path", None)
        result.pop("source_sha256", None)
        return result

    @staticmethod
    def _section_dict(row: sqlite3.Row, block_counts: dict[str, int]) -> dict[str, Any]:
        result = dict(row)
        result.pop("analysis_json", None)
        translatable = int(result.pop("translatable_count") or 0)
        translated = int(result.pop("translated_count") or 0)
        if translated == 0:
            status = "untranslated"
        elif translated < translatable:
            status = "partial"
        else:
            status = "translated"
        result["translation_status"] = status
        result["translatable_count"] = translatable
        result["translated_count"] = translated
        result["block_counts"] = block_counts
        return result


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _annotation_selection_fingerprint(
    segments: Sequence[Mapping[str, object]],
) -> str:
    canonical = [
        [
            segment.get("source_block_id"),
            segment.get("translation_revision_id"),
            segment.get("start_offset"),
            segment.get("end_offset"),
            segment.get("selected_text"),
        ]
        for segment in segments
    ]
    return hashlib.sha256(_json(canonical).encode("utf-8")).hexdigest()


def _load_json(value: str | None, fallback: Any) -> Any:
    return json.loads(value) if value else fallback


def _utf16_slice(value: str, start: int, end: int) -> str:
    encoded = value.encode("utf-16-le")
    if end * 2 > len(encoded):
        raise ValueError("选择范围超出段落文字")
    try:
        return encoded[start * 2 : end * 2].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise ValueError("选择范围落在无效的字符边界") from exc


def _migrate_legacy_inline_reference_tokens(
    target_text: str,
    metadata: Mapping[str, Any],
) -> str | None:
    raw_refs = metadata.get("inline_refs")
    if not isinstance(raw_refs, Sequence) or isinstance(raw_refs, (str, bytes)):
        return None

    refs: list[tuple[str, str]] = []
    for raw_ref in raw_refs:
        if not isinstance(raw_ref, Mapping):
            return None
        label = raw_ref.get("label")
        token = raw_ref.get("token")
        if not isinstance(label, str) or not label:
            return None
        if not isinstance(token, str) or not token:
            return None
        refs.append((label, token))
    token_counts = [target_text.count(token) for _label, token in refs]
    if any(token_counts):
        return None
    inline_source = metadata.get("inline_source_text")
    if not isinstance(inline_source, str):
        return None
    if any(inline_source.count(token) != 1 for _label, token in refs):
        return None
    visible_source = inline_source
    for label, token in refs:
        visible_source = visible_source.replace(token, label)

    replacements: list[tuple[int, int, str]] = []
    for label, token in refs:
        pattern = rf"(?<!\d){re.escape(label)}(?!\d)" if label.isdigit() else re.escape(label)
        matches = list(re.finditer(pattern, target_text))
        if len(matches) != 1:
            return None
        match = matches[0]
        following_character = target_text[match.end() : match.end() + 1]
        if (
            following_character
            and not following_character.isspace()
            and following_character.isalnum()
        ):
            return None
        source_prefix = inline_source[: inline_source.index(token)]
        for source_label, source_token in refs:
            source_prefix = source_prefix.replace(source_token, source_label)
        source_ratio = len(source_prefix) / max(1, len(visible_source))
        target_ratio = match.start() / max(1, len(target_text))
        if abs(source_ratio - target_ratio) > 0.25:
            return None
        replacements.append((match.start(), match.end(), token))
    ordered = sorted(replacements, reverse=True)
    for later_replacement, earlier_replacement in zip(ordered, ordered[1:], strict=False):
        if earlier_replacement[1] > later_replacement[0]:
            return None
    result = target_text
    for start, end, token in ordered:
        result = f"{result[:start]}{token}{result[end:]}"

    restored_result = result
    for label, token in refs:
        restored_result = restored_result.replace(token, label)
    return result if restored_result == target_text else None


def _normalized_title(value: str) -> str:
    return "".join(character.casefold() for character in value if character.isalnum())


_ANNOTATION_SELECT = """
SELECT
    a.id, a.section_id, a.selected_text, a.note,
    a.created_at, a.updated_at,
    first_segment.source_block_id, first_segment.translation_revision_id,
    first_segment.start_offset, first_segment.end_offset,
    s.book_id, s.title AS section_title, s.ordinal AS section_ordinal,
    first_block.ordinal AS block_ordinal
FROM annotations a
JOIN sections s ON s.id = a.section_id
LEFT JOIN annotation_segments first_segment
  ON first_segment.annotation_id = a.id AND first_segment.ordinal = 0
LEFT JOIN source_blocks first_block ON first_block.id = first_segment.source_block_id
"""


_ANNOTATIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS annotations (
    id TEXT PRIMARY KEY,
    section_id TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
    selected_text TEXT NOT NULL CHECK (length(selected_text) > 0),
    selection_fingerprint TEXT NOT NULL CHECK (length(selection_fingerprint) = 64),
    note TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (section_id, selection_fingerprint)
)
"""


_ANNOTATION_SEGMENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS annotation_segments (
    annotation_id TEXT NOT NULL REFERENCES annotations(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    source_block_id TEXT NOT NULL REFERENCES source_blocks(id) ON DELETE RESTRICT,
    translation_revision_id INTEGER REFERENCES translation_revisions(id) ON DELETE SET NULL,
    start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
    end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
    selected_text TEXT NOT NULL CHECK (length(selected_text) > 0),
    PRIMARY KEY (annotation_id, ordinal),
    UNIQUE (annotation_id, source_block_id)
)
"""


_ANNOTATION_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_annotation_segments_block
ON annotation_segments(source_block_id, start_offset)
"""


def _create_annotation_tables(connection: sqlite3.Connection) -> None:
    connection.execute(_ANNOTATIONS_TABLE_SQL)
    connection.execute(_ANNOTATION_SEGMENTS_TABLE_SQL)
    connection.execute(_ANNOTATION_INDEX_SQL)


_SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS books (
    id TEXT PRIMARY KEY,
    source_sha256 TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    language TEXT NOT NULL,
    publisher TEXT,
    published_at TEXT,
    source_path TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    structure_confirmed_at TEXT,
    sample_section_id TEXT
);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    href TEXT NOT NULL,
    media_type TEXT NOT NULL,
    UNIQUE (book_id, href)
);

CREATE TABLE IF NOT EXISTS sections (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    role TEXT NOT NULL,
    source_href TEXT NOT NULL,
    word_count INTEGER NOT NULL,
    analysis_json TEXT,
    UNIQUE (book_id, ordinal),
    UNIQUE (book_id, source_href)
);

CREATE TABLE IF NOT EXISTS source_blocks (
    id TEXT PRIMARY KEY,
    section_id TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL,
    source_text TEXT NOT NULL,
    translatable INTEGER NOT NULL CHECK (translatable IN (0, 1)),
    locator_json TEXT NOT NULL,
    asset_id TEXT REFERENCES assets(id),
    metadata_json TEXT NOT NULL,
    current_translation_id INTEGER,
    UNIQUE (section_id, ordinal)
);

CREATE TABLE IF NOT EXISTS translation_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_block_id TEXT NOT NULL REFERENCES source_blocks(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    target_text TEXT NOT NULL,
    source TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    risk_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (source_block_id, revision)
);

"""
    + _ANNOTATIONS_TABLE_SQL
    + ";\n"
    + _ANNOTATION_SEGMENTS_TABLE_SQL
    + ";\n"
    + _ANNOTATION_INDEX_SQL
    + ";\n"
    + """
CREATE TABLE IF NOT EXISTS term_decisions (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL,
    note TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (book_id, version)
);

CREATE TABLE IF NOT EXISTS term_placements (
    term_decision_id TEXT PRIMARY KEY REFERENCES term_decisions(id) ON DELETE CASCADE,
    first_source_block_id TEXT NOT NULL REFERENCES source_blocks(id),
    matcher_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS book_analysis_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    analysis_json TEXT NOT NULL,
    source TEXT NOT NULL,
    profile_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (book_id, revision)
);

CREATE TABLE IF NOT EXISTS term_candidates (
    id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    analysis_revision_id INTEGER NOT NULL REFERENCES book_analysis_revisions(id) ON DELETE CASCADE,
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL,
    evidence_block_id TEXT NOT NULL REFERENCES source_blocks(id),
    rationale TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    term_decision_id TEXT REFERENCES term_decisions(id),
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    pause_requested INTEGER NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_calls (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    error TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    http_status INTEGER,
    request_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS translation_chunk_checkpoints (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    section_id TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    chunk_count INTEGER NOT NULL CHECK (chunk_count > 0 AND chunk_index < chunk_count),
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL CHECK (length(payload_sha256) = 64),
    accepted_model TEXT NOT NULL,
    model_call_id TEXT NOT NULL REFERENCES model_calls(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, section_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_sections_book ON sections(book_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_blocks_section ON source_blocks(section_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_revisions_block ON translation_revisions(source_block_id, revision);
CREATE INDEX IF NOT EXISTS idx_analysis_book ON book_analysis_revisions(book_id, revision);
CREATE INDEX IF NOT EXISTS idx_candidates_book ON term_candidates(book_id, status);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_chunk_checkpoints_job
ON translation_chunk_checkpoints(job_id, section_id, chunk_index);
"""
)
