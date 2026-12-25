import {
  ArrowLeft,
  BookMarked,
  ChevronRight,
  List,
  PanelLeft,
  PanelLeftClose,
  StickyNote,
  Type,
} from "lucide-react";
import type * as React from "react";
import { AppearancePopover } from "@/components/AppearancePopover";
import { BrandMark } from "@/components/BrandMark";
import { cn } from "@/lib/cn";
import type { Book, ReaderPrefs } from "@/lib/types";

/** 「中 / 中英」分段切换：状态一目了然，不靠按钮颜色猜开关。 */
export function BilingualToggle({
  value,
  onChange,
  size = "md",
}: {
  value: boolean;
  onChange: (next: boolean) => void;
  size?: "sm" | "md";
}) {
  const options = [
    { id: false, short: "中", long: "仅中文", title: "仅显示译文；点击段落查看原文（快捷键 B）" },
    { id: true, short: "中英", long: "中英对照", title: "每段译文下附英文原文（快捷键 B）" },
  ];
  return (
    <div
      role="radiogroup"
      aria-label="阅读模式"
      className={cn(
        "inline-flex shrink-0 items-center rounded-full border border-line bg-paper-soft p-0.5",
        size === "sm" ? "h-8" : "h-9",
      )}
    >
      {options.map((opt) => {
        const active = value === opt.id;
        return (
          <button
            key={String(opt.id)}
            type="button"
            role="radio"
            aria-checked={active}
            title={opt.title}
            onClick={() => onChange(opt.id)}
            className={cn(
              "h-full rounded-full font-semibold transition-all cursor-pointer",
              size === "sm" ? "min-w-9 px-2.5 text-xs" : "px-3 text-[13px]",
              active
                ? "bg-paper-raised text-ink shadow-[0_1px_3px_rgba(40,30,20,0.14)]"
                : "text-ink-faint hover:text-ink",
            )}
          >
            {size === "sm" ? (
              opt.short
            ) : (
              <>
                <span className="xl:hidden">{opt.short}</span>
                <span className="hidden xl:inline">{opt.long}</span>
              </>
            )}
          </button>
        );
      })}
    </div>
  );
}

function HeaderIconButton({
  label,
  hint,
  showLabel,
  badge,
  children,
  className,
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  label: string;
  hint?: string;
  showLabel?: boolean;
  badge?: number;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={hint || label}
      className={cn(
        "relative inline-flex h-9 shrink-0 items-center justify-center gap-1.5 rounded-full text-[13px] font-semibold text-ink-soft transition-colors hover:bg-[var(--hover-tint)] hover:text-ink aria-pressed:bg-paper-soft aria-pressed:text-ink data-[state=open]:bg-paper-soft data-[state=open]:text-ink cursor-pointer",
        showLabel ? "px-3" : "w-9",
        className,
      )}
      {...props}
    >
      {children}
      {showLabel && <span className="hidden xl:inline">{label}</span>}
      {typeof badge === "number" && badge > 0 && (
        <span className="rounded-full bg-amber-wash px-1.5 py-0.2 text-[10px] font-bold tabular-nums text-amber">
          {badge}
        </span>
      )}
    </button>
  );
}

interface ReaderHeaderProps {
  book: Book | null;
  sectionTitle: string;
  prefs: ReaderPrefs;
  /** 本章阅读进度 0–100，渲染为顶栏下缘细线。 */
  progress: number;
  remaining: string;
  annotationCount?: number;
  /** 手机端滚动阅读时收起顶栏。 */
  hidden: boolean;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onGoLibrary: () => void;
  onOpenBook: () => void;
  onOpenChaptersDrawer: () => void;
  onOpenAnnotations: () => void;
  onOpenTerms: () => void;
}

export function ReaderHeader({
  book,
  sectionTitle,
  prefs,
  progress,
  remaining,
  annotationCount = 0,
  hidden,
  onUpdatePrefs,
  onGoLibrary,
  onOpenBook,
  onOpenChaptersDrawer,
  onOpenAnnotations,
  onOpenTerms,
}: ReaderHeaderProps) {
  return (
    <header
      className={cn(
        "z-40 shrink-0 border-b border-line bg-[var(--header-bg)] pt-[env(safe-area-inset-top,0px)] backdrop-blur-md transition-transform duration-300 ease-out",
        // 手机：悬浮在正文之上，收起时只位移不改布局，正文不会跳动
        "max-md:absolute max-md:inset-x-0 max-md:top-0 md:relative",
        hidden && "max-md:pointer-events-none max-md:-translate-y-full",
      )}
    >
      <div
        className="absolute bottom-[-1px] left-0 h-[2px] bg-accent/80 transition-[width] duration-150"
        style={{ width: `${progress.toFixed(2)}%` }}
        aria-hidden="true"
      />

      {/* 手机：返回 · 章节名 · 中/中英 */}
      <div className="flex h-[var(--header-height)] items-center gap-1 px-1.5 md:hidden">
        <button
          type="button"
          onClick={onOpenBook}
          aria-label={book ? `返回《${book.title}》概览` : "返回书籍概览"}
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-ink-soft active:bg-[var(--hover-tint)] cursor-pointer"
        >
          <ArrowLeft className="h-5 w-5" />
        </button>
        <div className="min-w-0 flex-1 text-center">
          <p className="truncate font-serif text-[15px] leading-tight font-semibold text-ink">
            {sectionTitle}
          </p>
          {book && (
            <p className="truncate text-[11px] leading-tight text-ink-faint">{book.title}</p>
          )}
        </div>
        <div className="shrink-0 pr-1.5">
          <BilingualToggle
            size="sm"
            value={prefs.bilingualInline}
            onChange={(bilingualInline) => onUpdatePrefs({ bilingualInline })}
          />
        </div>
      </div>

      {/* iPad / 桌面 */}
      <div className="hidden h-[var(--header-height)] items-center gap-2 px-3 md:flex lg:px-5">
        <BrandMark onClick={onGoLibrary} compact />

        {/* iPad 竖屏（768–1023px）：打开侧滑抽屉目录，把完整版心留给阅读 */}
        <HeaderIconButton
          label="章节目录"
          className="lg:hidden"
          onClick={onOpenChaptersDrawer}
        >
          <List className="h-[18px] w-[18px]" />
        </HeaderIconButton>

        {/* iPad 横屏 / 桌面（>=1024px）：折叠或展开常驻侧栏 */}
        <HeaderIconButton
          label={prefs.sidebarCollapsed ? "展开目录" : "收起目录"}
          hint={prefs.sidebarCollapsed ? "展开目录（[）" : "收起目录，专注阅读（[）"}
          className="hidden lg:inline-flex"
          aria-pressed={!prefs.sidebarCollapsed}
          onClick={() => onUpdatePrefs({ sidebarCollapsed: !prefs.sidebarCollapsed })}
        >
          {prefs.sidebarCollapsed ? (
            <PanelLeft className="h-[18px] w-[18px]" />
          ) : (
            <PanelLeftClose className="h-[18px] w-[18px]" />
          )}
        </HeaderIconButton>

        <nav aria-label="当前位置" className="flex min-w-0 flex-1 items-center gap-1 text-[13px]">
          {book && (
            <>
              <button
                type="button"
                onClick={onOpenBook}
                title={`返回《${book.title}》概览`}
                className="min-w-0 max-w-[36%] shrink truncate rounded-md px-1.5 py-1 font-medium text-ink-faint transition-colors hover:text-ink cursor-pointer"
              >
                {book.title}
              </button>
              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-ink-faint/70" aria-hidden="true" />
            </>
          )}
          <span
            className="min-w-0 truncate px-1 font-serif font-semibold text-ink"
            aria-current="page"
          >
            {sectionTitle}
          </span>
          <span
            aria-label="阅读进度"
            className="ml-2 hidden shrink-0 text-[11.5px] tabular-nums text-ink-faint lg:inline"
          >
            {remaining} · {Math.round(progress)}%
          </span>
        </nav>

        <div className="flex shrink-0 items-center gap-1">
          <BilingualToggle
            value={prefs.bilingualInline}
            onChange={(bilingualInline) => onUpdatePrefs({ bilingualInline })}
          />
          <span className="mx-1 h-5 w-px bg-line" aria-hidden="true" />
          <AppearancePopover
            prefs={prefs}
            onChange={onUpdatePrefs}
            showReadingMode={false}
            trigger={
              <HeaderIconButton label="外观" showLabel>
                <Type className="h-[17px] w-[17px]" />
              </HeaderIconButton>
            }
          />
          <HeaderIconButton
            label="笔记"
            showLabel
            badge={annotationCount}
            onClick={onOpenAnnotations}
          >
            <StickyNote className="h-[17px] w-[17px]" />
          </HeaderIconButton>
          <HeaderIconButton label="术语" showLabel onClick={onOpenTerms}>
            <BookMarked className="h-[17px] w-[17px]" />
          </HeaderIconButton>
        </div>
      </div>
    </header>
  );
}
