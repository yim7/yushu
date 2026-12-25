import { Check } from "lucide-react";
import { useEffect, useRef } from "react";
import { cn } from "@/lib/cn";
import { sectionDisplayTitle } from "@/lib/format";
import type { ChapterHeadingItem } from "@/lib/reading";
import type { SectionSummary } from "@/lib/types";

interface ChapterListProps {
  sections: SectionSummary[];
  activeId: string;
  activeHeadings?: ChapterHeadingItem[];
  activeHeadingId?: string | null;
  onSelect: (sectionId: string) => void;
  onSelectHeading?: (blockId: string) => void;
  className?: string;
}

/**
 * 章节目录 + 当前章内小节大纲：
 * 当前章自动滚入视野；若章内包含小节标题（如 4.1 / 4.1.1），在当前章下方展开可点击大纲并跟随阅读位置高亮。
 */
export function ChapterList({
  sections,
  activeId,
  activeHeadings = [],
  activeHeadingId = null,
  onSelect,
  onSelectHeading,
  className,
}: ChapterListProps) {
  const activeRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    activeRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [activeId]);

  return (
    <nav className={cn("px-2.5 py-3", className)} aria-label="章节列表">
      <ol className="space-y-0.5">
        {sections.map((sec, idx) => {
          const active = sec.id === activeId;
          const ready = sec.translation_status === "translated";
          const partial = sec.translation_status === "partial";
          const showOutline = active && activeHeadings.length > 0 && Boolean(onSelectHeading);
          return (
            <li key={sec.id}>
              <button
                ref={active ? activeRef : undefined}
                type="button"
                aria-current={active ? "page" : undefined}
                onClick={() => onSelect(sec.id)}
                className={cn(
                  "relative grid min-h-10 w-full grid-cols-[26px_1fr_14px] items-start gap-2 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer",
                  active
                    ? "bg-paper-raised text-ink shadow-[0_1px_8px_rgba(45,36,23,0.07)]"
                    : "text-ink-soft hover:bg-[var(--hover-tint)] hover:text-ink",
                )}
              >
                {active && (
                  <span
                    aria-hidden="true"
                    className="absolute inset-y-2 left-0 w-[3px] rounded-full bg-accent"
                  />
                )}
                <span
                  className={cn(
                    "pt-[2px] text-[10.5px] font-semibold tabular-nums",
                    active ? "text-accent" : "text-ink-faint",
                  )}
                >
                  {String(idx + 1).padStart(2, "0")}
                </span>
                <span
                  className={cn(
                    "text-[13px] leading-snug",
                    active ? "font-semibold" : "font-medium",
                    !ready && !partial && !active && "text-ink-faint",
                  )}
                >
                  {sectionDisplayTitle(sec, idx)}
                </span>
                <span className="pt-[2px]" aria-label={ready ? "已译" : partial ? "部分已译" : "未译"}>
                  {ready ? (
                    <Check className="h-3.5 w-3.5 text-jade" aria-hidden="true" />
                  ) : partial ? (
                    <span className="mt-1 block h-1.5 w-1.5 rounded-full bg-amber" aria-hidden="true" />
                  ) : null}
                </span>
              </button>

              {showOutline && (
                <ol
                  aria-label="本章小节大纲"
                  className="my-1.5 ml-[21px] border-l border-line pl-2.5 space-y-0.5"
                >
                  {activeHeadings.map((heading) => {
                    const isCurrent = activeHeadingId === heading.id;
                    return (
                      <li key={heading.id}>
                        <button
                          type="button"
                          onClick={() => onSelectHeading?.(heading.id)}
                          className={cn(
                            "relative block w-full rounded-lg py-1.5 pr-2 text-left text-[12px] leading-snug transition-colors cursor-pointer",
                            heading.level === 2 && "pl-2 font-medium",
                            heading.level === 3 && "pl-4 text-[11.5px]",
                            heading.level === 4 && "pl-6 text-[11.5px]",
                            isCurrent
                              ? "bg-accent-wash/70 font-semibold text-accent"
                              : "text-ink-faint hover:bg-[var(--hover-tint)] hover:text-ink",
                          )}
                        >
                          {isCurrent && (
                            <span
                              aria-hidden="true"
                              className="absolute top-1/2 -left-[11.5px] h-3 w-[2px] -translate-y-1/2 rounded-full bg-accent"
                            />
                          )}
                          <span className="line-clamp-2">{heading.title}</span>
                        </button>
                      </li>
                    );
                  })}
                </ol>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
