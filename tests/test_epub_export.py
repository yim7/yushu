from __future__ import annotations

import io
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from defusedxml import ElementTree

from yushu.domain import BlockKind
from yushu.epub import parse_epub
from yushu.library import Library
from yushu.storage import ConflictError, Storage
from yushu.translation import build_context_pack

from .epub_factory import make_epub, make_inline_image_epub, make_mathml_epub
from .export_helpers import translate_all_sections
from .pdf_factory import make_pdf


def _rich_epub() -> bytes:
    """构造同时包含图片、代码、表格、MathML 和链接脚注的输入书。"""

    source = make_mathml_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        chapter = archive.read("OPS/text/chapter.xhtml").decode("utf-8")
        chapter = chapter.replace(
            "</body>",
            """<p>Code follows:</p>
  <pre>print(&quot;hello&quot;)</pre>
  <p>Statement<sup><a id="rfn-export" href="#fn-export">1</a></sup>.</p>
  <p class="foot"><sup><a id="fn-export" href="#rfn-export">1</a></sup>
    Footnote body.</p>
</body>""",
        )
        rebuilt.writestr("OPS/text/chapter.xhtml", chapter)
    return output.getvalue()


class EpubExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.data_directory = Path(self.temporary.name)
        self.storage = Storage(self.data_directory / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, self.data_directory)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_does_not_repeat_chapter_title_and_preserves_its_block_anchor(self) -> None:
        imported = self.library.import_bytes(make_epub(), "example.epub")
        translate_all_sections(self.storage, imported)
        first = self.storage.get_section_blocks(imported["sections"][0]["id"])[0]
        title = first["translated_text"]
        self.assertEqual("heading", first["kind"])
        exported = self.library.export_epub(imported["book"]["id"])
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            root = ElementTree.fromstring(archive.read("EPUB/text/section-0001.xhtml"))
        headings = [node for node in root.iter()
                    if node.tag.rsplit("}", 1)[-1] in {"h1", "h2", "h3"}
                    and "".join(node.itertext()) == title]
        self.assertEqual(1, len(headings))
        self.assertEqual("block-" + first["id"], headings[0].get("id"))

    def test_exports_a_complete_epub_translation_as_a_parseable_new_epub(self) -> None:
        imported = self.library.import_bytes(_rich_epub(), "rich.epub")
        translate_all_sections(self.storage, imported)

        exported = self.library.export_epub(imported["book"]["id"])

        self.assertIsInstance(exported, bytes)
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            first = archive.infolist()[0]
            self.assertEqual("mimetype", first.filename)
            self.assertEqual(zipfile.ZIP_STORED, first.compress_type)
            self.assertEqual(b"application/epub+zip", archive.read("mimetype"))

        parsed = parse_epub(exported, "translated.epub")
        blocks = [block for section in parsed.sections for block in section.blocks]
        self.assertTrue(
            any(block.translatable and "译文：" in block.source_text for block in blocks)
        )

        images = [block for block in blocks if block.kind is BlockKind.IMAGE]
        self.assertTrue(images)
        self.assertTrue(parsed.assets)
        self.assertTrue(all(image.asset_id for image in images))

        code = next(block for block in blocks if block.kind is BlockKind.CODE)
        self.assertIn('print("hello")', code.source_text)

        table = next(block for block in blocks if block.kind is BlockKind.TABLE)
        self.assertEqual(4, len(table.metadata["rows"]))
        self.assertTrue(all(len(row) == 2 for row in table.metadata["rows"]))
        self.assertIn("译文：Group", table.source_text)
        self.assertTrue(table.metadata["table_math_spans"])

        footnote = next(block for block in blocks if block.kind is BlockKind.FOOTNOTE)
        paragraph = next(block for block in blocks if block.metadata.get("inline_refs"))
        self.assertIn("译文：Footnote body.", footnote.source_text)
        self.assertEqual(
            footnote.id,
            paragraph.metadata["inline_refs"][0]["note_block_id"],
        )

        self.assertTrue(any(block.metadata.get("mathml", {}).get("markup") for block in blocks))
        self.assertTrue(any(block.metadata.get("inline_math_spans") for block in blocks))

    def test_exports_a_complete_pdf_translation_to_the_same_epub_reading_model(self) -> None:
        imported = self.library.import_bytes(make_pdf(), "example.pdf")
        translate_all_sections(self.storage, imported)

        exported = self.library.export_epub(imported["book"]["id"])

        parsed = parse_epub(exported, "translated-from-pdf.epub")
        blocks = [block for section in parsed.sections for block in section.blocks]
        self.assertTrue(parsed.sections)
        self.assertTrue(
            any(block.translatable and "译文：" in block.source_text for block in blocks)
        )
        self.assertTrue(any(block.kind is BlockKind.IMAGE for block in blocks))
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            png_names = [name for name in archive.namelist() if name.endswith(".png")]
            self.assertTrue(png_names)
            self.assertTrue(archive.read(png_names[0]).startswith(b"\x89PNG\r\n\x1a\n"))

    def test_preserves_media_text_groups_for_small_callout_images(self) -> None:
        imported = self.library.import_bytes(make_inline_image_epub(), "callouts.epub")
        translate_all_sections(self.storage, imported)

        exported = self.library.export_epub(imported["book"]["id"])

        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            chapter_name = next(
                name
                for name in archive.namelist()
                if name.startswith("EPUB/text/section-") and name.endswith(".xhtml")
            )
            chapter = archive.read(chapter_name).decode("utf-8")
            stylesheet = archive.read("EPUB/styles/book.css").decode("utf-8")

        # 解析的是刚由本进程生成的固定测试输出，不接收不可信 XML。
        root = ET.fromstring(chapter)  # noqa: S314
        namespace = {"x": "http://www.w3.org/1999/xhtml"}
        groups = root.findall('.//x:div[@class="media-text-group"]', namespace)
        self.assertEqual(2, len(groups))
        grouped_alts: list[str] = []
        for group in groups:
            children = list(group)
            self.assertEqual(
                ["media-text-assets", "media-text-content"],
                [child.attrib.get("class") for child in children],
            )
            images = group.findall(".//x:img", namespace)
            self.assertEqual(1, len(images))
            grouped_alts.append(images[0].attrib["alt"])
            self.assertIn("译文：", "".join(group.itertext()))
        self.assertEqual(["example icon", "note icon"], grouped_alts)

        all_images = root.findall(".//x:img", namespace)
        standalone_alts = {
            "standalone figure",
            "nested standalone",
            "multirow figure",
        }
        self.assertTrue(standalone_alts <= {image.attrib["alt"] for image in all_images})
        self.assertTrue(standalone_alts.isdisjoint(grouped_alts))
        self.assertIn(".media-text-group", stylesheet)
        self.assertIn("max-height: 2em", stylesheet)

    def test_rejects_export_when_any_translatable_block_is_missing_a_translation(self) -> None:
        imported = self.library.import_bytes(make_epub(), "incomplete.epub")
        section_id = imported["sections"][0]["id"]
        context = build_context_pack(self.storage, section_id)
        first = context["blocks"][0]
        self.storage.add_translation_batch(
            section_id,
            [
                {
                    "source_block_id": first["source_block_id"],
                    "translated_text": f"译文：{first['source_text']}",
                }
            ],
            source="test",
            profile_version="test-v1",
            require_complete=False,
        )

        with self.assertRaises(ConflictError):
            self.library.export_epub(imported["book"]["id"])

    def test_latex_display_math_and_legacy_layout_group_export_as_mathml_figure(self) -> None:
        from yushu.epub_export import export_epub
        from yushu.math_convert import annotate_latex_math_in_block

        latex_text, canonical_meta = annotate_latex_math_in_block(
            "$$W_T = F_T + I_T + Y_T. \\tag{2.21}$$",
            {},
            block_key="b-canonical",
        )
        self.assertEqual("mathml", canonical_meta["display_group"]["kind"])
        self.assertEqual(1, canonical_meta["display_group"]["size"])
        self.assertEqual(0, canonical_meta["display_group"]["index"])

        legacy_meta = dict(canonical_meta)
        legacy_group = legacy_meta.pop("display_group")
        legacy_meta["layout_group"] = {"kind": "mathml", "id": legacy_group["id"], "role": "leader"}

        epub_bytes = export_epub(
            book={"id": "book-math", "title": "数学测试", "author": "Author"},
            sections=[
                {
                    "id": "sec-1",
                    "title": "Chapter 1",
                    "translated_title": "第1章",
                    "blocks": [
                        {
                            "id": "b-canonical",
                            "kind": "paragraph",
                            "translatable": False,
                            "source_text": latex_text,
                            "translated_text": None,
                            "locator": {"href": "pdf:p1"},
                            "metadata": canonical_meta,
                        },
                        {
                            "id": "b-legacy",
                            "kind": "paragraph",
                            "translatable": False,
                            "source_text": latex_text,
                            "translated_text": None,
                            "locator": {"href": "pdf:p2"},
                            "metadata": legacy_meta,
                        },
                    ],
                }
            ],
            read_asset=lambda _asset_id: (b"", "image/png"),
        )
        with zipfile.ZipFile(io.BytesIO(epub_bytes)) as archive:
            xhtml = archive.read("EPUB/text/section-0001.xhtml").decode("utf-8")
            opf = archive.read("EPUB/package.opf").decode("utf-8")
        self.assertEqual(2, xhtml.count('<figure class="math-display has-tag"'))
        self.assertEqual(2, xhtml.count('<span class="math-tag">(2.21)</span>'))
        self.assertEqual(2, xhtml.count('display="block"'))
        self.assertNotIn("<pre class=\"code-block\"", xhtml)
        self.assertIn('properties="mathml"', opf)

    def test_math_convert_handles_aligned_t_and_numeric_inline_math_without_currency_false_positive(
        self,
    ) -> None:
        from yushu.math_convert import annotate_latex_math_in_block, latex_to_trusted_mathml

        aligned = latex_to_trusted_mathml(
            r"\begin{aligned}[t] \lim_{x\to c} x^2 &= c^2 \end{aligned}",
            display="inline",
        )
        self.assertIn("markup", aligned)

        num_text, num_meta = annotate_latex_math_in_block(
            "From second $1$ to second $2$, limit is $0$.",
            {},
            block_key="b-num",
        )
        self.assertEqual("From second 1 to second 2, limit is 0.", num_text)
        self.assertEqual(3, len(num_meta["inline_math_spans"]))
        self.assertNotIn("$", num_meta["inline_source_text"])

        cur_text, cur_meta = annotate_latex_math_in_block(
            "Prices ranged between $10 and $20 yesterday.",
            {},
            block_key="b-cur",
        )
        self.assertEqual("Prices ranged between $10 and $20 yesterday.", cur_text)
        self.assertNotIn("inline_math_spans", cur_meta)
