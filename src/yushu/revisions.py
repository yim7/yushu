"""已有译文的原子定向修订；不请求模型，不修改原文结构。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .storage import ConflictError, NotFoundError, Storage
from .translation import build_context_pack, validate_stored_translations


class _TransactionStorage(Storage):
    def __init__(self, path: Path, connection: sqlite3.Connection) -> None:
        super().__init__(path)
        self.connection = connection

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        yield self.connection


def revise_translations(
    storage: Storage, book_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    if set(payload) != {"reason", "edits"}:
        raise ValueError("修订只接受 reason 和 edits")
    reason = payload["reason"]
    edits = payload["edits"]
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("reason 必须为 1–500 个字符")
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits 必须为非空数组")
    requested: dict[str, dict[str, Any]] = {}
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("每项修订必须为对象")
        keys = set(edit)
        base = {"source_block_id", "expected_revision_id"}
        if keys not in (base | {"translated_text"}, base | {"restore_revision_id"}):
            raise ValueError("修订需要块 ID、expected_revision_id 和译文或 restore_revision_id")
        block_id = edit["source_block_id"]
        if not isinstance(block_id, str) or not block_id:
            raise ValueError("source_block_id 必须为非空字符串")
        for key in ("expected_revision_id", "restore_revision_id"):
            if key in edit and (type(edit[key]) is not int or edit[key] <= 0):
                raise ValueError(f"{key} 必须为正整数")
        if "translated_text" in edit and not isinstance(edit["translated_text"], str):
            raise ValueError("translated_text 必须为字符串")
        if block_id in requested:
            raise ValueError("重复的 source_block_id")
        requested[block_id] = edit

    with storage._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        view = _TransactionStorage(storage.database_path, connection)
        book = view.get_book(book_id)
        if not book["structure_confirmed"]:
            raise ConflictError("请先审阅并确认原文结构")
        active = connection.execute(
            "SELECT 1 FROM jobs j LEFT JOIN sections s ON s.id=j.target_id "
            "WHERE (j.target_id=? OR s.book_id=?) "
            "AND j.status IN ('queued','running','paused') LIMIT 1",
            (book_id, book_id),
        ).fetchone()
        if active:
            raise ConflictError("书籍仍有未结束任务，不能修订译文")
        affected: dict[str, list[dict[str, Any]]] = {}
        previous: dict[str, int] = {}
        replacements: dict[str, str] = {}
        for block_id, edit in requested.items():
            row = connection.execute(
                "SELECT b.section_id,b.current_translation_id,b.translatable "
                "FROM source_blocks b JOIN sections s ON s.id=b.section_id "
                "WHERE b.id=? AND s.book_id=?",
                (block_id, book_id),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"本书不存在此原文块：{block_id}")
            if not row["translatable"] or row["current_translation_id"] is None:
                raise ConflictError("定向修订只接受已有译文的可译块；缺译使用补译流程")
            if row["current_translation_id"] != edit["expected_revision_id"]:
                raise ConflictError(f"译文已变化，请重新读取：{block_id}")
            previous[block_id] = int(row["current_translation_id"])
            if "restore_revision_id" in edit:
                old = connection.execute(
                    "SELECT target_text FROM translation_revisions "
                    "WHERE id=? AND source_block_id=?",
                    (edit["restore_revision_id"], block_id),
                ).fetchone()
                if old is None:
                    raise ValueError("恢复修订不存在或属于另一块")
                replacements[block_id] = str(old["target_text"])
            else:
                replacements[block_id] = edit["translated_text"]
            sid = str(row["section_id"])
            if sid not in affected:
                affected[sid] = view.get_section_blocks(sid)

        # 全部受影响章节先校验，再一次性写入，任何一项失败都不留下半批修订。
        batches: dict[str, list[dict[str, str]]] = {}
        for sid, blocks in affected.items():
            candidates = [
                {
                    "source_block_id": b["id"],
                    "translated_text": replacements.get(b["id"], b["translated_text"]),
                }
                for b in blocks
                if b["translatable"]
            ]
            checked = validate_stored_translations(build_context_pack(view, sid), candidates)
            before = {b["id"]: b for b in blocks}
            batches[sid] = [
                t
                for t in checked
                if t["source_block_id"] in requested
                and t["translated_text"] != before[t["source_block_id"]]["translated_text"]
            ]
        changed: list[dict[str, Any]] = []
        for sid, batch in batches.items():
            risks = {
                str(row["source_block_id"]): json.loads(row["risk_json"])
                for row in connection.execute(
                    "SELECT r.source_block_id,r.risk_json FROM translation_revisions r "
                    "JOIN source_blocks b ON b.current_translation_id=r.id WHERE b.section_id=?",
                    (sid,),
                )
            }
            view._add_translation_batch(
                connection,
                sid,
                batch,
                source="manual-correction: " + reason.strip(),
                profile_version="manual-correction-v1",
                risks=risks,
                require_complete=False,
            )
            for item in batch:
                block_id = item["source_block_id"]
                revision = connection.execute(
                    "SELECT current_translation_id FROM source_blocks WHERE id=?",
                    (block_id,),
                ).fetchone()[0]
                changed.append(
                    {
                        "source_block_id": block_id,
                        "previous_revision_id": previous[block_id],
                        "revision_id": revision,
                        **(
                            {
                                "restored_from_revision_id": requested[block_id][
                                    "restore_revision_id"
                                ]
                            }
                            if "restore_revision_id" in requested[block_id]
                            else {}
                        ),
                    }
                )
        return {
            "book_id": book_id,
            "changes": changed,
            "unchanged_block_ids": [
                bid for bid in requested if bid not in {c["source_block_id"] for c in changed}
            ],
            "review_required": bool(changed),
            "affected_section_ids": list(affected),
        }
