import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, History, Pin, PinOff, X } from "lucide-react";
import { useState } from "react";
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
      <p lang="en" className="font-serif text-[15px] leading-relaxed text-ink">
        {fn.label && <span className="footnote-label">{fn.label}</span>}
        <InlineContent text={fn.body} metadata={block.metadata} />
      </p>
    );
  }
  return (
    <p lang="en" className="font-serif text-[15px] leading-relaxed text-ink">
      <InlineContent text={raw} metadata={block.metadata} />
    </p>
  );
}

export function SourceInspector({
  block,
  allBlocks,
  pinned,
  embedded = false,
  onTogglePin,
  onClose,
}: SourceInspectorProps) {
  const [contextOpen, setContextOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);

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
        <div className="flex items-center justify-between border-b border-line-soft px-5 py-4">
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

  const idx = allBlocks.findIndex((item) => item.id === block.id);
  const prev = idx > 0 ? allBlocks[idx - 1] : null;
  const next = idx >= 0 && idx < allBlocks.length - 1 ? allBlocks[idx + 1] : null;
  const risk = blockRiskDescription(block.risk);

  const bodyContent = (
    <div className={embedded ? "space-y-4" : "flex-1 space-y-4 overflow-y-auto px-5 py-5"}>
      {contextOpen && prev && (
        <div className="rounded-xl border border-line-soft bg-paper/70 p-3.5 opacity-80">
          <p className="mb-1.5 text-[11px] font-semibold tracking-wider text-ink-faint">
            上一段原文
          </p>
          <SourceParagraph block={prev} />
        </div>
      )}

      <div className="rounded-2xl border border-line bg-paper-raised p-4 shadow-[var(--shadow-sm)]">
        <div className="mb-2 flex items-center justify-between text-[11px] font-semibold tracking-wider text-accent">
          <span>当前对应原文</span>
          {block.revision ? (
            <span className="text-ink-faint">译文 v{block.revision}</span>
          ) : null}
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
        <div className="rounded-xl border border-line-soft bg-paper/70 p-3.5 opacity-80">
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
            {historyOpen ? "收起修订历史" : "查看修订历史"}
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
      <div className="flex items-center justify-between gap-2 border-b border-line-soft px-5 py-3.5">
        <div className="flex items-center gap-2">
          <h2 className="font-serif text-base font-semibold text-ink">原文对照</h2>
          <Badge tone="muted">第 {block.ordinal + 1} 块</Badge>
        </div>
        <div className="flex items-center gap-1.5">
          <Button
            variant="quiet"
            size="xs"
            onClick={onTogglePin}
            title={pinned ? "取消固定" : "固定侧栏对照"}
          >
            {pinned ? <PinOff className="h-3.5 w-3.5" /> : <Pin className="h-3.5 w-3.5" />}
            <span>{pinned ? "已固定" : "固定"}</span>
          </Button>
          <Button
            variant="icon"
            size="icon"
            className="h-8 w-8"
            onClick={onClose}
            aria-label="关闭原文对照"
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      </div>

      {bodyContent}
    </aside>
  );
}
