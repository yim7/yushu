from __future__ import annotations

import io
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

from yushu.book_analysis import (
    BookAnalysisValidationError,
    apply_book_analysis,
    build_book_analysis_pack,
    ensure_book_analysis_capacity,
    validate_book_analysis,
)
from yushu.jobs import JobWorker
from yushu.library import Library
from yushu.llm import ModelResult
from yushu.storage import ConflictError, Storage
from yushu.translation import (
    TranslationValidationError,
    build_context_pack,
    validate_translation_result,
)


class FakeAnalysisClient:
    provider = "fake"
    model = "analysis-model"
    max_output_tokens = 16_384
    context_window_tokens = 65_536

    def translate(self, context_pack: dict[str, Any]) -> ModelResult:
        raise AssertionError("整书分析任务不应调用章节翻译")

    def analyse_book(self, analysis_pack: dict[str, Any]) -> ModelResult:
        evidence = next(
            block
            for block in analysis_pack["evidence_blocks"]
            if "complexity" in block["source_text"].casefold()
        )
        return ModelResult(
            payload={
                "summary": "全书围绕复杂性展开。",
                "translation_principles": ["保留论证语气"],
                "risks": [],
                "section_cards": [],
                "term_candidates": [
                    {
                        "source_term": "complexity",
                        "target_term": "复杂性",
                        "evidence_block_id": evidence["source_block_id"],
                        "note": "核心设计概念",
                        "priority": "high",
                    }
                ],
            },
            model=self.model,
            input_tokens=240,
            output_tokens=80,
            duration_ms=12,
        )


def _two_chapter_epub() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile full-path="content.opf" media-type="application/oebps-package+xml" />
  </rootfiles>
</container>""",
        )
        archive.writestr(
            "content.opf",
            """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">analysis-fixture</dc:identifier>
    <dc:title>Analysis Fixture</dc:title>
    <dc:creator>Test Author</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml" />
    <item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml" />
    <item id="c2" href="chapter2.xhtml" media-type="application/xhtml+xml" />
  </manifest>
  <spine toc="ncx"><itemref idref="c1" /><itemref idref="c2" /></spine>
</package>""",
        )
        archive.writestr(
            "toc.ncx",
            """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/">
  <navMap>
    <navPoint id="n1"><navLabel><text>1 Foundations</text></navLabel>
      <content src="chapter1.xhtml" /></navPoint>
    <navPoint id="n2"><navLabel><text>2 Consequences</text></navLabel>
      <content src="chapter2.xhtml" /></navPoint>
  </navMap>
</ncx>""",
        )
        archive.writestr(
            "chapter1.xhtml",
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h1>1 Foundations</h1>
  <div class="code"><p>complexity_budget = 1</p></div>
  <p>Complexity is the central constraint.</p>
  <p>Managing complexity requires discipline.</p>
  <p>Teams should build deep modules.</p>
  <p>A deep module offers substantial functionality behind a small interface.</p>
  <p>Pull Complexity Downwards.</p>
</body></html>""",
        )
        archive.writestr(
            "chapter2.xhtml",
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h1>2 Consequences</h1>
  <p>Complexity returns when boundaries leak.</p>
</body></html>""",
        )
    return buffer.getvalue()


class BookAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        data_directory = Path(self.temporary.name)
        self.database_path = data_directory / "yushu.sqlite3"
        self.storage = Storage(self.database_path)
        self.storage.initialise()
        imported = Library(self.storage, data_directory).import_bytes(
            _two_chapter_epub(), "analysis.epub"
        )
        self.book_id = imported["book"]["id"]
        self.section_ids = [section["id"] for section in imported["sections"]]
        self.storage.confirm_structure(self.book_id)
        self.pack = build_book_analysis_pack(self.storage, self.book_id)
        first_blocks = self.storage.get_section_blocks(self.section_ids[0])
        later_blocks = self.storage.get_section_blocks(self.section_ids[1])
        self.first_occurrence_id = next(
            block["id"]
            for block in first_blocks
            if block["translatable"] and "complexity" in block["source_text"].casefold()
        )
        self.later_evidence_id = next(
            block["id"]
            for block in later_blocks
            if block["translatable"] and "complexity" in block["source_text"].casefold()
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_candidate_evidence_must_belong_to_the_analysis_pack(self) -> None:
        payload = self._analysis_payload(evidence_block_id="not-a-book-block")

        with self.assertRaisesRegex(BookAnalysisValidationError, "证据|原文块"):
            validate_book_analysis(self.pack, payload)

    def test_candidate_evidence_is_relocated_when_the_term_exists_elsewhere(self) -> None:
        wrong_evidence = next(
            block["source_block_id"]
            for block in self.pack["evidence_blocks"]
            if "complexity" not in block["source_text"].casefold()
        )

        normalized = validate_book_analysis(
            self.pack,
            self._analysis_payload(evidence_block_id=wrong_evidence),
        )

        relocated = normalized["term_candidates"][0]["evidence_block_id"]
        evidence = next(
            block for block in self.pack["evidence_blocks"] if block["source_block_id"] == relocated
        )
        self.assertIn("complexity", evidence["source_text"].casefold())

    def test_candidate_can_be_grounded_in_unsampled_book_text(self) -> None:
        sampled_plural = next(
            block
            for block in self.pack["evidence_blocks"]
            if "deep modules" in block["source_text"]
        )
        self.assertFalse(
            any("deep module " in block["source_text"] for block in self.pack["evidence_blocks"])
        )
        payload = self._analysis_payload(
            source_term="deep module",
            target_term="深模块",
            evidence_block_id=sampled_plural["source_block_id"],
        )

        apply_book_analysis(
            self.storage,
            self.book_id,
            payload,
            source="test-analysis",
            profile_version="analysis-v1",
        )

        candidate = self.storage.list_term_candidates(self.book_id)[0]
        self.assertIn("deep module", candidate["evidence_source_text"])
        self.assertNotIn(
            candidate["evidence_block_id"],
            {block["source_block_id"] for block in self.pack["evidence_blocks"]},
        )

    def test_candidate_evidence_allows_case_normalization(self) -> None:
        payload = self._analysis_payload(
            source_term="pull complexity downwards",
            target_term="下沉复杂性",
        )

        apply_book_analysis(
            self.storage,
            self.book_id,
            payload,
            source="test-analysis",
            profile_version="analysis-v1",
        )

        candidate = self.storage.list_term_candidates(self.book_id)[0]
        self.assertIn("Pull Complexity Downwards", candidate["evidence_source_text"])

    def test_candidate_absent_from_the_entire_book_is_quarantined(self) -> None:
        payload = self._analysis_payload(source_term="imaginary architecture term")

        result = apply_book_analysis(
            self.storage,
            self.book_id,
            payload,
            source="test-analysis",
            profile_version="analysis-v1",
        )

        self.assertEqual([], result["candidates"])
        self.assertIn("imaginary architecture term", result["validation_warnings"][0])

    def test_invalid_candidate_does_not_discard_valid_candidates(self) -> None:
        payload = self._analysis_payload()
        payload["term_candidates"].append(
            {
                "source_term": "imaginary architecture term",
                "target_term": "虚构术语",
                "evidence_block_id": self.pack["evidence_blocks"][0]["source_block_id"],
                "note": "模型幻觉",
                "priority": "high",
            }
        )

        result = apply_book_analysis(
            self.storage,
            self.book_id,
            payload,
            source="test-analysis",
            profile_version="analysis-v1",
        )

        self.assertEqual(["complexity"], [item["source_term"] for item in result["candidates"]])
        self.assertEqual(1, len(result["validation_warnings"]))

    def test_analysis_requires_all_contract_arrays(self) -> None:
        payload = self._analysis_payload()
        payload.pop("risks")

        with self.assertRaisesRegex(BookAnalysisValidationError, "risks"):
            validate_book_analysis(self.pack, payload)

    def test_pending_candidate_is_not_a_translation_fact(self) -> None:
        self._apply_analysis()

        latest = self.storage.latest_book_analysis(self.book_id)
        candidates = self.storage.list_term_candidates(self.book_id)
        context = build_context_pack(self.storage, self.section_ids[0])

        self.assertEqual("全书围绕复杂性展开。", latest["summary"])
        self.assertEqual("pending", candidates[0]["status"])
        self.assertFalse(
            any(
                term["source_term"].casefold() == "complexity" for term in context["term_decisions"]
            )
        )

    def test_context_continuity_defaults_without_analysis_or_prior_summaries(self) -> None:
        context = build_context_pack(self.storage, self.section_ids[0])

        self.assertEqual(
            {
                "summary": "",
                "translation_principles": [],
                "risks": [],
            },
            context["continuity"]["book_analysis"],
        )
        self.assertIsNone(context["continuity"]["current_section_card"])
        self.assertEqual([], context["continuity"]["previous_section_summaries"])
        self.assertIn(
            "待翻译的 blocks 才是本章正文的事实源",
            context["translation_contract"],
        )
        self.assertIn("不得把大纲", context["translation_contract"])

    def test_context_inherits_outline_analysis_card_and_only_prior_summaries(self) -> None:
        sections = self.storage.list_sections(self.book_id)
        self.storage.add_book_analysis(
            self.book_id,
            {
                "summary": "全书分析摘要",
                "translation_principles": ["保持技术论证的准确性"],
                "risks": ["边界一词需要根据上下文处理"],
                "section_cards": [
                    {
                        "section_id": self.section_ids[1],
                        "note": "本章承接第一章的复杂性论证。",
                    }
                ],
            },
            [],
            source="test-analysis",
            profile_version="analysis-v1",
        )
        self.storage.set_section_analysis(
            self.section_ids[0],
            {"chapter_summary": "第一章已经界定复杂性的核心含义。"},
        )
        self.storage.set_section_analysis(
            self.section_ids[1],
            {"chapter_summary": "当前章已有的旧摘要不应进入自己的上下文。"},
        )

        first_context = build_context_pack(self.storage, self.section_ids[0])
        second_context = build_context_pack(self.storage, self.section_ids[1])
        continuity = second_context["continuity"]

        self.assertEqual(
            [
                {
                    "section_id": section["id"],
                    "title": section["title"],
                    "ordinal": section["ordinal"],
                    "role": section["role"],
                }
                for section in sections
            ],
            continuity["outline"],
        )
        self.assertEqual(
            {
                "summary": "全书分析摘要",
                "translation_principles": ["保持技术论证的准确性"],
                "risks": ["边界一词需要根据上下文处理"],
            },
            continuity["book_analysis"],
        )
        self.assertEqual(
            {
                "section_id": self.section_ids[1],
                "note": "本章承接第一章的复杂性论证。",
            },
            continuity["current_section_card"],
        )
        self.assertEqual(
            [
                {
                    "section_id": self.section_ids[0],
                    "title": sections[0]["title"],
                    "ordinal": sections[0]["ordinal"],
                    "summary": "第一章已经界定复杂性的核心含义。",
                }
            ],
            continuity["previous_section_summaries"],
        )
        self.assertEqual(
            [],
            first_context["continuity"]["previous_section_summaries"],
        )

    def test_confirmation_finds_the_earliest_translatable_occurrence(self) -> None:
        candidate = self._apply_analysis()

        decision = self.storage.confirm_term_candidate(candidate["id"])
        first_context = build_context_pack(self.storage, self.section_ids[0])
        later_context = build_context_pack(self.storage, self.section_ids[1])
        first_term = self._context_term(first_context)
        later_term = self._context_term(later_context)

        self.assertEqual(self.first_occurrence_id, decision["first_source_block_id"])
        self.assertEqual(self.first_occurrence_id, first_term["first_source_block_id"])
        self.assertEqual("mark_first_occurrence", first_term["marker_policy"])
        self.assertEqual(
            "复杂性（complexity）",
            first_term["required_first_rendering"],
        )
        contract = first_context["translation_contract"]
        self.assertIn("required_first_rendering", contract)
        self.assertIn("唯一允许的首次标注形式", contract)
        self.assertIn("大小写完全一致", contract)
        self.assertIn("只有 required_first_rendering 不存在时", contract)
        self.assertIn("marker_policy 为 chinese_only 时", contract)
        self.assertIn("required_first_rendering 原样出现一次后", contract)
        self.assertIn("纯大写缩写", contract)
        self.assertIn("首次释义后可继续使用该缩写", contract)
        self.assertIn("引号和大小写变化", contract)
        self.assertIn("demo、sample、project、resource", contract)
        self.assertIn("人类可读名称", contract)
        self.assertIn("不构成 chinese_only 的例外", contract)
        self.assertIn("[[code:...]] 中的内容必须原样保留", contract)
        self.assertIn("term_decisions 优先于一般的专业术语首次标注规则", contract)
        self.assertIn("更长复合术语的一部分", contract)
        self.assertIn("正文必须使用全中文", contract)
        self.assertIn("glossary_candidates", contract)
        self.assertIn("open_questions", contract)
        self.assertEqual("chinese_only", later_term["marker_policy"])
        self.assertNotIn("required_first_rendering", later_term)

    def test_confirmation_prefers_the_first_body_occurrence(self) -> None:
        with sqlite3.connect(self.database_path) as connection:
            connection.execute(
                "UPDATE sections SET role = 'frontmatter' WHERE id = ?",
                (self.section_ids[0],),
            )
        candidate = self._apply_analysis()

        decision = self.storage.confirm_term_candidate(candidate["id"])

        self.assertEqual(self.later_evidence_id, decision["first_source_block_id"])

    def test_contract_distinguishes_human_names_from_machine_identifiers(self) -> None:
        contract = build_context_pack(self.storage, self.section_ids[0])["translation_contract"]

        self.assertIn("即使 EPUB 未标记为等宽代码", contract)
        self.assertIn("CubeMapGS", contract)
        self.assertIn("CascadedShadowMaps11", contract)
        self.assertIn("必须逐字符保留，不得意译", contract)
        self.assertIn("“Cube Map” demo", contract)
        self.assertIn("必须按 term_decisions 翻译", contract)
        self.assertRegex(contract, r"source_term 的\s+大小写或空格变体")
        self.assertIn("仍服从术语规则", contract)
        self.assertNotIn(
            "只有 [[code:...]] 中的文件名、路径和程序标识符可以",
            contract,
        )

    def test_confirmed_term_marker_can_appear_only_in_the_first_block(self) -> None:
        candidate = self._apply_analysis()
        self.storage.confirm_term_candidate(candidate["id"])
        first_context = build_context_pack(self.storage, self.section_ids[0])
        later_context = build_context_pack(self.storage, self.section_ids[1])

        validate_translation_result(first_context, self._translation_payload(first_context))
        validate_translation_result(later_context, self._translation_payload(later_context))

        repeated_in_first_chapter = self._translation_payload(
            first_context, mark_every_occurrence=True
        )
        repeated_in_later_chapter = self._translation_payload(
            later_context, mark_every_occurrence=True
        )
        for payload in (repeated_in_first_chapter, repeated_in_later_chapter):
            with (
                self.subTest(payload=payload),
                self.assertRaisesRegex(TranslationValidationError, "首次|标注|重复"),
            ):
                validate_translation_result(
                    first_context if payload is repeated_in_first_chapter else later_context,
                    payload,
                )

    def test_required_first_rendering_rejects_different_source_casing(self) -> None:
        candidate = self._apply_analysis()
        self.storage.confirm_term_candidate(candidate["id"])
        context = build_context_pack(self.storage, self.section_ids[0])
        payload = self._translation_payload(context)
        first_translation = next(
            item
            for item in payload["translations"]
            if item["source_block_id"] == self.first_occurrence_id
        )
        first_translation["translated_text"] = "复杂性（Complexity）是核心约束。"

        with self.assertRaisesRegex(TranslationValidationError, "required_first_rendering"):
            validate_translation_result(context, payload)

    def test_required_first_rendering_rejects_allowed_abbreviation_variant(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "heading",
                    "source_text": "Least Recently Used (LRU)",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Least Recently Used",
                    "target_term": "最近最久未使用",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "required_first_rendering": "最近最久未使用（Least Recently Used）",
                    "allowed_abbreviations": ["LRU"],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "block-1",
                    "translated_text": "最近最久未使用（Least Recently Used，LRU）",
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        with self.assertRaisesRegex(TranslationValidationError, "required_first_rendering"):
            validate_translation_result(context, payload)

    def test_confirmed_term_marker_accepts_source_abbreviation(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "paragraph",
                    "source_text": "Thread Control Block (TCB)",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Thread Control Block (TCB)",
                    "target_term": "线程控制块",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "block-1",
                    "translated_text": "线程控制块（TCB）",
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_source_abbreviation_can_repeat_after_the_first_marker(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "later-1",
                    "kind": "paragraph",
                    "source_text": "The TCB stores the thread state.",
                },
                {
                    "source_block_id": "later-2",
                    "kind": "paragraph",
                    "source_text": "Each thread has a TCB.",
                },
            ],
            "term_decisions": [
                {
                    "source_term": "Thread Control Block (TCB)",
                    "target_term": "线程控制块",
                    "first_source_block_id": "earlier-block",
                    "marker_policy": "chinese_only",
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "later-1",
                    "translated_text": "线程控制块（TCB）保存线程状态。",
                },
                {
                    "source_block_id": "later-2",
                    "translated_text": "每个线程都有一个线程控制块（TCB）。",
                },
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_abbreviation_can_repeat_later_in_the_first_term_section(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "first-block",
                    "kind": "heading",
                    "source_text": "Translation Lookaside Buffers",
                },
                {
                    "source_block_id": "later-block",
                    "kind": "paragraph",
                    "source_text": "A TLB caches recent translations.",
                },
            ],
            "term_decisions": [
                {
                    "source_term": "Translation Lookaside Buffers",
                    "target_term": "转换后备缓冲器",
                    "first_source_block_id": "first-block",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": ["TLB"],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "first-block",
                    "translated_text": ("转换后备缓冲器（Translation Lookaside Buffers，TLB）"),
                },
                {
                    "source_block_id": "later-block",
                    "translated_text": "转换后备缓冲器（TLB）缓存近期的转换结果。",
                },
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_pure_acronym_term_can_repeat_after_its_first_explanation(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "first-block",
                    "kind": "paragraph",
                    "source_text": "The FAT file system is widely used.",
                },
                {
                    "source_block_id": "later-block",
                    "kind": "paragraph",
                    "source_text": "Each file has a FAT entry.",
                },
            ],
            "term_decisions": [
                {
                    "source_term": "FAT",
                    "target_term": "文件分配表",
                    "first_source_block_id": "first-block",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": [],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "first-block",
                    "translated_text": "文件分配表（FAT）文件系统被广泛使用。",
                },
                {
                    "source_block_id": "later-block",
                    "translated_text": "每个文件都有一个 FAT 条目。",
                },
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_pure_acronym_first_marker_accepts_source_plural(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "first-block",
                    "kind": "paragraph",
                    "source_text": "Several RAIDs improve reliability.",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "RAID",
                    "target_term": "廉价磁盘冗余阵列",
                    "first_source_block_id": "first-block",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": [],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "first-block",
                    "translated_text": "多个廉价磁盘冗余阵列（RAIDs）可提高可靠性。",
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_pure_acronym_first_marker_accepts_its_source_expansion(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "first-block",
                    "kind": "paragraph",
                    "source_text": (
                        "Redundant Arrays of Inexpensive Disks (RAIDs) improve reliability."
                    ),
                }
            ],
            "term_decisions": [
                {
                    "source_term": "RAID",
                    "target_term": "廉价磁盘冗余阵列",
                    "first_source_block_id": "first-block",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": [],
                    "allowed_expansions": ["Redundant Arrays of Inexpensive Disks"],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "first-block",
                    "translated_text": (
                        "廉价磁盘冗余阵列（Redundant Arrays of Inexpensive Disks，RAID）"
                        "可提高可靠性。"
                    ),
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_confirmed_term_marker_accepts_discovered_abbreviation(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "heading",
                    "source_text": "Least Recently Used (LRU)",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Least Recently Used",
                    "target_term": "最近最久未使用",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": ["LRU"],
                }
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "block-1",
                    "translated_text": "最近最久未使用（Least Recently Used，LRU）",
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_context_discovers_an_abbreviation_recorded_in_the_term_note(self) -> None:
        self.storage.add_term(
            self.book_id,
            "Pull Complexity Downwards",
            "下推复杂性",
            "建议首次标注缩写 PCD。",
        )

        context = build_context_pack(self.storage, self.section_ids[0])
        term = next(
            item
            for item in context["term_decisions"]
            if item["source_term"] == "Pull Complexity Downwards"
        )

        self.assertEqual(["PCD"], term["allowed_abbreviations"])

    def test_context_ignores_unrelated_acronyms_in_the_term_note(self) -> None:
        self.storage.add_term(
            self.book_id,
            "deep module",
            "深模块",
            "全章主题并与提示方法、RAG 形成关键对比。",
        )

        context = build_context_pack(self.storage, self.section_ids[0])
        term = next(
            item for item in context["term_decisions"] if item["source_term"] == "deep module"
        )

        self.assertEqual([], term["allowed_abbreviations"])

    def test_specific_term_marker_covers_nested_term_in_the_same_first_block(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "heading",
                    "source_text": "base and bound memory protection",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Memory Protection",
                    "target_term": "内存保护",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": [],
                },
                {
                    "source_term": "base and bound memory protection",
                    "target_term": "基址与界限内存保护",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "allowed_abbreviations": [],
                },
            ],
        }
        for translated_text in (
            "基址与界限内存保护（base and bound memory protection）",
            (
                "内存保护（Memory Protection）包括"
                "基址与界限内存保护（base and bound memory protection）。"
            ),
        ):
            with self.subTest(translated_text=translated_text):
                validate_translation_result(
                    context,
                    {
                        "translations": [
                            {
                                "source_block_id": "block-1",
                                "translated_text": translated_text,
                            }
                        ],
                        "chapter_summary": "摘要",
                        "glossary_candidates": [],
                        "open_questions": [],
                    },
                )

    def test_specific_required_rendering_covers_nested_required_term(self) -> None:
        context = {
            "blocks": [
                {
                    "source_block_id": "block-1",
                    "kind": "heading",
                    "source_text": "base and bound memory protection",
                }
            ],
            "term_decisions": [
                {
                    "source_term": "Memory Protection",
                    "target_term": "内存保护",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "required_first_rendering": "内存保护（Memory Protection）",
                    "allowed_abbreviations": [],
                },
                {
                    "source_term": "base and bound memory protection",
                    "target_term": "基址与界限内存保护",
                    "first_source_block_id": "block-1",
                    "marker_policy": "mark_first_occurrence",
                    "required_first_rendering": (
                        "基址与界限内存保护（base and bound memory protection）"
                    ),
                    "allowed_abbreviations": [],
                },
            ],
        }
        payload = {
            "translations": [
                {
                    "source_block_id": "block-1",
                    "translated_text": ("基址与界限内存保护（base and bound memory protection）"),
                }
            ],
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }

        validate_translation_result(context, payload)

    def test_confirmed_term_marker_cannot_repeat_inside_the_first_block(self) -> None:
        candidate = self._apply_analysis()
        self.storage.confirm_term_candidate(candidate["id"])
        context = build_context_pack(self.storage, self.section_ids[0])
        payload = self._translation_payload(context)
        first_block_id = self.first_occurrence_id
        first_translation = next(
            item for item in payload["translations"] if item["source_block_id"] == first_block_id
        )
        first_translation["translated_text"] += " 再次写作复杂性（complexity）。"

        with self.assertRaisesRegex(TranslationValidationError, "首次|标注|重复"):
            validate_translation_result(context, payload)

    def test_confirmed_english_term_cannot_leak_after_its_first_block(self) -> None:
        candidate = self._apply_analysis()
        self.storage.confirm_term_candidate(candidate["id"])
        context = build_context_pack(self.storage, self.section_ids[1])
        payload = self._translation_payload(context)
        translated = next(
            item
            for item in payload["translations"]
            if "complexity"
            in next(
                block["source_text"].casefold()
                for block in context["blocks"]
                if block["source_block_id"] == item["source_block_id"]
            )
        )
        translated["translated_text"] = "复杂性 complexity 再次出现。"

        with self.assertRaisesRegex(TranslationValidationError, "首次|标注|英文"):
            validate_translation_result(context, payload)

    def test_overlapping_terms_do_not_treat_another_valid_marker_as_a_leak(self) -> None:
        for source_term, target_term in (
            ("complexity", "复杂性"),
            ("central constraint", "核心约束"),
            ("constraint", "约束"),
        ):
            candidate = self._apply_analysis(source_term=source_term, target_term=target_term)
            self.storage.confirm_term_candidate(candidate["id"])
        context = build_context_pack(self.storage, self.section_ids[0])
        payload = self._translation_payload(context)
        first_translation = next(
            item
            for item in payload["translations"]
            if item["source_block_id"] == self.first_occurrence_id
        )
        first_translation["translated_text"] = (
            "复杂性（complexity）是核心约束（central constraint），"
            "这里的约束（constraint）必须统一。"
        )

        validate_translation_result(context, payload)

    def test_new_decision_for_the_same_source_term_supersedes_the_old_one(self) -> None:
        first_candidate = self._apply_analysis(target_term="复杂性")
        self.storage.confirm_term_candidate(first_candidate["id"])
        second_candidate = self._apply_analysis(source_term="Complexity", target_term="复杂度")

        self.storage.confirm_term_candidate(second_candidate["id"])

        decisions = self.storage.list_terms(self.book_id)
        active = [decision for decision in decisions if decision["status"] == "active"]
        superseded = [decision for decision in decisions if decision["status"] == "superseded"]
        self.assertEqual(["复杂度"], [decision["target_term"] for decision in active])
        self.assertEqual(["复杂性"], [decision["target_term"] for decision in superseded])

    def test_analysis_job_runs_through_the_worker_and_persists_proposals(self) -> None:
        job_id = self.storage.create_book_analysis_job(self.book_id)
        worker = JobWorker(self.storage, client_factory=lambda: FakeAnalysisClient())

        worker.process_job(job_id)

        job = self.storage.get_job(job_id)
        analysis = self.storage.latest_book_analysis(self.book_id)
        candidates = self.storage.list_term_candidates(self.book_id)
        calls = self.storage.list_model_calls(job_id)
        self.assertEqual("completed", job["status"])
        self.assertEqual("fake:analysis-model", analysis["source"])
        self.assertEqual("pending", candidates[0]["status"])
        self.assertEqual("complexity", candidates[0]["source_term"])
        self.assertEqual((240, 80), (calls[0]["input_tokens"], calls[0]["output_tokens"]))

    def test_analysis_capacity_accepts_codex_without_a_published_output_limit(self) -> None:
        estimated_input = ensure_book_analysis_capacity(
            self.pack,
            max_output_tokens=None,
            context_window_tokens=272_000,
        )

        self.assertGreater(estimated_input, 0)

    def test_analysis_capacity_reserves_estimated_output_inside_272k_context(self) -> None:
        near_limit_pack = {"outline": [], "padding": "x" * 675_000}

        with self.assertRaisesRegex(ConflictError, "上下文的安全预算"):
            ensure_book_analysis_capacity(
                near_limit_pack,
                max_output_tokens=None,
                context_window_tokens=272_000,
            )

    def test_analysis_capacity_does_not_reserve_the_entire_api_output_ceiling(self) -> None:
        large_but_safe_pack = {"outline": [], "padding": "x" * 330_000}

        estimated_input = ensure_book_analysis_capacity(
            large_but_safe_pack,
            max_output_tokens=128_000,
            context_window_tokens=272_000,
        )

        self.assertGreater(estimated_input, 100_000)

    def test_analysis_capacity_rejects_an_insufficient_output_limit(self) -> None:
        with self.assertRaisesRegex(ConflictError, "输出预算"):
            ensure_book_analysis_capacity(
                self.pack,
                max_output_tokens=1_000,
                context_window_tokens=272_000,
            )

    def _analysis_payload(
        self,
        *,
        source_term: str = "complexity",
        target_term: str = "复杂性",
        evidence_block_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "summary": "全书围绕复杂性展开。",
            "translation_principles": [],
            "risks": [],
            "section_cards": [],
            "term_candidates": [
                {
                    "source_term": source_term,
                    "target_term": target_term,
                    "evidence_block_id": evidence_block_id or self.later_evidence_id,
                    "note": "核心设计概念",
                }
            ],
        }

    def _apply_analysis(
        self,
        *,
        source_term: str = "complexity",
        target_term: str = "复杂性",
    ) -> dict[str, Any]:
        payload = self._analysis_payload(source_term=source_term, target_term=target_term)
        apply_book_analysis(
            self.storage,
            self.book_id,
            payload,
            source="test-analysis",
            profile_version="analysis-v1",
        )
        return next(
            candidate
            for candidate in self.storage.list_term_candidates(self.book_id)
            if candidate["status"] == "pending" and candidate["target_term"] == target_term
        )

    @staticmethod
    def _context_term(context: dict[str, Any]) -> dict[str, Any]:
        return next(
            term
            for term in context["term_decisions"]
            if term["source_term"].casefold() == "complexity"
        )

    def _translation_payload(
        self,
        context: dict[str, Any],
        *,
        mark_every_occurrence: bool = False,
    ) -> dict[str, Any]:
        translations = []
        for block in context["blocks"]:
            source = block["source_text"]
            contains_term = "complexity" in source.casefold()
            is_first = block["source_block_id"] == self.first_occurrence_id
            should_mark = contains_term and (is_first or mark_every_occurrence)
            if contains_term:
                translated = (
                    "复杂性（complexity）是核心约束。" if should_mark else "复杂性是核心约束。"
                )
            else:
                translated = "章节标题"
            translations.append(
                {
                    "source_block_id": block["source_block_id"],
                    "translated_text": translated,
                }
            )
        return {
            "translations": translations,
            "chapter_summary": "摘要",
            "glossary_candidates": [],
            "open_questions": [],
        }


if __name__ == "__main__":
    unittest.main()
