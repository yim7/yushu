from __future__ import annotations

from typing import Any

from yushu.storage import Storage
from yushu.translation import build_context_pack, validate_translation_result


def translate_all_sections(storage: Storage, book: dict[str, Any]) -> None:
    """通过生产校验后保存，使用 worker 实际持久化的译文格式。"""

    for section in book["sections"]:
        context = build_context_pack(storage, str(section["id"]))
        translations = [
            {
                "source_block_id": str(block["source_block_id"]),
                "translated_text": _translated_text(block),
            }
            for block in context["blocks"]
        ]
        storage.add_translation_batch(
            str(section["id"]),
            validate_translation_result(context, {
                "translations": translations, "chapter_summary": "测试章节摘要",
            }),
            source="test",
            profile_version="test-v1",
        )


def _translated_text(block: dict[str, Any]) -> str:
    source = str(block["source_text"])
    if block["kind"] != "table":
        return f"译文：{source}"

    # 表格译文必须保持原有行列数；给每个单元格添加标记，便于导出测试
    # 独立确认最终 EPUB 使用的是译文，而不是重新读取了原文件。
    return "\n".join(
        "\t".join(f"译文：{cell}" for cell in row.split("\t"))
        for row in source.split("\n")
    )
