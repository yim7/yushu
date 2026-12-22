from __future__ import annotations

import hashlib
import unittest
import uuid

from yushu.domain import BlockKind, SectionRole
from yushu.epub import EncryptedContentError, EpubError, parse_epub

from .epub_factory import (
    make_css_monospace_code_epub,
    make_epub,
    make_flat_fragmented_chapter_epub,
    make_fragmented_toc_epub,
    make_html_script_epub,
    make_inline_image_epub,
    make_mathml_epub,
    make_mixed_content_epub,
    make_mixed_mathml_media_epub,
    make_multi_spine_chapter_epub,
)


class ParseEpubTests(unittest.TestCase):
    def test_preserves_html_superscripts_and_subscripts_as_inline_math(self) -> None:
        section = parse_epub(make_html_script_epub(), "html-script.epub").sections[0]
        scripted = next(block for block in section.blocks if block.source_text.startswith("Powers"))

        self.assertEqual("Powers 232, xi, and 2n+1 remain.", scripted.source_text)
        self.assertEqual(
            "Powers 2[[math:m1]], x[[math:m2]], and 2[[math:m3]] remain.",
            scripted.metadata["inline_source_text"],
        )
        spans = scripted.metadata["inline_math_spans"]
        self.assertEqual(
            ["32", "i", "n+1"],
            [span["fallback_text"] for span in spans],
        )
        self.assertIn("<msup>", spans[0]["markup"])
        self.assertIn("<msub>", spans[1]["markup"])
        self.assertIn("<msup>", spans[2]["markup"])

        table = next(block for block in section.blocks if block.kind is BlockKind.TABLE)
        self.assertEqual("Limit 216.", table.source_text)
        self.assertEqual([["Limit 2[[math:m1]]."]], table.metadata["rows"])
        table_span = table.metadata["table_math_spans"][0]
        self.assertEqual("cell", table_span["scope"])
        self.assertEqual("16", table_span["fallback_text"])
        self.assertIn("<msup>", table_span["markup"])

        statement = next(
            block for block in section.blocks if block.source_text == "Statement."
        )
        self.assertEqual(1, len(statement.metadata["inline_refs"]))
        self.assertNotIn("inline_math_spans", statement.metadata)

    def test_preserves_and_sanitizes_display_and_inline_mathml(self) -> None:
        epub = make_mathml_epub()
        first = parse_epub(epub, "mathml.epub").sections[0]
        second = parse_epub(epub, "mathml.epub").sections[0]

        display_text = [
            "Score(D)",
            "=",
            "∑",
            "i",
            "=",
            "1",
            "n",
            "1",
            "k",
            "+",
            "r",
            "i",
            "(",
            "D",
            ")",
        ]
        display_blocks = list(first.blocks[1 : 1 + len(display_text)])
        self.assertEqual(display_text, [block.source_text for block in display_blocks])
        self.assertEqual(
            [block.id for block in display_blocks],
            [block.id for block in second.blocks[1 : 1 + len(display_text)]],
        )
        source_sha = hashlib.sha256(epub).hexdigest()
        expected_ids = []
        for ordinal, source_text in enumerate(display_text, start=1):
            fingerprint = hashlib.sha256(
                f"{BlockKind.PARAGRAPH}:{source_text}".encode()
            ).hexdigest()[:16]
            identity = (
                f"yushu:{source_sha}:block:OPS/text/chapter.xhtml:"
                f"{ordinal}:{fingerprint}"
            )
            expected_ids.append(uuid.uuid5(uuid.NAMESPACE_URL, identity).hex)
        self.assertEqual(expected_ids, [block.id for block in display_blocks])

        group = display_blocks[0].metadata["display_group"]
        self.assertEqual("mathml", group["kind"])
        self.assertEqual(len(display_blocks), group["size"])
        for index, block in enumerate(display_blocks):
            self.assertFalse(block.translatable)
            self.assertEqual(True, block.metadata["verbatim"])
            self.assertEqual("mathml", block.metadata["verbatim_kind"])
            self.assertEqual(group["id"], block.metadata["display_group"]["id"])
            self.assertEqual(index, block.metadata["display_group"]["index"])
            if index:
                self.assertNotIn("mathml", block.metadata)

        mathml = display_blocks[0].metadata["mathml"]
        markup = mathml["markup"]
        self.assertEqual(1, mathml["sanitizer_version"])
        self.assertEqual("Score of D", mathml["alttext"])
        self.assertIn(
            '<math xmlns="http://www.w3.org/1998/Math/MathML" alttext="Score of D">',
            markup,
        )
        self.assertIn('<mtext mathvariant="normal">Score(D)</mtext>', markup)
        self.assertIn('<mo form="infix">=</mo>', markup)
        self.assertIn('<mspace width="0.5em"></mspace>', markup)
        for unsafe_fragment in ("onclick", "onmouseover", "style=", "xlink", "href="):
            self.assertNotIn(unsafe_fragment, markup)

        inline = first.blocks[1 + len(display_text)]
        self.assertEqual("The rank ri(D) remains stable.", inline.source_text)
        self.assertTrue(inline.translatable)
        self.assertEqual(
            "The rank [[math:m1]] remains stable.",
            inline.metadata["inline_source_text"],
        )
        self.assertEqual(1, len(inline.metadata["inline_math_spans"]))
        inline_span = inline.metadata["inline_math_spans"][0]
        self.assertEqual("[[math:m1]]", inline_span["token"])
        self.assertEqual("ri(D)", inline_span["fallback_text"])
        self.assertEqual("r sub i of D", inline_span["alttext"])
        self.assertEqual(1, inline_span["sanitizer_version"])
        self.assertIn("<msub><mi>r</mi><mi>i</mi></msub>", inline_span["markup"])

        legacy_fingerprint = hashlib.sha256(
            f"{BlockKind.PARAGRAPH}:The rank ri(D) remains stable.".encode()
        ).hexdigest()[:16]
        legacy_identity = (
            f"yushu:{source_sha}:block:OPS/text/chapter.xhtml:"
            f"{inline.ordinal}:{legacy_fingerprint}"
        )
        self.assertEqual(
            uuid.uuid5(uuid.NAMESPACE_URL, legacy_identity).hex,
            inline.id,
        )

        fake = next(
            block
            for block in first.blocks
            if block.source_text == "Fake not MathML stays text."
        )
        self.assertEqual("Fake not MathML stays text.", fake.source_text)
        self.assertNotIn("inline_math_spans", fake.metadata)

        for source_text in (
            "Quote q2.",
            "Item xi.",
            "Term t2",
            "Description di.",
        ):
            with self.subTest(source_text=source_text):
                block = next(
                    candidate
                    for candidate in first.blocks
                    if candidate.source_text == source_text
                )
                self.assertIn("[[math:m1]]", block.metadata["inline_source_text"])
                self.assertEqual(1, len(block.metadata["inline_math_spans"]))

        table = next(block for block in first.blocks if block.kind is BlockKind.TABLE)
        self.assertEqual(
            "Group\tScore\nHuman α\t76.5\nHuman β\t84.4\nHuman ζ\t100.0",
            table.source_text,
        )
        self.assertEqual(
            [
                ["Group", "Score"],
                ["Human [[math:m4]]", "76.5"],
                ["Human [[math:m5]]", "84.4"],
                ["Human [[math:m6]]", "100.0"],
            ],
            table.metadata["rows"],
        )
        self.assertEqual(
            "Exposure [[math:m1]], [[math:m2]], and [[math:m3]].",
            table.metadata["table_caption"],
        )
        table_math = table.metadata["table_math_spans"]
        self.assertEqual(6, len(table_math))
        self.assertEqual(
            ["caption", "caption", "caption", "cell", "cell", "cell"],
            [span["scope"] for span in table_math],
        )
        self.assertEqual(
            (1, 0),
            (table_math[3]["row_index"], table_math[3]["cell_index"]),
        )
        self.assertEqual("[[math:m4]]", table_math[3]["token"])
        self.assertIn("<mi>α</mi>", table_math[3]["markup"])
        self.assertEqual(1, table_math[3]["sanitizer_version"])

        legacy_fingerprint = hashlib.sha256(
            f"{BlockKind.TABLE}:{table.source_text}".encode()
        ).hexdigest()[:16]
        legacy_identity = (
            f"yushu:{source_sha}:block:OPS/text/chapter.xhtml:"
            f"{table.ordinal}:{legacy_fingerprint}"
        )
        self.assertEqual(uuid.uuid5(uuid.NAMESPACE_URL, legacy_identity).hex, table.id)

        unsupported_inline = next(
            block
            for block in first.blocks
            if block.source_text
            == "Unsupported inline ∑in remains readable."
        )
        unsupported_span = unsupported_inline.metadata["inline_math_spans"][0]
        self.assertEqual("", unsupported_span["markup"])
        self.assertEqual("sum from i to n", unsupported_span["alttext"])
        self.assertEqual("∑in", unsupported_span["fallback_text"])

        unsupported_display = next(
            block
            for block in first.blocks
            if block.metadata.get("mathml", {}).get("alttext")
            == "two by two matrix"
        )
        self.assertEqual("", unsupported_display.metadata["mathml"]["markup"])
        self.assertEqual(
            "two by two matrix",
            unsupported_display.metadata["mathml"]["alttext"],
        )

    def test_display_mathml_nested_in_text_containers_is_not_inline(self) -> None:
        section = parse_epub(make_mathml_epub(), "mathml.epub").sections[0]

        for alttext in (
            "paragraph display",
            "heading display",
            "list display",
        ):
            with self.subTest(alttext=alttext):
                leader = next(
                    block
                    for block in section.blocks
                    if block.metadata.get("mathml", {}).get("alttext") == alttext
                )
                self.assertEqual("mathml", leader.metadata["display_group"]["kind"])
                self.assertFalse(leader.translatable)

        inline_alttexts = {
            span["alttext"]
            for block in section.blocks
            for span in block.metadata.get("inline_math_spans", [])
        }
        self.assertTrue(
            {
                "paragraph display",
                "heading display",
                "list display",
            }.isdisjoint(inline_alttexts)
        )

    def test_mixed_media_containers_keep_legacy_mathml_fragment_boundaries(self) -> None:
        epub = make_mixed_mathml_media_epub()
        first = parse_epub(
            epub,
            "mixed-mathml-media.epub",
        ).sections[0]
        second = parse_epub(
            epub,
            "mixed-mathml-media.epub",
        ).sections[0]

        self.assertEqual(
            [
                "Mixed MathML",
                "Image before",
                "z",
                "2",
                "beside",
                "",
                "after image.",
                "Code before",
                "x",
                "i",
                "beside",
                "keep()",
                "after code.",
            ],
            [block.source_text for block in first.blocks],
        )
        self.assertEqual(
            [block.id for block in first.blocks],
            [block.id for block in second.blocks],
        )
        self.assertEqual(
            [
                (0, BlockKind.HEADING),
                (1, BlockKind.PARAGRAPH),
                (2, BlockKind.PARAGRAPH),
                (3, BlockKind.PARAGRAPH),
                (4, BlockKind.PARAGRAPH),
                (5, BlockKind.IMAGE),
                (6, BlockKind.PARAGRAPH),
                (7, BlockKind.PARAGRAPH),
                (8, BlockKind.PARAGRAPH),
                (9, BlockKind.PARAGRAPH),
                (10, BlockKind.PARAGRAPH),
                (11, BlockKind.CODE),
                (12, BlockKind.PARAGRAPH),
            ],
            [(block.ordinal, block.kind) for block in first.blocks],
        )
        self.assertFalse(
            any(block.metadata.get("inline_math_spans") for block in first.blocks)
        )
        for indexes, alttext in (((2, 3), "z2"), ((8, 9), "xi")):
            with self.subTest(alttext=alttext):
                formula = [first.blocks[index] for index in indexes]
                group = formula[0].metadata["display_group"]
                self.assertEqual("mathml", group["kind"])
                self.assertEqual(len(formula), group["size"])
                self.assertEqual(alttext, formula[0].metadata["mathml"]["alttext"])
                for index, block in enumerate(formula):
                    self.assertFalse(block.translatable)
                    self.assertTrue(block.metadata["verbatim"])
                    self.assertEqual("mathml", block.metadata["verbatim_kind"])
                    self.assertEqual(group["id"], block.metadata["display_group"]["id"])
                    self.assertEqual(index, block.metadata["display_group"]["index"])
                    if index:
                        self.assertNotIn("mathml", block.metadata)

    def test_parses_epub_into_stable_semantic_blocks(self) -> None:
        data = make_epub()

        first = parse_epub(data, "example.epub")
        second = parse_epub(data, "example.epub")

        self.assertEqual("Example Book", first.title)
        self.assertEqual("Example Author", first.author)
        self.assertEqual(first.id, second.id)
        self.assertEqual(1, len(first.sections))
        section = first.sections[0]
        self.assertEqual("1 Example Chapter", section.title)
        self.assertEqual(SectionRole.BODY, section.role)
        self.assertEqual(
            [
                BlockKind.HEADING,
                BlockKind.HEADING,
                BlockKind.PARAGRAPH,
                BlockKind.HEADING,
                BlockKind.LIST_ITEM,
                BlockKind.LIST_ITEM,
                BlockKind.CODE,
                BlockKind.IMAGE,
                BlockKind.CAPTION,
                BlockKind.TABLE,
                BlockKind.FOOTNOTE,
            ],
            [block.kind for block in section.blocks],
        )
        self.assertEqual(
            [block.id for block in section.blocks],
            [block.id for block in second.sections[0].blocks],
        )
        code = next(block for block in section.blocks if block.kind is BlockKind.CODE)
        image = next(block for block in section.blocks if block.kind is BlockKind.IMAGE)
        self.assertFalse(code.translatable)
        self.assertFalse(image.translatable)
        self.assertIn("# keep comment", code.source_text)
        self.assertIsNotNone(image.asset_id)
        table = next(block for block in section.blocks if block.kind is BlockKind.TABLE)
        self.assertEqual(
            [["Name", "Value"], ["A", "1"], ["Total"]], table.metadata["rows"]
        )
        self.assertEqual(2, table.metadata["spans"][2][0]["colspan"])

    def test_treats_spelled_number_chapters_and_parts_as_body(self) -> None:
        for title in (
            "Chapter One. The Flawed Human Brain",
            "Part One. Theory",
        ):
            with self.subTest(title=title):
                book = parse_epub(make_epub(toc_title=title), "example.epub")

                self.assertEqual(SectionRole.BODY, book.sections[0].role)

    def test_rejects_unsafe_zip_member(self) -> None:
        with self.assertRaises(EpubError):
            parse_epub(make_epub(unsafe_path=True), "unsafe.epub")

    def test_rejects_encrypted_body(self) -> None:
        with self.assertRaises(EncryptedContentError):
            parse_epub(make_epub(encrypted_body=True), "encrypted.epub")

    def test_splits_one_spine_document_at_toc_fragments(self) -> None:
        data = make_fragmented_toc_epub()

        first = parse_epub(data, "fragmented.epub")
        second = parse_epub(data, "fragmented.epub")

        self.assertEqual(
            [
                "Front Matter",
                "Contents",
                "1 Core Ideas",
                "Glossary",
                "About the Authors",
            ],
            [section.title for section in first.sections],
        )
        self.assertEqual(
            [
                SectionRole.FRONTMATTER,
                SectionRole.FRONTMATTER,
                SectionRole.BODY,
                SectionRole.BACKMATTER,
                SectionRole.BACKMATTER,
            ],
            [section.role for section in first.sections],
        )
        self.assertEqual(
            [
                ["Copyright notice.", "Copyright-only paragraph."],
                ["Visible Contents", "Contents-only paragraph."],
                [
                    "Visible Chapter One",
                    "Core lead with mixed text.",
                    "Core-only paragraph.",
                ],
                [
                    "Visible Glossary",
                    "deep module",
                    "A module with a simple interface.",
                ],
                ["Visible Authors", "Authors-only paragraph."],
            ],
            [[block.source_text for block in section.blocks] for section in first.sections],
        )
        self.assertEqual(
            [
                "OPS/text/book.xhtml",
                "OPS/text/book.xhtml#contents",
                "OPS/text/book.xhtml#chapter-one",
                "OPS/text/book.xhtml#glossary",
                "OPS/text/book.xhtml#authors",
            ],
            [section.source_href for section in first.sections],
        )
        self.assertEqual(
            [section.id for section in first.sections],
            [section.id for section in second.sections],
        )
        first_block_ids = [block.id for section in first.sections for block in section.blocks]
        second_block_ids = [block.id for section in second.sections for block in section.blocks]
        self.assertEqual(first_block_ids, second_block_ids)
        self.assertEqual(len(first_block_ids), len(set(first_block_ids)))

        self.assertEqual(
            [BlockKind.HEADING, BlockKind.HEADING, BlockKind.PARAGRAPH],
            [block.kind for block in first.sections[3].blocks],
        )
        core_paragraph = first.sections[2].blocks[2]
        authors_footnote = first.sections[4].blocks[1]
        self.assertEqual(
            authors_footnote.id,
            core_paragraph.metadata["inline_refs"][0]["note_block_id"],
        )
        self.assertEqual(
            core_paragraph.id,
            authors_footnote.metadata["backref_block_id"],
        )
        self.assertTrue(
            all(
                block.locator.href == "OPS/text/book.xhtml"
                for section in first.sections
                for block in section.blocks
            )
        )

    def test_does_not_partially_split_when_a_toc_fragment_is_missing(self) -> None:
        data = make_fragmented_toc_epub(missing_fragment=True)

        book = parse_epub(data, "fragmented.epub")

        self.assertEqual(1, len(book.sections))
        self.assertEqual("Contents", book.sections[0].title)
        self.assertIn(
            "A module with a simple interface.",
            [block.source_text for block in book.sections[0].blocks],
        )

    def test_groups_spine_documents_using_nested_major_chapter_boundaries(self) -> None:
        book = parse_epub(make_multi_spine_chapter_epub(), "multi-spine.epub")

        self.assertEqual(
            [
                "Front Matter",
                "Chapter 1 Vector Algebra",
                "Chapter 2 Matrix Algebra",
                "Appendix A: Windows",
                "Index",
            ],
            [section.title for section in book.sections],
        )
        chapter_one = book.sections[1]
        self.assertEqual(
            [
                "Chapter 1",
                "Chapter one begins.",
                "1.2 Continued Vectors",
                "Chapter one continues.",
            ],
            [block.source_text for block in chapter_one.blocks],
        )
        self.assertEqual(
            list(range(len(chapter_one.blocks))),
            [block.ordinal for block in chapter_one.blocks],
        )
        self.assertTrue(
            all(block.section_id == chapter_one.id for block in chapter_one.blocks)
        )
        self.assertEqual(SectionRole.BODY, chapter_one.role)
        self.assertEqual(SectionRole.BODY, book.sections[2].role)
        self.assertEqual(SectionRole.BACKMATTER, book.sections[3].role)
        self.assertEqual(SectionRole.BACKMATTER, book.sections[4].role)

    def test_groups_flat_fragmented_numeric_chapters_and_unlisted_pages(self) -> None:
        book = parse_epub(
            make_flat_fragmented_chapter_epub(),
            "flat-fragmented.epub",
        )

        self.assertEqual(
            [
                "Front Matter",
                "1. First Chapter",
                "2. Second Chapter",
                "Notes",
                "Index",
            ],
            [section.title for section in book.sections],
        )
        self.assertEqual(
            [
                SectionRole.FRONTMATTER,
                SectionRole.BODY,
                SectionRole.BODY,
                SectionRole.BACKMATTER,
                SectionRole.BACKMATTER,
            ],
            [section.role for section in book.sections],
        )

        chapter_one_text = [
            block.source_text for block in book.sections[1].blocks if block.source_text
        ]
        self.assertEqual(
            [
                "First Chapter",
                "Chapter one begins.",
                "A Topic",
                "Topic details.",
                "Continued Reasoning",
                "Unlisted chapter-one continuation.",
                "Chapter one ends.",
            ],
            chapter_one_text,
        )
        self.assertEqual(
            ["Second Chapter", "Chapter two material."],
            [
                block.source_text
                for block in book.sections[2].blocks
                if block.source_text
            ],
        )
        self.assertIn(
            "Notes material.",
            [block.source_text for block in book.sections[3].blocks],
        )
        self.assertIn(
            "Index material.",
            [block.source_text for block in book.sections[4].blocks],
        )

    def test_falls_back_when_major_boundaries_conflict_on_one_document(self) -> None:
        book = parse_epub(
            make_multi_spine_chapter_epub(conflicting_major_document=True),
            "conflicting-major.epub",
        )

        self.assertEqual(
            [
                "Introduction",
                "Chapter 1",
                "1.2 Continued Vectors",
                "Chapter 2",
                "Appendix A",
                "Index",
            ],
            [section.title for section in book.sections],
        )

    def test_preserves_mixed_text_images_and_nested_code_in_document_order(self) -> None:
        section = parse_epub(make_mixed_content_epub(), "mixed.epub").sections[0]

        self.assertEqual(
            [
                BlockKind.HEADING,
                BlockKind.PARAGRAPH,
                BlockKind.PARAGRAPH,
                BlockKind.IMAGE,
                BlockKind.LIST_ITEM,
                BlockKind.IMAGE,
                BlockKind.LIST_ITEM,
                BlockKind.LIST_ITEM,
                BlockKind.CODE,
                BlockKind.LIST_ITEM,
                BlockKind.PARAGRAPH,
                BlockKind.CODE,
                BlockKind.PARAGRAPH,
                BlockKind.CAPTION,
            ],
            [block.kind for block in section.blocks],
        )
        self.assertEqual(
            "Mixed text begins with emphasis and a link before a regular block.",
            section.blocks[1].source_text,
        )
        self.assertEqual(
            ["Diagram item.", "After diagram.", "Code item.", "After code."],
            [
                block.source_text
                for block in section.blocks
                if block.kind is BlockKind.LIST_ITEM
            ],
        )
        images = [block for block in section.blocks if block.kind is BlockKind.IMAGE]
        codes = [block for block in section.blocks if block.kind is BlockKind.CODE]
        self.assertEqual(2, len(images))
        self.assertTrue(all(block.asset_id for block in images))
        self.assertEqual(2, len(codes))
        self.assertTrue(all(not block.translatable for block in codes))
        self.assertIn("// keep comment", codes[0].source_text)

    def test_preserves_safe_media_text_groups_without_grouping_block_images(
        self,
    ) -> None:
        source = make_inline_image_epub()
        first = parse_epub(
            source,
            "inline-image.epub",
        ).sections[0]
        second = parse_epub(
            source,
            "inline-image.epub",
        ).sections[0]
        images = [block for block in first.blocks if block.kind is BlockKind.IMAGE]
        by_alt = {str(block.metadata["alt"]): block for block in images}

        self.assertEqual(
            [
                "example icon",
                "note icon",
                "standalone figure",
                "nested standalone",
                "multirow figure",
            ],
            [block.metadata["alt"] for block in images],
        )
        example_label = next(
            block for block in first.blocks if block.source_text == "Example 1.1"
        )
        callout_text = next(
            block for block in first.blocks if block.source_text == "Callout explanation."
        )
        example_group = by_alt["example icon"].metadata["display_group"]
        callout_group = by_alt["note icon"].metadata["display_group"]
        self.assertEqual("media_text", example_group["kind"])
        self.assertEqual(example_group, example_label.metadata["display_group"])
        self.assertEqual("media_text", callout_group["kind"])
        self.assertEqual(callout_group, callout_text.metadata["display_group"])
        self.assertNotEqual(example_group["id"], callout_group["id"])
        for alt in ("standalone figure", "nested standalone", "multirow figure"):
            self.assertNotIn("display_group", by_alt[alt].metadata)
        self.assertEqual(
            [
                block.metadata.get("display_group")
                for block in first.blocks
            ],
            [
                block.metadata.get("display_group")
                for block in second.blocks
            ],
        )

    def test_marks_wholly_monospace_css_blocks_as_verbatim_without_changing_kind(
        self,
    ) -> None:
        epub = make_css_monospace_code_epub()
        section = parse_epub(
            epub,
            "css-monospace-code.epub",
        ).sections[0]
        second_section = parse_epub(
            epub,
            "css-monospace-code.epub",
        ).sections[0]
        self.assertEqual(
            [
                (block.id, block.kind, block.source_text, block.ordinal)
                for block in section.blocks
            ],
            [
                (block.id, block.kind, block.source_text, block.ordinal)
                for block in second_section.blocks
            ],
        )

        numbered_heading = next(
            block for block in section.blocks if block.source_text == "4.1 PRELIMINARIES"
        )
        quote_code = next(
            block for block in section.blocks if "UINT Count;" in block.source_text
        )
        paragraph_code = next(
            block
            for block in section.blocks
            if block.source_text == "DrawIndexedInstanced();"
        )
        inherited_code = next(
            block for block in section.blocks if block.source_text == "InheritedCode();"
        )
        inline_style_code = next(
            block
            for block in section.blocks
            if block.source_text == "InlineStyleCode();"
        )
        mixed_prose = next(
            block
            for block in section.blocks
            if block.source_text == "Use Draw() in this paragraph."
        )

        self.assertEqual(BlockKind.PARAGRAPH, numbered_heading.kind)
        self.assertTrue(numbered_heading.translatable)
        self.assertEqual("heading", numbered_heading.metadata["structural_role"])
        self.assertEqual(2, numbered_heading.metadata["heading_level"])

        self.assertEqual(BlockKind.QUOTE, quote_code.kind)
        self.assertFalse(quote_code.translatable)
        self.assertEqual(True, quote_code.metadata["verbatim"])
        self.assertEqual("code", quote_code.metadata["verbatim_kind"])
        self.assertIn("// keep comment", quote_code.source_text)

        self.assertEqual(BlockKind.PARAGRAPH, paragraph_code.kind)
        self.assertFalse(paragraph_code.translatable)
        self.assertEqual(True, paragraph_code.metadata["verbatim"])
        self.assertEqual("code", paragraph_code.metadata["verbatim_kind"])

        for styled_code in (inherited_code, inline_style_code):
            self.assertEqual(BlockKind.PARAGRAPH, styled_code.kind)
            self.assertFalse(styled_code.translatable)
            self.assertEqual(True, styled_code.metadata["verbatim"])
            self.assertEqual("code", styled_code.metadata["verbatim_kind"])

        self.assertEqual(BlockKind.PARAGRAPH, mixed_prose.kind)
        self.assertTrue(mixed_prose.translatable)
        self.assertNotIn("verbatim", mixed_prose.metadata)

        legacy_fingerprint = hashlib.sha256(
            f"{mixed_prose.kind}:Use Draw() in this paragraph.".encode()
        ).hexdigest()[:16]
        identity = (
            f"yushu:{hashlib.sha256(epub).hexdigest()}:block:"
            f"OPS/text/chapter.xhtml:{mixed_prose.ordinal}:{legacy_fingerprint}"
        )
        self.assertEqual(
            uuid.uuid5(uuid.NAMESPACE_URL, identity).hex,
            mixed_prose.id,
        )

    def test_preserves_code_comments_and_tokenizes_inline_monospace_code(self) -> None:
        section = parse_epub(
            make_css_monospace_code_epub(),
            "css-monospace-code.epub",
        ).sections[0]

        line_comment = next(
            block
            for block in section.blocks
            if block.source_text.startswith("// Keep this standalone")
        )
        block_comment = next(
            block
            for block in section.blocks
            if block.source_text.startswith("/* Keep this standalone")
        )
        prose_with_marker = next(
            block
            for block in section.blocks
            if block.source_text.endswith("ordinary prose.")
        )
        pointer_example = next(
            block
            for block in section.blocks
            if block.source_text.startswith("Returns a raw pointer.")
        )
        initializer_example = next(
            block
            for block in section.blocks
            if block.source_text.startswith("Call the base initializer first:")
        )
        emphasis = next(
            block
            for block in section.blocks
            if block.source_text == "Use ordinary emphasis in this paragraph."
        )

        for comment in (line_comment, block_comment):
            self.assertFalse(comment.translatable)
            self.assertEqual(True, comment.metadata["verbatim"])
            self.assertEqual("code", comment.metadata["verbatim_kind"])
        self.assertTrue(prose_with_marker.translatable)
        self.assertNotIn("verbatim", prose_with_marker.metadata)

        for mixed_block, exact_fragments in (
            (
                pointer_example,
                [
                    "// SetGraphicsRootSignature expects "
                    "ID3D12RootSignature* argument.",
                    "mCommandList->SetGraphicsRootSignature(mRootSignature.Get());",
                ],
            ),
            (
                initializer_example,
                ["/* Rest of initialization code goes here */"],
            ),
        ):
            self.assertTrue(mixed_block.translatable)
            tokenized = mixed_block.metadata["inline_source_text"]
            spans = mixed_block.metadata["inline_code_spans"]
            self.assertTrue(
                all(fragment in mixed_block.source_text for fragment in exact_fragments)
            )
            self.assertTrue(all(fragment not in tokenized for fragment in exact_fragments))
            self.assertEqual(exact_fragments, [span["text"] for span in spans])
            self.assertTrue(
                all(tokenized.count(span["token"]) == 1 for span in spans)
            )

        self.assertNotIn("inline_code_spans", emphasis.metadata)
        self.assertNotIn("[[code:", emphasis.metadata.get("inline_source_text", ""))


if __name__ == "__main__":
    unittest.main()
