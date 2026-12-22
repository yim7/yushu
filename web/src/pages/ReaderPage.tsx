import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  BookMarked,
  List,
  Loader2,
  RefreshCw,
  StickyNote,
  Type,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnnotationEditorDialog } from "@/components/AnnotationEditorDialog";
import { AnnotationsDrawer } from "@/components/AnnotationsDrawer";
import { AppearancePopover } from "@/components/AppearancePopover";
import { AppHeader } from "@/components/AppHeader";
import { ReaderBlocks } from "@/components/ReaderBlock";
import { SelectionToolbar } from "@/components/SelectionToolbar";
import { SourceInspector } from "@/components/SourceInspector";
import { TermsDrawer } from "@/components/TermsDrawer";
import { useToast } from "@/components/ToastRegion";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import {
  formatNumber,
  roleLabel,
  sectionDisplayTitle,
  translationStatusInfo,
} from "@/lib/format";
import { captureSelectionSegments } from "@/lib/inline";
import { getBookProgress, saveBookProgress } from "@/lib/progress";
import type {
  Annotation,
  AnnotationSegment,
  ReaderPrefs,
  SourceBlock,
} from "@/lib/types";

interface ReaderPageProps {
  bookId: string;
  sectionId: string;
  prefs: ReaderPrefs;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onGoLibrary: () => void;
  onOpenBook: (bookId: string) => void;
  onOpenSection: (bookId: string, sectionId: string) => void;
}

type ToolbarState =
  | { mode: "new"; segments: AnnotationSegment[]; rect: DOMRect }
  | { mode: "existing"; annotation: Annotation; rect: DOMRect };

type EditorState =
  | { mode: "new"; segments: AnnotationSegment[]; quote: string }
  | { mode: "edit"; annotation: Annotation };

function matchingTitleBlock(blocks: SourceBlock[], heading: string): SourceBlock | null {
  const first = blocks[0];
  if (!first || first.kind !== "heading" || !first.translated_text) return null;
  const meta = first.metadata || {};
  if (
    meta.inline_refs?.length ||
    meta.inline_code_spans?.length ||
    meta.inline_math_spans?.length
  ) {
    return null;
  }
  const norm = (value: string) => value.replace(/\s+/g, " ").trim();
  return norm(first.translated_text) === norm(heading) ? first : null;
}

export function ReaderPage({
  bookId,
  sectionId,
  prefs,
  onUpdatePrefs,
  onGoLibrary,
  onOpenBook,
  onOpenSection,
}: ReaderPageProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();

  const mainScrollRef = useRef<HTMLElement | null>(null);
  const progressTimerRef = useRef<number | null>(null);
  const serverProgressTimerRef = useRef<number | null>(null);
  const selectionTimerRef = useRef<number | null>(null);
  const restoredSectionRef = useRef<string | null>(null);
  const lastScrollTopRef = useRef(0);
  const [scrollProgress, setScrollProgress] = useState(0);
  const [chromeHidden, setChromeHidden] = useState(false);
  const [isMobileViewport, setIsMobileViewport] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth < 768 : false,
  );
  const [isTouchViewport, setIsTouchViewport] = useState(() =>
    typeof window !== "undefined"
      ? window.matchMedia?.("(pointer: coarse)").matches || window.innerWidth < 1024
      : false,
  );
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(null);
  const [sourcePinned, setSourcePinned] = useState(false);
  const [flashedBlockId, setFlashedBlockId] = useState<string | null>(null);
  const [pendingFocusBlockId, setPendingFocusBlockId] = useState<string | null>(null);

  const [mobileChaptersOpen, setMobileChaptersOpen] = useState(false);
  const [annotationsOpen, setAnnotationsOpen] = useState(false);
  const [termsOpen, setTermsOpen] = useState(false);

  const [toolbar, setToolbar] = useState<ToolbarState | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [sectionJobId, setSectionJobId] = useState<string | null>(null);

  useEffect(() => {
    document.body.classList.add("is-reading");
    const updateTouch = () => {
      setIsMobileViewport(window.innerWidth < 768);
      setIsTouchViewport(
        Boolean(window.matchMedia?.("(pointer: coarse)").matches) || window.innerWidth < 1024,
      );
    };
    window.addEventListener("resize", updateTouch);
    return () => {
      document.body.classList.remove("is-reading");
      window.removeEventListener("resize", updateTouch);
      if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
      if (serverProgressTimerRef.current) window.clearTimeout(serverProgressTimerRef.current);
      if (selectionTimerRef.current) window.clearTimeout(selectionTimerRef.current);
    };
  }, []);

  // Reset per-section transient states when switching chapters
  useEffect(() => {
    setSelectedBlockId(null);
    setToolbar(null);
    setScrollProgress(0);
    setChromeHidden(false);
    lastScrollTopRef.current = 0;
    setSectionJobId(null);
    restoredSectionRef.current = null;
    if (mainScrollRef.current) mainScrollRef.current.scrollTop = 0;
  }, [sectionId]);

  const bookQuery = useQuery({
    queryKey: ["book", bookId],
    queryFn: () => api.getBook(bookId),
  });

  const sectionQuery = useQuery({
    queryKey: ["section", sectionId],
    queryFn: () => api.getSection(sectionId),
  });

  const progressQuery = useQuery({
    queryKey: ["book-progress", bookId],
    queryFn: () => api.getReadingProgress(bookId),
    enabled: Boolean(bookId),
  });

  const jobQuery = useQuery({
    queryKey: ["job", sectionJobId],
    queryFn: () => api.getJob(sectionJobId!),
    enabled: Boolean(sectionJobId),
    refetchInterval: (query) => {
      const st = query.state.data?.status;
      if (!st || st === "queued" || st === "running") return 1500;
      return false;
    },
  });

  useEffect(() => {
    const job = jobQuery.data;
    if (!job) return;
    if (job.status === "completed") {
      setSectionJobId(null);
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      pushToast("本章翻译已完成，译文已按原文段落对齐写入。");
    } else if (job.status === "failed") {
      setSectionJobId(null);
      pushToast(job.error || "翻译任务失败。", "error");
    }
  }, [bookId, jobQuery.data, pushToast, queryClient, sectionId]);

  const translateSectionMutation = useMutation({
    mutationFn: () => api.startSectionTranslation(sectionId),
    onSuccess: (job) => {
      setSectionJobId(job.id);
      pushToast("翻译任务已启动，完成前可继续浏览原文结构。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const startBookTranslationMutation = useMutation({
    mutationFn: () => api.startBookTranslation(bookId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("整书翻译已开始。");
      onOpenBook(bookId);
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const createAnnotationMutation = useMutation({
    mutationFn: ({ segments, note }: { segments: AnnotationSegment[]; note: string }) =>
      api.createAnnotation(bookId, segments, note),
    onSuccess: (_ann, vars) => {
      setToolbar(null);
      setEditor(null);
      window.getSelection()?.removeAllRanges();
      queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      queryClient.invalidateQueries({ queryKey: ["book-annotations", bookId] });
      pushToast(vars.note ? "笔记已保存。" : "已标记；点击高亮可写笔记或删除。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const updateAnnotationMutation = useMutation({
    mutationFn: ({ id, note }: { id: string; note: string }) => api.updateAnnotation(id, note),
    onSuccess: () => {
      setToolbar(null);
      setEditor(null);
      queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      queryClient.invalidateQueries({ queryKey: ["book-annotations", bookId] });
      pushToast("笔记已更新。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const deleteAnnotationMutation = useMutation({
    mutationFn: (id: string) => api.deleteAnnotation(id),
    onSuccess: () => {
      setToolbar(null);
      queryClient.invalidateQueries({ queryKey: ["section", sectionId] });
      queryClient.invalidateQueries({ queryKey: ["book-annotations", bookId] });
      pushToast("标记已删除。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const blocks = sectionQuery.data?.blocks || [];
  const annotations = sectionQuery.data?.annotations || [];
  const sections = bookQuery.data?.sections || [];
  const book = bookQuery.data?.book || null;
  const listedSection = sections.find((s) => s.id === sectionId) || null;
  const section =
    listedSection || sectionQuery.data?.section
      ? { ...listedSection, ...sectionQuery.data?.section } as NonNullable<typeof listedSection>
      : null;

  const scrollToBlock = useCallback((blockId: string) => {
    const el = document.getElementById(`block-${blockId}`);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlashedBlockId(blockId);
    window.setTimeout(() => {
      setFlashedBlockId((curr) => (curr === blockId ? null : curr));
    }, 1600);
  }, []);

  // Scroll to a deferred target block after cross-chapter annotation jump, or restore saved progress
  useEffect(() => {
    if (sectionQuery.isLoading || progressQuery.isLoading || blocks.length === 0) return;
    if (pendingFocusBlockId) {
      const targetId = pendingFocusBlockId;
      setPendingFocusBlockId(null);
      restoredSectionRef.current = sectionId;
      window.requestAnimationFrame(() => scrollToBlock(targetId));
      return;
    }
    if (restoredSectionRef.current === sectionId) return;
    restoredSectionRef.current = sectionId;
    const serverSaved = progressQuery.data;
    const localSaved = getBookProgress(bookId);
    const saved =
      serverSaved && serverSaved.section_id === sectionId
        ? {
            sectionId: serverSaved.section_id,
            blockId: serverSaved.block_id || undefined,
            scrollRatio: serverSaved.scroll_ratio,
          }
        : localSaved && localSaved.sectionId === sectionId
          ? localSaved
          : null;
    if (saved) {
      window.requestAnimationFrame(() => {
        const container = mainScrollRef.current;
        if (!container) return;
        if (saved.blockId) {
          const el = document.getElementById(`block-${saved.blockId}`);
          if (el) {
            el.scrollIntoView({ behavior: "auto", block: "start" });
            return;
          }
        }
        const max = Math.max(0, container.scrollHeight - container.clientHeight);
        if (max > 0 && saved.scrollRatio > 0.02) {
          container.scrollTop = Math.round(max * saved.scrollRatio);
        }
      });
    } else {
      saveBookProgress(bookId, { sectionId, scrollRatio: 0, updatedAt: Date.now() });
      api.saveReadingProgress(bookId, { section_id: sectionId, scroll_ratio: 0 }).catch(() => {});
    }
  }, [
    blocks.length,
    bookId,
    pendingFocusBlockId,
    progressQuery.data,
    progressQuery.isLoading,
    scrollToBlock,
    sectionId,
    sectionQuery.isLoading,
  ]);

  // Global Escape handler & iPadOS-friendly debounced selectionchange listener
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (toolbar) setToolbar(null);
      else if (selectedBlockId && !sourcePinned) setSelectedBlockId(null);
    };
    const onSelectionChange = () => {
      if (editor || annotationsOpen || termsOpen) return;
      if (selectionTimerRef.current) window.clearTimeout(selectionTimerRef.current);
      selectionTimerRef.current = window.setTimeout(() => {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed || !sel.toString().trim()) {
          setToolbar((curr) => (curr?.mode === "new" ? null : curr));
          return;
        }
        const captured = captureSelectionSegments(sel, blocks);
        if (captured) {
          setToolbar({ mode: "new", segments: captured.segments, rect: captured.rect });
        }
      }, 180);
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("selectionchange", onSelectionChange);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("selectionchange", onSelectionChange);
    };
  }, [annotationsOpen, blocks, editor, selectedBlockId, sourcePinned, termsOpen, toolbar]);

  // Text selection capture on pointerup inside the prose area
  const handleProsePointerUp = useCallback(() => {
    window.setTimeout(() => {
      const captured = captureSelectionSegments(window.getSelection(), blocks);
      if (captured) {
        setToolbar({ mode: "new", segments: captured.segments, rect: captured.rect });
      }
    }, 60);
  }, [blocks]);

  const handleSelectBlock = useCallback((block: SourceBlock) => {
    setToolbar(null);
    setSelectedBlockId(block.id);
  }, []);

  const handleClickAnnotation = useCallback(
    (annotationId: string, anchorEl: HTMLElement) => {
      const ann = annotations.find((a) => a.id === annotationId);
      if (!ann) return;
      setToolbar({
        mode: "existing",
        annotation: ann,
        rect: anchorEl.getBoundingClientRect(),
      });
    },
    [annotations],
  );

  const handleJumpAnnotation = useCallback(
    (ann: Annotation) => {
      const firstBlockId = ann.segments?.[0]?.source_block_id;
      if (!firstBlockId) return;
      if (ann.section_id === sectionId) {
        scrollToBlock(firstBlockId);
      } else {
        setPendingFocusBlockId(firstBlockId);
        onOpenSection(bookId, ann.section_id);
      }
    },
    [bookId, onOpenSection, scrollToBlock, sectionId],
  );

  const selectedBlock = useMemo(
    () => blocks.find((b) => b.id === selectedBlockId) || null,
    [blocks, selectedBlockId],
  );

  const sectionIndex = sections.findIndex((s) => s.id === sectionId);
  const prevSection = sectionIndex > 0 ? sections[sectionIndex - 1] : null;
  const nextSection =
    sectionIndex >= 0 && sectionIndex < sections.length - 1 ? sections[sectionIndex + 1] : null;

  const translatedHeading = sectionDisplayTitle(section, Math.max(0, sectionIndex));
  const titleBlock = useMemo(
    () => matchingTitleBlock(blocks, translatedHeading),
    [blocks, translatedHeading],
  );
  const bodyBlocks = useMemo(
    () => (titleBlock ? blocks.slice(1) : blocks),
    [blocks, titleBlock],
  );

  const translatableCount = blocks.filter((b) => b.translatable).length;
  const translatedCount = blocks.filter((b) => b.translatable && b.translated_text).length;
  const fullyTranslated = translatableCount > 0 && translatedCount === translatableCount;
  const jobRunning = Boolean(
    sectionJobId && (!jobQuery.data || ["queued", "running"].includes(jobQuery.data.status)),
  );
  const jobFailed = jobQuery.data?.status === "failed";
  const structureConfirmed = Boolean(book?.structure_confirmed);
  const bookCompleted =
    bookQuery.data?.epub_export?.ready === true ||
    bookQuery.data?.translation_job?.status === "completed";
  const bookJobActive = ["queued", "running", "paused"].includes(
    bookQuery.data?.translation_job?.status || "",
  );
  const isSample =
    section?.id === book?.sample_section_id || Boolean(section?.is_recommended);
  const sampleReady = Boolean(isSample && fullyTranslated && !bookCompleted);
  const pendingTerms = (bookQuery.data?.analysis?.candidates || []).filter(
    (c) => c.status === "pending",
  ).length;
  const quietTranslatedMode = fullyTranslated && !jobRunning && !jobFailed && !sampleReady;
  const status = translationStatusInfo(section?.translation_status);
  const translatedSections = sections.filter((s) => s.translation_status === "translated").length;

  const inspectorVisible = Boolean(selectedBlock || sourcePinned);

  const renderChapterList = (closeMobile?: boolean) => (
    <nav className="flex-1 overflow-y-auto px-2.5 py-3" aria-label="章节列表">
      {sections.map((sec, idx) => {
        const active = sec.id === sectionId;
        const ready = sec.translation_status === "translated";
        return (
          <button
            key={sec.id}
            type="button"
            onClick={() => {
              if (closeMobile) setMobileChaptersOpen(false);
              onOpenSection(bookId, sec.id);
            }}
            className={cn(
              "relative mb-0.5 grid w-full grid-cols-[24px_1fr] items-start gap-2 rounded-xl px-2.5 py-2 text-left transition-colors cursor-pointer",
              active
                ? "bg-paper-raised text-ink shadow-[0_2px_10px_rgba(45,36,23,0.06)]"
                : "text-ink-soft hover:bg-[var(--hover-tint)] hover:text-ink",
            )}
          >
            {active && (
              <span
                aria-hidden="true"
                className="absolute inset-y-2 left-0 w-[3px] rounded-full bg-accent"
              />
            )}
            <span className="pt-0.5 text-[10px] font-medium tabular-nums text-ink-faint">
              {String(idx + 1).padStart(2, "0")}
            </span>
            <span className="flex items-start gap-1.5 text-[12.5px] leading-snug font-medium">
              <span
                aria-hidden="true"
                className={cn(
                  "mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full",
                  ready ? "bg-jade" : "bg-line",
                )}
              />
              <span>{sectionDisplayTitle(sec, idx)}</span>
            </span>
          </button>
        );
      })}
    </nav>
  );

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-paper-raised">
      <AppHeader
        mode="reader"
        book={book}
        sectionTitle={translatedHeading}
        prefs={prefs}
        mobileHidden={chromeHidden && !toolbar && !selectedBlock}
        onUpdatePrefs={onUpdatePrefs}
        onGoLibrary={onGoLibrary}
        onOpenBook={onOpenBook}
        onOpenMobileChapters={() => setMobileChaptersOpen(true)}
        onOpenAnnotations={() => setAnnotationsOpen(true)}
        onOpenTerms={() => setTermsOpen(true)}
      />

      <div
        id="main-content"
        tabIndex={-1}
        className="flex min-h-0 flex-1 overflow-hidden"
      >
        {/* Desktop Collapsible Chapter Sidebar */}
        <aside
          aria-label="章节目录"
          className={cn(
            "hidden shrink-0 flex-col border-r border-line bg-sidebar transition-all duration-200 md:flex",
            prefs.sidebarCollapsed ? "w-0 overflow-hidden border-r-0 opacity-0" : "w-[268px]",
          )}
        >
          <div className="border-b border-line-soft px-4 pt-4 pb-3.5">
            <p className="text-[11px] font-medium text-ink-faint">
              目录 · {formatNumber(translatedSections)} / {formatNumber(sections.length)} 章已译
            </p>
            <h2 className="mt-1 line-clamp-2 font-serif text-base font-semibold text-ink">
              {book?.title || "本书"}
            </h2>
          </div>
          {renderChapterList()}
          <div className="border-t border-line-soft px-3 py-2.5">
            <Button
              variant="quiet"
              size="sm"
              className="w-full justify-start text-xs"
              onClick={() => onOpenBook(bookId)}
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              返回书籍概览
            </Button>
          </div>
        </aside>

        {/* Central Editorial Reading Sheet */}
        <section
          ref={mainScrollRef}
          aria-label="中文译文阅读区"
          onScroll={(e) => {
            const el = e.currentTarget;
            const currentTop = el.scrollTop;
            const max = Math.max(0, el.scrollHeight - el.clientHeight);
            const ratio = max > 0 ? Math.min(1, Math.max(0, currentTop / max)) : 0;
            setScrollProgress(ratio * 100);
            if (isMobileViewport) {
              const delta = currentTop - lastScrollTopRef.current;
              if (currentTop < 48 || max - currentTop < 64) {
                setChromeHidden(false);
              } else if (delta > 16) {
                setChromeHidden(true);
              } else if (delta < -14) {
                setChromeHidden(false);
              }
              lastScrollTopRef.current = currentTop;
            }
            if (toolbar && !isTouchViewport) setToolbar(null);
            if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
            progressTimerRef.current = window.setTimeout(() => {
              const containerTop = el.getBoundingClientRect().top + 80;
              let visibleBlockId: string | undefined;
              const nodes = el.querySelectorAll<HTMLElement>("[id^='block-']");
              for (const node of nodes) {
                const rect = node.getBoundingClientRect();
                if (rect.bottom >= containerTop) {
                  visibleBlockId = node.id.replace(/^block-/, "");
                  break;
                }
              }
              saveBookProgress(bookId, {
                sectionId,
                blockId: visibleBlockId,
                scrollRatio: ratio,
                updatedAt: Date.now(),
              });
              if (serverProgressTimerRef.current) {
                window.clearTimeout(serverProgressTimerRef.current);
              }
              serverProgressTimerRef.current = window.setTimeout(() => {
                api
                  .saveReadingProgress(bookId, {
                    section_id: sectionId,
                    block_id: visibleBlockId || null,
                    scroll_ratio: ratio,
                  })
                  .then(() => {
                    queryClient.invalidateQueries({ queryKey: ["book-progress", bookId] });
                  })
                  .catch(() => {});
              }, 900);
            }, 350);
          }}
          onPointerUp={handleProsePointerUp}
          className="relative min-w-0 flex-1 overflow-y-auto bg-paper-raised scroll-smooth"
        >
          {/* 2px Editorial Reading Progress Hairline */}
          <div className="sticky top-0 z-20 h-[2px] w-full bg-transparent" aria-hidden="true">
            <div
              className="h-full bg-accent transition-[width] duration-75"
              style={{ width: `${scrollProgress.toFixed(2)}%` }}
            />
          </div>

          {sectionQuery.isLoading ? (
            <div className="grid min-h-[60vh] place-items-center text-sm text-ink-faint">
              <div className="flex items-center gap-2">
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
                正在打开章节…
              </div>
            </div>
          ) : sectionQuery.isError ? (
            <div className="mx-auto max-w-lg px-6 py-20 text-center">
              <p className="font-serif text-lg font-semibold text-ink">无法读取本章内容</p>
              <p className="mt-2 text-sm text-ink-soft">
                {(sectionQuery.error as Error).message}
              </p>
              <Button variant="primary" className="mt-5" onClick={() => sectionQuery.refetch()}>
                重试
              </Button>
            </div>
          ) : (
            <article className="reader-prose">
              <header className="reader-doc-head">
                <div className="reader-accent-bar" aria-hidden="true" />
                <p className="mb-2 text-[11px] font-bold tracking-[0.14em] text-accent uppercase">
                  {sectionIndex >= 0
                    ? `第 ${String(sectionIndex + 1).padStart(2, "0")} 节 · `
                    : ""}
                  {roleLabel(section?.role)}
                </p>

                {titleBlock ? (
                  <h1
                    id={`block-${titleBlock.id}`}
                    onClick={() => handleSelectBlock(titleBlock)}
                    title="点击查看英文原题"
                    className={cn(
                      "reader-doc-title is-selectable",
                      selectedBlockId === titleBlock.id && "text-accent",
                    )}
                  >
                    {translatedHeading}
                  </h1>
                ) : (
                  <h1 className="reader-doc-title">{translatedHeading}</h1>
                )}

                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-2 text-xs text-ink-faint">
                  <span lang="en" className="font-serif italic">
                    {section?.title || "Untitled"}
                  </span>
                  <span className="h-1 w-1 rounded-full bg-line" aria-hidden="true" />
                  <Badge tone={status.tone} dot>
                    {status.label}
                  </Badge>
                  <span className="h-1 w-1 rounded-full bg-line" aria-hidden="true" />
                  <span>
                    {formatNumber(translatedCount)} / {formatNumber(translatableCount)} 段
                  </span>

                  {quietTranslatedMode && (
                    <Button
                      variant="quiet"
                      size="xs"
                      className="ml-auto hidden text-ink-faint hover:text-accent md:inline-flex"
                      disabled={bookJobActive || !structureConfirmed || translateSectionMutation.isPending}
                      onClick={() => translateSectionMutation.mutate()}
                    >
                      <RefreshCw className="h-3 w-3" />
                      重新翻译本章
                    </Button>
                  )}
                </div>

                {!quietTranslatedMode && (
                  <div className="mt-5 flex flex-wrap items-center gap-2.5">
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={
                        jobRunning ||
                        bookJobActive ||
                        !translatableCount ||
                        !structureConfirmed ||
                        translateSectionMutation.isPending
                      }
                      onClick={() => translateSectionMutation.mutate()}
                    >
                      {jobRunning && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                      {!structureConfirmed
                        ? "先确认目录结构"
                        : bookJobActive
                          ? "整书翻译进行中"
                          : jobRunning
                            ? "正在翻译本章…"
                            : jobFailed
                              ? "重新尝试翻译"
                              : translatedCount > 0
                                ? "重新翻译本章"
                                : "开始翻译本章"}
                    </Button>

                    {sampleReady && (
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={
                          bookJobActive ||
                          pendingTerms > 0 ||
                          startBookTranslationMutation.isPending
                        }
                        onClick={() => startBookTranslationMutation.mutate()}
                      >
                        {pendingTerms > 0
                          ? `还有 ${pendingTerms} 个术语待确认`
                          : "样章通过，开始整书翻译"}
                      </Button>
                    )}

                    <Badge tone={jobRunning ? "amber" : "muted"}>
                      {jobRunning ? "后台任务运行中" : "整章翻译，逐段写入"}
                    </Badge>
                  </div>
                )}

                {jobFailed && jobQuery.data?.error && (
                  <div className="mt-4 rounded-xl border border-danger/30 bg-accent-wash px-3.5 py-2.5 text-xs text-danger">
                    <strong>翻译失败：</strong>
                    {jobQuery.data.error}
                  </div>
                )}
              </header>

              {bodyBlocks.length > 0 ? (
                <ReaderBlocks
                  blocks={bodyBlocks}
                  allBlocks={blocks}
                  annotations={annotations}
                  bilingualInline={prefs.bilingualInline}
                  selectedBlockId={selectedBlockId}
                  flashedBlockId={flashedBlockId}
                  activeAnnotationId={
                    toolbar?.mode === "existing" ? toolbar.annotation.id : null
                  }
                  onSelectBlock={handleSelectBlock}
                  onClickAnnotation={handleClickAnnotation}
                  onGoFootnote={scrollToBlock}
                />
              ) : (
                <div className="rounded-2xl border border-dashed border-line p-10 text-center text-sm text-ink-faint">
                  这一章没有可显示的正文内容。
                </div>
              )}

              {/* Bottom Editorial Prev / Next Chapter Navigation */}
              {(prevSection || nextSection) && (
                <nav
                  aria-label="章节切换"
                  className="mt-16 grid gap-4 border-t border-line pt-7 sm:grid-cols-2"
                >
                  {prevSection ? (
                    <button
                      type="button"
                      onClick={() => onOpenSection(bookId, prevSection.id)}
                      className="group flex flex-col gap-1.5 rounded-2xl border border-line bg-paper px-5 py-4 text-left transition-all hover:-translate-y-0.5 hover:border-accent hover:bg-paper-raised cursor-pointer"
                    >
                      <span className="inline-flex items-center gap-1 text-xs font-semibold text-ink-faint group-hover:text-accent">
                        <ArrowLeft className="h-3.5 w-3.5" />
                        上一章
                      </span>
                      <strong className="font-serif text-[15px] leading-snug font-semibold text-ink">
                        {sectionDisplayTitle(prevSection, sectionIndex - 1)}
                      </strong>
                    </button>
                  ) : (
                    <div />
                  )}

                  {nextSection ? (
                    <button
                      type="button"
                      onClick={() => onOpenSection(bookId, nextSection.id)}
                      className="group flex flex-col items-end gap-1.5 rounded-2xl border border-line bg-paper px-5 py-4 text-right transition-all hover:-translate-y-0.5 hover:border-accent hover:bg-paper-raised cursor-pointer"
                    >
                      <span className="inline-flex items-center gap-1 text-xs font-semibold text-ink-faint group-hover:text-accent">
                        下一章
                        <ArrowRight className="h-3.5 w-3.5" />
                      </span>
                      <strong className="font-serif text-[15px] leading-snug font-semibold text-ink">
                        {sectionDisplayTitle(nextSection, sectionIndex + 1)}
                      </strong>
                    </button>
                  ) : (
                    <div />
                  )}
                </nav>
              )}
            </article>
          )}
        </section>

        {/* Right-Side English Source Inspector */}
        {inspectorVisible && (
          <div className="hidden w-[clamp(310px,28vw,430px)] shrink-0 lg:block">
            <SourceInspector
              block={selectedBlock}
              allBlocks={blocks}
              pinned={sourcePinned}
              onTogglePin={() => setSourcePinned((p) => !p)}
              onClose={() => {
                setSourcePinned(false);
                setSelectedBlockId(null);
              }}
            />
          </div>
        )}
      </div>

      {/* Mobile Bottom Thumb Reading Bar (auto-hides on scroll down) */}
      <nav
        aria-label="移动端阅读工具栏"
        className={cn(
          "fixed inset-x-0 bottom-0 z-30 border-t border-line bg-[var(--header-bg)] pb-[env(safe-area-inset-bottom,0px)] backdrop-blur-md transition-transform duration-200 md:hidden",
          (chromeHidden || Boolean(toolbar) || Boolean(selectedBlock)) &&
            "translate-y-full pointer-events-none",
        )}
      >
        <div className="grid grid-cols-5 items-center px-1.5 py-1.5">
          <button
            type="button"
            onClick={() => setMobileChaptersOpen(true)}
            className="flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium text-ink-soft active:bg-paper-deep/60 cursor-pointer"
          >
            <List className="h-4.5 w-4.5" />
            <span>目录</span>
          </button>

          <AppearancePopover
            prefs={prefs}
            onChange={onUpdatePrefs}
            align="center"
            trigger={
              <button
                type="button"
                className="flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium text-ink-soft active:bg-paper-deep/60 cursor-pointer"
              >
                <Type className="h-4.5 w-4.5" />
                <span>外观</span>
              </button>
            }
          />

          <button
            type="button"
            onClick={() => setAnnotationsOpen(true)}
            className="flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium text-ink-soft active:bg-paper-deep/60 cursor-pointer"
          >
            <StickyNote className="h-4.5 w-4.5" />
            <span>笔记</span>
          </button>

          <button
            type="button"
            onClick={() => setTermsOpen(true)}
            className="flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium text-ink-soft active:bg-paper-deep/60 cursor-pointer"
          >
            <BookMarked className="h-4.5 w-4.5" />
            <span>术语</span>
          </button>

          <button
            type="button"
            onClick={() => {
              if (nextSection) onOpenSection(bookId, nextSection.id);
              else if (prevSection) onOpenSection(bookId, prevSection.id);
            }}
            disabled={!nextSection && !prevSection}
            className="flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium text-ink-soft active:bg-paper-deep/60 disabled:opacity-40 cursor-pointer"
          >
            <span className="text-xs font-semibold tabular-nums text-accent">
              {Math.round(scrollProgress)}%
            </span>
            <span>{nextSection ? "下一章" : "已到章末"}</span>
          </button>
        </div>
      </nav>

      {/* Mobile Bottom-Sheet & iPad Portrait Side-Sheet Source Inspector */}
      {selectedBlock && (
        <div className="lg:hidden">
          <Sheet
            open={Boolean(selectedBlock)}
            onOpenChange={(open) => {
              if (!open) setSelectedBlockId(null);
            }}
          >
            <SheetContent
              side={isMobileViewport ? "bottom" : "right"}
              title="原文对照"
              subtitle={`第 ${selectedBlock.ordinal + 1} 块 · 点击前后段可查看上下文`}
            >
              <SourceInspector
                embedded
                block={selectedBlock}
                allBlocks={blocks}
                pinned={false}
                onTogglePin={() => {}}
                onClose={() => setSelectedBlockId(null)}
              />
            </SheetContent>
          </Sheet>
        </div>
      )}

      {/* Mobile Chapters Sheet */}
      <Sheet open={mobileChaptersOpen} onOpenChange={setMobileChaptersOpen}>
        <SheetContent side="left" title={book?.title || "章节目录"} subtitle="点击章节切换阅读">
          <div className="-mx-4">{renderChapterList(true)}</div>
        </SheetContent>
      </Sheet>

      {/* Floating / Touch-Docked Selection & Annotation Toolbar */}
      {toolbar && (
        <SelectionToolbar
          rect={toolbar.rect}
          mode={toolbar.mode}
          docked={isTouchViewport}
          hasNote={toolbar.mode === "existing" && Boolean(toolbar.annotation.note?.trim())}
          onDismiss={() => {
            setToolbar(null);
            window.getSelection()?.removeAllRanges();
          }}
          onHighlight={
            toolbar.mode === "new"
              ? () => createAnnotationMutation.mutate({ segments: toolbar.segments, note: "" })
              : undefined
          }
          onWriteNote={() => {
            if (toolbar.mode === "new") {
              setEditor({
                mode: "new",
                segments: toolbar.segments,
                quote: toolbar.segments.map((s) => s.selected_text).join("\n\n"),
              });
            } else {
              setEditor({ mode: "edit", annotation: toolbar.annotation });
            }
            setToolbar(null);
          }}
          onDelete={
            toolbar.mode === "existing"
              ? () => deleteAnnotationMutation.mutate(toolbar.annotation.id)
              : undefined
          }
        />
      )}

      {/* Annotation Note Dialog */}
      <AnnotationEditorDialog
        open={Boolean(editor)}
        quote={
          editor ? (editor.mode === "new" ? editor.quote : editor.annotation.selected_text) : ""
        }
        initialNote={editor && editor.mode === "edit" ? editor.annotation.note || "" : ""}
        isEdit={editor?.mode === "edit"}
        saving={createAnnotationMutation.isPending || updateAnnotationMutation.isPending}
        onOpenChange={(open) => {
          if (!open) setEditor(null);
        }}
        onSave={(note) => {
          if (!editor) return;
          if (editor.mode === "new") {
            createAnnotationMutation.mutate({ segments: editor.segments, note });
          } else {
            updateAnnotationMutation.mutate({ id: editor.annotation.id, note });
          }
        }}
      />

      {/* Annotations & Terms Drawers */}
      <AnnotationsDrawer
        open={annotationsOpen}
        bookId={bookId}
        sections={sections}
        onOpenChange={setAnnotationsOpen}
        onJump={handleJumpAnnotation}
        onEdit={(ann) => setEditor({ mode: "edit", annotation: ann })}
      />

      <TermsDrawer open={termsOpen} bookId={bookId} onOpenChange={setTermsOpen} />
    </div>
  );
}
