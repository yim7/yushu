"""在独立书库修复解析结构；原书库只读，旧事实完整归档。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .library import parse_source
from .revisions import _TransactionStorage
from .storage import ConflictError, NotFoundError, Storage, _utf16_slice
from .translation import (
    TranslationValidationError,
    build_context_pack,
    validate_stored_translations,
)

INCOMPLETE_MARKER = ".migration-incomplete"


def migrate_book(
    data_directory: Path, book_id: str, *, expected_source_sha256: str, destination: Path
) -> dict[str, Any]:
    """同一源文件重新解析；只复用身份、内容及契约均可确认的译文。"""
    database = (data_directory / "yushu.sqlite3").resolve()
    destination = destination.resolve()
    if destination.exists():
        raise ConflictError("迁移目标必须是不存在的新目录，不覆盖已有书库或失败现场")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
        reader.row_factory = sqlite3.Row
        reader.execute("BEGIN")
        book = reader.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        if book is None:
            raise NotFoundError(f"书籍不存在：{book_id}")
        active = reader.execute(
            "SELECT 1 FROM jobs j LEFT JOIN sections s ON s.id=j.target_id "
            "WHERE (j.target_id=? OR s.book_id=?) "
            "AND j.status IN ('queued','running','paused') LIMIT 1",
            (book_id, book_id),
        ).fetchone()
        if active:
            raise ConflictError("书籍仍有未结束任务，请先处理原任务再迁移")
        source = Path(book["source_path"]).read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        if digest != book["source_sha256"] or digest != expected_source_sha256:
            raise ConflictError("源文件摘要与书库或 expected-source-sha256 不一致")
        parsed = parse_source(source, str(book["filename"]))
        if parsed.id != book_id:
            raise ConflictError("重新解析所得书籍 ID 与目标不一致")
        destination.mkdir(parents=True, exist_ok=False)
        marker = destination / INCOMPLETE_MARKER
        marker.write_text("迁移未完成；保留原书库，查看 migration.json。\n", encoding="utf-8")
        report: dict[str, Any] = {
            "schema_version": 1,
            "status": "building",
            "book_id": book_id,
            "started_at": datetime.now(UTC).isoformat(),
            "original_database": str(database),
            "destination": str(destination),
            "source_sha256": digest,
        }
        try:
            archive = destination / "archive"
            archive.mkdir()
            backup_path = archive / "original.sqlite3"
            with closing(sqlite3.connect(backup_path)) as backup:
                reader.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ConflictError("原书库快照完整性检查失败")
            report["archive"] = {
                "path": str(backup_path),
                "sha256": hashlib.sha256(backup_path.read_bytes()).hexdigest(),
                "scope": "完整原书库快照；仅目标书的源文件随迁移复制，其他书资产仍在原目录",
            }
            # 后续只从固定快照取旧事实，不再读取可继续变化的原书库。
            reader.rollback()
            source_path = destination / "books" / book_id / f"source.{parsed.source_format}"
            source_path.parent.mkdir(parents=True)
            source_path.write_bytes(source)
            build_dir = destination / "build"
            storage = Storage(build_dir / "yushu.sqlite3")
            storage.initialise()
            storage.import_book(parsed, source_path)
            with closing(sqlite3.connect(backup_path.as_uri() + "?mode=ro", uri=True)) as old:
                old.row_factory = sqlite3.Row
                with storage._connect() as new:
                    new.execute("BEGIN IMMEDIATE")
                    new.execute("UPDATE books SET title=? WHERE id=?", (book["title"], book_id))
                    _reuse(old, new, storage, book_id, report)
                    if new.execute("PRAGMA foreign_key_check").fetchone() is not None:
                        raise ConflictError("迁移结果外键检查失败")
                # 发布独立单文件，避免移动仍处于 WAL 模式的数据库。
                final_db = destination / "yushu.sqlite3"
                with storage._connect() as new, closing(sqlite3.connect(final_db)) as final:
                    new.backup(final)
                    if final.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise ConflictError("迁移结果数据库完整性检查失败")
            report.update(
                {
                    "status": "migrated_needs_review",
                    "structure_confirmed": False,
                    "next_action": (
                        "审阅结构、术语位置和迁移清单；确认后只补缺失块或定向校对，重新导出验收"
                    ),
                    "rollback": (
                        "停止目标目录服务，返回原 data-dir；原库没有迁移写入。"
                        "新库后续修订不会自动合并回原库"
                    ),
                    "archived_only": [
                        "旧任务及检查点",
                        "模型调用记录",
                        "整书与章节分析",
                        "术语候选",
                        "未复用块及其全部历史",
                    ],
                    "review_required": (
                        "复用仅证明身份、源内容和确定性契约；"
                        "上下文、图片裁切、语义和版面仍需重新审阅"
                    ),
                }
            )
            _write_report(destination, report)
            marker.unlink()
            return report
        except Exception:
            # 失败现场供诊断，目标禁止作为普通书库初始化；原书库从未写入。
            report["status"] = "failed"
            _write_report(destination, report)
            raise


def _write_report(destination: Path, report: dict[str, Any]) -> None:
    (destination / "migration.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _rows(connection: sqlite3.Connection, book_id: str) -> dict[str, dict[str, Any]]:
    return {
        str(row["id"]): dict(row)
        for row in connection.execute(
            "SELECT b.* FROM source_blocks b JOIN sections s ON s.id=b.section_id "
            "WHERE s.book_id=? ORDER BY s.ordinal,b.ordinal",
            (book_id,),
        )
    }


def _same_block(old: dict[str, Any], new: dict[str, Any]) -> bool:
    # 不以相似文本猜测身份；序号可因修复插入块而改变，来源及语义元数据必须一致。
    return all(
        old[key] == new[key] for key in ("kind", "source_text", "translatable", "asset_id")
    ) and all(
        json.loads(old[key]) == json.loads(new[key]) for key in ("locator_json", "metadata_json")
    )


def _insert(connection: sqlite3.Connection, table: str, row: sqlite3.Row) -> None:
    # table 和列名仅来自本模块固定表/SQLite schema，不来自用户输入。
    columns = list(row.keys())
    connection.execute(
        f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",  # noqa: S608
        tuple(row),
    )


def _describe(block: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "block_id": block["id"],
        "section_id": block["section_id"],
        "kind": block["kind"],
        "locator": json.loads(block["locator_json"]),
        "source_excerpt": block["source_text"][:180],
        "reason": reason,
    }


def _reuse(
    old: sqlite3.Connection,
    new: sqlite3.Connection,
    storage: Storage,
    book_id: str,
    report: dict[str, Any],
) -> None:
    before, after = _rows(old, book_id), _rows(new, book_id)
    identical = {bid for bid in after if bid in before and _same_block(before[bid], after[bid])}
    report["changed_blocks"] = [
        _describe(block, "新增身份" if bid not in before else "源内容、类型、位置或元数据改变")
        for bid, block in after.items()
        if bid not in identical
    ]
    report["removed_blocks"] = [
        _describe(block, "新解析中无此身份，旧译文及历史保存在 archive")
        for bid, block in before.items()
        if bid not in after
    ]
    revision_ids: set[int] = set()
    for row in old.execute(
        "SELECT r.* FROM translation_revisions r JOIN source_blocks b ON b.id=r.source_block_id "
        "JOIN sections s ON s.id=b.section_id WHERE s.book_id=? ORDER BY r.id",
        (book_id,),
    ):
        if row["source_block_id"] in identical:
            _insert(new, "translation_revisions", row)
            revision_ids.add(row["id"])
    invalidated: list[dict[str, Any]] = []
    for bid in identical:
        revision = before[bid]["current_translation_id"]
        valid = new.execute(
            "SELECT 1 FROM translation_revisions WHERE id=? AND source_block_id=?",
            (revision, bid),
        ).fetchone()
        if revision is not None and valid and after[bid]["translatable"]:
            new.execute(
                "UPDATE source_blocks SET current_translation_id=? WHERE id=?", (revision, bid)
            )
        elif revision is not None:
            invalidated.append(_describe(after[bid], "原当前译文指针无效或块不可译"))
    for row in old.execute("SELECT * FROM term_decisions WHERE book_id=?", (book_id,)):
        _insert(new, "term_decisions", row)
    storage._refresh_term_placements(new, book_id)
    old_placements = {
        row["term_decision_id"]: row["first_source_block_id"]
        for row in old.execute(
            "SELECT p.* FROM term_placements p JOIN term_decisions t ON t.id=p.term_decision_id "
            "WHERE t.book_id=?",
            (book_id,),
        )
    }
    report["term_changes"] = [
        dict(row) | {"old_first_block_id": old_placements.get(row["id"])}
        for row in new.execute(
            "SELECT t.id,t.source_term,t.status,p.first_source_block_id FROM term_decisions t "
            "LEFT JOIN term_placements p ON p.term_decision_id=t.id WHERE t.book_id=?",
            (book_id,),
        )
        if row["first_source_block_id"] != old_placements.get(row["id"])
        or row["status"] != "active"
    ]
    view = _TransactionStorage(storage.database_path, new)
    for section in view.list_sections(book_id):
        context = build_context_pack(view, section["id"])
        while True:
            blocks = view.get_section_blocks(section["id"])
            candidates = [
                {"source_block_id": b["id"], "translated_text": b["translated_text"]}
                for b in blocks
                if b["translatable"] and b["translation_revision_id"]
            ]
            ids = {t["source_block_id"] for t in candidates}
            if not ids:
                break
            scoped = dict(context)
            scoped["blocks"] = [b for b in context["blocks"] if b["source_block_id"] in ids]
            scoped["term_decisions"] = []
            for term in context["term_decisions"]:
                term = dict(term)
                if term.get("first_source_block_id") not in ids:
                    term["marker_policy"] = "chinese_only"
                    term.pop("required_first_rendering", None)
                scoped["term_decisions"].append(term)
            try:
                validate_stored_translations(scoped, candidates)
                break
            except TranslationValidationError as exc:
                affected = set(exc.block_ids) & ids or ids
                for bid in sorted(affected):
                    new.execute(
                        "UPDATE source_blocks SET current_translation_id=NULL WHERE id=?", (bid,)
                    )
                    invalidated.append(_describe(after[bid], str(exc)))
    report["invalidated_translations"] = invalidated
    reused = {
        row["id"]: row["current_translation_id"]
        for row in new.execute(
            "SELECT id,current_translation_id FROM source_blocks "
            "WHERE current_translation_id IS NOT NULL"
        )
    }
    report["reused_translations"] = reused
    report["copied_revision_count"] = len(revision_ids)
    report["missing_translations"] = [
        _describe(block, "需要补译或有原文依据的定向修复")
        for bid, block in after.items()
        if block["translatable"] and bid not in reused
    ]
    kept, deferred = [], []
    invalid_ids = {item["block_id"] for item in invalidated}
    for annotation in old.execute(
        "SELECT a.* FROM annotations a JOIN sections s ON s.id=a.section_id WHERE s.book_id=?",
        (book_id,),
    ):
        segments = old.execute(
            "SELECT * FROM annotation_segments WHERE annotation_id=? ORDER BY ordinal",
            (annotation["id"],),
        ).fetchall()
        safe = bool(segments) and all(
            s["source_block_id"] in identical - invalid_ids
            and after[s["source_block_id"]]["section_id"] == annotation["section_id"]
            and (
                s["translation_revision_id"] is None or s["translation_revision_id"] in revision_ids
            )
            for s in segments
        )
        if safe:
            ordinals = [after[s["source_block_id"]]["ordinal"] for s in segments]
            safe = ordinals == sorted(set(ordinals)) and annotation["selected_text"] == "\n\n".join(
                s["selected_text"] for s in segments
            )
            for segment in segments:
                revision = new.execute(
                    "SELECT target_text FROM translation_revisions "
                    "WHERE id=? AND source_block_id=?",
                    (segment["translation_revision_id"], segment["source_block_id"]),
                ).fetchone()
                if (
                    revision is None
                    or _utf16_slice(revision[0], segment["start_offset"], segment["end_offset"])
                    != segment["selected_text"]
                ):
                    safe = False
        if safe:
            _insert(new, "annotations", annotation)
            for segment in segments:
                _insert(new, "annotation_segments", segment)
            kept.append(annotation["id"])
        else:
            deferred.append(
                {"id": annotation["id"], "reason": "锚点或译文不再能确认；完整标记保存在原库快照"}
            )
    report["preserved_annotation_ids"] = kept
    report["deferred_annotations"] = deferred
