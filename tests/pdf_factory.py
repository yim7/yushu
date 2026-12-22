from __future__ import annotations

import io

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

_PAGE_WIDTH = 612
_PAGE_HEIGHT = 792


def make_pdf(
    *,
    title: str = "Example PDF Book",
    author: str = "Example Author",
    encrypted: bool = False,
    blank: bool = False,
    extra_blank_pages: int = 0,
    caption_label: str = "Figure 1.1. A complete diagram.",
    display_equation: bool = False,
    display_equation_without_equals: bool = False,
    numbered_display_equation: bool = False,
    stacked_unnumbered_display_equation: bool = False,
    separated_unnumbered_display_equations: bool = False,
    misaligned_unnumbered_display_equations: bool = False,
    intervening_text_between_equations: bool = False,
    standalone_bullet: bool = False,
    standalone_code_bullet: bool = False,
    multiline_chapter_heading: bool = False,
    uncaptioned_graphic: bool = False,
    inferred_code_space: bool = False,
    two_column_page: bool = False,
    staggered_two_column_page: bool = False,
    shell_command: bool = False,
    pdf_footnote: bool = False,
    running_matter_variant: bool = False,
) -> bytes:
    """构造带文字层、书签、代码和矢量图的最小 PDF 测试书。"""

    writer = PdfWriter()
    fonts = _add_fonts(writer)

    if blank:
        writer.add_blank_page(width=_PAGE_WIDTH, height=_PAGE_HEIGHT)
    else:
        first_page = _add_page(writer, fonts, _first_page_commands(title))
        _add_page(
            writer,
            fonts,
            _second_page_commands(
                title,
                caption_label,
                inferred_code_space=inferred_code_space,
            ),
        )
        third_page = _add_page(
            writer,
            fonts,
            _third_page_commands(
                title,
                display_equation=display_equation,
                display_equation_without_equals=display_equation_without_equals,
                numbered_display_equation=numbered_display_equation,
                stacked_unnumbered_display_equation=stacked_unnumbered_display_equation,
                separated_unnumbered_display_equations=separated_unnumbered_display_equations,
                misaligned_unnumbered_display_equations=misaligned_unnumbered_display_equations,
                intervening_text_between_equations=intervening_text_between_equations,
                standalone_bullet=standalone_bullet,
                standalone_code_bullet=standalone_code_bullet,
                multiline_chapter_heading=multiline_chapter_heading,
                uncaptioned_graphic=uncaptioned_graphic,
                two_column_page=two_column_page,
                staggered_two_column_page=staggered_two_column_page,
                shell_command=shell_command,
                pdf_footnote=pdf_footnote,
                running_matter_variant=running_matter_variant,
            ),
        )
        writer.add_outline_item("1 Foundations", first_page)
        writer.add_outline_item("2 Rendering", third_page)
        for _ in range(extra_blank_pages):
            writer.add_blank_page(width=_PAGE_WIDTH, height=_PAGE_HEIGHT)

    writer.add_metadata({"/Title": title, "/Author": author, "/Language": "en"})
    if encrypted:
        writer.encrypt("secret")

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def make_pdf_with_compound_figure() -> bytes:
    """构造一个由多组矢量图元和页面文字共同组成的单幅图。"""

    title = "Compound Figure PDF"
    writer = PdfWriter()
    fonts = _add_fonts(writer)
    first_page = _add_page(writer, fonts, _first_page_commands(title))
    _add_page(
        writer,
        fonts,
        _second_page_commands(
            title,
            "Figure 1.1. A complete diagram.",
            inferred_code_space=False,
        ),
    )
    third_page = _add_page(
        writer,
        fonts,
        [
            *_header_and_footer(title, 3),
            _text("F2", 18, 72, 730, "2 Compound Figures"),
            _text("F1", 8, 220, 708, "Obtain marker after allocating blocks A and B."),
            "180 654 252 50 re S",
            "300 654 m 300 704 l S",
            _text("F1", 8, 230, 674, "A"),
            _text("F1", 8, 350, 674, "B"),
            _text("F1", 8, 232, 638, "Allocate additional blocks C, D and E."),
            _text("F1", 8, 400, 638, "Time"),
            "180 586 252 50 re S",
            "260 586 m 260 636 l S",
            "340 586 m 340 636 l S",
            _text("F1", 8, 218, 606, "C"),
            _text("F1", 8, 298, 606, "D"),
            _text("F1", 8, 378, 606, "E"),
            _text("F1", 8, 268, 568, "Free back to marker."),
            "180 516 252 50 re S",
            "300 516 m 300 566 l S",
            _text("F1", 8, 230, 536, "A"),
            _text("F1", 8, 350, 536, "B"),
            _text("F1", 9, 180, 475, "Figure 2.1. One compound vector figure."),
            _text(
                "F1",
                11,
                72,
                430,
                "The paragraph below the complete figure remains translatable.",
            ),
        ],
    )
    writer.add_outline_item("1 Foundations", first_page)
    writer.add_outline_item("2 Compound Figures", third_page)
    writer.add_metadata({"/Title": title, "/Author": "Example Author", "/Language": "en"})

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def make_pdf_with_separate_aligned_figures() -> bytes:
    """构造由正文隔开的两个对齐图形，避免把版面相似误判为一幅图。"""

    title = "Separate Figures PDF"
    writer = PdfWriter()
    fonts = _add_fonts(writer)
    first_page = _add_page(writer, fonts, _first_page_commands(title))
    _add_page(
        writer,
        fonts,
        _second_page_commands(
            title,
            "Figure 1.1. A complete diagram.",
            inferred_code_space=False,
        ),
    )
    third_page = _add_page(
        writer,
        fonts,
        [
            *_header_and_footer(title, 3),
            _text("F2", 18, 72, 730, "2 Separate Figures"),
            "180 654 252 50 re S",
            _text("F1", 8, 230, 674, "First graphic label"),
            _text(
                "F1",
                9,
                180,
                635,
                "This prose separates the figures.",
            ),
            "180 570 252 50 re S",
            _text("F1", 8, 230, 590, "Second graphic label"),
            _text("F1", 9, 180, 530, "Figure 2.1. Only the lower graphic."),
        ],
    )
    writer.add_outline_item("1 Foundations", first_page)
    writer.add_outline_item("2 Separate Figures", third_page)
    writer.add_metadata({"/Title": title, "/Author": "Example Author", "/Language": "en"})

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def make_pdf_with_two_captioned_figures() -> bytes:
    """构造各有图注的两个对齐图形，确保图注是复合图的硬边界。"""

    title = "Two Captioned Figures PDF"
    writer = PdfWriter()
    fonts = _add_fonts(writer)
    first_page = _add_page(writer, fonts, _first_page_commands(title))
    _add_page(
        writer,
        fonts,
        _second_page_commands(
            title,
            "Figure 1.1. A complete diagram.",
            inferred_code_space=False,
        ),
    )
    third_page = _add_page(
        writer,
        fonts,
        [
            *_header_and_footer(title, 3),
            _text("F2", 18, 72, 730, "2 Two Figures"),
            "180 654 252 50 re S",
            _text("F1", 8, 230, 674, "First graphic label"),
            _text("F1", 9, 180, 635, "Figure 2.1. The upper graphic."),
            "180 550 252 50 re S",
            _text("F1", 8, 230, 570, "Second graphic label"),
            _text("F1", 9, 180, 520, "Figure 2.2. The lower graphic."),
        ],
    )
    writer.add_outline_item("1 Foundations", first_page)
    writer.add_outline_item("2 Two Figures", third_page)
    writer.add_metadata({"/Title": title, "/Author": "Example Author", "/Language": "en"})

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def make_pdf_with_inline_code_and_hanging_heading() -> bytes:
    """复现小字号代码同基线、编号标题悬挂续行，并包含不可合并的反例。"""
    writer = PdfWriter()
    fonts = _add_fonts(writer)
    fonts["bold"] = writer._add_object(_type1_font("Helvetica-Oblique"))
    page = _add_page(writer, fonts, [
        _text("F2", 18, 72, 720, "1 Source boundaries"),
        _text("F1", 10, 102, 690, "Ordinary prose establishes the body font size for this page."),
        _text("F1", 10, 102, 677,
              "We preserve the relation between identifiers and their sentence."),
        _text("F1", 10, 102, 660, "The compiler provides"),
        _text("F3", 8, 102, 647, "equals"),
        _text("F1", 10, 130.8, 647, ", and "),
        _text("F3", 8, 155.82, 647, "hashCode"),
        _text("F1", 10, 194.22, 647, " automatically."),
        _text("F3", 8, 102, 610, "invoke();"),
        _text("F1", 10, 350, 610, "Separate annotation."),
        _text("F3", 8, 102, 598, "return result;"),
        _text("F2", 10.5, 66, 560, "1.1 Heading with action, scene,"),
        _text("F2", 10.5, 102, 547.5, "and table of contents"),
        _text("F1", 10, 102, 529, "This is the first body paragraph after the complete heading."),
        _text("F1", 10, 102, 516, "It must not absorb the title or become part of that title."),
        _text("F2", 10.5, 66, 480, "1.2 Independent heading"),
        _text("F2", 10.5, 66, 467.5, "1.3 Another independent heading"),
        _text("F1", 10, 102, 449, "Adjacent numbered headings represent different topics."),
        _text("F1", 10, 102, 436, "This final paragraph remains ordinary translatable prose."),
        _text("F1", 10, 102, 412, "Repeated ink is still one letter, not two."),
        _text("F1", 10, 102, 412, "Repeated ink is still one letter, not two."),
    ])
    parent = writer.add_outline_item("1 Source boundaries", page)
    writer.add_outline_item("1.1 Heading with action, scene, and table of contents", page,
                            parent=parent)
    writer.add_metadata({"/Title": "Source Boundary Fixture", "/Language": "en"})
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _add_fonts(writer: PdfWriter) -> dict[str, object]:
    return {
        "regular": writer._add_object(_type1_font("Helvetica")),
        "bold": writer._add_object(_type1_font("Helvetica-Bold")),
        "mono": writer._add_object(_type1_font("Courier")),
    }


def _type1_font(name: str) -> DictionaryObject:
    return DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject(f"/{name}"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )


def _add_page(writer: PdfWriter, fonts: dict[str, object], commands: list[str]) -> int:
    page = writer.add_blank_page(width=_PAGE_WIDTH, height=_PAGE_HEIGHT)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): fonts["regular"],
                    NameObject("/F2"): fonts["bold"],
                    NameObject("/F3"): fonts["mono"],
                }
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    return len(writer.pages) - 1


def _text(font: str, size: float, x: float, y: float, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /{font} {size} Tf 1 0 0 1 {x} {y} Tm ({escaped}) Tj ET"


def _header_and_footer(title: str, page_number: int | str) -> list[str]:
    return [
        _text("F1", 8, 72, 760, title),
        "72 752 m 540 752 l S",
        _text("F1", 8, 302, 28, str(page_number)),
    ]


def _first_page_commands(title: str) -> list[str]:
    return [
        *_header_and_footer(title, 1),
        _text("F2", 18, 72, 700, "1 Foundations"),
        _text("F1", 28, 72, 647, "W"),
        _text(
            "F1",
            11,
            101,
            660,
            "hen a reliable parser reads a regular single-column page, it",
        ),
        _text("F1", 11, 72, 645, "reconstructs semantic blocks and repairs archi-"),
        _text("F1", 11, 72, 630, "tecture when a word splits across a visual line."),
        _text("F1", 11, 88, 110, "This indented paragraph deliberately continues"),
        _text("F1", 11, 72, 95, "across the page boundary without ending"),
    ]


def _second_page_commands(
    title: str,
    caption_label: str,
    *,
    inferred_code_space: bool,
) -> list[str]:
    commands = [
        *_header_and_footer(title, 2),
        _text("F1", 11, 72, 720, "the sentence before the next heading."),
        _text("F2", 14, 72, 680, "1.1 Structured Content"),
        _text("F1", 11, 72, 650, "The parser keeps prose separate from other blocks."),
        _text("F1", 11, 80, 620, "- First list item"),
        _text("F1", 11, 80, 602, "- Second list item"),
    ]
    if inferred_code_space:
        commands.extend(
            [
                _text("F3", 10, 96, 550, "void"),
                _text("F3", 10, 124, 550, "drawShapes()"),
                _text("F3", 10, 114, 536, "return;"),
                _text("F3", 10, 96, 522, "}"),
            ]
        )
    else:
        commands.extend(
            [
                _text("F3", 10, 96, 550, "int main() {"),
                _text("F3", 10, 96, 536, "    return 0;"),
                _text("F3", 10, 96, 522, "}"),
            ]
        )
    commands.extend(
        [
            "180 330 252 120 re S",
            "180 330 m 432 450 l S",
            "180 450 m 432 330 l S",
            _text("F1", 9, 180, 310, caption_label),
        ]
    )
    return commands


def _third_page_commands(
    title: str,
    *,
    display_equation: bool,
    display_equation_without_equals: bool,
    numbered_display_equation: bool,
    stacked_unnumbered_display_equation: bool,
    separated_unnumbered_display_equations: bool,
    misaligned_unnumbered_display_equations: bool,
    intervening_text_between_equations: bool,
    standalone_bullet: bool,
    standalone_code_bullet: bool,
    multiline_chapter_heading: bool,
    uncaptioned_graphic: bool,
    two_column_page: bool,
    staggered_two_column_page: bool,
    shell_command: bool,
    pdf_footnote: bool,
    running_matter_variant: bool,
) -> list[str]:
    commands = [
        *_header_and_footer(
            "Unique Running Header" if running_matter_variant else title,
            "xvi" if running_matter_variant else 3,
        )
    ]
    if multiline_chapter_heading:
        commands.extend(
            [
                _text("F2", 18, 530, 700, "2"),
                _text("F2", 18, 365, 678, "Rendering Systems"),
                _text("F2", 18, 452, 656, "for Games"),
                _text("F1", 11, 72, 620, "A second chapter starts after its full title."),
                _text("F2", 18, 72, 560, "2.1 Separate Topic"),
                _text("F1", 11, 72, 525, "A distant heading must remain a separate block."),
            ]
        )
    else:
        commands.extend(
            [
                _text("F2", 18, 72, 700, "2 Rendering"),
                _text(
                    "F1",
                    11,
                    72,
                    660,
                    "A second chapter starts at its outline destination.",
                ),
            ]
        )
    if display_equation:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The matrix below is defined by a centered display equation for this example.",
                ),
                _text("F1", 11, 210, 590, "M ="),
                _text("F1", 11, 258, 602, "[ a11"),
                _text("F1", 11, 318, 602, "a12 ]"),
                _text("F1", 11, 258, 582, "[ a21"),
                _text("F1", 11, 318, 582, "a22 ]"),
                _text(
                    "F1",
                    11,
                    72,
                    545,
                    "The ordinary statement x = y remains part of this prose.",
                ),
            ]
        )
    if display_equation_without_equals:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The centered expression below is a display equation.",
                ),
                _text("F1", 11, 185, 590, "f(x) + g(x)"),
                _text(
                    "F1",
                    11,
                    72,
                    545,
                    "The following prose must remain translatable.",
                ),
            ]
        )
    if numbered_display_equation:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The numbered expression below is a display equation.",
                ),
                _text("F1", 8, 210, 603, "N - 1"),
                _text("F1", 11, 155, 590, "T ="),
                _text("F1", 11, 245, 590, "Ti"),
                _text("F1", 8, 215, 579, "i=0"),
                _text("F1", 10, 500, 590, "(1)"),
                _text("F1", 11, 72, 545, "The prose after the equation remains separate."),
            ]
        )
    if stacked_unnumbered_display_equation:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The two-line hash equation below must remain one display region.",
                ),
                _text("F1", 11, 191, 590, "h = H(k),"),
                _text("F1", 11, 193, 572.5, "i = h mod N,"),
                _text("F1", 11, 72, 535, "The prose after both rows remains separate."),
            ]
        )
    if separated_unnumbered_display_equations:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The equations below are intentionally separate display regions.",
                ),
                _text("F1", 11, 191, 590, "h = H(k),"),
                _text("F1", 11, 193, 562.5, "j = G(k),"),
                _text("F1", 11, 72, 520, "The prose after both equations remains separate."),
            ]
        )
    if misaligned_unnumbered_display_equations:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "The nearby equations below belong to separate horizontal regions.",
                ),
                _text("F1", 11, 210, 590, "h = H(k),"),
                _text("F1", 11, 270, 572.5, "j = G(k),"),
                _text("F1", 11, 72, 530, "The prose after both equations remains separate."),
            ]
        )
    if intervening_text_between_equations:
        commands.extend(
            [
                _text(
                    "F1",
                    11,
                    72,
                    625,
                    "Intervening text must keep the nearby equations separate.",
                ),
                _text("F1", 11, 191, 590, "h = H(k),"),
                _text(
                    "F1",
                    6,
                    72,
                    581.5,
                    "This intervening prose line must prevent equation merging.",
                ),
                _text("F1", 11, 193, 572.5, "j = G(k),"),
                _text("F1", 11, 72, 530, "The prose after both equations remains separate."),
            ]
        )
    if standalone_bullet:
        commands.extend(
            [
                _text("F1", 11, 72, 505, "\x95"),
                _text("F1", 11, 96, 505, "A bullet whose marker is a separate run"),
                _text("F1", 11, 80, 475, "A following indented paragraph stays separate."),
            ]
        )
    if standalone_code_bullet:
        commands.extend(
            [
                _text("F1", 11, 72, 445, "\x95"),
                _text("F3", 11, 96, 445, "float."),
                _text(
                    "F1",
                    11,
                    142,
                    445,
                    "On modern compilers this is an IEEE-754 value.",
                ),
            ]
        )
    if uncaptioned_graphic:
        commands.extend(
            [
                "180 300 252 120 re S",
                "180 300 m 432 420 l S",
                "180 420 m 432 300 l S",
                "72 270 m 170 270 l S",
            ]
        )
    if two_column_page or staggered_two_column_page:
        right_offset = 10 if staggered_two_column_page else 2
        for index in range(8):
            y = 620 - index * 17
            commands.extend(
                [
                    _text("F1", 11, 72, y, f"Left entry {index + 1:02d}, {101 + index}"),
                    _text(
                        "F1",
                        11,
                        340,
                        y + right_offset,
                        f"Right entry {index + 1:02d}, {201 + index}",
                    ),
                ]
            )
    if shell_command:
        commands.append(_text("F3", 9, 96, 470, "> cl /c foo.cpp /Fo foo.obj /Wall /Od /Zi"))
    if pdf_footnote:
        commands.extend(
            [
                _text("F1", 11, 72, 470, "A body sentence cites a note"),
                _text("F1", 7, 215, 476, "1"),
                _text("F1", 11, 223, 470, "before continuing."),
                "72 125 m 240 125 l S",
                _text(
                    "F1",
                    8,
                    72,
                    105,
                    "1 This PDF footnote has no recoverable link relationship.",
                ),
            ]
        )
    return commands


def make_pdf_with_caption_reference_prose(label: str) -> bytes:
    """正文提及小数编号，不能抢占后置图注及其图形。"""
    writer = PdfWriter()
    fonts = _add_fonts(writer)
    page = _add_page(writer, fonts, [
        _text('F2', 18, 72, 720, '1 Figure references'),
        _text('F1', 11, 72, 680, f'{label} 1.1 shows the first stage of the process.'),
        _text('F1', 11, 72, 666, 'This complete sentence belongs to the body, not the caption.'),
        '180 450 252 120 re S',
        '180 450 m 432 570 l S',
        _text('F1', 9, 180, 430, f'{label} 1.1. A complete diagram.'),
        _text('F1', 11, 72, 380, 'The following paragraph remains separately translatable.'),
    ])
    writer.add_outline_item('1 Figure references', page)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
