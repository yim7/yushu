import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ReaderBlocks } from "@/components/ReaderBlock";
import { ChapterList } from "@/components/reader/ChapterList";
import { FootnotePreviewCard } from "@/components/reader/FootnotePreviewCard";
import { applyPrefsToDocument, DEFAULT_PREFS, normalizePrefs, resolveTheme } from "@/lib/prefs";
import {
  estimateReadingMinutes,
  extractChapterHeadings,
  remainingLabel,
} from "@/lib/reading";
import type { SectionSummary, SourceBlock } from "@/lib/types";

function makeBlock(partial: Partial<SourceBlock> & Pick<SourceBlock, "id" | "kind">): SourceBlock {
  return {
    section_id: "sec-1",
    ordinal: 0,
    source_text: "Source text",
    translated_text: "中文译文",
    translatable: true,
    asset_id: null,
    asset_url: null,
    translation_revision_id: 1,
    revision: 1,
    risk: null,
    locator: {},
    metadata: {},
    ...partial,
  };
}

describe("reader preferences, outline extraction, and interactive block UX", () => {
  it("normalizes stored preferences and resolves auto theme against system dark mode", () => {
    const prefs = normalizePrefs({
      theme: "auto",
      fontSize: 99,
      fontFamily: "sans",
      density: "airy",
    });
    expect(prefs.theme).toBe("auto");
    expect(prefs.fontSize).toBe(26);
    expect(prefs.fontFamily).toBe("sans");
    expect(resolveTheme("auto", true)).toBe("night");
    expect(resolveTheme("auto", false)).toBe("paper");

    applyPrefsToDocument({ ...DEFAULT_PREFS, theme: "auto", fontFamily: "sans" }, true);
    expect(document.documentElement.getAttribute("data-theme")).toBe("night");
    expect(document.documentElement.style.getPropertyValue("--reader-font")).toBe("var(--sans)");
    expect(document.documentElement.style.getPropertyValue("--reader-measure-chars")).toBe("36");
  });

  it("extracts clean chapter subheadings with normalized levels and estimates reading time", () => {
    const blocks: SourceBlock[] = [
      makeBlock({
        id: "h-1",
        kind: "heading",
        translated_text: "4.1 知情交易者的战略行为 [[fnref:f1]]",
        metadata: {
          heading_level: 2,
          inline_refs: [{ token: "[[fnref:f1]]", label: "1", note_block_id: "fn-1" }],
        },
      }),
      makeBlock({
        id: "h-2",
        kind: "heading",
        translated_text: "4.1.1 单期模型 [[math:m1]]",
        metadata: {
          heading_level: 3,
          inline_math_spans: [{ token: "[[math:m1]]", alttext: "(Kyle)" }],
        },
      }),
      makeBlock({
        id: "p-1",
        kind: "paragraph",
        translated_text: "市场微观结构".repeat(140),
      }),
    ];

    const headings = extractChapterHeadings(blocks);
    expect(headings).toEqual([
      { id: "h-1", title: "4.1 知情交易者的战略行为", level: 2 },
      { id: "h-2", title: "4.1.1 单期模型 (Kyle)", level: 3 },
    ]);

    const mins = estimateReadingMinutes(blocks);
    expect(mins).toBeGreaterThanOrEqual(2);
    expect(remainingLabel(10, 0.5)).toBe("剩 5 分钟");
    expect(remainingLabel(10, 0.99)).toBe("本章已读完");
  });

  it("renders semantic h2/h3 headings, code copy buttons, and triggers inline footnote preview", () => {
    const onPreviewFootnote = vi.fn();
    const blocks: SourceBlock[] = [
      makeBlock({
        id: "h2-blk",
        kind: "heading",
        translated_text: "4.1 战略行为",
        metadata: { heading_level: 2 },
      }),
      makeBlock({
        id: "h3-blk",
        kind: "heading",
        translated_text: "4.1.1 均衡条件",
        metadata: { heading_level: 3 },
      }),
      makeBlock({
        id: "p-fn",
        kind: "paragraph",
        translated_text: "均衡价格满足线性法则[[fnref:f1]]。",
        metadata: {
          inline_refs: [{ token: "[[fnref:f1]]", label: "1", note_block_id: "fn-1" }],
        },
      }),
      makeBlock({
        id: "code-1",
        kind: "code",
        translatable: false,
        source_text: "const price = lambda * orderFlow;",
        translated_text: null,
      }),
    ];

    const { container } = render(
      <ReaderBlocks
        blocks={blocks}
        allBlocks={blocks}
        annotations={[]}
        selectedBlockId={null}
        flashedBlockId={null}
        activeAnnotationId={null}
        onSelectBlock={vi.fn()}
        onClickAnnotation={vi.fn()}
        onGoFootnote={vi.fn()}
        onPreviewFootnote={onPreviewFootnote}
      />,
    );

    expect(container.querySelector("h2")?.textContent).toBe("4.1 战略行为");
    expect(container.querySelector("h3")?.textContent).toBe("4.1.1 均衡条件");
    expect(screen.getByRole("button", { name: "复制代码" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "1" }));
    expect(onPreviewFootnote).toHaveBeenCalledTimes(1);
    expect(onPreviewFootnote.mock.calls[0][0]).toBe("fn-1");
    expect(onPreviewFootnote.mock.calls[0][2]).toBe("1");
  });

  it("renders bilingual footnote preview card and in-chapter outline navigation", () => {
    const onJumpToEnd = vi.fn();
    const fnBlock = makeBlock({
      id: "fn-1",
      kind: "footnote",
      source_text: "1. Rochet and Vila [1994] analyze a related model.",
      translated_text: "1. Rochet 和 Vila [1994] 分析了一个相关模型。",
      metadata: { footnote_label: "1" },
    });

    render(
      <FootnotePreviewCard
        block={fnBlock}
        label="1"
        rect={new DOMRect(120, 200, 16, 16)}
        docked
        onJumpToEnd={onJumpToEnd}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText(/Rochet 和 Vila/)).toBeInTheDocument();
    expect(screen.getByText(/Rochet and Vila/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /定位至章末/ }));
    expect(onJumpToEnd).toHaveBeenCalledTimes(1);

    const sections: SectionSummary[] = [
      {
        id: "sec-1",
        book_id: "book-1",
        ordinal: 0,
        title: "Chapter 4",
        translated_title: "第4章 战略交易者模型",
        role: "body",
        source_href: "ch4.xhtml",
        word_count: 5000,
        blocks_count: 50,
        translatable_count: 50,
        translated_count: 50,
        block_counts: { paragraph: 50 },
        translation_status: "translated",
        is_recommended: false,
      },
    ];
    const onSelectHeading = vi.fn();
    render(
      <ChapterList
        sections={sections}
        activeId="sec-1"
        activeHeadings={[{ id: "h-1", title: "4.1 知情交易者", level: 2 }]}
        activeHeadingId="h-1"
        onSelect={vi.fn()}
        onSelectHeading={onSelectHeading}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "4.1 知情交易者" }));
    expect(onSelectHeading).toHaveBeenCalledWith("h-1");
  });
});
