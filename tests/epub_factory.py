from __future__ import annotations

import io
import zipfile


def make_epub(
    *,
    encrypted_body: bool = False,
    unsafe_path: bool = False,
    trailing_empty_table_row: bool = False,
    trailing_empty_table_cell: bool = False,
    middle_empty_table_row: bool = False,
    leading_empty_table_row: bool = False,
    toc_title: str = "1 Example Chapter",
) -> bytes:
    empty_table_row = "<tr><td> </td></tr>" if trailing_empty_table_row else ""
    empty_table_cell_row = (
        "<tr><td>Optional</td><td></td></tr>" if trailing_empty_table_cell else ""
    )
    middle_empty_row = "<tr><td></td><td></td></tr>" if middle_empty_table_row else ""
    leading_empty_row = (
        '<tr><td colspan="2"></td></tr>' if leading_empty_table_row else ""
    )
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
    <dc:title>Example Book</dc:title><dc:creator>Example Author</dc:creator>
    <dc:language>en</dc:language><dc:identifier id="book-id">example</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="chapter" href="text/chapter.xhtml" media-type="application/xhtml+xml"/>
    <item id="figure" href="images/figure.png" media-type="image/png"/>
  </manifest>
  <spine toc="ncx"><itemref idref="chapter"/></spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            f"""<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="n1"><navLabel><text>{toc_title}</text></navLabel>
    <content src="text/chapter.xhtml"/>
  </navPoint></navMap>
</ncx>""",
        )
        archive.writestr(
            "OPS/text/chapter.xhtml",
            f"""<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h1>Chapter 1</h1><h2>Example Chapter</h2>
  <p class="noindent">A paragraph with <i>emphasis</i>.</p>
  <h2 id="sec1">1.1 A heading</h2>
  <ul><li>First item</li><li>Second item</li></ul>
  <div class="code"><p><span>print(&quot;hello&quot;)</span></p><p># keep comment</p></div>
  <p class="image"><img src="../images/figure.png" alt="img"/></p>
  <figcaption>Figure 1: A useful figure.</figcaption>
  <table>
    {leading_empty_row}
    <tr><td>Name</td><td>Value</td></tr>
    <tr><td>A</td><td>1</td></tr>
    {middle_empty_row}
    {empty_table_cell_row}
    <tr><td colspan="2">Total</td></tr>
    {empty_table_row}
  </table>
  <p class="foot" id="fn1">1 A translated footnote.</p>
</body></html>""",
        )
        archive.writestr("OPS/images/figure.png", b"\x89PNG\r\n\x1a\n")
        if encrypted_body:
            archive.writestr(
                "META-INF/encryption.xml",
                """<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
                  xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
                  <enc:EncryptedData><enc:CipherData>
                    <enc:CipherReference URI="OPS/text/chapter.xhtml"/>
                  </enc:CipherData></enc:EncryptedData>
                </encryption>""",
            )
        if unsafe_path:
            archive.writestr("../escape.txt", "unsafe")
    return buffer.getvalue()


def make_fragmented_toc_epub(*, missing_fragment: bool = False) -> bytes:
    """构造一本在同一 spine 文档内用 fragment 标记章节边界的 EPUB。"""

    glossary_fragment = "missing" if missing_fragment else "glossary"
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
    <dc:title>Fragmented Book</dc:title><dc:creator>Example Author</dc:creator>
    <dc:language>en</dc:language><dc:identifier id="book-id">fragmented</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="book" href="text/book.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="book"/></spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            f"""<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n1"><navLabel><text>Contents</text></navLabel>
      <content src="text/book.xhtml#contents"/></navPoint>
    <navPoint id="n2"><navLabel><text>1 Core Ideas</text></navLabel>
      <content src="text/book.xhtml#chapter-one"/></navPoint>
    <navPoint id="n3"><navLabel><text>Glossary</text></navLabel>
      <content src="text/book.xhtml#{glossary_fragment}"/></navPoint>
    <navPoint id="n4"><navLabel><text>About the Authors</text></navLabel>
      <content src="text/book.xhtml#authors"/></navPoint>
  </navMap>
</ncx>""",
        )
        archive.writestr(
            "OPS/text/book.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <p>Copyright notice.</p><p>Copyright-only paragraph.</p>
  <a id="contents" name="contents"><h2>Visible Contents</h2></a>
  <p>Contents-only paragraph.</p>
  <a id="chapter-one" name="chapter-one"><h2>Visible Chapter One</h2></a>
  Core lead with <em>mixed text</em>.
  <p>Core-only paragraph.<sup><a id="rfn-cross" href="#fn-cross">1</a></sup></p>
  <a id="glossary" name="glossary"><h2>Visible Glossary</h2></a>
  <dl><dt>deep module</dt><dd>A module with a simple interface.</dd></dl>
  <a id="authors" name="authors"><h2>Visible Authors</h2></a>
  <p class="foot"><sup><a id="fn-cross" href="#rfn-cross">1</a></sup>Authors-only paragraph.</p>
</body></html>""",
        )
    return buffer.getvalue()


def make_multi_spine_chapter_epub(
    *, conflicting_major_document: bool = False
) -> bytes:
    """构造一本大章跨多个 spine 文档、且 NCX 大章被错误嵌套的 EPUB。"""

    conflicting_entry = (
        """<navPoint id="part-one"><navLabel><text>PART I FOUNDATIONS</text></navLabel>
        <content src="text/chapter-one.xhtml"/></navPoint>"""
        if conflicting_major_document
        else ""
    )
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
    <dc:title>Multi-spine Book</dc:title><dc:creator>Example Author</dc:creator>
    <dc:language>en</dc:language><dc:identifier id="book-id">multi-spine</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="intro" href="text/intro.xhtml" media-type="application/xhtml+xml"/>
    <item id="chapter-one" href="text/chapter-one.xhtml" media-type="application/xhtml+xml"/>
    <item id="chapter-one-more" href="text/chapter-one-more.xhtml"
      media-type="application/xhtml+xml"/>
    <item id="chapter-two" href="text/chapter-two.xhtml" media-type="application/xhtml+xml"/>
    <item id="appendix" href="text/appendix.xhtml" media-type="application/xhtml+xml"/>
    <item id="index" href="text/index.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="intro"/>
    <itemref idref="chapter-one"/>
    <itemref idref="chapter-one-more"/>
    <itemref idref="chapter-two"/>
    <itemref idref="appendix"/>
    <itemref idref="index"/>
  </spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            f"""<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="intro"><navLabel><text>Introduction</text></navLabel>
      <content src="text/intro.xhtml"/>
      {conflicting_entry}
      <navPoint id="chapter-one"><navLabel><text>Chapter 1  Vector Algebra</text></navLabel>
        <content src="text/chapter-one.xhtml"/></navPoint>
      <navPoint id="chapter-two"><navLabel><text>Chapter 2  Matrix Algebra</text></navLabel>
        <content src="text/chapter-two.xhtml"/></navPoint>
      <navPoint id="appendix"><navLabel><text>Appendix A: Windows</text></navLabel>
        <content src="text/appendix.xhtml"/></navPoint>
      <navPoint id="index"><navLabel><text>Index</text></navLabel>
        <content src="text/index.xhtml"/></navPoint>
    </navPoint>
  </navMap>
</ncx>""",
        )
        documents = {
            "OPS/text/intro.xhtml": (
                "<h1>Introduction</h1><p>Introductory material.</p>"
            ),
            "OPS/text/chapter-one.xhtml": (
                "<h1>Chapter 1</h1><p>Chapter one begins.</p>"
            ),
            "OPS/text/chapter-one-more.xhtml": (
                "<h2>1.2 Continued Vectors</h2><p>Chapter one continues.</p>"
            ),
            "OPS/text/chapter-two.xhtml": (
                "<h1>Chapter 2</h1><p>Chapter two begins.</p>"
            ),
            "OPS/text/appendix.xhtml": (
                "<h1>Appendix A</h1><p>Appendix material.</p>"
            ),
            "OPS/text/index.xhtml": "<h1>Index</h1><p>Index material.</p>",
        }
        for path, body in documents.items():
            archive.writestr(
                path,
                '<?xml version="1.0"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                f"{body}</body></html>",
            )
    return buffer.getvalue()


def make_flat_fragmented_chapter_epub() -> bytes:
    """构造平级 NCX，且大章锚点落在上一 spine 文档末尾的 EPUB。"""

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
    <dc:title>Flat Fragmented Book</dc:title><dc:creator>Example Author</dc:creator>
    <dc:language>en</dc:language><dc:identifier id="book-id">flat-fragmented</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="intro" href="text/intro.xhtml" media-type="application/xhtml+xml"/>
    <item id="chapter-one" href="text/chapter-one.xhtml"
      media-type="application/xhtml+xml"/>
    <item id="chapter-one-continuation" href="text/chapter-one-continuation.xhtml"
      media-type="application/xhtml+xml"/>
    <item id="chapter-one-end" href="text/chapter-one-end.xhtml"
      media-type="application/xhtml+xml"/>
    <item id="chapter-two" href="text/chapter-two.xhtml"
      media-type="application/xhtml+xml"/>
    <item id="notes" href="text/notes.xhtml" media-type="application/xhtml+xml"/>
    <item id="index" href="text/index.xhtml" media-type="application/xhtml+xml"/>
    <item id="marker" href="images/marker.png" media-type="image/png"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="intro"/>
    <itemref idref="chapter-one"/>
    <itemref idref="chapter-one-continuation"/>
    <itemref idref="chapter-one-end"/>
    <itemref idref="chapter-two"/>
    <itemref idref="notes"/>
    <itemref idref="index"/>
  </spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            """<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="intro"><navLabel><text>Introduction</text></navLabel>
      <content src="text/intro.xhtml#intro"/></navPoint>
    <navPoint id="chapter-one"><navLabel><text>1. First Chapter</text></navLabel>
      <content src="text/intro.xhtml#chapter-one-marker"/></navPoint>
    <navPoint id="topic"><navLabel><text>A Topic</text></navLabel>
      <content src="text/chapter-one.xhtml#topic"/></navPoint>
    <navPoint id="chapter-two"><navLabel><text>2. Second Chapter</text></navLabel>
      <content src="text/chapter-one-end.xhtml#chapter-two-marker"/></navPoint>
    <navPoint id="notes"><navLabel><text>Notes</text></navLabel>
      <content src="text/chapter-two.xhtml#notes-marker"/></navPoint>
    <navPoint id="index"><navLabel><text>Index</text></navLabel>
      <content src="text/notes.xhtml#index-marker"/></navPoint>
  </navMap>
</ncx>""",
        )
        documents = {
            "OPS/text/intro.xhtml": """
  <h1 id="intro">Introduction</h1><p>Introductory material.</p>
  <p><img id="chapter-one-marker" src="../images/marker.png" alt="chapter one"/></p>
""",
            "OPS/text/chapter-one.xhtml": """
  <h1>First Chapter</h1><p>Chapter one begins.</p>
  <h2 id="topic">A Topic</h2><p>Topic details.</p>
""",
            "OPS/text/chapter-one-continuation.xhtml": """
  <h2>Continued Reasoning</h2><p>Unlisted chapter-one continuation.</p>
""",
            "OPS/text/chapter-one-end.xhtml": """
  <p>Chapter one ends.</p>
  <p><img id="chapter-two-marker" src="../images/marker.png" alt="chapter two"/></p>
""",
            "OPS/text/chapter-two.xhtml": """
  <h1>Second Chapter</h1><p>Chapter two material.</p>
  <p><img id="notes-marker" src="../images/marker.png" alt="notes"/></p>
""",
            "OPS/text/notes.xhtml": """
  <h1>Notes</h1><p>Notes material.</p>
  <p><img id="index-marker" src="../images/marker.png" alt="index"/></p>
""",
            "OPS/text/index.xhtml": """
  <h1>Index</h1><p>Index material.</p>
""",
        }
        for path, body in documents.items():
            archive.writestr(
                path,
                '<?xml version="1.0"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                f"{body}</body></html>",
            )
        archive.writestr("OPS/images/marker.png", b"\x89PNG\r\n\x1a\n")
    return buffer.getvalue()


def make_mixed_content_epub() -> bytes:
    """构造包含 TeX4ht 混排文本和嵌套固定内容的 EPUB。"""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h2 id="start">Mixed Chapter</h2>
  Mixed text begins <em>with emphasis</em> and <a href="#target">a link</a>
  before a regular block.
  <p id="target">Ordinary paragraph.</p>
  <center><img src="../images/figure.png" alt="standalone"/></center>
  <ul>
    <li>Diagram item.
      <center><img src="../images/figure.png" alt="nested"/></center>
      After diagram.
    </li>
    <li>Code item.<pre>if (ready) {\n  run(); // keep comment\n}</pre>After code.</li>
  </ul>
  <table><tr><td>Example:<pre>printf(&quot;fixed&quot;);</pre>Done.</td></tr></table>
  <p class="caption">Figure caption.</p>
</body></html>""",
        )
    return output.getvalue()


def make_mathml_epub() -> bytes:
    """构造同时包含行间、行内和伪 MathML 的 EPUB。"""

    source = make_epub()
    output = io.BytesIO()
    inline_rank = (
        '<m:math alttext="r sub i of D">'
        "<m:mrow>"
        "<m:msub><m:mi>r</m:mi><m:mi>i</m:mi></m:msub>"
        "<m:mo>(</m:mo><m:mi>D</m:mi><m:mo>)</m:mo>"
        "</m:mrow>"
        "</m:math>"
    )
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            "OPS/text/chapter.xhtml",
            f"""<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:m="http://www.w3.org/1998/Math/MathML"
      xmlns:xlink="http://www.w3.org/1999/xlink"><body>
  <h2>MathML Chapter</h2>
  <div data-type="equation">
    <m:math alttext="Score of D" onclick="alert('unsafe')">
      <m:mrow>
        <m:mtext mathvariant="normal" style="color:red">Score(D)</m:mtext>
        <m:mo form="infix" xlink:href="https://unsafe.example">=</m:mo>
        <m:msubsup><m:mo>∑</m:mo><m:mrow><m:mi>i</m:mi><m:mo>=</m:mo><m:mn>1</m:mn></m:mrow><m:mi>n</m:mi></m:msubsup>
        <m:mfrac><m:mn>1</m:mn><m:mrow><m:mi>k</m:mi><m:mo>+</m:mo><m:msub><m:mi>r</m:mi><m:mi>i</m:mi></m:msub><m:mrow><m:mo>(</m:mo><m:mi>D</m:mi><m:mo>)</m:mo></m:mrow></m:mrow></m:mfrac>
        <m:mspace width="0.5em" onmouseover="alert('unsafe')"/>
      </m:mrow>
    </m:math>
  </div>
  <p>The rank {inline_rank} remains stable.</p>
  <p>Set temperature with <m:math alttext="x over T"><m:mfrac>
    <m:mi>x</m:mi><m:mi>T</m:mi>
  </m:mfrac></m:math>.</p>
  <p>Fake <math><mi>not MathML</mi></math> stays text.</p>
  <blockquote>Quote <m:math><m:msup><m:mi>q</m:mi><m:mn>2</m:mn></m:msup></m:math>.</blockquote>
  <ul><li>Item <m:math><m:msub><m:mi>x</m:mi><m:mi>i</m:mi></m:msub></m:math>.</li></ul>
  <dl><dt>Term <m:math><m:msup><m:mi>t</m:mi><m:mn>2</m:mn></m:msup></m:math></dt>
      <dd>Description <m:math><m:msub><m:mi>d</m:mi><m:mi>i</m:mi></m:msub></m:math>.</dd></dl>
  <table id="math-table">
    <caption>Exposure <m:math alttext="alpha"><m:mi>α</m:mi></m:math>,
      <m:math alttext="beta"><m:mi>β</m:mi></m:math>, and
      <m:math alttext="zeta"><m:mi>ζ</m:mi></m:math>.</caption>
    <tr><th>Group</th><th>Score</th></tr>
    <tr><td>Human <m:math alttext="alpha"><m:mi>α</m:mi></m:math></td><td>76.5</td></tr>
    <tr><td>Human <m:math alttext="beta"><m:mi>β</m:mi></m:math></td><td>84.4</td></tr>
    <tr><td>Human <m:math alttext="zeta"><m:mi>ζ</m:mi></m:math></td><td>100.0</td></tr>
  </table>
  <p>Mixed <m:math><m:msup><m:mi>z</m:mi><m:mn>2</m:mn></m:msup></m:math> before
     <img src="../images/figure.png" alt="separator"/> after.</p>
  <p>Unsupported inline <m:math alttext="sum from i to n">
    <m:munderover><m:mo>∑</m:mo><m:mi>i</m:mi><m:mi>n</m:mi></m:munderover>
  </m:math> remains readable.</p>
  <div><m:math display="block" alttext="two by two matrix">
    <m:mtable><m:mtr><m:mtd><m:mn>1</m:mn></m:mtd></m:mtr></m:mtable>
  </m:math></div>
  <p>Paragraph before <m:math display="block" alttext="paragraph display">
    <m:mi>p</m:mi></m:math> after.</p>
  <h3>Heading before <m:math display="block" alttext="heading display">
    <m:mi>h</m:mi></m:math> after</h3>
  <ul><li>List before <m:math display="block" alttext="list display">
    <m:mi>l</m:mi></m:math> after.</li></ul>
</body></html>""",
        )
    return output.getvalue()


def make_html_script_epub() -> bytes:
    """构造包含普通 HTML 上下标和一个真正脚注引用的 EPUB。"""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h2>HTML Script Chapter</h2>
  <p>Powers 2<sup>32</sup>, x<sub>i</sub>, and 2<sup><em>n</em>+1</sup> remain.</p>
  <table><tr><td>Limit 2<sup>16</sup>.</td></tr></table>
  <p>Statement<sup><a id="rfn-script" href="#fn-script">1</a></sup>.</p>
  <p class="foot" id="fn-script"><sup><a id="fn-script" href="#rfn-script">1</a></sup>
    Script footnote.</p>
</body></html>""",
        )
    return output.getvalue()


def make_mixed_mathml_media_epub() -> bytes:
    """构造会触发旧解析器分块契约的 MathML、图片和代码混排 EPUB。"""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:m="http://www.w3.org/1998/Math/MathML"><body>
  <h2>Mixed MathML</h2>
  <p>Image before <m:math><m:msup><m:mi>z</m:mi><m:mn>2</m:mn></m:msup></m:math>
     beside <img src="../images/figure.png" alt="separator"/> after image.</p>
  <p>Code before <m:math><m:msub><m:mi>x</m:mi><m:mi>i</m:mi></m:msub></m:math>
     beside <pre>keep()</pre> after code.</p>
</body></html>""",
        )
    return output.getvalue()


def make_inline_image_epub() -> bytes:
    """构造包含行内提示图标和独立插图的 EPUB。"""

    source = make_epub()
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(source)) as archive,
        zipfile.ZipFile(output, "w") as rebuilt,
    ):
        for info in archive.infolist():
            if info.filename != "OPS/text/chapter.xhtml":
                rebuilt.writestr(info, archive.read(info.filename))
        rebuilt.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <h2>Inline Images</h2>
  <blockquote><p><span><img src="../images/figure.png" alt="example icon"/></span>
    <span>Example 1.1</span></p></blockquote>
  <table><tbody><tr>
    <td><img src="../images/figure.png" alt="note icon"/></td>
    <td></td>
    <td><p>Callout explanation.</p></td>
  </tr></tbody></table>
  <p><img src="../images/figure.png" alt="standalone figure"/></p>
  <p>Paragraph after the standalone figure.</p>
  <p>Before a block image.
    <center><img src="../images/figure.png" alt="nested standalone"/></center>
    After the block image.
  </p>
  <table><tbody>
    <tr><td><img src="../images/figure.png" alt="multirow figure"/></td>
      <td>First data row.</td></tr>
    <tr><td>Second data row.</td><td>Value.</td></tr>
  </tbody></table>
</body></html>""",
        )
    return output.getvalue()


def make_css_monospace_code_epub() -> bytes:
    """构造以 CSS 等宽字体表达代码、但没有使用 code/pre 标签的 EPUB。"""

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
    <dc:title>CSS Code Book</dc:title><dc:creator>Example Author</dc:creator>
    <dc:language>en</dc:language><dc:identifier id="book-id">css-code</dc:identifier>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="style" href="styles/book.css" media-type="text/css"/>
    <item id="chapter" href="text/chapter.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="chapter"/></spine>
</package>""",
        )
        archive.writestr(
            "OPS/toc.ncx",
            """<?xml version="1.0"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="n1"><navLabel><text>Chapter 4 Rendering</text></navLabel>
    <content src="text/chapter.xhtml"/>
  </navPoint></navMap>
</ncx>""",
        )
        archive.writestr(
            "OPS/styles/book.css",
            """
/* DirectX-style generated class names. */
.calibre13 { color: #222; font-family: "Courier New", Courier, monospace; }
.consolas { font-family: Consolas; }
.prose { font-family: Georgia, serif; }
""",
        )
        archive.writestr(
            "OPS/text/chapter.xhtml",
            """<?xml version="1.0"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body>
  <p>Chapter 4 Rendering</p>
  <p>4.1 PRELIMINARIES</p>
  <blockquote><p><span class="calibre13">UINT Count;</span>
    <span class="calibre13">// keep comment</span></p></blockquote>
  <p class="consolas">DrawIndexedInstanced();</p>
  <p>
    <span class="calibre13">XMMATRIX XM_CALLCONV XMMatrixLookAtLH(</span>// Outputs view matrix V
  </p>
  <p><span class="calibre13">FXMVECTOR EyePosition,</span>// Input camera position Q</p>
  <p><span class="calibre13">FXMVECTOR FocusPosition,</span>// Input target point T</p>
  <p><span class="calibre13">FXMVECTOR UpDirection);</span>// Input world up direction j</p>
  <div class="consolas"><p>InheritedCode();</p></div>
  <p style="font-family: Monaco, monospace">InlineStyleCode();</p>
  <p>// Keep this standalone English code comment unchanged.</p>
  <p>/* Keep this standalone block comment unchanged. */</p>
  <p>/* This marker */ is discussed as ordinary prose.</p>
  <ol>
    <li>Returns a raw pointer. For example:
      <p class="calibre_16"><span class="calibre13">
        // SetGraphicsRootSignature expects ID3D12RootSignature* argument.
      </span></p>
      <p class="calibre_16"><span class="calibre13">
        mCommandList-&gt;SetGraphicsRootSignature(mRootSignature.Get());
      </span></p>
    </li>
    <li>Call the base initializer first:
      <blockquote><p><span class="calibre13">
        /* Rest of initialization code goes here */
      </span></p></blockquote>
      so later prose remains translatable.
    </li>
  </ol>
  <p>Use <span class="calibre13">DrawIndexedInstanced()</span>
    carefully<sup><a id="rfn-code" href="#fn-code">1</a></sup>.</p>
  <p class="foot" id="fn-code"><sup><a id="fn-code" href="#rfn-code">1</a></sup>
    The call still requires a command list.</p>
  <p class="prose">Use <span class="calibre13">Draw()</span> in this paragraph.</p>
  <p class="prose">Use <em>ordinary emphasis</em> in this paragraph.</p>
</body></html>""",
        )
    return buffer.getvalue()
