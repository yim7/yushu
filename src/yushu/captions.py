"""把表题作为独立可译事实，保留表格及既有正文的稳定 ID。"""
from __future__ import annotations

import uuid
from dataclasses import replace

from .domain import BlockKind, ImportedBlock, ImportedSection


def caption_id(table_id: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"yushu:table-caption:{table_id}").hex


def with_table_captions(section: ImportedSection) -> ImportedSection:
    blocks: list[ImportedBlock] = []
    added_words = 0
    for block in section.blocks:
        caption = block.metadata.get("table_caption")
        if block.kind is not BlockKind.TABLE or not isinstance(caption, str) or not caption.strip():
            blocks.append(replace(block, ordinal=len(blocks)))
            continue
        identifier = caption_id(block.id)
        blocks.append(replace(block, ordinal=len(blocks), metadata={
            **block.metadata, "caption_block_id": identifier,
        }))
        maths = [dict(span) for span in block.metadata.get("table_math_spans", [])
                 if span.get("scope") == "caption"]
        blocks.append(ImportedBlock(
            id=identifier, section_id=section.id, ordinal=len(blocks), kind=BlockKind.CAPTION,
            source_text=caption, translatable=True,
            locator=replace(block.locator,
                            structural_index=block.locator.structural_index + ".caption"),
            metadata={"table_caption_for": block.id, "inline_math_spans": maths,
                      "inline_source_text": caption},
        ))
        added_words += len(caption.split())
    return replace(section, blocks=tuple(blocks), word_count=section.word_count + added_words)
