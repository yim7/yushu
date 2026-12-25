import { ArrowDownRight, X } from "lucide-react";
import { useEffect, useRef } from "react";
import { InlineContent } from "@/components/InlineContent";
import { cn } from "@/lib/cn";
import { footnoteBodyWithOffset } from "@/lib/inline";
import type { SourceBlock } from "@/lib/types";

interface FootnotePreviewCardProps {
  block: SourceBlock;
  label: string;
  rect: DOMRect;
  docked: boolean;
  onJumpToEnd: () => void;
  onClose: () => void;
}

/**
 * 即点即看的脚注预览卡片：
 * 桌面端悬浮在角标附近，手机 / 触屏端停靠在底部安全区上方，免去读一句话来回翻到章末的打断感。
 */
export function FootnotePreviewCard({
  block,
  label,
  rect,
  docked,
  onJumpToEnd,
  onClose,
}: FootnotePreviewCardProps) {
  const cardRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      if (cardRef.current && !cardRef.current.contains(event.target as Node)) {
        onClose();
      }
    };
    window.addEventListener("pointerdown", onPointerDown);
    return () => window.removeEventListener("pointerdown", onPointerDown);
  }, [onClose]);

  const hasTranslation = Boolean(block.translated_text?.trim());
  const effectiveMeta = block.metadata?.footnote_label
    ? block.metadata
    : { ...block.metadata, footnote_label: label };
  const zhRaw = hasTranslation ? block.translated_text! : block.source_text;
  const zhFn = footnoteBodyWithOffset(zhRaw, effectiveMeta);
  const enRaw = block.metadata?.inline_source_text || block.source_text || "";
  const enFn = footnoteBodyWithOffset(enRaw, effectiveMeta);
  const displayLabel = label || zhFn.label || "*";

  const width = 380;
  const half = width / 2 + 16;
  const vw = typeof window !== "undefined" ? window.innerWidth : 1024;
  const vh = typeof window !== "undefined" ? window.innerHeight : 768;
  const left = Math.max(half, Math.min(vw - half, rect.left + rect.width / 2));
  const placeAbove = rect.top > Math.min(280, vh * 0.42);
  const top = placeAbove ? rect.top - 10 : rect.bottom + 10;

  return (
    <div
      ref={cardRef}
      role="dialog"
      aria-label={`脚注 ${displayLabel}`}
      style={docked ? undefined : { left: `${left}px`, top: `${top}px` }}
      className={cn(
        "z-50 border border-line bg-paper-raised text-ink shadow-[var(--shadow-lg)]",
        docked
          ? "anim-toolbar-docked fixed inset-x-3.5 bottom-[calc(env(safe-area-inset-bottom,0px)+14px)] mx-auto max-w-lg rounded-2xl p-4"
          : cn(
              "anim-pop fixed w-[min(380px,calc(100vw-32px))] -translate-x-1/2 rounded-2xl p-4",
              placeAbove && "-translate-y-full",
            ),
      )}
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-accent">
          <span className="grid h-5 min-w-5 place-items-center rounded-full bg-accent-wash px-1.5 text-[11px] font-bold tabular-nums">
            {displayLabel}
          </span>
          <span>页下注</span>
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onJumpToEnd}
            className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11.5px] font-medium text-ink-soft transition-colors hover:bg-[var(--hover-tint)] hover:text-ink cursor-pointer"
          >
            <span>定位至章末</span>
            <ArrowDownRight className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭脚注预览"
            className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ink-faint transition-colors hover:bg-[var(--hover-tint)] hover:text-ink cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      <div className="max-h-[38dvh] space-y-2.5 overflow-y-auto overscroll-contain pr-0.5">
        <p className="font-serif text-[14px] leading-[1.72] text-ink">
          <InlineContent text={zhFn.body} metadata={block.metadata} />
        </p>
        {hasTranslation && enFn.body.trim() && (
          <p
            lang="en"
            className="border-t border-line-soft pt-2 font-serif text-[12.5px] leading-[1.6] text-ink-soft"
          >
            <InlineContent text={enFn.body} metadata={block.metadata} />
          </p>
        )}
      </div>
    </div>
  );
}
