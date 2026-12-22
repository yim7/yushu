from __future__ import annotations

import html
import io
import re
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

AssetReader = Callable[[str], tuple[bytes, str]]


@dataclass(frozen=True, slots=True)
class _PackagedAsset:
    asset_id: str
    path: str
    media_type: str


@dataclass(frozen=True, slots=True)
class _RenderedSection:
    path: str
    title: str
    document: str
    has_mathml: bool


_TOKEN_PATTERN = re.compile(r"(\[\[(?:fnref|code|math):[^\]]+\]\])")
_INVALID_XML_CHARACTERS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_STRUCTURAL_SECTION_TITLES = {
    "front matter": "卷首",
    "title page": "扉页",
    "copyright": "版权页",
    "contents": "目录",
    "preface": "前言",
    "references": "参考文献",
    "bibliography": "参考文献",
    "glossary": "术语表",
    "about the author": "作者简介",
    "about the authors": "作者简介",
}
_IMAGE_EXTENSIONS = {
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/svg+xml": ".svg",
    "image/webp": ".webp",
}


def export_epub(
    book: Mapping[str, Any],
    sections: Sequence[Mapping[str, Any]],
    read_asset: AssetReader,
    *,
    theme_css: str | None = None,
) -> bytes:
    """从规范化书籍模型生成独立、可重排的中文 EPUB 3。"""

    section_paths = {
        str(section["id"]): f"text/section-{index:04d}.xhtml"
        for index, section in enumerate(sections, start=1)
    }
    block_locations = _block_locations(sections, section_paths)
    footnote_backrefs = _footnote_backrefs(sections)

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        mimetype = zipfile.ZipInfo("mimetype")
        mimetype.compress_type = zipfile.ZIP_STORED
        archive.writestr(mimetype, b"application/epub+zip")
        archive.writestr("META-INF/container.xml", _CONTAINER_XML)
        stylesheet = _BOOK_CSS
        if theme_css and theme_css.strip():
            stylesheet = f"{_BOOK_CSS}\n/* Book Theme Override */\n{theme_css.strip()}\n"
        archive.writestr("EPUB/styles/book.css", stylesheet)

        packaged_assets: list[_PackagedAsset] = []
        asset_paths: dict[str, str] = {}
        for index, asset_id in enumerate(_asset_ids(sections), start=1):
            data, reported_type = read_asset(asset_id)
            media_type = _image_media_type(data, reported_type)
            extension = _IMAGE_EXTENSIONS.get(media_type, ".img")
            path = f"EPUB/images/image-{index:04d}{extension}"
            packaged_assets.append(
                _PackagedAsset(asset_id=asset_id, path=path, media_type=media_type)
            )
            asset_paths[asset_id] = f"../{path.removeprefix('EPUB/')}"
            archive.writestr(path, data)

        rendered_sections: list[_RenderedSection] = []
        for section in sections:
            section_id = str(section["id"])
            renderer = _SectionRenderer(
                current_path=section_paths[section_id],
                block_locations=block_locations,
                footnote_backrefs=footnote_backrefs,
                asset_paths=asset_paths,
            )
            title = _section_title(section)
            blocks = _blocks(section)
            title_anchor: str | None = None
            if blocks:
                first = blocks[0]
                metadata = _metadata(first)
                if (first.get("kind") == "heading"
                        and " ".join(str(first.get("translated_text") or "").split())
                        == " ".join(title.split())
                        and not any(metadata.get(key) for key in (
                            "inline_refs", "inline_code_spans", "inline_math_spans"))):
                    title_anchor = _block_anchor(str(first["id"]), "heading")
                    blocks = blocks[1:]
            body = renderer.render_blocks(blocks)
            rendered_sections.append(
                _RenderedSection(
                    path=section_paths[section_id],
                    title=title,
                    document=_chapter_document(title, body, title_anchor=title_anchor),
                    has_mathml=renderer.has_mathml,
                )
            )

        archive.writestr("EPUB/nav.xhtml", _navigation_document(book, rendered_sections))
        archive.writestr("EPUB/toc.ncx", _ncx_document(book, rendered_sections))
        archive.writestr(
            "EPUB/package.opf",
            _package_document(book, rendered_sections, packaged_assets),
        )
        for rendered_section in rendered_sections:
            archive.writestr(f"EPUB/{rendered_section.path}", rendered_section.document)
    return output.getvalue()


class _SectionRenderer:
    def __init__(
        self,
        *,
        current_path: str,
        block_locations: Mapping[str, tuple[str, str]],
        footnote_backrefs: Mapping[str, tuple[str, int]],
        asset_paths: Mapping[str, str],
    ) -> None:
        self.current_path = current_path
        self.block_locations = block_locations
        self.footnote_backrefs = footnote_backrefs
        self.asset_paths = asset_paths
        self.has_mathml = False

    def render_blocks(self, blocks: Sequence[Mapping[str, Any]]) -> str:
        self.caption_blocks = {str(block["id"]): block for block in blocks
                               if _metadata(block).get("table_caption_for")}
        rendered: list[str] = []
        index = 0
        while index < len(blocks):
            block = blocks[index]
            if _metadata(block).get("table_caption_for"):
                index += 1
                continue

            media_group_id = _media_text_group_id(block)
            if media_group_id is not None:
                group = [block]
                next_index = index + 1
                while next_index < len(blocks) and _same_media_text_group(
                    group[-1], blocks[next_index]
                ):
                    group.append(blocks[next_index])
                    next_index += 1
                if _is_complete_media_text_group(group):
                    rendered.append(self._media_text_group(group))
                    index = next_index
                    continue

            math_group = _display_math_group(block)
            if math_group is not None:
                group = [block]
                next_index = index + 1
                while next_index < len(blocks) and _same_display_math_group(
                    block, blocks[next_index]
                ):
                    group.append(blocks[next_index])
                    next_index += 1
                if len(group) == math_group[1]:
                    rendered.append(self._display_math(group))
                    index = next_index
                    continue

            if _is_verbatim_code(block):
                group = [block]
                next_index = index + 1
                while next_index < len(blocks) and _is_verbatim_code(blocks[next_index]):
                    if not _same_source_document(group[-1], blocks[next_index]):
                        break
                    group.append(blocks[next_index])
                    next_index += 1
                rendered.append(self._code_group(group))
                index = next_index
                continue

            if str(block.get("kind")) == "list_item":
                group = [block]
                next_index = index + 1
                while (
                    next_index < len(blocks) and str(blocks[next_index].get("kind")) == "list_item"
                ):
                    group.append(blocks[next_index])
                    next_index += 1
                rendered.append(self._list(group))
                index = next_index
                continue

            rendered.append(self._block(block))
            index += 1
        return "\n".join(fragment for fragment in rendered if fragment)

    def _block(self, block: Mapping[str, Any]) -> str:
        kind = str(block.get("kind") or "paragraph")
        metadata = _metadata(block)
        block_id = str(block.get("id") or "")
        anchor = _block_anchor(block_id, kind)

        if kind == "image":
            asset_id = str(block.get("asset_id") or "")
            source = self.asset_paths.get(asset_id)
            if source is None:
                return ""
            alt = str(metadata.get("alt") or "原书图片（保持原样）")
            return (
                f'<figure id="{_attribute(anchor)}" class="book-image">'
                f'<img src="{_attribute(source)}" alt="{_attribute(alt)}"/>'
                "</figure>"
            )

        if kind == "code":
            source_text = str(block.get("source_text") or "")
            return (
                f'<pre id="{_attribute(anchor)}" class="code-block">'
                f"<code>{_text(source_text)}</code></pre>"
            )

        if not bool(block.get("translatable")):
            source_text = str(block.get("source_text") or "")
            if not source_text.strip():
                return ""
            return (
                f'<pre id="{_attribute(anchor)}" class="verbatim-block">{_text(source_text)}</pre>'
            )

        translated = str(block.get("translated_text") or "")
        content = self._inline(translated, metadata, block_id)
        if kind == "table":
            return self._table(block, translated)
        if kind == "footnote":
            return self._footnote(block, translated)
        if kind == "heading" or metadata.get("structural_role") == "heading":
            raw_level = metadata.get("heading_level")
            level = raw_level if isinstance(raw_level, int) else 1
            level = min(max(level + 1, 2), 6)
            return f'<h{level} id="{_attribute(anchor)}">{content}</h{level}>'
        if kind == "quote":
            return f'<blockquote id="{_attribute(anchor)}"><p>{content}</p></blockquote>'
        class_name = "caption" if kind == "caption" else "paragraph"
        return f'<p id="{_attribute(anchor)}" class="{class_name}">{content}</p>'

    def _inline(
        self,
        value: str,
        metadata: Mapping[str, Any],
        block_id: str,
        *,
        math_spans: Sequence[Mapping[str, Any]] | None = None,
    ) -> str:
        refs = _mapping_sequence(metadata.get("inline_refs"))
        code_spans = _mapping_sequence(metadata.get("inline_code_spans"))
        maths = (
            list(math_spans)
            if math_spans is not None
            else _mapping_sequence(metadata.get("inline_math_spans"))
        )
        tokenized = _compatible_footnote_tokens(value, refs)
        for span in code_spans:
            token = span.get("token")
            source = span.get("text")
            if (
                isinstance(token, str)
                and token
                and isinstance(source, str)
                and source
                and token not in tokenized
                and source in tokenized
            ):
                tokenized = tokenized.replace(source, token, 1)

        refs_by_token = {
            str(ref["token"]): (index, ref)
            for index, ref in enumerate(refs, start=1)
            if isinstance(ref.get("token"), str)
        }
        code_by_token = {
            str(span["token"]): span for span in code_spans if isinstance(span.get("token"), str)
        }
        math_by_token = {
            str(span["token"]): span for span in maths if isinstance(span.get("token"), str)
        }

        fragments: list[str] = []
        for part in _TOKEN_PATTERN.split(tokenized):
            reference = refs_by_token.get(part)
            if reference is not None:
                fragments.append(self._footnote_reference(block_id, *reference))
                continue
            code = code_by_token.get(part)
            if code is not None:
                fragments.append(f"<code>{_text(str(code.get('text') or ''))}</code>")
                continue
            math = math_by_token.get(part)
            if math is not None:
                fragments.append(self._inline_math(math))
                continue
            fragments.append(_text(part))
        return "".join(fragments)

    def _footnote_reference(
        self,
        block_id: str,
        index: int,
        reference: Mapping[str, Any],
    ) -> str:
        label = str(reference.get("label") or "*")
        note_block_id = str(reference.get("note_block_id") or "")
        location = self.block_locations.get(note_block_id)
        if location is None:
            return f'<sup class="footnote-ref">{_text(label)}</sup>'
        href = _href(self.current_path, *location)
        anchor = _footnote_reference_anchor(block_id, index)
        return (
            f'<a id="{_attribute(anchor)}" class="footnote-ref" '
            f'epub:type="noteref" href="{_attribute(href)}">'
            f"<sup>{_text(label)}</sup></a>"
        )

    def _inline_math(self, math: Mapping[str, Any]) -> str:
        alt = str(math.get("alttext") or math.get("fallback_text") or "数学公式")
        markup = _trusted_mathml(math)
        if markup:
            self.has_mathml = True
            content = markup
        else:
            content = f'<span class="math-fallback">{_text(alt)}</span>'
        return (
            f'<span class="math-inline" role="math" aria-label="{_attribute(alt)}">{content}</span>'
        )

    def _display_math(self, blocks: Sequence[Mapping[str, Any]]) -> str:
        leader_metadata = _metadata(blocks[0])
        raw_math = leader_metadata.get("mathml")
        math = raw_math if isinstance(raw_math, Mapping) else {}
        alt = str(math.get("alttext") or "数学公式")
        markup = _trusted_mathml(math)
        if markup:
            self.has_mathml = True
            content = markup
        else:
            fallback = alt or " ".join(str(block.get("source_text") or "") for block in blocks)
            content = f'<span class="math-fallback">{_text(fallback)}</span>'
        anchors = "".join(
            '<span id="'
            + _attribute(_block_anchor(str(block.get("id") or ""), "paragraph"))
            + '"></span>'
            for block in blocks
        )
        equation_tag = str(math.get("equation_tag") or "").strip()
        tag_markup = f'<span class="math-tag">{_text(equation_tag)}</span>' if equation_tag else ""
        figure_class = "math-display has-tag" if equation_tag else "math-display"
        return (
            f'<figure class="{figure_class}" role="math" aria-label="{_attribute(alt)}">'
            f'{anchors}<div class="math-body">{content}</div>{tag_markup}</figure>'
        )

    def _media_text_group(self, blocks: Sequence[Mapping[str, Any]]) -> str:
        runs: list[tuple[str, list[str]]] = []
        for block in blocks:
            run_kind = "assets" if str(block.get("kind")) == "image" else "content"
            fragment = self._block(block)
            if not fragment:
                continue
            if runs and runs[-1][0] == run_kind:
                runs[-1][1].append(fragment)
            else:
                runs.append((run_kind, [fragment]))
        content = "".join(
            f'<div class="media-text-{run_kind}">{"".join(fragments)}</div>'
            for run_kind, fragments in runs
        )
        return f'<div class="media-text-group">{content}</div>'

    def _code_group(self, blocks: Sequence[Mapping[str, Any]]) -> str:
        lines = []
        for block in blocks:
            anchor = _block_anchor(str(block.get("id") or ""), str(block.get("kind") or ""))
            lines.append(
                f'<span id="{_attribute(anchor)}" class="code-line">'
                f"{_text(str(block.get('source_text') or ''))}</span>"
            )
        joined_lines = "\n".join(lines)
        return f'<pre class="code-block"><code>{joined_lines}</code></pre>'

    def _list(self, blocks: Sequence[Mapping[str, Any]]) -> str:
        items = []
        for block in blocks:
            block_id = str(block.get("id") or "")
            content = self._inline(
                str(block.get("translated_text") or ""), _metadata(block), block_id
            )
            items.append(
                f'<li id="{_attribute(_block_anchor(block_id, "list_item"))}">{content}</li>'
            )
        return f'<ul class="book-list">{"".join(items)}</ul>'

    def _footnote(self, block: Mapping[str, Any], translated: str) -> str:
        metadata = _metadata(block)
        block_id = str(block.get("id") or "")
        label = str(metadata.get("label") or "")
        body = _strip_footnote_label(translated, metadata)
        content = self._inline(body, metadata, block_id)
        backref = self.footnote_backrefs.get(block_id)
        backlink = ""
        if backref is not None:
            source_block_id, ref_index = backref
            source_location = self.block_locations.get(source_block_id)
            if source_location is not None:
                source_path, _source_anchor = source_location
                href = _href(
                    self.current_path,
                    source_path,
                    _footnote_reference_anchor(source_block_id, ref_index),
                )
                backlink = (
                    f' <a class="footnote-backlink" href="{_attribute(href)}" '
                    f'aria-label="返回脚注引用 {_attribute(label)}">↩</a>'
                )
        label_markup = f'<sup class="footnote-label">{_text(label)}</sup> ' if label else ""
        anchor = _block_anchor(block_id, "footnote")
        return (
            f'<aside id="{_attribute(anchor)}" class="footnote" epub:type="footnote">'
            f"<p>{label_markup}{content}{backlink}</p></aside>"
        )

    def _table(self, block: Mapping[str, Any], translated: str) -> str:
        metadata = _metadata(block)
        raw_spans = metadata.get("spans")
        spans = raw_spans if isinstance(raw_spans, Sequence) else []
        table_math = _mapping_sequence(metadata.get("table_math_spans"))
        caption = metadata.get("table_caption")
        caption_markup = ""
        caption_block = self.caption_blocks.get(str(metadata.get("caption_block_id")))
        if caption_block is not None:
            caption_id = str(caption_block["id"])
            rendered_caption = self._inline(str(caption_block.get("translated_text") or ""),
                                            _metadata(caption_block), caption_id)
            caption_markup = (f'<caption id="{_attribute(_block_anchor(caption_id, "caption"))}">'
                              f"{rendered_caption}</caption>")
        elif isinstance(caption, str) and caption.strip():
            caption_math = [span for span in table_math if span.get("scope") == "caption"]
            rendered_caption = self._inline(caption, {}, "", math_spans=caption_math)
            caption_markup = f"<caption>{rendered_caption}</caption>"

        rows = translated.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        row_markup: list[str] = []
        for row_index, row in enumerate(rows):
            cells = row.split("\t")
            cell_markup: list[str] = []
            for cell_index, cell in enumerate(cells):
                span = _table_span(spans, row_index, cell_index)
                attributes = ""
                colspan = _valid_span(span.get("colspan"))
                rowspan = _valid_span(span.get("rowspan"))
                if colspan is not None:
                    attributes += f' colspan="{colspan}"'
                if rowspan is not None:
                    attributes += f' rowspan="{rowspan}"'
                math = [
                    item
                    for item in table_math
                    if item.get("scope") == "cell"
                    and item.get("row_index") == row_index
                    and item.get("cell_index") == cell_index
                ]
                rendered_cell = self._inline(
                    cell,
                    metadata,
                    str(block.get("id") or ""),
                    math_spans=math,
                )
                cell_markup.append(f"<td{attributes}>{rendered_cell}</td>")
            row_markup.append(f"<tr>{''.join(cell_markup)}</tr>")
        anchor = _block_anchor(str(block.get("id") or ""), "table")
        return (
            f'<div id="{_attribute(anchor)}" class="table-wrap"><table>'
            f"{caption_markup}<tbody>{''.join(row_markup)}</tbody></table></div>"
        )


def _asset_ids(sections: Sequence[Mapping[str, Any]]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for section in sections:
        for block in _blocks(section):
            if str(block.get("kind")) != "image":
                continue
            asset_id = str(block.get("asset_id") or "")
            if not asset_id or asset_id in seen:
                continue
            seen.add(asset_id)
            result.append(asset_id)
    return result


def _chapter_document(title: str, body: str, *, title_anchor: str | None = None) -> str:
    anchor_attribute = f' id="{_attribute(title_anchor)}"' if title_anchor else ""
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="zh-CN" lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <title>{_text(title)}</title>
  <link rel="stylesheet" type="text/css" href="../styles/book.css"/>
</head>
<body>
  <main>
    <header class="section-header"><h1{anchor_attribute}>{_text(title)}</h1></header>
    {body}
  </main>
</body>
</html>
"""


def _navigation_document(book: Mapping[str, Any], sections: Sequence[_RenderedSection]) -> str:
    book_title = str(book.get("title") or "书籍")
    author = str(book.get("author") or "").strip()
    author_markup = f'<p class="toc-author">{_text(author)}</p>' if author else ""
    items = "".join(
        f'<li><a href="{_attribute(section.path)}">{_text(section.title)}</a></li>'
        for section in sections
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="zh-CN" lang="zh-CN">
<head>
  <meta charset="utf-8"/>
  <title>{_text(book_title)} · 目录</title>
  <link rel="stylesheet" type="text/css" href="styles/book.css"/>
</head>
<body class="toc-body">
  <main class="toc-page">
    <header class="toc-book-header">
      <div class="toc-book-rule"></div>
      <p class="toc-book-title">{_text(book_title)}</p>
      {author_markup}
    </header>
    <nav epub:type="toc" id="toc" class="toc-nav">
      <h1>目录</h1>
      <ol class="toc-list">{items}</ol>
    </nav>
  </main>
</body>
</html>
"""


def _ncx_document(book: Mapping[str, Any], sections: Sequence[_RenderedSection]) -> str:
    points = "".join(
        f'<navPoint id="nav-{index}" playOrder="{index}">'
        f"<navLabel><text>{_text(section.title)}</text></navLabel>"
        f'<content src="{_attribute(section.path)}"/></navPoint>'
        for index, section in enumerate(sections, start=1)
    )
    identifier = _book_identifier(book)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="{_attribute(identifier)}"/></head>
  <docTitle><text>{_text(str(book.get("title") or "书籍"))}</text></docTitle>
  <navMap>{points}</navMap>
</ncx>
"""


def _package_document(
    book: Mapping[str, Any],
    sections: Sequence[_RenderedSection],
    assets: Sequence[_PackagedAsset],
) -> str:
    metadata = [
        f'<dc:identifier id="book-id">{_text(_book_identifier(book))}</dc:identifier>',
        f"<dc:title>{_text(str(book.get('title') or '书籍'))}</dc:title>",
        "<dc:language>zh-CN</dc:language>",
    ]
    author = str(book.get("author") or "").strip()
    if author:
        metadata.append(f"<dc:creator>{_text(author)}</dc:creator>")
    publisher = str(book.get("publisher") or "").strip()
    if publisher:
        metadata.append(f"<dc:publisher>{_text(publisher)}</dc:publisher>")
    published_at = str(book.get("published_at") or "").strip()
    if published_at:
        metadata.append(f"<dc:date>{_text(published_at)}</dc:date>")
    modified = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    metadata.append(f'<meta property="dcterms:modified">{modified}</meta>')

    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '<item id="css" href="styles/book.css" media-type="text/css"/>',
    ]
    spine = []
    for index, section in enumerate(sections, start=1):
        properties = ' properties="mathml"' if section.has_mathml else ""
        manifest.append(
            f'<item id="section-{index}" href="{_attribute(section.path)}" '
            f'media-type="application/xhtml+xml"{properties}/>'
        )
        spine.append(f'<itemref idref="section-{index}"/>')
    for index, asset in enumerate(assets, start=1):
        manifest.append(
            f'<item id="image-{index}" href="{_attribute(asset.path.removeprefix("EPUB/"))}" '
            f'media-type="{_attribute(asset.media_type)}"/>'
        )

    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"
         unique-identifier="book-id" xml:lang="zh-CN">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{"".join(metadata)}</metadata>
  <manifest>{"".join(manifest)}</manifest>
  <spine toc="ncx">{"".join(spine)}</spine>
</package>
"""


def _block_locations(
    sections: Sequence[Mapping[str, Any]], section_paths: Mapping[str, str]
) -> dict[str, tuple[str, str]]:
    result: dict[str, tuple[str, str]] = {}
    for section in sections:
        path = section_paths[str(section["id"])]
        for block in _blocks(section):
            block_id = str(block.get("id") or "")
            if block_id:
                result[block_id] = (
                    path,
                    _block_anchor(block_id, str(block.get("kind") or "")),
                )
    return result


def _footnote_backrefs(
    sections: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[str, int]]:
    result: dict[str, tuple[str, int]] = {}
    for section in sections:
        for block in _blocks(section):
            block_id = str(block.get("id") or "")
            refs = _mapping_sequence(_metadata(block).get("inline_refs"))
            for index, reference in enumerate(refs, start=1):
                note_block_id = str(reference.get("note_block_id") or "")
                if note_block_id and note_block_id not in result:
                    result[note_block_id] = (block_id, index)
    return result


def _href(current_path: str, target_path: str, anchor: str) -> str:
    if current_path == target_path:
        return f"#{anchor}"
    return f"{target_path.rsplit('/', 1)[-1]}#{anchor}"


def _display_math_group(block: Mapping[str, Any]) -> tuple[str, int] | None:
    metadata = _metadata(block)
    raw_group = metadata.get("display_group")
    if isinstance(raw_group, Mapping) and raw_group.get("kind") == "mathml":
        group_id = raw_group.get("id")
        size = raw_group.get("size")
        index = raw_group.get("index")
        if (
            isinstance(group_id, str)
            and group_id
            and isinstance(size, int)
            and size >= 1
            and isinstance(index, int)
            and index == 0
        ):
            return group_id, size
        return None
    if metadata.get("verbatim_kind") == "mathml" and isinstance(metadata.get("mathml"), Mapping):
        legacy = metadata.get("layout_group")
        legacy_id = legacy.get("id") if isinstance(legacy, Mapping) else None
        group_id = str(legacy_id or block.get("id") or "mathml")
        return group_id, 1
    return None


def _media_text_group_id(block: Mapping[str, Any]) -> str | None:
    raw_group = _metadata(block).get("display_group")
    if not isinstance(raw_group, Mapping) or raw_group.get("kind") != "media_text":
        return None
    group_id = raw_group.get("id")
    return group_id if isinstance(group_id, str) and group_id else None


def _same_media_text_group(
    leader: Mapping[str, Any], candidate: Mapping[str, Any]
) -> bool:
    leader_id = _media_text_group_id(leader)
    return bool(
        leader_id
        and leader_id == _media_text_group_id(candidate)
        and _same_source_document(leader, candidate)
    )


def _is_complete_media_text_group(blocks: Sequence[Mapping[str, Any]]) -> bool:
    allowed_kinds = {"heading", "image", "list_item", "paragraph", "quote"}
    kinds = {str(block.get("kind") or "") for block in blocks}
    return bool(kinds <= allowed_kinds and "image" in kinds and kinds != {"image"})


def _same_display_math_group(leader: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    leader_group = _metadata(leader).get("display_group")
    candidate_group = _metadata(candidate).get("display_group")
    return bool(
        isinstance(leader_group, Mapping)
        and isinstance(candidate_group, Mapping)
        and leader_group.get("kind") == "mathml"
        and candidate_group.get("kind") == "mathml"
        and leader_group.get("id") == candidate_group.get("id")
        and leader_group.get("size") == candidate_group.get("size")
        and _same_source_document(leader, candidate)
    )


def _is_verbatim_code(block: Mapping[str, Any]) -> bool:
    metadata = _metadata(block)
    return bool(
        str(block.get("kind")) != "image"
        and not bool(block.get("translatable"))
        and metadata.get("verbatim") is True
        and metadata.get("verbatim_kind") == "code"
    )


def _same_source_document(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    first_locator = first.get("locator")
    second_locator = second.get("locator")
    if not isinstance(first_locator, Mapping) or not isinstance(second_locator, Mapping):
        return False
    first_href = str(first_locator.get("href") or "")
    return bool(first_href and first_href == str(second_locator.get("href") or ""))


def _trusted_mathml(math: Mapping[str, Any]) -> str:
    markup = math.get("markup")
    if math.get("sanitizer_version") != 1 or not isinstance(markup, str):
        return ""
    return markup.strip()


def _compatible_footnote_tokens(value: str, references: Sequence[Mapping[str, Any]]) -> str:
    result = value
    for reference in references:
        token = reference.get("token")
        label = reference.get("label")
        if not isinstance(token, str) or not token or token in result:
            continue
        if not isinstance(label, str) or not label:
            continue
        marker = re.compile(rf"{re.escape(label)}(?=[。！？.!?,，；;])")
        result = (
            marker.sub(lambda _match: token, result, count=1)
            if marker.search(result)
            else result + token
        )
    return result


def _strip_footnote_label(value: str, metadata: Mapping[str, Any]) -> str:
    label = str(metadata.get("label") or "")
    if not label:
        return value
    source_label = metadata.get("source_label")
    if isinstance(source_label, str) and source_label:
        stripped = re.sub(rf"^\s*{re.escape(source_label)}\s*", "", value, count=1)
        if stripped != value:
            return stripped
    return re.sub(rf"^\s*{re.escape(label)}(?:(?:[.)])\s*|\s+)", "", value, count=1)


def _table_span(spans: Sequence[object], row_index: int, cell_index: int) -> Mapping[str, Any]:
    if row_index >= len(spans):
        return {}
    row = spans[row_index]
    if not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or cell_index >= len(row):
        return {}
    cell = row[cell_index]
    return cell if isinstance(cell, Mapping) else {}


def _valid_span(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 1 < value <= 100:
        return value
    return None


def _mapping_sequence(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _blocks(section: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_blocks = section.get("blocks")
    if not isinstance(raw_blocks, Sequence) or isinstance(raw_blocks, (str, bytes)):
        return []
    return [block for block in raw_blocks if isinstance(block, Mapping)]


def _metadata(block: Mapping[str, Any]) -> Mapping[str, Any]:
    metadata = block.get("metadata")
    return metadata if isinstance(metadata, Mapping) else {}


def _section_title(section: Mapping[str, Any]) -> str:
    translated = str(section.get("translated_title") or "").strip().strip("*").strip()
    if translated and translated != "本章尚未生成中文标题":
        return translated
    source = str(section.get("title") or "").strip()
    return _STRUCTURAL_SECTION_TITLES.get(source.casefold(), source or "未命名章节")


def _block_anchor(block_id: str, kind: str) -> str:
    prefix = "note" if kind == "footnote" else "block"
    return _safe_identifier(prefix, block_id)


def _footnote_reference_anchor(block_id: str, index: int) -> str:
    return f"{_safe_identifier('fnref', block_id)}-{index}"


def _safe_identifier(prefix: str, value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-.")
    return f"{prefix}-{cleaned or 'item'}"


def _image_media_type(data: bytes, reported_type: str) -> str:
    normalized = reported_type.partition(";")[0].strip().casefold()
    aliases = {"image/jpg": "image/jpeg", "image/x-png": "image/png"}
    normalized = aliases.get(normalized, normalized)
    if normalized in _IMAGE_EXTENSIONS:
        return normalized
    stripped = data.lstrip()
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    is_svg = stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in stripped[:1024]
    )
    if is_svg:
        return "image/svg+xml"
    return normalized if normalized.startswith("image/") else "application/octet-stream"


def _book_identifier(book: Mapping[str, Any]) -> str:
    raw = str(book.get("id") or "")
    try:
        return f"urn:uuid:{uuid.UUID(raw)}"
    except ValueError:
        return f"urn:yushu:{raw or uuid.uuid4().hex}"


def _clean_xml(value: str) -> str:
    return _INVALID_XML_CHARACTERS.sub("", value)


def _text(value: str) -> str:
    return html.escape(_clean_xml(value), quote=False)


def _attribute(value: str) -> str:
    return html.escape(_clean_xml(value), quote=True)


_CONTAINER_XML = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


_BOOK_CSS = """@charset "UTF-8";
:root {
  color-scheme: light dark;
  --paper: #fffdf9;
  --surface: #f7f3ea;
  --surface-code: #f4efe4;
  --ink: #221f1a;
  --ink-soft: #5f594f;
  --ink-muted: #8b8375;
  --rule: #e2dacb;
  --rule-soft: #ede6da;
  --accent: #a63d2b;
  --accent-soft: rgba(166, 61, 43, 0.24);
  --serif: "Songti SC", "Source Han Serif SC", "Noto Serif CJK SC", "STSong",
           "Iowan Old Style", "Palatino Linotype", Georgia, serif;
  --sans: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", -apple-system,
          BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif;
  --mono: ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace;
}

@media (prefers-color-scheme: dark) {
  :root {
    --paper: #1b1a17;
    --surface: #24221e;
    --surface-code: #26241f;
    --ink: #e8e2d7;
    --ink-soft: #ada496;
    --ink-muted: #7c7467;
    --rule: #35312a;
    --rule-soft: #2a2722;
    --accent: #d46955;
    --accent-soft: rgba(212, 105, 85, 0.32);
  }
}

html {
  background-color: var(--paper);
}

body {
  background-color: var(--paper);
  color: var(--ink);
  font-family: var(--serif);
  font-size: 1em;
  line-height: 1.88;
  letter-spacing: 0.014em;
  margin: 0 auto;
  max-width: 42em;
  padding: 5.5% 6.5% 8%;
  orphans: 2;
  widows: 2;
  -webkit-font-smoothing: antialiased;
}

.section-header {
  border-bottom: 1px solid var(--rule);
  margin: 0.5em 0 2.2em;
  padding: 0 0 1.35em;
}

.section-header::before {
  background-color: var(--accent);
  content: "";
  display: block;
  height: 3px;
  margin-bottom: 1.15em;
  width: 2.4em;
}

.section-header h1 {
  color: var(--ink);
  font-family: var(--serif);
  font-size: 1.72em;
  font-weight: 600;
  letter-spacing: -0.01em;
  line-height: 1.32;
  margin: 0;
}

h1, h2, h3, h4, h5, h6 {
  color: var(--ink);
  font-family: var(--sans);
  line-height: 1.38;
  page-break-after: avoid;
}

h2 {
  font-size: 1.22em;
  font-weight: 650;
  margin: 2.1em 0 0.75em;
}

h3 {
  font-size: 1.08em;
  font-weight: 650;
  margin: 1.65em 0 0.6em;
}

h4, h5, h6 {
  color: var(--ink-soft);
  font-size: 0.98em;
  font-weight: 650;
  margin: 1.35em 0 0.5em;
}

p {
  margin: 0.92em 0;
  text-align: justify;
  text-justify: inter-ideograph;
}

ul, ol {
  margin: 0.9em 0;
  padding-left: 1.55em;
}

li {
  margin: 0.42em 0;
  text-align: justify;
}

blockquote {
  background-color: var(--surface);
  border-left: 3px solid var(--accent);
  border-radius: 0 6px 6px 0;
  color: var(--ink-soft);
  margin: 1.35em 0;
  padding: 0.85em 1.2em;
}

blockquote p {
  margin: 0.45em 0;
  text-indent: 0;
}

blockquote p:first-child { margin-top: 0; }
blockquote p:last-child { margin-bottom: 0; }

img {
  border-radius: 4px;
  display: block;
  height: auto;
  margin: 0 auto;
  max-width: 100%;
}

.book-image {
  margin: 1.65em auto;
  page-break-inside: avoid;
  text-align: center;
}

.media-text-group {
  align-items: flex-start;
  display: flex;
  gap: 0.8em;
  margin: 0.95em 0;
  page-break-inside: avoid;
}

.media-text-assets {
  align-items: center;
  display: flex;
  flex: 0 0 auto;
  gap: 0.4em;
  padding-top: 0.25em;
}

.media-text-content { flex: 1 1 auto; min-width: 0; }
.media-text-group .book-image { margin: 0; }
.media-text-group img {
  height: auto;
  margin: 0;
  max-height: 2em;
  max-width: 6em;
  width: auto;
}
.media-text-group p,
.media-text-group blockquote,
.media-text-group h2,
.media-text-group h3,
.media-text-group h4,
.media-text-group h5,
.media-text-group h6 { margin-top: 0; }

.caption {
  color: var(--ink-soft);
  font-family: var(--sans);
  font-size: 0.86em;
  line-height: 1.6;
  margin: 0.55em auto 1.4em;
  text-align: center;
  text-indent: 0;
}

code {
  background-color: var(--surface-code);
  border-radius: 3px;
  font-family: var(--mono);
  font-size: 0.86em;
  padding: 0.1em 0.34em;
}

.code-block, .verbatim-block {
  background-color: var(--surface-code);
  border: 1px solid var(--rule);
  border-radius: 6px;
  font-family: var(--mono);
  font-size: 0.84em;
  line-height: 1.58;
  margin: 1.35em 0;
  overflow-wrap: normal;
  overflow-x: auto;
  padding: 0.95em 1.1em;
  white-space: pre-wrap;
}

.code-block code {
  background: transparent;
  padding: 0;
}

.code-line { display: block; }

.table-wrap {
  margin: 1.45em 0;
  overflow-x: auto;
}

table {
  border-collapse: collapse;
  border-bottom: 1.5px solid var(--ink-soft);
  border-top: 1.5px solid var(--ink-soft);
  font-family: var(--sans);
  font-size: 0.88em;
  line-height: 1.55;
  width: 100%;
}

caption {
  color: var(--ink-soft);
  font-family: var(--sans);
  font-size: 0.88em;
  font-weight: 600;
  margin-bottom: 0.6em;
  text-align: left;
}

td, th {
  border-bottom: 1px solid var(--rule-soft);
  padding: 0.52em 0.7em;
  text-align: left;
  vertical-align: top;
}

th {
  background-color: var(--surface);
  border-bottom: 1px solid var(--rule);
  font-weight: 650;
}

.footnote {
  border-top: 1px solid var(--rule-soft);
  color: var(--ink-soft);
  font-family: var(--sans);
  font-size: 0.84em;
  line-height: 1.68;
  margin: 1.4em 0 0.8em;
  padding-top: 0.8em;
  text-indent: 0;
}

.footnote-label {
  color: var(--accent);
  font-weight: 650;
  margin-right: 0.35em;
}

.footnote-ref,
.footnote-backlink {
  color: var(--accent);
  font-family: var(--sans);
  font-weight: 650;
  text-decoration: none;
}

.footnote-backlink {
  margin-left: 0.35em;
}

.math-inline {
  white-space: nowrap;
}

.math-display {
  align-items: center;
  display: flex;
  gap: 1em;
  justify-content: center;
  margin: 1.55em 0;
  page-break-inside: avoid;
}

.math-display.has-tag::before {
  content: "";
  flex: 0 1 3.5em;
}

.math-body {
  flex: 1 1 auto;
  min-width: 0;
  overflow-x: auto;
  text-align: center;
}

.math-body > math {
  margin: 0 auto;
}

.math-tag {
  color: var(--ink-soft);
  flex: 0 0 auto;
  font-family: var(--serif);
  font-size: 0.92em;
  font-variant-numeric: tabular-nums;
  min-width: 3.5em;
  text-align: right;
  white-space: nowrap;
}

math mtd[columnalign="left"] {
  text-align: left;
}

math mtd[columnalign="right"] {
  text-align: right;
}

math mtd[columnalign="center"] {
  text-align: center;
}

math mtr > mtd {
  padding-block: 0.24em;
}

.math-fallback {
  font-family: var(--serif);
  font-style: italic;
}

/* Editorial TOC Page */
.toc-book-header {
  border-bottom: 1px solid var(--rule);
  margin: 0.4em 0 1.8em;
  padding-bottom: 1.25em;
}

.toc-book-rule {
  background-color: var(--accent);
  height: 3px;
  margin-bottom: 1em;
  width: 2.4em;
}

.toc-book-header p.toc-book-title {
  color: var(--ink);
  font-family: var(--serif);
  font-size: 1.8em;
  font-weight: 600;
  line-height: 1.28;
  margin: 0 0 0.35em;
  text-align: left;
  text-indent: 0;
}

.toc-book-header p.toc-author {
  color: var(--ink-soft);
  font-family: var(--sans);
  font-size: 0.9em;
  margin: 0;
  text-align: left;
  text-indent: 0;
}

.toc-nav h1 {
  color: var(--accent);
  font-family: var(--sans);
  font-size: 0.82em;
  font-weight: 700;
  letter-spacing: 0.14em;
  margin: 0 0 1em;
  text-transform: uppercase;
}

.toc-list {
  counter-reset: toc-item;
  list-style: none;
  margin: 0;
  padding: 0;
}

.toc-list li {
  border-bottom: 1px solid var(--rule-soft);
  counter-increment: toc-item;
  display: flex;
  align-items: baseline;
  gap: 0.9em;
  margin: 0;
  padding: 0.65em 0;
}

.toc-list li:last-child {
  border-bottom: 0;
}

.toc-list li::before {
  color: var(--ink-muted);
  content: counter(toc-item, decimal-leading-zero);
  flex: 0 0 auto;
  font-family: var(--sans);
  font-size: 0.78em;
  font-variant-numeric: tabular-nums;
}

.toc-list a {
  color: var(--ink);
  font-family: var(--serif);
  font-size: 1em;
  line-height: 1.5;
  text-decoration: none;
}

.toc-list a:hover {
  color: var(--accent);
}
"""
