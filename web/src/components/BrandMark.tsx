import { cn } from "@/lib/cn";

interface BrandMarkProps {
  onClick: () => void;
  showTagline?: boolean;
  compact?: boolean;
  className?: string;
}

/** 「译」字印章 + 品牌名；点击返回书架。 */
export function BrandMark({ onClick, showTagline = false, compact = false, className }: BrandMarkProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="返回书架"
      title="返回书架"
      className={cn(
        "inline-flex shrink-0 items-center gap-2.5 rounded-xl px-1.5 py-1 text-left transition-colors hover:bg-[var(--hover-tint)] cursor-pointer",
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          "grid place-items-center rounded-[9px_9px_9px_3px] bg-accent font-serif font-bold text-white shadow-[0_4px_12px_rgba(166,61,43,0.22)]",
          compact ? "h-8 w-8 text-[15px]" : "h-9 w-9 text-lg",
        )}
      >
        译
      </span>
      {!compact && (
        <span className="flex flex-col">
          <span className="font-serif text-[17px] leading-tight font-bold tracking-[0.08em] text-ink">
            译书
          </span>
          {showTagline && (
            <span className="hidden text-[10px] tracking-[0.08em] text-ink-faint sm:inline">
              忠实 · 对照 · 可修订
            </span>
          )}
        </span>
      )}
    </button>
  );
}
