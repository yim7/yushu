from __future__ import annotations

import copy
import hashlib
import io
import sqlite3
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path

from yushu.epub import parse_epub
from yushu.library import Library
from yushu.storage import Storage, _migrate_legacy_inline_reference_tokens
from yushu.translation import (
    TranslationValidationError,
    _strip_footnote_prefix,
    build_context_pack,
    validate_translation_result,
)

from .epub_factory import make_epub

_CHAPTER_PATH = "OPS/text/chapter.xhtml"
_PARAGRAPH_LEGACY_TEXT = "Interfaces can include informal behavior1."
_FOOTNOTE_LEGACY_TEXT = "1A translated footnote."
_INDESIGN_PARAGRAPH_LEGACY_TEXT = (
    "Semi-automatic traders make opportunistic bets2 on a fluid set of assets."
)
_INDESIGN_FOOTNOTE_LEGACY_TEXT = "2. Bet is used here in a neutral sense."


def _footnote_epub() -> bytes:
    """Return the standard fixture with a linked, inline footnote reference."""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != _CHAPTER_PATH:
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            _CHAPTER_PATH,
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <p class="chap">Chapter 1</p>
  <p>Interfaces can include informal behavior<sup><a id="rfn1" href="#fn1">1</a></sup>.</p>
  <p class="foot"><sup><a id="fn1" href="#rfn1">1</a></sup>A translated footnote.</p>
</body></html>""",
        )
    return output.getvalue()


def _indesign_footnote_epub() -> bytes:
    """Return an EPUB using InDesign's nested span footnote markup."""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != _CHAPTER_PATH:
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            _CHAPTER_PATH,
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"><body>
  <p class="chap">Chapter 1</p>
  <p>Semi-automatic traders make opportunistic bets<span
    class="Footnote-reference"><span id="footnote-000-backlink"><a
      class="_idFootnoteLink"
      href="chapter.xhtml#footnote-000">2</a></span></span> on a fluid set of assets.</p>
  <ul><li>A list item can also have a note<span
    class="Footnote-reference"><span id="footnote-001-backlink"><a
      class="_idFootnoteLink"
      href="chapter.xhtml#footnote-001">3</a></span></span>.</li></ul>
  <p>A source marker remains ordinary text<span class="Footnote-reference">*</span>.</p>
  <p>See <a href="#ordinary-section">section 2</a> for details.</p>
  <div id="footnote-000" class="_idFootnote" epub:type="footnote">
    <p class="Footnote-Text"><a class="_idFootnoteAnchor"
      href="chapter.xhtml#footnote-000-backlink">2.</a>
      Bet is used here in a neutral sense.</p>
    <p>This second paragraph belongs to the same note.</p>
  </div>
  <div id="footnote-001" class="_idFootnote" epub:type="footnote">
    <p class="Footnote-Text"><a class="_idFootnoteAnchor"
      href="chapter.xhtml#footnote-001-backlink">3.</a>
      The list note is linked too.</p>
  </div>
  <p id="ordinary-section">Ordinary section.</p>
</body></html>""",
        )
    return output.getvalue()


def _legacy_block_id(
    epub: bytes, *, ordinal: int, kind: str, flattened_text: str
) -> str:
    """Freeze the block identity produced before footnote structure was preserved."""

    book_sha = hashlib.sha256(epub).hexdigest()
    fingerprint = hashlib.sha256(f"{kind}:{flattened_text}".encode()).hexdigest()[:16]
    identity = f"yushu:{book_sha}:block:{_CHAPTER_PATH}:{ordinal}:{fingerprint}"
    return uuid.uuid5(uuid.NAMESPACE_URL, identity).hex


def _translation_payload(context: dict[str, object]) -> dict[str, object]:
    blocks = context["blocks"]
    assert isinstance(blocks, list)
    return {
        "translations": [
            {
                "source_block_id": block["source_block_id"],
                "translated_text": block["source_text"],
            }
            for block in blocks
        ]
    }


class FootnoteParsingTests(unittest.TestCase):
    def test_preserves_link_structure_without_changing_legacy_block_ids(self) -> None:
        epub = _footnote_epub()

        book = parse_epub(epub, "footnotes.epub")
        blocks = book.sections[0].blocks
        paragraph = next(block for block in blocks if block.metadata.get("inline_refs"))
        footnote = next(block for block in blocks if block.kind == "footnote")

        self.assertEqual(
            _legacy_block_id(
                epub,
                ordinal=paragraph.ordinal,
                kind="paragraph",
                flattened_text=_PARAGRAPH_LEGACY_TEXT,
            ),
            paragraph.id,
        )
        self.assertEqual(
            _legacy_block_id(
                epub,
                ordinal=footnote.ordinal,
                kind="footnote",
                flattened_text=_FOOTNOTE_LEGACY_TEXT,
            ),
            footnote.id,
        )

        refs = paragraph.metadata["inline_refs"]
        self.assertEqual(1, len(refs))
        reference = refs[0]
        self.assertEqual("1", reference["label"])
        self.assertTrue(reference["token"])
        self.assertEqual(footnote.id, reference["note_block_id"])
        self.assertNotEqual(_PARAGRAPH_LEGACY_TEXT, paragraph.source_text)

        self.assertEqual("1", footnote.metadata["label"])
        self.assertEqual(paragraph.id, footnote.metadata["backref_block_id"])
        self.assertEqual("A translated footnote.", footnote.source_text)

    def test_duplicate_import_refreshes_metadata_without_rewriting_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_directory = Path(temporary)
            storage = Storage(data_directory / "yushu.sqlite3")
            storage.initialise()
            library = Library(storage, data_directory)
            imported = library.import_bytes(_footnote_epub(), "footnotes.epub")
            section_id = imported["sections"][0]["id"]
            footnote = next(
                block
                for block in storage.get_section_blocks(section_id)
                if block["kind"] == "footnote"
            )
            legacy_source = "1 Legacy footnote body."
            with sqlite3.connect(storage.database_path) as connection:
                connection.execute(
                    "UPDATE source_blocks SET source_text = ?, metadata_json = '{}' "
                    "WHERE id = ?",
                    (legacy_source, footnote["id"]),
                )

            library.import_bytes(_footnote_epub(), "footnotes.epub")

            refreshed = next(
                block
                for block in storage.get_section_blocks(section_id)
                if block["id"] == footnote["id"]
            )
            self.assertEqual(legacy_source, refreshed["source_text"])
            self.assertEqual("1", refreshed["metadata"]["label"])
            context = build_context_pack(storage, section_id)
            context_footnote = next(
                block
                for block in context["blocks"]
                if block["source_block_id"] == footnote["id"]
            )
            self.assertEqual("Legacy footnote body.", context_footnote["source_text"])

    def test_preserves_indesign_footnotes_and_ignores_unlinked_markers(self) -> None:
        epub = _indesign_footnote_epub()

        book = parse_epub(epub, "indesign-footnotes.epub")
        blocks = book.sections[0].blocks
        paragraph = next(
            block
            for block in blocks
            if block.source_text.startswith("Semi-automatic traders")
        )
        list_item = next(block for block in blocks if block.kind == "list_item")
        footnotes = [block for block in blocks if block.kind == "footnote"]
        source_marker = next(
            block for block in blocks if block.source_text.startswith("A source marker")
        )
        ordinary_link = next(
            block for block in blocks if block.source_text.startswith("See section 2")
        )

        self.assertEqual(3, len(footnotes))
        self.assertEqual(
            _legacy_block_id(
                epub,
                ordinal=paragraph.ordinal,
                kind="paragraph",
                flattened_text=_INDESIGN_PARAGRAPH_LEGACY_TEXT,
            ),
            paragraph.id,
        )
        first_footnote = next(
            block for block in footnotes if block.metadata.get("label") == "2"
        )
        self.assertEqual(
            _legacy_block_id(
                epub,
                ordinal=first_footnote.ordinal,
                kind="paragraph",
                flattened_text=_INDESIGN_FOOTNOTE_LEGACY_TEXT,
            ),
            first_footnote.id,
        )
        self.assertNotIn("bets2", paragraph.source_text)
        self.assertEqual(first_footnote.id, paragraph.metadata["inline_refs"][0]["note_block_id"])
        continuation = next(
            block for block in footnotes if block.source_text.startswith("This second")
        )
        self.assertNotEqual(
            continuation.id,
            paragraph.metadata["inline_refs"][0]["note_block_id"],
        )
        self.assertEqual(paragraph.id, first_footnote.metadata["backref_block_id"])
        self.assertEqual("2.", first_footnote.metadata["source_label"])
        self.assertEqual("footnote-000", first_footnote.locator.anchor)
        self.assertEqual("Bet is used here in a neutral sense.", first_footnote.source_text)
        self.assertEqual(1, len(list_item.metadata["inline_refs"]))
        self.assertNotIn("inline_refs", source_marker.metadata)
        self.assertIn("*", source_marker.source_text)
        self.assertNotIn("inline_refs", ordinary_link.metadata)

    def test_duplicate_import_promotes_legacy_indesign_footnote_without_losing_translation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_directory = Path(temporary)
            storage = Storage(data_directory / "yushu.sqlite3")
            storage.initialise()
            library = Library(storage, data_directory)
            epub = _indesign_footnote_epub()
            imported = library.import_bytes(epub, "indesign-footnotes.epub")
            section_id = imported["sections"][0]["id"]
            parsed = parse_epub(epub, "indesign-footnotes.epub")
            parsed_footnote = next(
                block
                for block in parsed.sections[0].blocks
                if block.kind == "footnote" and block.metadata.get("label") == "2"
            )
            parsed_paragraph = next(
                block
                for block in parsed.sections[0].blocks
                if block.source_text.startswith("Semi-automatic traders")
            )

            with sqlite3.connect(storage.database_path) as connection:
                connection.execute(
                    "UPDATE source_blocks SET kind = 'paragraph', source_text = ?, "
                    "metadata_json = '{}' WHERE id = ?",
                    (_INDESIGN_FOOTNOTE_LEGACY_TEXT, parsed_footnote.id),
                )
                connection.execute(
                    "UPDATE source_blocks SET source_text = ?, metadata_json = '{}' "
                    "WHERE id = ?",
                    (_INDESIGN_PARAGRAPH_LEGACY_TEXT, parsed_paragraph.id),
                )
            storage.add_translation_batch(
                section_id,
                [
                    {
                        "source_block_id": parsed_paragraph.id,
                        "translated_text": "半自动交易者会进行机会性押注2。",
                    },
                    {
                        "source_block_id": parsed_footnote.id,
                        "translated_text": "2. 这里的押注是中性用语。",
                    }
                ],
                source="test",
                profile_version="v1",
                risks={
                    parsed_paragraph.id: [
                        {"kind": "legacy-risk", "reason": "保留旧风险"}
                    ]
                },
                require_complete=False,
            )

            library.import_bytes(epub, "indesign-footnotes.epub")

            refreshed = next(
                block
                for block in storage.get_section_blocks(section_id)
                if block["id"] == parsed_footnote.id
            )
            self.assertEqual("footnote", refreshed["kind"])
            self.assertEqual(_INDESIGN_FOOTNOTE_LEGACY_TEXT, refreshed["source_text"])
            self.assertEqual("2", refreshed["metadata"]["label"])
            self.assertEqual(
                "2. 这里的押注是中性用语。",
                storage.get_block_revisions(parsed_footnote.id)[0]["target_text"],
            )
            paragraph_revisions = storage.get_block_revisions(parsed_paragraph.id)
            token = next(
                block
                for block in storage.get_section_blocks(section_id)
                if block["id"] == parsed_paragraph.id
            )["metadata"]["inline_refs"][0]["token"]
            self.assertEqual(2, len(paragraph_revisions))
            self.assertEqual(
                f"半自动交易者会进行机会性押注{token}。",
                paragraph_revisions[0]["target_text"],
            )
            self.assertEqual(
                "半自动交易者会进行机会性押注2。",
                paragraph_revisions[1]["target_text"],
            )
            self.assertEqual(paragraph_revisions[1]["risk"], paragraph_revisions[0]["risk"])
            context = build_context_pack(storage, section_id)
            context_footnote = next(
                block
                for block in context["blocks"]
                if block["source_block_id"] == parsed_footnote.id
            )
            self.assertEqual(
                "Bet is used here in a neutral sense.",
                context_footnote["source_text"],
            )

    def test_duplicate_import_does_not_guess_an_ambiguous_legacy_marker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_directory = Path(temporary)
            storage = Storage(data_directory / "yushu.sqlite3")
            storage.initialise()
            library = Library(storage, data_directory)
            epub = _indesign_footnote_epub()
            imported = library.import_bytes(epub, "indesign-footnotes.epub")
            section_id = imported["sections"][0]["id"]
            paragraph = next(
                block
                for block in parse_epub(epub, "indesign-footnotes.epub").sections[0].blocks
                if block.source_text.startswith("Semi-automatic traders")
            )
            with sqlite3.connect(storage.database_path) as connection:
                connection.execute(
                    "UPDATE source_blocks SET metadata_json = '{}' WHERE id = ?",
                    (paragraph.id,),
                )
            legacy_target = "2个交易者会进行机会性押注2。"
            storage.add_translation_batch(
                section_id,
                [
                    {
                        "source_block_id": paragraph.id,
                        "translated_text": legacy_target,
                    }
                ],
                source="test",
                profile_version="v1",
                require_complete=False,
            )

            library.import_bytes(epub, "indesign-footnotes.epub")

            revisions = storage.get_block_revisions(paragraph.id)
            self.assertEqual(1, len(revisions))
            self.assertEqual(legacy_target, revisions[0]["target_text"])
            refreshed = next(
                block
                for block in storage.get_section_blocks(section_id)
                if block["id"] == paragraph.id
            )
            self.assertEqual(1, len(refreshed["metadata"]["inline_refs"]))


class FootnoteTranslationContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        data_directory = Path(self.temporary.name)
        self.storage = Storage(data_directory / "yushu.sqlite3")
        self.storage.initialise()
        imported = Library(self.storage, data_directory).import_bytes(
            _footnote_epub(), "footnotes.epub"
        )
        self.section_id = imported["sections"][0]["id"]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_context_inserts_the_reference_token(self) -> None:
        stored = self.storage.get_section_blocks(self.section_id)
        paragraph = next(block for block in stored if block["metadata"].get("inline_refs"))
        token = paragraph["metadata"]["inline_refs"][0]["token"]

        context = build_context_pack(self.storage, self.section_id)
        context_block = next(
            block
            for block in context["blocks"]
            if block["source_block_id"] == paragraph["id"]
        )

        self.assertEqual(1, context_block["source_text"].count(token))

    def test_rejects_missing_or_duplicated_reference_tokens(self) -> None:
        stored = self.storage.get_section_blocks(self.section_id)
        stored_paragraph = next(
            block for block in stored if block["metadata"].get("inline_refs")
        )
        token = stored_paragraph["metadata"]["inline_refs"][0]["token"]
        context = build_context_pack(self.storage, self.section_id)
        paragraph = next(
            block
            for block in context["blocks"]
            if block["source_block_id"] == stored_paragraph["id"]
        )
        valid = _translation_payload(context)

        for label, replacement in (("missing", ""), ("duplicated", token + token)):
            with self.subTest(label=label):
                payload = copy.deepcopy(valid)
                translation = next(
                    item
                    for item in payload["translations"]
                    if item["source_block_id"] == paragraph["source_block_id"]
                )
                translation["translated_text"] = translation["translated_text"].replace(
                    token, replacement
                )

                with self.assertRaises(TranslationValidationError):
                    validate_translation_result(context, payload)

    def test_migrates_multiple_legacy_markers_without_matching_token_digits(self) -> None:
        metadata = {
            "inline_source_text": (
                "Correlation is 0.75.[[fnref:footnote-118-backlink]] "
                "Continue with table 18.[[fnref:footnote-117-backlink]]"
            ),
            "inline_refs": [
                {
                    "label": "117",
                    "token": "[[fnref:footnote-118-backlink]]",
                },
                {
                    "label": "118",
                    "token": "[[fnref:footnote-117-backlink]]",
                },
            ]
        }

        migrated = _migrate_legacy_inline_reference_tokens(
            "相关系数为0.75。117 根据表18继续计算。118",
            metadata,
        )

        self.assertEqual(
            "相关系数为0.75。[[fnref:footnote-118-backlink]] "
            "根据表18继续计算。[[fnref:footnote-117-backlink]]",
            migrated,
        )

    def test_does_not_migrate_a_unique_number_inside_an_ordinary_phrase(self) -> None:
        migrated = _migrate_legacy_inline_reference_tokens(
            "我持有2项资产。",
            {
                "inline_source_text": "I own [[fnref:r2]] assets.",
                "inline_refs": [{"label": "2", "token": "[[fnref:r2]]"}],
            },
        )

        self.assertIsNone(migrated)

    def test_does_not_strip_a_numeric_footnote_body_prefix_without_a_delimiter(
        self,
    ) -> None:
        metadata = {"label": "2", "source_label": "2."}

        self.assertEqual(
            "2-factor authentication matters.",
            _strip_footnote_prefix("2-factor authentication matters.", metadata),
        )
        self.assertEqual(
            "A delimited footnote body.",
            _strip_footnote_prefix("2. A delimited footnote body.", metadata),
        )


if __name__ == "__main__":
    unittest.main()
