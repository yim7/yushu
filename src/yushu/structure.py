"""修正解析器后、开始翻译前的显式结构重建入口。"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

from .library import parse_source
from .storage import ConflictError, NotFoundError, Storage


def reparse_book(
    data_directory: Path, book_id: str, *, expected_source_sha256: str, backup_path: Path
) -> dict[str, Any]:
    database = (data_directory / "yushu.sqlite3").resolve()
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as reader:
        row = reader.execute(
            "SELECT source_path,source_sha256,title,filename FROM books WHERE id=?", (book_id,)
        ).fetchone()
    if row is None:
        raise NotFoundError(f"书籍不存在：{book_id}")
    source_path = Path(row[0])
    source = source_path.read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    if digest != row[1] or digest != expected_source_sha256:
        raise ConflictError("源文件摘要与书库或指定的 expected-source-sha256 不一致")
    parsed = parse_source(source, str(row[3]))
    if parsed.id != book_id:
        raise ConflictError("重新解析所得书籍 ID 与目标书籍不一致")
    storage = Storage(database)
    backup_path = backup_path.resolve()
    # 写事务阻止备份与重建之间出现新的业务写入；独立读连接备份已提交状态。
    with storage._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        before = _structure_summary(connection, book_id)
        title = connection.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
        if title is None:
            raise NotFoundError(f"书籍不存在：{book_id}")
        # 在事务内先检查是否允许重建；异常退出时数据库回滚，不产生备份或半成品。
        storage._rebuild_imported_book(connection, parsed, source_path)
        connection.execute("UPDATE books SET title=? WHERE id=?", (title[0], book_id))
        after = _structure_summary(connection, book_id)
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        with backup_path.open("xb"):
            pass
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as original:
            with sqlite3.connect(backup_path) as backup:
                original.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ConflictError("重建前备份未通过 SQLite 完整性检查，重建已回滚")
                # 未提交重建不应进入备份；验证原书结构和旧分析数量。
                if _structure_summary(backup, book_id) != before:
                    raise ConflictError("备份与重建前结构不一致，重建已回滚")
        backup_sha = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    return {
        "book_id": book_id,
        "source_sha256": digest,
        "backup_path": str(backup_path),
        "backup_sha256": backup_sha,
        "before": before,
        "after": after,
        "structure_confirmed": False,
        "next_action": "对照源文件重新审阅结构，再确认并重新分析；旧验收记录失效",
    }


def _structure_summary(connection: sqlite3.Connection, book_id: str) -> dict[str, int]:
    return {
        "sections": connection.execute(
            "SELECT count(*) FROM sections WHERE book_id=?", (book_id,)
        ).fetchone()[0],
        "blocks": connection.execute(
            "SELECT count(*) FROM source_blocks b JOIN sections s ON s.id=b.section_id "
            "WHERE s.book_id=?",
            (book_id,),
        ).fetchone()[0],
        "analysis_revisions": connection.execute(
            "SELECT count(*) FROM book_analysis_revisions WHERE book_id=?", (book_id,)
        ).fetchone()[0],
    }
