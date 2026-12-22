import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { InlineContent } from "@/components/InlineContent";
import { ReaderBlocks } from "@/components/ReaderBlock";
import {
  displayGroupDescriptor,
  splitTextByAnnotations,
  tokenizeInlineText,
} from "@/lib/inline";
import type { Annotation, SourceBlock } from "@/lib/types";

describe("inline token & data-driven annotation rendering", () => {
  it("renders sanitized inline MathML alongside footnotes without guessing substrings", () => {
    const onGoFootnote = vi.fn();
    const { container } = render(
      <p>
        <InlineContent
          text="价格 [[math:m1]] 满足条件[[fnref:f1]]，其中 index 保持原样。"
          metadata={{
            inline_math_spans: [
              {
                token: "[[math:m1]]",
                alttext: "p_t",
                fallback_text: "x",
                markup: "<math><msub><mi>p</mi><mi>t</mi></msub></math>",
                sanitizer_version: 1,
              },
            ],
            inline_refs: [{ token: "[[fnref:f1]]", label: "1", note_block_id: "note-1" }],
          }}
          onGoFootnote={onGoFootnote}
        />
      </p>,
    );

    expect(container.querySelectorAll("math")).toHaveLength(1);
    expect(container.textContent).not.toContain("[[math:m1]]");
    expect(container.textContent).toContain("index 保持原样");
    const fnBtn = screen.getByRole("button", { name: "1" });
    fnBtn.click();
    expect(onGoFootnote).toHaveBeenCalledWith("note-1");
  });

  it("splits text into non-overlapping data-driven annotation marks", () => {
    const slices = splitTextByAnnotations("市场微观结构理论研究价格形成。", 0, [
      { annotationId: "a1", hasNote: true, start: 2, end: 6 },
    ]);
    expect(slices).toEqual([
      { text: "市场", rawStart: 0, annotationId: undefined, hasNote: undefined },
      { text: "微观结构", rawStart: 2, annotationId: "a1", hasNote: true },
      { text: "理论研究价格形成。", rawStart: 6, annotationId: undefined, hasNote: undefined },
    ]);
  });

  it("renders table cell MathML tokens and translated table captions cleanly", () => {
    const captionBlock: SourceBlock = {
      id: "cap-1",
      section_id: "sec-1",
      ordinal: 0,
      kind: "caption",
      source_text: "Original caption",
      translated_text: "中文表题",
      translatable: true,
      asset_id: null,
      asset_url: null,
      translation_revision_id: 1,
      revision: 1,
      risk: null,
      locator: {},
      metadata: { table_caption_for: "tbl-1" },
    };
    const tableBlock: SourceBlock = {
      id: "tbl-1",
      section_id: "sec-1",
      ordinal: 1,
      kind: "table",
      source_text: "index\tvalue [[math:m1]]",
      translated_text: "index\t取值 [[math:m1]]",
      translatable: true,
      asset_id: null,
      asset_url: null,
      translation_revision_id: 2,
      revision: 1,
      risk: null,
      locator: {},
      metadata: {
        caption_block_id: "cap-1",
        table_caption: "Original caption",
        table_math_spans: [
          {
            token: "[[math:m1]]",
            scope: "cell",
            row_index: 0,
            cell_index: 1,
            alttext: "x",
            markup: "<math><mi>x</mi></math>",
            sanitizer_version: 1,
          },
        ],
      },
    };

    const { container } = render(
      <ReaderBlocks
        blocks={[captionBlock, tableBlock]}
        allBlocks={[captionBlock, tableBlock]}
        annotations={[]}
        selectedBlockId={null}
        flashedBlockId={null}
        activeAnnotationId={null}
        onSelectBlock={vi.fn()}
        onClickAnnotation={vi.fn()}
        onGoFootnote={vi.fn()}
      />,
    );

    expect(container.querySelector("caption")?.textContent).toBe("中文表题");
    expect(container.querySelector("caption")?.getAttribute("lang")).toBe("zh-CN");
    const cells = container.querySelectorAll("td");
    expect(cells).toHaveLength(2);
    expect(cells[0].querySelector("math")).toBeNull();
    expect(cells[1].querySelector("math")).not.toBeNull();
  });

  it("recognizes both canonical display_group and legacy layout_group for display MathML", () => {
    const legacyMath: SourceBlock = {
      id: "m-legacy",
      section_id: "sec-1",
      ordinal: 0,
      kind: "paragraph",
      source_text: "W_T = F_T",
      translated_text: null,
      translatable: false,
      asset_id: null,
      asset_url: null,
      translation_revision_id: null,
      revision: null,
      risk: null,
      locator: {},
      metadata: {
        verbatim: true,
        verbatim_kind: "mathml",
        layout_group: { kind: "mathml", id: "math-1", role: "leader" },
        mathml: {
          display: "block",
          alttext: "W_T = F_T",
          markup: '<math display="block"><mi>W</mi></math>',
          sanitizer_version: 1,
        },
      },
    };
    expect(displayGroupDescriptor(legacyMath)).toEqual({
      id: "math-1",
      kind: "mathml",
      index: 0,
      size: 1,
    });

    const annotations: Annotation[] = [];
    const { container } = render(
      <ReaderBlocks
        blocks={[legacyMath]}
        allBlocks={[legacyMath]}
        annotations={annotations}
        selectedBlockId={null}
        flashedBlockId={null}
        activeAnnotationId={null}
        onSelectBlock={vi.fn()}
        onClickAnnotation={vi.fn()}
        onGoFootnote={vi.fn()}
      />,
    );
    expect(container.querySelector("figure.mathml-display math")).not.toBeNull();
    expect(tokenizeInlineText("plain", undefined)).toHaveLength(1);
  });

  it("renders inline English companion paragraph when bilingualInline is enabled", () => {
    const para: SourceBlock = {
      id: "p-bi",
      section_id: "sec-1",
      ordinal: 0,
      kind: "paragraph",
      source_text: "Price equals p_t.",
      translated_text: "价格等于 [[math:m1]]。",
      translatable: true,
      asset_id: null,
      asset_url: null,
      translation_revision_id: 10,
      revision: 1,
      risk: null,
      locator: {},
      metadata: {
        inline_source_text: "Price equals [[math:m1]].",
        inline_math_spans: [
          {
            token: "[[math:m1]]",
            alttext: "p_t",
            markup: "<math><msub><mi>p</mi><mi>t</mi></msub></math>",
            sanitizer_version: 1,
          },
        ],
      },
    };
    const { container } = render(
      <ReaderBlocks
        blocks={[para]}
        allBlocks={[para]}
        annotations={[]}
        bilingualInline
        selectedBlockId={null}
        flashedBlockId={null}
        activeAnnotationId={null}
        onSelectBlock={vi.fn()}
        onClickAnnotation={vi.fn()}
        onGoFootnote={vi.fn()}
      />,
    );
    const companion = container.querySelector("p.inline-source-companion");
    expect(companion).not.toBeNull();
    expect(companion?.getAttribute("lang")).toBe("en");
    expect(companion?.querySelector("math")).not.toBeNull();
  });
});
