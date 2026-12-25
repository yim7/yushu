import { BookMarked, ChevronLeft, ChevronRight, List, StickyNote, Type } from "lucide-react";
import type * as React from "react";
import { AppearancePopover } from "@/components/AppearancePopover";
import { cn } from "@/lib/cn";
import type { ReaderPrefs } from "@/lib/types";

interface ReaderMobileBarProps {
  hidden: boolean;
  prefs: ReaderPrefs;
  progress: number;
  chapterIndex: number;
  chapterCount: number;
  remaining: string;
  hasPrev: boolean;
  hasNext: boolean;
  onPrev: () => void;
  onNext: () => void;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onOpenChapters: () => void;
  onOpenAnnotations: () => void;
  onOpenTerms: () => void;
}

function BarButton({
  icon: Icon,
  label,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
}) {
  return (
    <button
      type="button"
      className="flex min-h-12 flex-col items-center justify-center gap-1 rounded-xl text-[11px] font-medium text-ink-soft transition-colors active:bg-[var(--hover-tint)] active:text-ink cursor-pointer"
      {...props}
    >
      <Icon className="h-5 w-5" />
      <span>{label}</span>
    </button>
  );
}

/** 手机底部阅读栏：上排章节进度与翻章，下排四个高频入口，拇指可达。 */
export function ReaderMobileBar({
  hidden,
  prefs,
  progress,
  chapterIndex,
  chapterCount,
  remaining,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
  onUpdatePrefs,
  onOpenChapters,
  onOpenAnnotations,
  onOpenTerms,
}: ReaderMobileBarProps) {
  return (
    <nav
      aria-label="阅读工具栏"
      aria-hidden={hidden || undefined}
      className={cn(
        "fixed inset-x-0 bottom-0 z-30 border-t border-line bg-[var(--header-bg)] pb-[env(safe-area-inset-bottom,0px)] backdrop-blur-md transition-transform duration-300 ease-out md:hidden",
        hidden && "pointer-events-none translate-y-full",
      )}
    >
      <div className="flex items-center gap-1 px-1.5 pt-1.5">
        <button
          type="button"
          onClick={onPrev}
          disabled={!hasPrev}
          aria-label="上一章"
          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-soft active:bg-[var(--hover-tint)] disabled:opacity-30 cursor-pointer"
        >
          <ChevronLeft className="h-5 w-5" />
        </button>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline justify-between text-[11px] text-ink-faint">
            <span className="tabular-nums">
              第 {chapterIndex + 1} / {chapterCount} 章
            </span>
            <span className="tabular-nums">
              {remaining} · {Math.round(progress)}%
            </span>
          </div>
          <div
            className="mt-1 h-[3px] overflow-hidden rounded-full bg-line-soft"
            role="progressbar"
            aria-label="本章阅读进度"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress)}
          >
            <div
              className="h-full rounded-full bg-accent transition-[width] duration-150"
              style={{ width: `${progress.toFixed(1)}%` }}
            />
          </div>
        </div>
        <button
          type="button"
          onClick={onNext}
          disabled={!hasNext}
          aria-label="下一章"
          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-soft active:bg-[var(--hover-tint)] disabled:opacity-30 cursor-pointer"
        >
          <ChevronRight className="h-5 w-5" />
        </button>
      </div>
      <div className="grid grid-cols-4 px-2 pt-0.5 pb-1">
        <BarButton icon={List} label="目录" onClick={onOpenChapters} />
        <BarButton icon={StickyNote} label="笔记" onClick={onOpenAnnotations} />
        <AppearancePopover
          prefs={prefs}
          onChange={onUpdatePrefs}
          showReadingMode
          trigger={<BarButton icon={Type} label="外观" />}
        />
        <BarButton icon={BookMarked} label="术语" onClick={onOpenTerms} />
      </div>
    </nav>
  );
}
