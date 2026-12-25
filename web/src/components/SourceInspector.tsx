import { useQuery } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  History,
  Pin,
  PinOff,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { InlineContent } from "@/components/InlineContent";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { blockRiskDescription, revisionSourceLabel } from "@/lib/format";
import { footnoteBodyWithOffset } from "@/lib/inline";
import type { SourceBlock } from "@/lib/types";

interface SourceInspectorProps {
  block: SourceBlock | null;
  allBlocks: SourceBlock[];
  pinned: boolean;
  embedded?: boolean;
  onSelectBlock?: (block: SourceBlock) => void;
  onTogglePin: () => void;
  onClose: () => void;
}

function SourceParagraph({ block }: { block: SourceBlock }) {
  if (block.kind === "image") {
    return <p className="text-xs italic text-ink-faint">［图片保持原样］</p>;
  }
  const raw = block.metadata?.inline_source_text || block.source_text || "［无可见文字］";
  if (block.kind === "footnote") {
    const fn = footnoteBodyWithOffset(raw, block.metadata);
    return (
      <p lang="en" className="font-serif text-[15px] leading-[1.68] text-ink">
        {fn.label && <span className="footnote-label">{fn.label}</span>}
        <InlineContent text={fn.body} metadata={block.metadata} />
      </p>
    );
  }
  return (
    <p lang="en" className="font-serif text-[15px] leading-[1.68] text-ink">
      <InlineContent text={raw} metadata={block.metadata} />
    </p>
  );
}

function TranslatedParagraph({ block }: { block: SourceBlock }) {
  const zh = block.translated_text?.trim();
  if (!zh) return null;
  const fn =
    block.kind === "footnote"
      ? footnoteBodyWithOffset(zh, block.metadata)
      : { body: zh, label: "" };
  return (
    <p className="font-serif text-[14.5px] leading-[1.78] text-ink">
      {fn.label && <span className="footnote-label">{fn.label}</span>}
      <InlineContent text={fn.body} metadata={block.metadata} />
    </p>
  );
}

function isInspectableBlock(item: SourceBlock): boolean {
  return item.kind !== "image" && Boolean(item.source_text?.trim());
}

export function SourceInspector({
  block,
  allBlocks,
  pinned,
  embedded = false,
  onSelectBlock,
  onTogglePin,
  onClose,
}: SourceInspectorProps) {
  const [contextOpen, setContextOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setHistoryOpen(false);
    setCopied(false);
  }, [block?.id]);

  const revisionsQuery = useQuery({
    queryKey: ["block-revisions", block?.id],
    queryFn: () => api.getBlockRevisions(block!.id),
    enabled: Boolean(block?.id && block.translatable && historyOpen),
  });

  if (!block) {
    return (
      <aside
        aria-label="原文对照"
        className="flex h-full flex-col border-l border-line bg-sidebar"
      >
        <div className="flex items-center justify-between border-b border-line-soft px-5 py-3.5">
          <h2 className="font-serif text-base font-semibold text-ink">原文对照</h2>
          <Button variant="icon" size="icon" className="h-8 w-8" onClick={onClose} aria-label="关闭原文对照">
            <X className="h-4 w-4" />
          </Button>
        </div>
        <div className="grid flex-1 place-items-center p-6 text-center text-sm leading-relaxed text-ink-faint">
          点击任意中文段落，
          <br />
          在这里查看严格对应的英文原文。
        </div>
      </aside>
    );
  }

  const inspectable = allBlocks.filter(isInspectableBlock);
  const navIdx = inspectable.findIndex((item) => item.id === block.id);
  const prevNav = navIdx > 0 ? inspectable[navIdx - 1] : null;
  const nextNav = navIdx >= 0 && navIdx < inspectable.length - 1 ? inspectable[navIdx + 1] : null;

  const idx = allBlocks.findIndex((item) => item.id === block.id);
  const prev = idx > 0 ? allBlocks[idx - 1] : null;
  const next = idx >= 0 && idx < allBlocks.length - 1 ? allBlocks[idx + 1] : null;
  const risk = blockRiskDescription(block.risk);

  const handleCopySource = () => {
    const text = (block.source_text || "").trim();
    if (!text) return;
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    });
  };

  const stepperNode = onSelectBlock && (prevNav || nextNav) && (
    <div className="inline-flex items-center gap-1">
      <button
        type="button"
        disabled={!prevNav}
        onClick={() => prevNav && onSelectBlock(prevNav)}
        title="上一段"
        aria-label="查看上一段原文"
        className="inline-flex h-7 items-center gap-1 rounded-full border border-line bg-paper px-2.5 text-[11px] font-semibold text-ink-soft transition-colors hover:border-accent/40 hover:text-ink disabled:opacity-35 cursor-pointer"
      >
        <ArrowUp className="h-3 w-3" />
        <span>上段</span>
      </button>
      <button
        type="button"
        disabled={!nextNav}
        onClick={() => nextNav && onSelectBlock(nextNav)}
        title="下一段"
        aria-label="查看下一段原文"
        className="inline-flex h-7 items-center gap-1 rounded-full border border-line bg-paper px-2.5 text-[11px] font-semibold text-ink-soft transition-colors hover:border-accent/40 hover:text-ink disabled:opacity-35 cursor-pointer"
      >
        <span>下段</span>
        <ArrowDown className="h-3 w-3" />
      </button>
    </div>
  );

  const bodyContent = (
    <div className={embedded ? "space-y-3.5" : "flex-1 space-y-4 overflow-y-auto overscroll-contain px-5 py-5"}>
      {embedded && stepperNode && (
        <div className="flex items-center justify-between gap-2 pb-0.5">
          <span className="text-[11.5px] tabular-nums text-ink-faint">
            第 {block.ordinal + 1} / {allBlocks.length} 块
          </span>
          {stepperNode}
        </div>
      )}

      {/* 手机 / iPad 抽屉会遮住正文，直接在此并列展示中文译文方便逐句比对 */}
      {embedded && Boolean(block.translated_text?.trim()) && (
        <div className="rounded-2xl border border-line-soft bg-paper p-3.5">
          <p className="mb-1.5 text-[11px] font-semibold tracking-wider text-ink-faint">
            当前中文译文
          </p>
          <TranslatedParagraph block={block} />
        </div>
      )}

      {contextOpen && prev && (
        <div
          onClick={() => onSelectBlock?.(prev)}
          className="rounded-xl border border-line-soft bg-paper/70 p-3.5 opacity-80 transition-opacity hover:opacity-100 cursor-pointer"
        >
          <p className="mb-1.5 text-[11px] font-semibold tracking-wider text-ink-faint">
            上一段原文
          </p>
          <SourceParagraph block={prev} />
        </div>
      )}

      <div className="rounded-2xl border border-line bg-paper-raised p-4 shadow-[var(--shadow-sm)]">
        <div className="mb-2.5 flex items-center justify-between gap-2 text-[11px] font-semibold tracking-wider">
          <span className="text-accent">对应英文原文</span>
          <div className="flex items-center gap-2">
            {block.revision ? (
              <span className="text-ink-faint">译文 v{block.revision}</span>
            ) : null}
            <button
              type="button"
              onClick={handleCopySource}
              className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium text-ink-faint transition-colors hover:bg-[var(--hover-tint)] hover:text-ink cursor-pointer"
            >
              {copied ? (
                <>
                  <Check className="h-3 w-3 text-jade" />
                  <span className="text-jade">已复制</span>
                </>
              ) : (
                <>
                  <Copy className="h-3 w-3" />
                  <span>复制</span>
                </>
              )}
            </button>
          </div>
        </div>
        <SourceParagraph block={block} />

        {risk && (
          <div className="mt-3 rounded-xl border border-amber/30 bg-amber-wash px-3 py-2 text-xs leading-relaxed text-amber">
            <strong>待复核：</strong>
            {risk}
          </div>
        )}
      </div>

      {contextOpen && next && (
        <div
          onClick={() => onSelectBlock?.(next)}
          className="rounded-xl border border-line-soft bg-paper/70 p-3.5 opacity-80 transition-opacity hover:opacity-100 cursor-pointer"
        >
          <p className="mb-1.5 text-[11px] font-semibold tracking-wider text-ink-faint">
            下一段原文
          </p>
          <SourceParagraph block={next} />
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {(prev || next) && (
          <Button
            variant="secondary"
            size="sm"
            onClick={() => setContextOpen((open) => !open)}
          >
            {contextOpen ? (
              <>
                <ChevronUp className="h-3.5 w-3.5" />
                收起前后段
              </>
            ) : (
              <>
                <ChevronDown className="h-3.5 w-3.5" />
                展开前后段
              </>
            )}
          </Button>
        )}

        {block.translatable && (
          <Button
            variant="quiet"
            size="sm"
            onClick={() => setHistoryOpen((open) => !open)}
          >
            <History className="h-3.5 w-3.5" />
            {historyOpen ? "收起修订历史" : "修订历史"}
          </Button>
        )}
      </div>

      {historyOpen && block.translatable && (
        <div className="space-y-2.5 pt-1">
          <p className="text-xs font-semibold text-ink-faint">译文历史</p>
          {revisionsQuery.isLoading ? (
            <p className="text-xs text-ink-faint">正在读取修订历史…</p>
          ) : revisionsQuery.data && revisionsQuery.data.length > 0 ? (
            revisionsQuery.data.map((rev) => {
              const isCurrent = Number(rev.revision) === Number(block.revision);
              return (
                <article
                  key={rev.id}
                  className="rounded-xl border border-line bg-paper-raised p-3.5 text-xs"
                >
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <strong className="font-semibold text-ink">
                      {revisionSourceLabel(rev.source)}
                    </strong>
                    <Badge tone={isCurrent ? "ready" : "muted"}>
                      v{rev.revision}
                      {isCurrent ? " · 当前" : ""}
                    </Badge>
                  </div>
                  <p className="font-serif text-[13.5px] leading-relaxed text-ink-soft">
                    <InlineContent text={rev.target_text} metadata={block.metadata} />
                  </p>
                  {rev.reason && (
                    <p className="mt-2 border-t border-line-soft pt-2 text-[11px] text-ink-faint">
                      修订说明：{rev.reason}
                    </p>
                  )}
                </article>
              );
            })
          ) : (
            <p className="text-xs text-ink-faint">还没有历史译文。</p>
          )}
        </div>
      )}
    </div>
  );

  if (embedded) return bodyContent;

  return (
    <aside
      aria-label="原文对照"
      className="flex h-full flex-col border-l border-line bg-sidebar"
    >
      <div className="flex items-center justify-between gap-2 border-b border-line-soft px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <h2 className="shrink-0 font-serif text-[15px] font-semibold text-ink">原文对照</h2>
          <span className="truncate text-[11px] tabular-nums text-ink-faint">
            #{block.ordinal + 1}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {stepperNode}
          <Button
            variant="quiet"
            size="xs"
            onClick={onTogglePin}
            title={pinned ? "取消固定" : "固定侧栏对照"}
          >
            {pinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
          </Button>
          <Button
            variant="icon"
            size="icon"
            className="h-7 w-7"
            onClick={onClose}
            aria-label="关闭原文对照"
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>

      {bodyContent}
    </aside>
  );
}
