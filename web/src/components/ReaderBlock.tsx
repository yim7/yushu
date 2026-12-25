import * as DialogPrimitive from "@radix-ui/react-dialog";
import { Check, Copy, Maximize2, X } from "lucide-react";
import { memo, useCallback, useMemo, useState } from "react";
import { InlineContent } from "@/components/InlineContent";
import { cn } from "@/lib/cn";
import { blockRiskDescription } from "@/lib/format";
import {
  blockAnnotationSpansFor,
  displayGroupDescriptor,
  footnoteBodyWithOffset,
  tableCaptionMathSpans,
  tableCellMathSpans,
  trustedMathMLMarkup,
} from "@/lib/inline";
import { normalizeHeadingLevel } from "@/lib/reading";
import type { Annotation, SourceBlock } from "@/lib/types";

interface ReaderBlocksProps {
  blocks: SourceBlock[];
  allBlocks: SourceBlock[];
  annotations: Annotation[];
  bilingualInline?: boolean;
  selectedBlockId: string | null;
  flashedBlockId: string | null;
  activeAnnotationId: string | null;
  onSelectBlock: (block: SourceBlock, element: HTMLElement) => void;
  onClickAnnotation: (annotationId: string, anchorEl: HTMLElement) => void;
  onGoFootnote: (noteBlockId: string) => void;
  onPreviewFootnote?: (noteBlockId: string, anchorEl: HTMLElement, label: string) => void;
}

function sameSourceDocument(a: SourceBlock, b: SourceBlock): boolean {
  const hrefA = String(a.locator?.href || "");
  return hrefA !== "" && hrefA === String(b.locator?.href || "");
}

function isVerbatimCode(block: SourceBlock): boolean {
  return (
    block.kind !== "image" &&
    !block.translatable &&
    block.metadata?.verbatim === true &&
    block.metadata?.verbatim_kind === "code"
  );
}

function isInlineLeadingImage(block: SourceBlock): boolean {
  return (
    !block.translatable &&
    block.kind === "image" &&
    block.metadata?.inline_with_next === true
  );
}

type RenderUnit =
  | { type: "single"; block: SourceBlock }
  | { type: "mathml"; blocks: SourceBlock[] }
  | { type: "media_text"; blocks: SourceBlock[] }
  | { type: "code"; blocks: SourceBlock[] };

function groupBlocks(blocks: SourceBlock[]): RenderUnit[] {
  const units: RenderUnit[] = [];
  for (let i = 0; i < blocks.length; ) {
    const current = blocks[i];
    if (current.metadata?.table_caption_for) {
      i += 1;
      continue;
    }

    const descriptor = displayGroupDescriptor(current);
    if (descriptor) {
      const group = [current];
      i += 1;
      while (i < blocks.length) {
        const nextDesc = displayGroupDescriptor(blocks[i]);
        if (
          nextDesc &&
          nextDesc.id === descriptor.id &&
          nextDesc.kind === descriptor.kind &&
          (descriptor.kind !== "mathml" || nextDesc.size === descriptor.size) &&
          sameSourceDocument(group[group.length - 1], blocks[i])
        ) {
          group.push(blocks[i]);
          i += 1;
        } else {
          break;
        }
      }
      if (descriptor.kind === "mathml" && group.length === (descriptor.size || 1)) {
        units.push({ type: "mathml", blocks: group });
        continue;
      }
      if (
        descriptor.kind === "media_text" &&
        group.some((b) => b.kind === "image") &&
        group.some((b) => b.kind !== "image")
      ) {
        units.push({ type: "media_text", blocks: group });
        continue;
      }
      for (const b of group) units.push({ type: "single", block: b });
      continue;
    }

    if (isInlineLeadingImage(current)) {
      const images = [current];
      i += 1;
      while (
        i < blocks.length &&
        isInlineLeadingImage(blocks[i]) &&
        sameSourceDocument(current, blocks[i])
      ) {
        images.push(blocks[i]);
        i += 1;
      }
      if (i < blocks.length && blocks[i].kind !== "image" && sameSourceDocument(current, blocks[i])) {
        units.push({ type: "media_text", blocks: [...images, blocks[i]] });
        i += 1;
      } else {
        for (const img of images) units.push({ type: "single", block: img });
      }
      continue;
    }

    if (isVerbatimCode(current)) {
      const group = [current];
      i += 1;
      while (
        i < blocks.length &&
        isVerbatimCode(blocks[i]) &&
        sameSourceDocument(group[group.length - 1], blocks[i])
      ) {
        group.push(blocks[i]);
        i += 1;
      }
      units.push({ type: "code", blocks: group });
      continue;
    }

    units.push({ type: "single", block: current });
    i += 1;
  }
  return units;
}

function CodeCopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = (event: React.MouseEvent) => {
    event.stopPropagation();
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    });
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      aria-label={copied ? "代码已复制" : "复制代码"}
      className="code-copy-btn"
    >
      {copied ? (
        <>
          <Check className="h-3 w-3 text-jade" />
          <span>已复制</span>
        </>
      ) : (
        <>
          <Copy className="h-3 w-3" />
          <span>复制</span>
        </>
      )}
    </button>
  );
}

const SingleBlockView = memo(function SingleBlockView({
  block,
  allBlocks,
  annotations,
  bilingualInline,
  isSelected,
  isFlashed,
  activeAnnotationId,
  onSelectBlock,
  onClickAnnotation,
  onGoFootnote,
  onPreviewFootnote,
  onOpenImage,
}: {
  block: SourceBlock;
  allBlocks: SourceBlock[];
  annotations: Annotation[];
  bilingualInline: boolean;
  isSelected: boolean;
  isFlashed: boolean;
  activeAnnotationId: string | null;
  onSelectBlock: (block: SourceBlock, element: HTMLElement) => void;
  onClickAnnotation: (annotationId: string, anchorEl: HTMLElement) => void;
  onGoFootnote: (noteBlockId: string) => void;
  onPreviewFootnote?: (noteBlockId: string, anchorEl: HTMLElement, label: string) => void;
  onOpenImage: (src: string, alt: string) => void;
}) {
  const annotationSpans = useMemo(
    () => blockAnnotationSpansFor(block, annotations),
    [block, annotations],
  );

  if (block.kind !== "image" && !block.source_text.trim()) {
    return null;
  }

  if (block.kind === "image") {
    const alt = String(block.metadata?.alt || block.source_text || "插图");
    return (
      <figure id={`block-${block.id}`} className="book-figure">
        {block.asset_url ? (
          <button
            type="button"
            onClick={() => onOpenImage(block.asset_url!, alt)}
            aria-label={`放大查看插图：${alt}`}
            className="book-figure-trigger group"
          >
            <img src={block.asset_url} alt={alt} loading="lazy" />
            <span className="book-figure-zoom" aria-hidden="true">
              <Maximize2 className="h-3.5 w-3.5" />
            </span>
          </button>
        ) : (
          <div className="untranslated-card">［图片资源不可用：{alt}］</div>
        )}
      </figure>
    );
  }

  if (block.kind === "code" || (block.metadata?.verbatim && block.metadata?.verbatim_kind === "code")) {
    return (
      <section id={`block-${block.id}`} className="code-block-wrap" aria-label="原书代码，保持原样">
        <CodeCopyButton text={block.source_text} />
        <pre className="code-block">
          <code>{block.source_text}</code>
        </pre>
      </section>
    );
  }

  if (block.kind === "table") {
    const text = block.translated_text || block.source_text;
    const rows = text.split(/\r?\n/).map((row) => row.split("\t"));
    const spans = Array.isArray(block.metadata?.spans) ? block.metadata.spans : [];
    const captionBlock = allBlocks.find((b) => b.id === block.metadata?.caption_block_id);
    const caption = captionBlock
      ? captionBlock.translated_text || "表题尚未翻译"
      : typeof block.metadata?.table_caption === "string"
        ? block.metadata.table_caption.trim()
        : "";
    return (
      <div
        id={`block-${block.id}`}
        className={cn(
          "reader-block kind-table",
          isSelected && "is-selected",
          isFlashed && "is-flash",
          Boolean(blockRiskDescription(block.risk)) && "has-risk",
        )}
        onClick={(e) => {
          if (window.getSelection()?.toString().trim()) return;
          onSelectBlock(block, e.currentTarget);
        }}
      >
        <div className="book-table-wrap">
          <table className="book-table">
            {caption && (
              <caption
                lang={captionBlock ? "zh-CN" : "en"}
                id={captionBlock ? `block-${captionBlock.id}` : undefined}
                onClick={(e) => {
                  if (!captionBlock) return;
                  e.stopPropagation();
                  onSelectBlock(captionBlock, e.currentTarget);
                }}
              >
                <InlineContent
                  text={caption}
                  extraMathSpans={tableCaptionMathSpans(block.metadata)}
                />
              </caption>
            )}
            <tbody>
              {rows.map((row, rowIdx) => (
                <tr key={rowIdx}>
                  {row.map((cell, cellIdx) => {
                    const span = spans[rowIdx]?.[cellIdx];
                    const colSpan = span?.colspan && span.colspan > 1 ? span.colspan : undefined;
                    const rowSpan = span?.rowspan && span.rowspan > 1 ? span.rowspan : undefined;
                    return (
                      <td key={cellIdx} colSpan={colSpan} rowSpan={rowSpan}>
                        <InlineContent
                          text={cell}
                          extraMathSpans={tableCellMathSpans(block.metadata, rowIdx, cellIdx)}
                        />
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    );
  }

  const hasTranslation = Boolean(block.translated_text && block.translated_text.trim());
  const hasRisk = Boolean(blockRiskDescription(block.risk));
  const headingLevel = block.kind === "heading" ? normalizeHeadingLevel(block.metadata?.heading_level) : null;
  const blockClass = cn(
    "reader-block",
    `kind-${block.kind}`,
    headingLevel && `heading-l${headingLevel}`,
    isSelected && "is-selected",
    isFlashed && "is-flash",
    hasRisk && "has-risk",
  );

  const handleClick = (e: React.MouseEvent<HTMLElement>) => {
    if (window.getSelection()?.toString().trim()) return;
    onSelectBlock(block, e.currentTarget);
  };

  if (block.translatable && !hasTranslation) {
    return (
      <div id={`block-${block.id}`} className={blockClass} onClick={handleClick}>
        <div className="untranslated-card">
          <strong>本段尚未翻译</strong>
          <span lang="en">{block.source_text}</span>
        </div>
      </div>
    );
  }

  const displayText = block.translatable ? block.translated_text || "" : block.source_text;
  const footnote =
    block.kind === "footnote"
      ? footnoteBodyWithOffset(displayText, block.metadata)
      : { body: displayText, offset: 0, label: "" };

  const contentNode = (
    <>
      {footnote.label && (
        <button
          type="button"
          className="footnote-label"
          title={block.metadata?.backref_block_id ? "返回正文脚注引用处" : `脚注 ${footnote.label}`}
          onClick={(e) => {
            e.stopPropagation();
            if (block.metadata?.backref_block_id) onGoFootnote(block.metadata.backref_block_id);
          }}
        >
          {footnote.label}
        </button>
      )}
      <InlineContent
        text={footnote.body}
        metadata={block.metadata}
        baseOffset={footnote.offset}
        annotationSpans={annotationSpans}
        activeAnnotationId={activeAnnotationId}
        onClickAnnotation={onClickAnnotation}
        onGoFootnote={onGoFootnote}
        onPreviewFootnote={onPreviewFootnote}
      />
    </>
  );

  const showInlineSource =
    bilingualInline &&
    block.translatable &&
    hasTranslation &&
    Boolean(block.source_text?.trim());
  const rawSource = block.metadata?.inline_source_text || block.source_text || "";
  const sourceFootnote =
    block.kind === "footnote"
      ? footnoteBodyWithOffset(rawSource, block.metadata)
      : { body: rawSource, offset: 0, label: "" };

  const HeadingTag = headingLevel === 3 ? "h3" : headingLevel === 4 ? "h4" : "h2";

  return (
    <div
      id={`block-${block.id}`}
      data-annotatable-block={block.translatable && hasTranslation ? block.id : undefined}
      className={cn(blockClass, showInlineSource && "has-inline-source")}
      onClick={handleClick}
    >
      {block.kind === "quote" ? (
        <blockquote>{contentNode}</blockquote>
      ) : block.kind === "heading" ? (
        <HeadingTag className="reader-heading-text">{contentNode}</HeadingTag>
      ) : (
        <p>{contentNode}</p>
      )}
      {showInlineSource && (
        <p className="inline-source-companion" lang="en">
          <InlineContent text={sourceFootnote.body} metadata={block.metadata} />
        </p>
      )}
    </div>
  );
});

export function ReaderBlocks({
  blocks,
  allBlocks,
  annotations,
  bilingualInline = false,
  selectedBlockId,
  flashedBlockId,
  activeAnnotationId,
  onSelectBlock,
  onClickAnnotation,
  onGoFootnote,
  onPreviewFootnote,
}: ReaderBlocksProps) {
  const units = useMemo(() => groupBlocks(blocks), [blocks]);
  const [lightbox, setLightbox] = useState<{ src: string; alt: string } | null>(null);

  const handleOpenImage = useCallback((src: string, alt: string) => {
    setLightbox({ src, alt });
  }, []);

  return (
    <>
      <div id="translation-blocks">
        {units.map((unit) => {
          if (unit.type === "mathml") {
            const leader = unit.blocks[0];
            const math = leader.metadata?.mathml;
            const markup = trustedMathMLMarkup(math);
            const alt = math?.alttext || leader.source_text || "数学公式";
            const equationTag = math?.equation_tag?.trim() || "";
            return (
              <figure
                key={`math-${leader.id}`}
                id={`block-${leader.id}`}
                className={cn("mathml-display", equationTag && "has-tag")}
                role="math"
                aria-label={alt}
              >
                <div
                  className="math-body"
                  dangerouslySetInnerHTML={markup ? { __html: markup } : undefined}
                >
                  {markup ? null : <span className="mathml-fallback">{alt}</span>}
                </div>
                {equationTag && <span className="math-tag">{equationTag}</span>}
              </figure>
            );
          }

          if (unit.type === "code") {
            const first = unit.blocks[0];
            const joinedCode = unit.blocks.map((b) => b.source_text).join("\n");
            return (
              <section
                key={`code-${first.id}`}
                className="code-block-wrap"
                aria-label="原书连续代码，保持原样"
              >
                <CodeCopyButton text={joinedCode} />
                <pre className="code-block">
                  <code>
                    {unit.blocks.map((b) => (
                      <span key={b.id} id={`block-${b.id}`} className="code-line">
                        {b.source_text}
                      </span>
                    ))}
                  </code>
                </pre>
              </section>
            );
          }

          if (unit.type === "media_text") {
            const assets = unit.blocks.filter((b) => b.kind === "image");
            const contents = unit.blocks.filter((b) => b.kind !== "image");
            return (
              <div key={`mt-${unit.blocks[0].id}`} className="media-text-group">
                <div className="media-text-assets">
                  {assets.map((img) => (
                    <img
                      key={img.id}
                      src={img.asset_url || ""}
                      alt={String(img.metadata?.alt || "图标")}
                      loading="lazy"
                    />
                  ))}
                </div>
                <div className="media-text-content">
                  {contents.map((b) => (
                    <SingleBlockView
                      key={b.id}
                      block={b}
                      allBlocks={allBlocks}
                      annotations={annotations}
                      bilingualInline={bilingualInline}
                      isSelected={selectedBlockId === b.id}
                      isFlashed={flashedBlockId === b.id}
                      activeAnnotationId={activeAnnotationId}
                      onSelectBlock={onSelectBlock}
                      onClickAnnotation={onClickAnnotation}
                      onGoFootnote={onGoFootnote}
                      onPreviewFootnote={onPreviewFootnote}
                      onOpenImage={handleOpenImage}
                    />
                  ))}
                </div>
              </div>
            );
          }

          const b = unit.block;
          return (
            <SingleBlockView
              key={b.id}
              block={b}
              allBlocks={allBlocks}
              annotations={annotations}
              bilingualInline={bilingualInline}
              isSelected={selectedBlockId === b.id}
              isFlashed={flashedBlockId === b.id}
              activeAnnotationId={activeAnnotationId}
              onSelectBlock={onSelectBlock}
              onClickAnnotation={onClickAnnotation}
              onGoFootnote={onGoFootnote}
              onPreviewFootnote={onPreviewFootnote}
              onOpenImage={handleOpenImage}
            />
          );
        })}
      </div>

      {/* 插图灯箱预览 */}
      <DialogPrimitive.Root
        open={Boolean(lightbox)}
        onOpenChange={(open) => {
          if (!open) setLightbox(null);
        }}
      >
        <DialogPrimitive.Portal>
          <DialogPrimitive.Overlay className="anim-overlay fixed inset-0 z-50 bg-black/82 backdrop-blur-xs" />
          <DialogPrimitive.Content
            onClick={() => setLightbox(null)}
            className="fixed inset-0 z-50 flex flex-col items-center justify-center p-4 outline-none sm:p-10"
          >
            <DialogPrimitive.Title className="sr-only">
              {lightbox?.alt || "插图放大预览"}
            </DialogPrimitive.Title>
            <DialogPrimitive.Description className="sr-only">
              点击背景或按 Esc 关闭预览
            </DialogPrimitive.Description>
            <DialogPrimitive.Close
              aria-label="关闭插图预览"
              className="fixed top-[calc(env(safe-area-inset-top,0px)+14px)] right-4 z-10 inline-flex h-10 w-10 items-center justify-center rounded-full bg-white/14 text-white backdrop-blur-md transition-colors hover:bg-white/24 cursor-pointer"
            >
              <X className="h-5 w-5" />
            </DialogPrimitive.Close>
            {lightbox && (
              <div
                onClick={(e) => e.stopPropagation()}
                className="anim-pop flex max-h-[86dvh] max-w-[94vw] flex-col items-center gap-3"
              >
                <img
                  src={lightbox.src}
                  alt={lightbox.alt}
                  className="max-h-[78dvh] max-w-full rounded-xl bg-[#faf7f0] object-contain p-2 shadow-2xl"
                />
                {lightbox.alt && lightbox.alt !== "插图" && (
                  <p className="max-w-xl text-center text-xs leading-relaxed text-white/80">
                    {lightbox.alt}
                  </p>
                )}
              </div>
            )}
          </DialogPrimitive.Content>
        </DialogPrimitive.Portal>
      </DialogPrimitive.Root>
    </>
  );
}
