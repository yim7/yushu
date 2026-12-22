from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from yushu.domain import BlockKind
from yushu.pdf import PdfError, parse_pdf, read_pdf_asset

from .pdf_factory import (
    make_pdf,
    make_pdf_with_caption_reference_prose,
    make_pdf_with_compound_figure,
    make_pdf_with_inline_code_and_hanging_heading,
    make_pdf_with_separate_aligned_figures,
    make_pdf_with_two_captioned_figures,
)


class ParsePdfTests(unittest.TestCase):
    def test_decimal_figure_mentions_do_not_steal_caption_or_crop(self) -> None:
        for label in ("Figure", "Fig.", "Table", "Plate"):
            with self.subTest(label=label):
                book = parse_pdf(make_pdf_with_caption_reference_prose(label), "reference.pdf")
                blocks = [b for section in book.sections for b in section.blocks]
                body = next(b for b in blocks if "shows the first stage" in b.source_text)
                self.assertEqual(BlockKind.PARAGRAPH, body.kind)
                self.assertIn("This complete sentence belongs", body.source_text)
                captions = [b for b in blocks if b.kind is BlockKind.CAPTION]
                self.assertEqual([f"{label} 1.1. A complete diagram."],
                                 [b.source_text for b in captions])
                images = [b for b in blocks if b.kind is BlockKind.IMAGE]
                self.assertEqual(1, len(images))
                self.assertTrue(images[0].metadata["captioned"])

    def test_rejects_encrypted_and_textless_documents(self) -> None:
        for data, message in (
            (make_pdf(encrypted=True), "加密"),
            (make_pdf(blank=True), "文字层"),
            (make_pdf(extra_blank_pages=3), "多数页面"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(PdfError, message):
                parse_pdf(data, "example.pdf")

    def test_allows_one_page_without_text_in_an_otherwise_textual_document(self) -> None:
        book = parse_pdf(make_pdf(extra_blank_pages=1), "example.pdf")

        self.assertEqual("Example PDF Book", book.title)
        self.assertTrue(book.sections)

    def test_uses_outline_as_chapter_boundaries(self) -> None:
        book = parse_pdf(make_pdf(), "example.pdf")

        self.assertEqual("Example PDF Book", book.title)
        self.assertEqual("Example Author", book.author)
        self.assertEqual("pdf", book.source_format)
        self.assertEqual(
            ["1 Foundations", "2 Rendering"],
            [section.title for section in book.sections],
        )
        self.assertTrue(all(section.blocks for section in book.sections))

    def test_reconstructs_semantic_blocks_and_omits_running_matter(self) -> None:
        book = parse_pdf(make_pdf(), "example.pdf")
        blocks = book.sections[0].blocks

        self.assertEqual(
            [
                BlockKind.HEADING,
                BlockKind.PARAGRAPH,
                BlockKind.PARAGRAPH,
                BlockKind.HEADING,
                BlockKind.PARAGRAPH,
                BlockKind.LIST_ITEM,
                BlockKind.LIST_ITEM,
                BlockKind.CODE,
                BlockKind.IMAGE,
                BlockKind.CAPTION,
            ],
            [block.kind for block in blocks],
        )
        self.assertIn("a reliable parser", blocks[1].source_text)
        self.assertIn("repairs architecture when", blocks[1].source_text)
        self.assertEqual(
            "This indented paragraph deliberately continues across the page "
            "boundary without ending the sentence before the next heading.",
            blocks[2].source_text,
        )
        self.assertEqual("int main() {\n    return 0;\n}", blocks[7].source_text)
        all_text = "\n".join(block.source_text for block in blocks)
        self.assertNotIn("Example PDF Book", all_text)
        self.assertFalse(any(text == "1" or text == "2" for text in all_text.splitlines()))

    def test_exposes_pdf_source_locations_and_stable_ids(self) -> None:
        data = make_pdf()
        first = parse_pdf(data, "first.pdf")
        second = parse_pdf(data, "renamed.pdf")
        first_blocks = [block for section in first.sections for block in section.blocks]
        second_blocks = [block for section in second.sections for block in section.blocks]

        self.assertEqual(
            [block.id for block in first_blocks],
            [block.id for block in second_blocks],
        )
        self.assertTrue(all(block.locator.kind == "pdf" for block in first_blocks))
        self.assertTrue(all(block.locator.page_index is not None for block in first_blocks))
        self.assertTrue(all(block.locator.bbox is not None for block in first_blocks))

    def test_renders_a_complete_figure_region_as_one_asset(self) -> None:
        data = make_pdf()
        book = parse_pdf(data, "example.pdf")
        images = [
            block
            for section in book.sections
            for block in section.blocks
            if block.kind is BlockKind.IMAGE
        ]

        self.assertEqual(1, len(images))
        image = images[0]
        asset = next(asset for asset in book.assets if asset.id == image.asset_id)
        self.assertTrue(asset.href.startswith("pdf-crop:"))

        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.pdf"
            source_path.write_bytes(data)
            rendered = read_pdf_asset(source_path, asset.href)

        self.assertTrue(rendered.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(rendered), 1_000)

    def test_keeps_a_captioned_compound_vector_figure_in_one_complete_region(self) -> None:
        book = parse_pdf(make_pdf_with_compound_figure(), "compound.pdf")
        page_blocks = [
            block
            for section in book.sections
            for block in section.blocks
            if block.locator.page_index == 2
        ]
        images = [block for block in page_blocks if block.kind is BlockKind.IMAGE]

        self.assertEqual(1, len(images))
        image = images[0]
        self.assertTrue(image.metadata.get("captioned"))
        self.assertIsNotNone(image.locator.bbox)
        assert image.locator.bbox is not None
        self.assertLessEqual(image.locator.bbox[1], 77.5)
        self.assertGreaterEqual(image.locator.bbox[3], 276)
        source_texts = [block.source_text for block in page_blocks]
        self.assertIn(
            "Figure 2.1. One compound vector figure.",
            source_texts,
        )
        self.assertTrue(
            {
                "Obtain marker after allocating blocks A and B.",
                "Allocate additional blocks C, D and E.",
                "Free back to marker.",
                "Time",
            }.isdisjoint(source_texts)
        )
        caption = next(block for block in page_blocks if block.kind is BlockKind.CAPTION)
        assert caption.locator.bbox is not None
        self.assertLess(image.locator.bbox[3], caption.locator.bbox[1])

    def test_does_not_merge_aligned_graphics_across_body_prose(self) -> None:
        book = parse_pdf(make_pdf_with_separate_aligned_figures(), "separate.pdf")
        page_blocks = [
            block
            for section in book.sections
            for block in section.blocks
            if block.locator.page_index == 2
        ]

        images = sorted(
            (block for block in page_blocks if block.kind is BlockKind.IMAGE),
            key=lambda block: block.locator.bbox or (0, 0, 0, 0),
        )
        self.assertEqual(2, len(images))
        assert images[0].locator.bbox is not None
        assert images[1].locator.bbox is not None
        self.assertLess(images[0].locator.bbox[3], images[1].locator.bbox[1])
        self.assertIn(
            "This prose separates the figures.",
            [block.source_text for block in page_blocks],
        )

    def test_does_not_merge_graphics_that_have_separate_captions(self) -> None:
        book = parse_pdf(make_pdf_with_two_captioned_figures(), "two-captioned.pdf")
        page_blocks = [
            block
            for section in book.sections
            for block in section.blocks
            if block.locator.page_index == 2
        ]
        images = [block for block in page_blocks if block.kind is BlockKind.IMAGE]
        captions = [block for block in page_blocks if block.kind is BlockKind.CAPTION]

        self.assertEqual(2, len(images))
        self.assertTrue(all(image.metadata.get("captioned") for image in images))
        self.assertEqual(
            ["Figure 2.1. The upper graphic.", "Figure 2.2. The lower graphic."],
            [caption.source_text for caption in captions],
        )

    def test_serialises_concurrent_pdf_region_renders(self) -> None:
        data = make_pdf()
        book = parse_pdf(data, "example.pdf")
        image = next(
            block
            for section in book.sections
            for block in section.blocks
            if block.kind is BlockKind.IMAGE
        )
        asset = next(asset for asset in book.assets if asset.id == image.asset_id)

        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "source.pdf"
            source_path.write_bytes(data)
            with ThreadPoolExecutor(max_workers=4) as executor:
                rendered = list(
                    executor.map(
                        lambda _: read_pdf_asset(source_path, asset.href),
                        range(8),
                    )
                )

        self.assertEqual(8, len(rendered))
        self.assertTrue(all(data.startswith(b"\x89PNG\r\n\x1a\n") for data in rendered))

    def test_recognises_table_and_plate_captions_as_complete_regions(self) -> None:
        for label in (
            "Table 1.1. A complete table.",
            "Plate IV. A complete plate.",
        ):
            with self.subTest(label=label):
                book = parse_pdf(make_pdf(caption_label=label), "example.pdf")
                first = book.sections[0].blocks
                image = next(block for block in first if block.kind is BlockKind.IMAGE)
                caption = next(block for block in first if block.source_text == label)

                if label.startswith("Table"):
                    risk = "PDF 表格仅按图片保留，未恢复单元格结构"
                    self.assertEqual("table", image.metadata.get("content_type"))
                    self.assertEqual([risk], image.metadata.get("risks"))
                    self.assertEqual([risk], caption.metadata.get("risks"))
                    self.assertFalse(image.translatable)
                else:
                    self.assertEqual("figure", image.metadata.get("content_type"))
                    self.assertNotIn("risks", image.metadata)
                    self.assertNotIn("risks", caption.metadata)

    def test_recognises_a_standalone_bullet_followed_by_indented_text(self) -> None:
        book = parse_pdf(make_pdf(standalone_bullet=True), "example.pdf")
        blocks = [block for section in book.sections for block in section.blocks]

        matching = [
            block for block in blocks if "whose marker is a separate run" in block.source_text
        ]
        self.assertEqual(1, len(matching))
        self.assertIs(BlockKind.LIST_ITEM, matching[0].kind)
        self.assertEqual(
            "A bullet whose marker is a separate run",
            matching[0].source_text,
        )

    def test_does_not_mark_a_marker_only_list_item_as_translatable(self) -> None:
        book = parse_pdf(make_pdf(standalone_code_bullet=True), "example.pdf")
        blocks = [block for section in book.sections for block in section.blocks]
        marker = next(
            block
            for block in blocks
            if block.kind is BlockKind.LIST_ITEM and not block.source_text.strip()
        )

        self.assertFalse(marker.translatable)

    def test_merges_adjacent_same_size_chapter_title_lines_only(self) -> None:
        book = parse_pdf(make_pdf(multiline_chapter_heading=True), "example.pdf")
        headings = [
            block.source_text
            for block in book.sections[1].blocks
            if block.kind is BlockKind.HEADING
        ]

        self.assertEqual(
            ["2 Rendering Systems for Games", "2.1 Separate Topic"],
            headings,
        )

    def test_preserves_inline_code_relation_and_hanging_heading_boundaries(self) -> None:
        book = parse_pdf(make_pdf_with_inline_code_and_hanging_heading(), "boundaries.pdf")
        self.assertEqual(["1 Source boundaries"], [section.title for section in book.sections])
        blocks = [b for section in book.sections for b in section.blocks]
        paragraph = next(b for b in blocks if "compiler provides" in b.source_text)
        self.assertEqual(BlockKind.PARAGRAPH, paragraph.kind)
        self.assertIn("compiler provides equals, and hashCode automatically.",
                      paragraph.source_text)
        self.assertFalse(any(b.kind is BlockKind.CODE and "hashCode" in b.source_text
                             for b in blocks))
        headings = [b.source_text for b in blocks if b.kind is BlockKind.HEADING]
        self.assertIn("1.1 Heading with action, scene, and table of contents", headings)
        self.assertIn("1.2 Independent heading", headings)
        self.assertIn("1.3 Another independent heading", headings)
        body = next(b for b in blocks if "first body paragraph" in b.source_text)
        self.assertEqual(BlockKind.PARAGRAPH, body.kind)
        self.assertNotIn("table of contents", body.source_text)
        standalone_code = next(b for b in blocks if "invoke();" in b.source_text)
        self.assertEqual(BlockKind.CODE, standalone_code.kind)
        self.assertNotIn("Separate annotation", standalone_code.source_text)
        repeated = [b for b in blocks if "Repeated ink" in b.source_text]
        self.assertEqual(1, len(repeated))
        self.assertIn("Repeated ink is still one letter, not two.", repeated[0].source_text)

    def test_crops_a_significant_uncaptioned_graphic_but_not_a_short_rule(self) -> None:
        data = make_pdf(uncaptioned_graphic=True)
        first = parse_pdf(data, "first.pdf")
        second = parse_pdf(data, "renamed.pdf")
        first_images = [
            block
            for section in first.sections
            for block in section.blocks
            if block.kind is BlockKind.IMAGE and block.locator.page_index == 2
        ]
        second_images = [
            block
            for section in second.sections
            for block in section.blocks
            if block.kind is BlockKind.IMAGE and block.locator.page_index == 2
        ]

        self.assertEqual(1, len(first_images))
        image = first_images[0]
        self.assertFalse(image.translatable)
        self.assertEqual("figure", image.metadata.get("content_type"))
        self.assertFalse(image.metadata.get("captioned", True))
        self.assertIsNotNone(image.locator.bbox)
        assert image.locator.bbox is not None
        self.assertLessEqual(image.locator.bbox[0], 180)
        self.assertGreaterEqual(image.locator.bbox[2], 432)
        self.assertEqual(image.id, second_images[0].id)
        self.assertEqual(image.asset_id, second_images[0].asset_id)

    def test_keeps_inferred_spaces_between_code_tokens(self) -> None:
        book = parse_pdf(make_pdf(inferred_code_space=True), "example.pdf")
        code = next(
            block
            for section in book.sections
            for block in section.blocks
            if block.kind is BlockKind.CODE
        )

        self.assertEqual("void drawShapes()\n   return;\n}", code.source_text)

    def test_recognises_a_single_command_prompt_as_code(self) -> None:
        book = parse_pdf(make_pdf(shell_command=True), "example.pdf")
        matching = [
            block
            for section in book.sections
            for block in section.blocks
            if "cl /c foo.cpp" in block.source_text
        ]

        self.assertEqual(1, len(matching))
        self.assertIs(BlockKind.CODE, matching[0].kind)
        self.assertFalse(matching[0].translatable)

    def test_omits_unique_small_running_headers_and_roman_page_numbers(self) -> None:
        book = parse_pdf(make_pdf(running_matter_variant=True), "example.pdf")
        source_text = "\n".join(
            block.source_text for section in book.sections for block in section.blocks
        )

        self.assertNotIn("Unique Running Header", source_text)
        self.assertNotIn("xvi", source_text)


if __name__ == "__main__":
    unittest.main()
