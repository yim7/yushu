import {
  ArrowLeft,
  BookMarked,
  BookOpen,
  Languages,
  PanelLeft,
  PanelLeftClose,
  Plus,
  StickyNote,
} from "lucide-react";
import { AppearancePopover } from "@/components/AppearancePopover";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import type { Book, ReaderPrefs } from "@/lib/types";

interface AppHeaderProps {
  mode: "app" | "reader";
  book?: Book | null;
  sectionTitle?: string;
  prefs: ReaderPrefs;
  mobileHidden?: boolean;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onGoLibrary: () => void;
  onOpenBook?: (bookId: string) => void;
  onFocusUpload?: () => void;
  onOpenMobileChapters?: () => void;
  onOpenAnnotations?: () => void;
  onOpenTerms?: () => void;
}

export function AppHeader({
  mode,
  book,
  sectionTitle,
  prefs,
  mobileHidden = false,
  onUpdatePrefs,
  onGoLibrary,
  onOpenBook,
  onFocusUpload,
  onOpenAnnotations,
  onOpenTerms,
}: AppHeaderProps) {
  const isReader = mode === "reader";
  return (
    <header
      className={cn(
        "sticky top-0 z-40 border-b border-line bg-[var(--header-bg)] pt-[env(safe-area-inset-top,0px)] backdrop-blur-md transition-transform duration-200",
        isReader && mobileHidden && "max-md:-translate-y-full max-md:pointer-events-none",
      )}
    >
      <div className="flex h-[var(--header-height)] items-center justify-between gap-3 px-3.5 sm:px-7">
        {/* Left area */}
        <div className="flex min-w-0 items-center gap-2">
          {isReader && book && onOpenBook ? (
            <>
              {/* Mobile reader: crisp Back button + current title */}
              <button
                type="button"
                onClick={() => onOpenBook(book.id)}
                aria-label={`返回《${book.title}》目录`}
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-ink-soft hover:bg-paper-deep/60 hover:text-ink md:hidden cursor-pointer"
              >
                <ArrowLeft className="h-5 w-5" />
              </button>
              <button
                type="button"
                onClick={onGoLibrary}
                aria-label="返回书架"
                className="hidden items-center gap-2.5 rounded-xl px-1.5 py-1 text-left transition-colors hover:bg-paper-deep/60 md:inline-flex cursor-pointer"
              >
                <span
                  aria-hidden="true"
                  className="grid h-9 w-9 place-items-center rounded-[9px_9px_9px_3px] bg-accent font-serif text-lg font-bold text-white shadow-[0_6px_16px_rgba(166,61,43,0.24)]"
                >
                  译
                </span>
                <span className="flex flex-col">
                  <span className="font-serif text-[17px] leading-tight font-bold tracking-[0.08em] text-ink">
                    译书
                  </span>
                  <span className="text-[10px] tracking-[0.08em] text-ink-faint">
                    忠实 · 对照 · 可修订
                  </span>
                </span>
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={onGoLibrary}
              aria-label="返回书架"
              className="inline-flex items-center gap-2.5 rounded-xl px-1.5 py-1 text-left transition-colors hover:bg-paper-deep/60 cursor-pointer"
            >
              <span
                aria-hidden="true"
                className="grid h-9 w-9 place-items-center rounded-[9px_9px_9px_3px] bg-accent font-serif text-lg font-bold text-white shadow-[0_6px_16px_rgba(166,61,43,0.24)]"
              >
                译
              </span>
              <span className="flex flex-col">
                <span className="font-serif text-[17px] leading-tight font-bold tracking-[0.08em] text-ink">
                  译书
                </span>
                <span className="hidden text-[10px] tracking-[0.08em] text-ink-faint sm:inline">
                  忠实 · 对照 · 可修订
                </span>
              </span>
            </button>
          )}

          {isReader && (
            <>
              <span className="hidden h-5 w-px bg-line md:inline-block" aria-hidden="true" />
              <Button
                variant="quiet"
                size="sm"
                className="hidden md:inline-flex"
                aria-pressed={!prefs.sidebarCollapsed}
                title={prefs.sidebarCollapsed ? "展开章节目录" : "收起目录，专注阅读"}
                onClick={() => onUpdatePrefs({ sidebarCollapsed: !prefs.sidebarCollapsed })}
              >
                {prefs.sidebarCollapsed ? (
                  <>
                    <PanelLeft className="h-4 w-4" />
                    <span>目录</span>
                  </>
                ) : (
                  <>
                    <PanelLeftClose className="h-4 w-4" />
                    <span>专注</span>
                  </>
                )}
              </Button>
            </>
          )}
        </div>

        {/* Center title: Mobile shows current section / book; Desktop shows book title */}
        {isReader && book && (
          <>
            <div className="min-w-0 flex-1 text-center md:hidden">
              <p className="truncate font-serif text-[14px] font-semibold text-ink">
                {sectionTitle || book.title}
              </p>
            </div>
            <button
              type="button"
              onClick={() => onOpenBook?.(book.id)}
              title={`返回《${book.title}》概览`}
              className="hidden max-w-[38vw] truncate rounded-full px-3 py-1 font-serif text-[15px] font-semibold text-ink-soft transition-colors hover:bg-[var(--hover-tint)] hover:text-ink lg:inline-block cursor-pointer"
            >
              {book.title}
            </button>
          </>
        )}

        {/* Right actions */}
        <div className="flex shrink-0 items-center gap-2">
          {isReader ? (
            <>
              {/* Mobile reader top-right: quick inline bilingual toggle */}
              <Button
                variant={prefs.bilingualInline ? "primary" : "secondary"}
                size="xs"
                className="md:hidden"
                aria-pressed={prefs.bilingualInline}
                onClick={() => onUpdatePrefs({ bilingualInline: !prefs.bilingualInline })}
              >
                <Languages className="h-3.5 w-3.5" />
                <span>{prefs.bilingualInline ? "双语" : "中"}</span>
              </Button>

              {/* Desktop / iPad toolbar */}
              <div className="hidden items-center gap-2 md:flex">
                <Button
                  variant={prefs.bilingualInline ? "primary" : "secondary"}
                  size="default"
                  aria-pressed={prefs.bilingualInline}
                  title="切换纯中文 / 逐段中英双语"
                  onClick={() => onUpdatePrefs({ bilingualInline: !prefs.bilingualInline })}
                >
                  <Languages className="h-3.5 w-3.5" />
                  <span className="hidden lg:inline">
                    {prefs.bilingualInline ? "逐段双语" : "双语对照"}
                  </span>
                </Button>
                <AppearancePopover prefs={prefs} onChange={onUpdatePrefs} />
                <Button variant="secondary" onClick={onOpenAnnotations}>
                  <StickyNote className="h-3.5 w-3.5" />
                  <span className="hidden lg:inline">标记与笔记</span>
                </Button>
                <Button variant="secondary" onClick={onOpenTerms}>
                  <BookMarked className="h-3.5 w-3.5" />
                  <span className="hidden lg:inline">术语账本</span>
                </Button>
              </div>
            </>
          ) : (
            <>
              <AppearancePopover prefs={prefs} onChange={onUpdatePrefs} />
              {onFocusUpload && (
                <Button variant="secondary" onClick={onFocusUpload}>
                  <Plus className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">导入书籍</span>
                </Button>
              )}
              {book && onOpenBook && (
                <Button variant="quiet" onClick={() => onOpenBook(book.id)}>
                  <BookOpen className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">书籍概览</span>
                </Button>
              )}
            </>
          )}
        </div>
      </div>
    </header>
  );
}
