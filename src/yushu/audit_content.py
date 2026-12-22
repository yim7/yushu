"""独立读取交付 XHTML，核对结构化内容；不调用导出器重建预期文件。"""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import re
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from PIL import Image

from .epub import read_epub_asset
from .ir import IR_ASSET_PREFIX, safe_ir_asset_path

XHTML = "{http://www.w3.org/1999/xhtml}"
MATHML = "{http://www.w3.org/1998/Math/MathML}"


def resolve(document: str, href: str) -> tuple[str, str] | None:
    url = urlsplit(href)
    if url.scheme or url.netloc:
        return None
    path = unquote(url.path)
    return (posixpath.normpath(posixpath.join(posixpath.dirname(document), path))
            if path else document, unquote(url.fragment))


def anchor(block_id: str, kind: str = "paragraph") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", block_id).strip("-.") or "item"
    return ("note-" if kind == "footnote" else "block-") + cleaned


def read_source_asset(asset: dict[str, str]) -> tuple[bytes | None, str]:
    source = Path(asset["source_path"])
    if asset["href"].startswith(IR_ASSET_PREFIX):
        target = safe_ir_asset_path(source.parent / "assets", asset["href"])
        if not target.is_file():
            return None, "ir_asset_missing"
        return target.read_bytes(), "ir_asset"
    if source.suffix.casefold() == ".pdf":
        cached = source.parent / "assets" / (asset["id"] + ".png")
        if not cached.is_file():
            return None, "pdf_cache_missing"
        return cached.read_bytes(), "pdf_cached_crop"
    return read_epub_asset(str(source), asset["href"]), "source_epub"


def _xml_identity(node: Element) -> Any:
    # 忽略排版缩进，保留运算符、属性、文本节点及有意义的 tail。
    return [node.tag, sorted(node.attrib.items()),
            node.text if node.text and node.text.strip() else "",
            [[_xml_identity(child), child.tail if child.tail and child.tail.strip() else ""]
             for child in node]]


def _math_marker(node: Element) -> str:
    content = json.dumps(_xml_identity(node), ensure_ascii=False).encode()
    return "[[formula:" + hashlib.sha256(content).hexdigest() + "]]"


def _expected_math(span: dict[str, Any]) -> str:
    if span.get("sanitizer_version") == 1 and span.get("markup"):
        return _math_marker(ElementTree.fromstring(span["markup"]))
    return "[[formula-fallback:" + str(span.get("alttext") or span.get("fallback_text")
                                       or "数学公式") + "]]"


class ContentAudit:
    def __init__(self, archive: zipfile.ZipFile, roots: dict[str, Element],
                 locations: dict[str, tuple[str, str]], blocks: list[dict[str, Any]],
                 assets: dict[str, tuple[bytes | None, str]],
                 counts: dict[str, Any], issue: Callable[..., None]) -> None:
        self.archive = archive
        self.roots = roots
        self.locations = locations
        self.reverse_locations = {value: key for key, value in locations.items()}
        self.blocks = {block["id"]: block for block in blocks}
        self.assets = assets
        self.counts = counts
        self.issue = issue
        self.parents = {child: node for root in roots.values() for node in root.iter()
                        for child in node}
        self.checked_math_groups: set[str] = set()
        self.note_ref_locations: dict[str, set[tuple[str, str]]] = {}
        for block in blocks:
            if block["id"] not in locations:
                continue
            for index, ref in enumerate(block["metadata"].get("inline_refs", []), 1):
                document, _ = locations[block["id"]]
                reference_id = anchor(block["id"]).replace("block-", "fnref-", 1) + f"-{index}"
                self.note_ref_locations.setdefault(ref.get("note_block_id", ""), set()).add(
                    (document, reference_id))

    def _failure(self, block: dict[str, Any], category: str, message: str) -> None:
        self.issue(category, "failure", block["id"], message)

    def _count(self, key: str) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1

    def check(self, block: dict[str, Any], element: Element, document: str) -> None:
        metadata = block["metadata"]
        group = _display_math_group_meta(block)
        if block["kind"] == "image":
            self._image(block, element, document)
        elif group is not None:
            self._display_math(block, element)
        elif block["kind"] == "table":
            self._table(block, element, document)
        else:
            expected = block["translated_text"] if block["translatable"] else block["source_text"]
            if block["kind"] == "footnote":
                expected = self._footnote_body(block, element, document, expected or "")
            self._compare(block, element, document, expected or "", metadata,
                          verbatim=block["kind"] == "code")
        if metadata.get("inline_code_spans"):
            expected_codes = Counter(str(span.get("text") or "")
                                     for span in metadata["inline_code_spans"])
            actual_codes = Counter("".join(node.itertext())
                                   for node in element.iter(XHTML + "code"))
            if expected_codes != actual_codes:
                self._failure(block, "epub_inline_code", "行内代码数量或原样内容不符")

    def _image(self, block: dict[str, Any], element: Element, document: str) -> None:
        images = list(element.iter(XHTML + "img"))
        if len(images) != 1:
            self._failure(block, "epub_image_missing", "图片节点数量不是 1")
            return
        location = resolve(document, images[0].get("src", ""))
        if location is None or location[0] not in self.archive.namelist():
            self._failure(block, "epub_image_missing", "图片资源不是有效的包内文件")
            return
        data = self.archive.read(location[0])
        original, origin = self.assets.get(block["asset_id"], (None, "asset_missing"))
        if original is None:
            self.issue("source_asset_unavailable",
                       "review" if origin == "pdf_cache_missing" else "failure", block["id"],
                       "无法核对源资产；补齐证据后重新验收", reason=origin)
        elif original != data:
            self._failure(block, "epub_image_content", "交付图片与对应原始资产或 PDF 缓存不同")
        else:
            self._count("image_assets_match")
        try:
            if location[0].lower().endswith(".svg"):
                svg = ElementTree.fromstring(data)
                if svg.tag != "{http://www.w3.org/2000/svg}svg":
                    raise ValueError("SVG 根元素不正确")
                self._count("svg_images_parsed")
            else:
                with Image.open(io.BytesIO(data)) as image:
                    image.verify()
                with Image.open(io.BytesIO(data)) as image:
                    for index in range(getattr(image, "n_frames", 1)):
                        image.seek(index)
                        image.load()
                self._count("images_decoded")
        except (OSError, ValueError, ElementTree.ParseError) as exc:
            self._failure(block, "epub_image_decode", f"图片无法完整解码：{exc}")

    def _display_math(self, block: dict[str, Any], element: Element) -> None:
        group = _display_math_group_meta(block)
        assert group is not None  # noqa: S101 - caller only enters when group is present
        group_id = group["id"]
        container = self.parents.get(element)
        container_classes = (
            set((container.get("class") or "").split()) if container is not None else set()
        )
        if container is None or "math-display" not in container_classes:
            self._failure(block, "epub_display_math", "公式块不在独立公式容器中")
            return
        if group_id in self.checked_math_groups:
            return
        self.checked_math_groups.add(group_id)
        members = [
            b
            for b in self.blocks.values()
            if (_display_math_group_meta(b) or {}).get("id") == group_id
        ]
        members.sort(key=lambda b: (_display_math_group_meta(b) or {}).get("index", 0))
        actual_ids = [node.get("id") for node in container if node.get("id")]
        if (len(members) != group.get("size")
                or actual_ids != [anchor(b["id"]) for b in members]):
            self._failure(block, "epub_display_math", "公式分组锚点缺失或顺序不符")
        expected = _expected_math(members[0]["metadata"].get("mathml", {}))
        actual = self._text(container, block, self.locations[block["id"]][0])
        if actual.strip() != expected:
            self._failure(block, "epub_math_content", "独立公式的 MathML 或后备内容与原文不符")
        else:
            self._count("display_math_matches")

    def _footnote_body(self, block: dict[str, Any], element: Element,
                       document: str, expected: str) -> str:
        metadata = block["metadata"]
        label = str(metadata.get("label") or "")
        labels = [n for n in element.iter() if n.get("class") == "footnote-label"]
        if label and ["".join(n.itertext()) for n in labels] != [label]:
            self._failure(block, "epub_footnote_label", "脚注编号与原文元数据不符")
        origins = self.note_ref_locations.get(block["id"], set())
        backlinks = [n for n in element.iter() if n.get("class") == "footnote-backlink"]
        if origins and (len(backlinks) != 1
                        or resolve(document, backlinks[0].get("href", "")) not in origins):
            self._failure(block, "epub_footnote_backlink", "脚注返回链接未指向本脚注的引用")
        source_label = metadata.get("source_label")
        if source_label:
            stripped = re.sub(rf"^\s*{re.escape(source_label)}\s*", "", expected, count=1)
            if stripped != expected:
                return stripped
        if label:
            return re.sub(rf"^\s*{re.escape(label)}(?:(?:[.)])\s*|\s+)", "", expected, count=1)
        return expected

    def _table(self, block: dict[str, Any], element: Element, document: str) -> None:
        metadata = block["metadata"]
        rows = list(element.iter(XHTML + "tr"))
        expected_rows = (block["translated_text"] or "").replace("\r\n", "\n").split("\n")
        if len(rows) != len(expected_rows):
            self._failure(block, "epub_table_shape", "表格行数与译文不符")
        for row_index, (row, expected) in enumerate(zip(rows, expected_rows, strict=False)):
            cells = [node for node in row if node.tag in {XHTML + "td", XHTML + "th"}]
            expected_cells = expected.split("\t")
            if len(cells) != len(expected_cells):
                self._failure(block, "epub_table_shape", f"表格第 {row_index + 1} 行列数不符")
            for cell_index, (cell, text) in enumerate(zip(cells, expected_cells, strict=False)):
                spans = metadata.get("spans", [])
                span = (spans[row_index][cell_index]
                        if row_index < len(spans) and cell_index < len(spans[row_index]) else {})
                for attribute in ("colspan", "rowspan"):
                    expected_span = str(span.get(attribute) or 1)
                    if cell.get(attribute, "1") != expected_span:
                        self._failure(block, "epub_table_span", "表格合并单元格属性不符")
                cell_metadata = {**metadata, "inline_math_spans": [
                    item for item in metadata.get("table_math_spans", [])
                    if item.get("scope") == "cell" and item.get("row_index") == row_index
                    and item.get("cell_index") == cell_index]}
                self._compare(block, cell, document, text, cell_metadata,
                              count_key="table_cells_match")
        captions = list(element.iter(XHTML + "caption"))
        caption = metadata.get("table_caption")
        caption_block = self.blocks.get(metadata.get("caption_block_id"))
        if bool(caption) != bool(captions) or len(captions) > 1:
            self._failure(block, "epub_table_caption", "表题存在性不符")
        elif caption_block is not None and captions:
            self._compare(caption_block, captions[0], document,
                          str(caption_block.get("translated_text") or ""),
                          caption_block["metadata"], count_key="table_captions_match")
        elif caption and captions:
            self._compare(block, captions[0], document, caption, {"inline_math_spans": [
                item for item in metadata.get("table_math_spans", [])
                if item.get("scope") == "caption"]}, count_key="table_captions_match")
        self._count("tables_checked")

    def _compare(self, block: dict[str, Any], element: Element, document: str,
                 expected: str, metadata: dict[str, Any], *, verbatim: bool = False,
                 count_key: str = "text_matches") -> None:
        for span in metadata.get("inline_code_spans", []):
            expected = expected.replace(span["token"], span.get("text", ""))
        for span in metadata.get("inline_math_spans", []):
            expected = expected.replace(span["token"], _expected_math(span))
        for reference in metadata.get("inline_refs", []):
            expected = expected.replace(reference["token"],
                                        "[[note:" + reference.get("note_block_id", "") + "]]")
        actual = self._text(element, block, document)
        matches = actual == expected if verbatim else " ".join(actual.split()) == " ".join(
            expected.split())
        if not matches:
            self._failure(block, "epub_text_mismatch", "交付正文或结构化内容与当前译文不符")
        else:
            self._count("code_exact" if verbatim else count_key)

    def _text(self, node: Element, block: dict[str, Any], document: str) -> str:
        css_class = node.get("class")
        if css_class in {"footnote-label", "footnote-backlink", "math-tag"}:
            return ""
        if node.tag == MATHML + "math":
            return _math_marker(node)
        if css_class == "math-fallback":
            return "[[formula-fallback:" + "".join(node.itertext()) + "]]"
        if css_class == "footnote-ref":
            destination = resolve(document, node.get("href", ""))
            note_id = self.reverse_locations.get(destination, "") if destination else ""
            refs = block["metadata"].get("inline_refs", [])
            matching = [r for r in refs if r.get("note_block_id") == note_id]
            if not matching or "".join(node.itertext()) not in [r.get("label") for r in matching]:
                self._failure(block, "epub_footnote_reference", "脚注指向或显示编号不符")
            return "[[note:" + note_id + "]]"
        return (node.text or "") + "".join(self._text(child, block, document) + (child.tail or "")
                                          for child in node)


def _display_math_group_meta(block: dict[str, Any]) -> dict[str, Any] | None:
    metadata = block.get("metadata") or {}
    group = metadata.get("display_group")
    if isinstance(group, dict) and group.get("kind") == "mathml":
        return group
    if metadata.get("verbatim_kind") == "mathml" and isinstance(metadata.get("mathml"), dict):
        legacy = metadata.get("layout_group")
        legacy_id = legacy.get("id") if isinstance(legacy, dict) else None
        return {
            "kind": "mathml",
            "id": str(legacy_id or block.get("id") or "mathml"),
            "size": 1,
            "index": 0,
        }
    return None
