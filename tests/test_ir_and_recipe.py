from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path

from PIL import Image

from tests.pdf_factory import make_pdf
from yushu.audit import audit_book
from yushu.domain import BlockKind, ImportedBook, SectionRole
from yushu.ir import (
    IrError,
    build_ir_preview_epub,
    load_ir_bundle,
    parse_to_ir,
    register_pdf_backend,
)
from yushu.library import Library
from yushu.pdf import PdfParseOptions, parse_pdf
from yushu.preview import EpubPreview
from yushu.recipe import RecipeError, apply_patches
from yushu.storage import Storage


def _png_bytes(color: tuple[int, int, int] = (40, 110, 180)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _make_custom_styled_epub() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles>
    <rootfile full-path="OPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        archive.writestr(
            "OPS/content.opf",
            """<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Custom Publisher Book</dc:title>
    <dc:creator>Ada Lovelace</dc:creator>
    <dc:language>en</dc:language>
    <dc:identifier id="book-id">custom-book</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="chapter" href="text/chapter.xhtml" media-type="application/xhtml+xml"/>
    <item id="dropcap" href="images/logo-t.png" media-type="image/png"/>
    <item id="diagram" href="images/diagram.png" media-type="image/png"/>
  </manifest>
  <spine toc="ncx"><itemref idref="chapter"/></spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            """<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="n1"><navLabel><text>1 Clean Architecture</text></navLabel>
    <content src="text/chapter.xhtml"/>
  </navPoint></navMap>
</ncx>""",
        )
        archive.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <p class="chap">1 Clean Architecture</p>
  <p class="ornament-divider">* * *</p>
  <p><img class="dropcap-logo" src="../images/logo-t.png" alt="T"/>he core stays stable
  while each book keeps its own recipe.</p>
  <div class="code1c"><p>def parse(book):</p><p>    return book</p></div>
  <p><img src="../images/diagram.png" alt="Diagram"/></p>
  <p class="cap">Figure 1: Separation of concerns.</p>
</body></html>""",
        )
        archive.writestr("OPS/images/logo-t.png", _png_bytes((180, 50, 50)))
        archive.writestr("OPS/images/diagram.png", _png_bytes((50, 140, 90)))
    return buffer.getvalue()


class IrAndRecipeTests(unittest.TestCase):
    def test_epub_recipe_handles_drop_cap_logo_custom_classes_theme_and_full_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "custom.epub"
            source.write_bytes(_make_custom_styled_epub())

            # 未配置 recipe 时，默认解析只认标准语义，但诊断能标出自定义类与疑似首字大 Logo。
            raw_book, raw_diag, _ = parse_to_ir(source)
            self.assertEqual(1, len(raw_diag["suspected_drop_caps"]))
            self.assertEqual("T", raw_diag["suspected_drop_caps"][0]["img_alt"])
            self.assertEqual("dropcap-logo", raw_diag["suspected_drop_caps"][0]["img_class"])
            self.assertFalse(
                any(b.kind is BlockKind.HEADING for b in raw_book.sections[0].blocks)
            )

            # 为本书编写独立 recipe 工作区（零引擎源码修改）
            recipe_dir = root / "recipe"
            recipe_dir.mkdir()
            (recipe_dir / "recipe.json").write_text(
                json.dumps(
                    {
                        "epub": {
                            "heading_classes": ["chap"],
                            "code_classes": ["code1c"],
                            "caption_classes": ["cap"],
                            "ignore_classes": ["ornament-divider"],
                            "drop_cap_classes": ["dropcap-logo"],
                        },
                        "metadata_overrides": {"title": "定制出版示例书"},
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (recipe_dir / "theme.css").write_text(
                "p { text-indent: 2em; }\n.caption { font-style: italic; }\n",
                encoding="utf-8",
            )

            ir_dir = root / "ir"
            book, _diag, _ = parse_to_ir(source, output_dir=ir_dir, recipe_path=recipe_dir)
            self.assertEqual("定制出版示例书", book.title)
            blocks = book.sections[0].blocks
            self.assertEqual(
                [
                    BlockKind.HEADING,
                    BlockKind.PARAGRAPH,
                    BlockKind.CODE,
                    BlockKind.IMAGE,
                    BlockKind.CAPTION,
                ],
                [block.kind for block in blocks],
            )
            self.assertEqual(
                "The core stays stable while each book keeps its own recipe.",
                blocks[1].source_text,
            )
            self.assertIn("drop_cap_asset_id", blocks[1].metadata)

            # 翻译前可以直接构建并验证 IR 预览包（含自定义 theme.css）
            bundle = load_ir_bundle(ir_dir)
            preview_bytes = build_ir_preview_epub(bundle)
            preview = EpubPreview(ir_dir / "book.ir.json", data=preview_bytes)
            try:
                self.assertTrue(preview.spine)
                css_payload = preview.content("/asset/EPUB/styles/book.css")
                assert css_payload is not None
                self.assertIn("text-indent: 2em;", css_payload[0].decode("utf-8"))
            finally:
                preview.archive.close()

            # 冻结导入稳定内核 → 写入译文 → 导出中文 EPUB → 只读验收机械检查零失败
            data_dir = root / "data"
            storage = Storage(data_dir / "yushu.sqlite3")
            storage.initialise()
            library = Library(storage, data_dir)
            imported = library.import_ir(ir_dir)
            book_id = imported["book"]["id"]
            section_id = imported["sections"][0]["id"]
            stored_blocks = storage.get_section_blocks(section_id)
            translations = [
                {
                    "source_block_id": b["id"],
                    "translated_text": f"译文：{b['source_text']}",
                    "risks": [],
                }
                for b in stored_blocks
                if b["translatable"]
            ]
            storage.add_translation_batch(
                section_id,
                translations,
                source="test",
                profile_version="v1",
                require_complete=True,
            )
            exported_epub = root / "delivered.epub"
            exported_bytes = library.export_epub(book_id)
            exported_epub.write_bytes(exported_bytes)
            with zipfile.ZipFile(io.BytesIO(exported_bytes)) as archive:
                self.assertIn(
                    "text-indent: 2em;",
                    archive.read("EPUB/styles/book.css").decode("utf-8"),
                )
            report = audit_book(data_dir, book_id, exported_epub)
            self.assertEqual(0, report["counts"]["failures"])
            self.assertEqual("needs_review", report["status"])

    def test_pdf_diagnostics_render_pages_page_overrides_patches_and_transform_hook(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf_path = root / "sample.pdf"
            pdf_path.write_bytes(make_pdf())

            # 1. 渲染疑难页 PNG 供视觉检查
            pages_dir = root / "rendered"
            cli_render = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "yushu",
                    "render-pages",
                    str(pdf_path),
                    "--pages",
                    "1,2",
                    "-o",
                    str(pages_dir),
                    "--dpi",
                    "100",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            rendered_info = json.loads(cli_render.stdout)
            self.assertEqual([1, 2], [item["page"] for item in rendered_info["pages"]])
            for item in rendered_info["pages"]:
                with Image.open(item["path"]) as img:
                    self.assertGreater(img.width, 100)

            # 2. 编写单书 recipe：第 1 页用视觉 page-override 替换 + patches + transform.py
            recipe_dir = root / "pdf-recipe"
            (recipe_dir / "page-overrides").mkdir(parents=True)
            (recipe_dir / "recipe.json").write_text(
                json.dumps(
                    {
                        "pdf": {
                            "section_roles": {"2 Rendering": "body"},
                        },
                        "metadata_overrides": {"title": "Visual Override PDF"},
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (recipe_dir / "page-overrides/p001.json").write_text(
                json.dumps(
                    {
                        "page": 1,
                        "source": "vlm-page-review",
                        "blocks": [
                            {"kind": "heading", "text": "1 Foundations", "level": 1},
                            {
                                "kind": "paragraph",
                                "text": "When a reliable parser separates core from book recipes, "
                                "drop-cap logos stop breaking the engine.",
                            },
                            {
                                "kind": "image",
                                "crop_bbox": [72, 260, 320, 420],
                                "alt": "Overridden diagram crop",
                            },
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (recipe_dir / "patches.json").write_text(
                json.dumps(
                    {
                        "patches": [
                            {
                                "op": "set_section_title",
                                "section_ordinal": 0,
                                "title": "1 Foundations (Clean)",
                            },
                            {
                                "op": "insert_block",
                                "section_ordinal": 0,
                                "ordinal": 3,
                                "kind": "caption",
                                "text": "Figure 1: Manually verified crop.",
                            },
                        ]
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (recipe_dir / "transform.py").write_text(
                "from dataclasses import replace\n"
                "def transform(book):\n"
                "    return replace(book, author='Verified Author')\n",
                encoding="utf-8",
            )

            # 3. 走真实 CLI：parse → import-ir
            ir_dir = root / "pdf-ir"
            cli_parse = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "yushu",
                    "parse",
                    str(pdf_path),
                    "--recipe",
                    str(recipe_dir),
                    "-o",
                    str(ir_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            parsed_summary = json.loads(cli_parse.stdout)
            self.assertEqual("Visual Override PDF", parsed_summary["title"])
            self.assertTrue(parsed_summary["diagnostics"]["flagged_pages"])

            bundle = load_ir_bundle(ir_dir)
            self.assertEqual("Verified Author", bundle.book.author)
            self.assertEqual("1 Foundations (Clean)", bundle.book.sections[0].title)
            first_blocks = bundle.book.sections[0].blocks
            self.assertTrue(
                first_blocks[1].source_text.startswith("When a reliable parser separates core")
            )
            self.assertEqual(BlockKind.IMAGE, first_blocks[2].kind)
            self.assertIsNotNone(first_blocks[2].asset_id)
            self.assertEqual(BlockKind.CAPTION, first_blocks[3].kind)
            self.assertEqual("Figure 1: Manually verified crop.", first_blocks[3].source_text)

            data_dir = root / "data"
            cli_import = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "yushu",
                    "--data-dir",
                    str(data_dir),
                    "import-ir",
                    str(ir_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            imported = json.loads(cli_import.stdout)
            self.assertEqual("Visual Override PDF", imported["book"]["title"])
            storage = Storage(data_dir / "yushu.sqlite3")
            library = Library(storage, data_dir)
            assert first_blocks[2].asset_id is not None
            crop_bytes, media_type = library.read_asset(first_blocks[2].asset_id)
            self.assertEqual("image/png", media_type)
            with Image.open(io.BytesIO(crop_bytes)) as cropped_image:
                self.assertGreater(cropped_image.width, 50)

            # 4. 篡改原书字节后 load_ir_bundle 必须拒绝
            (ir_dir / "source.pdf").write_bytes(b"%PDF-1.4 tampered")
            with self.assertRaisesRegex(IrError, "source_sha256"):
                load_ir_bundle(ir_dir)

    def test_patch_operations_and_pluggable_pdf_backend(self) -> None:
        raw_book = parse_pdf(make_pdf(), "sample.pdf")
        sec0 = raw_book.sections[0]
        patched = apply_patches(
            raw_book,
            [
                {"op": "set_book_metadata", "title": "Patched Title"},
                {"op": "set_section_role", "section_id": sec0.id, "role": "frontmatter"},
                {
                    "op": "replace_block_text",
                    "block_id": sec0.blocks[1].id,
                    "text": "Fixed paragraph text.",
                },
                {
                    "op": "merge_blocks",
                    "block_ids": [sec0.blocks[1].id, sec0.blocks[2].id],
                    "separator": " ",
                },
                {
                    "op": "set_block_kind",
                    "block_id": sec0.blocks[1].id,
                    "kind": "quote",
                },
                {"op": "drop_block", "block_id": sec0.blocks[0].id},
            ],
        )
        self.assertEqual("Patched Title", patched.title)
        self.assertEqual(SectionRole.FRONTMATTER, patched.sections[0].role)
        self.assertEqual(BlockKind.QUOTE, patched.sections[0].blocks[0].kind)
        self.assertTrue(
            patched.sections[0].blocks[0].source_text.startswith("Fixed paragraph text.")
        )

        with self.assertRaises(RecipeError):
            apply_patches(raw_book, [{"op": "unknown_op"}])

        # 测试可插拔 PDF 后端注册
        called: list[str] = []

        def custom_backend(
            data: bytes,
            filename: str,
            options: PdfParseOptions | None,
        ) -> ImportedBook:
            called.append(filename)
            parsed = parse_pdf(data, filename, options=options)
            return replace(parsed, title="From Custom PDF Backend")

        register_pdf_backend("test-external-mock", custom_backend)
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "mock.pdf"
            pdf_path.write_bytes(make_pdf())
            book, diag, _ = parse_to_ir(pdf_path, pdf_backend="test-external-mock")
            self.assertEqual(["mock.pdf"], called)
            self.assertEqual("From Custom PDF Backend", book.title)
            self.assertEqual("test-external-mock", diag["pdf_backend"])


if __name__ == "__main__":
    unittest.main()
