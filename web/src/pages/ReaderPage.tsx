import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  Clock3,
  CornerUpLeft,
  Loader2,
  RefreshCw,
  SlidersHorizontal,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnnotationEditorDialog } from "@/components/AnnotationEditorDialog";
import { AnnotationsDrawer } from "@/components/AnnotationsDrawer";
import { ReaderBlocks } from "@/components/ReaderBlock";
import { ChapterList } from "@/components/reader/ChapterList";
import { FootnotePreviewCard } from "@/components/reader/FootnotePreviewCard";
import { ReaderHeader } from "@/components/reader/ReaderHeader";
import { ReaderMobileBar } from "@/components/reader/ReaderMobileBar";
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
import {
  estimateReadingMinutes,
  extractChapterHeadings,
  remainingLabel,
} from "@/lib/reading";
import {
  COARSE_POINTER_QUERY,
  PHONE_QUERY,
  WIDE_QUERY,
  useMediaQuery,
} from "@/lib/useMediaQuery";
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

interface FootnotePreviewState {
  block: SourceBlock;
  label: string;
  rect: DOMRect;
}

/** 点击这些元素时不切换手机端沉浸模式（它们有自己的交互）。 */
const INTERACTIVE_SELECTOR =
  ".reader-block, button, a, input, textarea, figure, pre, table, math, [role='toolbar'], [role='dialog'], .reader-doc-title.is-selectable";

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

function isEditableTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return Boolean(el.closest("input, textarea, select, [contenteditable='true'], [role='dialog']"));
}

function ReaderSkeleton() {
  return (
    <div className="reader-prose" aria-busy="true" aria-label="正在打开章节">
      <div className="reader-doc-head animate-pulse">
        <div className="mb-4 h-3 w-24 rounded bg-paper-deep" />
        <div className="mb-3 h-8 w-3/4 rounded bg-paper-deep" />
        <div className="h-3 w-1/2 rounded bg-paper-soft" />
      </div>
      <div className="animate-pulse space-y-7">
        {[0, 1, 2].map((p) => (
          <div key={p} className="space-y-3">
            <div className="h-4 rounded bg-paper-soft" />
            <div className="h-4 rounded bg-paper-soft" />
            <div className="h-4 rounded bg-paper-soft" />
            <div className="h-4 w-2/3 rounded bg-paper-soft" />
          </div>
        ))}
      </div>
    </div>
  );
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

  const isPhone = useMediaQuery(PHONE_QUERY);
  const isWide = useMediaQuery(WIDE_QUERY, true);
  const isCoarse = useMediaQuery(COARSE_POINTER_QUERY);
  /** 触摸设备上划词工具栏与脚注预览停靠底部，避开系统原生选区菜单。 */
  const dockFloating = isCoarse || !isWide;

  const mainScrollRef = useRef<HTMLElement | null>(null);
  const progressTimerRef = useRef<number | null>(null);
  const serverProgressTimerRef = useRef<number | null>(null);
  const selectionTimerRef = useRef<number | null>(null);
  const scrollFrameRef = useRef<number | null>(null);
  const restoredSectionRef = useRef<string | null>(null);
  const lastScrollTopRef = useRef(0);
  const [scrollProgress, setScrollProgress] = useState(0);
  const [activeHeadingId, setActiveHeadingId] = useState<string | null>(null);
  const [chromeHidden, setChromeHidden] = useState(false);
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(null);
  const [sourcePinned, setSourcePinned] = useState(false);
  const [flashedBlockId, setFlashedBlockId] = useState<string | null>(null);
  const [pendingFocusBlockId, setPendingFocusBlockId] = useState<string | null>(null);
  const [footnotePreview, setFootnotePreview] = useState<FootnotePreviewState | null>(null);
  const [returnScrollTop, setReturnScrollTop] = useState<number | null>(null);

  const [chaptersDrawerOpen, setChaptersDrawerOpen] = useState(false);
  const [annotationsOpen, setAnnotationsOpen] = useState(false);
  const [termsOpen, setTermsOpen] = useState(false);

  const [toolbar, setToolbar] = useState<ToolbarState | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [sectionJobId, setSectionJobId] = useState<string | null>(null);

  useEffect(() => {
    document.body.classList.add("is-reading");
    return () => {
      document.body.classList.remove("is-reading");
      if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
      if (serverProgressTimerRef.current) window.clearTimeout(serverProgressTimerRef.current);
      if (selectionTimerRef.current) window.clearTimeout(selectionTimerRef.current);
      if (scrollFrameRef.current) window.cancelAnimationFrame(scrollFrameRef.current);
    };
  }, []);

  // 切换章节时重置本章临时状态
  useEffect(() => {
    setSelectedBlockId(null);
    setToolbar(null);
    setFootnotePreview(null);
    setReturnScrollTop(null);
    setActiveHeadingId(null);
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

  const blocks = useMemo(() => sectionQuery.data?.blocks || [], [sectionQuery.data]);
  const currentBlockIds = useMemo(() => new Set(blocks.map((b) => b.id)), [blocks]);
  const annotations = useMemo(() => sectionQuery.data?.annotations || [], [sectionQuery.data]);
  const sections = bookQuery.data?.sections || [];
  const book = bookQuery.data?.book || null;
  const listedSection = sections.find((s) => s.id === sectionId) || null;
  const section =
    listedSection || sectionQuery.data?.section
      ? ({ ...listedSection, ...sectionQuery.data?.section } as NonNullable<typeof listedSection>)
      : null;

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
  const chapterHeadings = useMemo(() => extractChapterHeadings(bodyBlocks), [bodyBlocks]);
  const readingMinutes = useMemo(() => estimateReadingMinutes(blocks), [blocks]);

  const scrollToBlock = useCallback((blockId: string) => {
    const el = document.getElementById(`block-${blockId}`);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlashedBlockId(blockId);
    window.setTimeout(() => {
      setFlashedBlockId((curr) => (curr === blockId ? null : curr));
    }, 1600);
  }, []);

  const handleJumpFootnoteWithReturn = useCallback(
    (noteBlockId: string) => {
      const container = mainScrollRef.current;
      if (container) setReturnScrollTop(container.scrollTop);
      setFootnotePreview(null);
      scrollToBlock(noteBlockId);
    },
    [scrollToBlock],
  );

  const handlePreviewFootnote = useCallback(
    (noteBlockId: string, anchorEl: HTMLElement, label: string) => {
      const noteBlock = blocks.find((b) => b.id === noteBlockId);
      if (!noteBlock) {
        handleJumpFootnoteWithReturn(noteBlockId);
        return;
      }
      setToolbar(null);
      setFootnotePreview({
        block: noteBlock,
        label,
        rect: anchorEl.getBoundingClientRect(),
      });
    },
    [blocks, handleJumpFootnoteWithReturn],
  );

  // 跨章跳转笔记后定位目标段落，或恢复上次阅读位置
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
        let restored = false;
        if (saved.blockId) {
          const el = document.getElementById(`block-${saved.blockId}`);
          if (el && el.offsetTop > 240) {
            el.scrollIntoView({ behavior: "auto", block: "start" });
            restored = true;
          }
        }
        if (!restored) {
          const max = Math.max(0, container.scrollHeight - container.clientHeight);
          if (max > 0 && saved.scrollRatio > 0.02) {
            container.scrollTop = Math.round(max * saved.scrollRatio);
            restored = true;
          }
        }
        if (restored) pushToast("已回到上次读到的位置。");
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
    pushToast,
    scrollToBlock,
    sectionId,
    sectionQuery.isLoading,
  ]);

  const overlayOpen =
    Boolean(editor) || annotationsOpen || termsOpen || chaptersDrawerOpen;

  const goPrev = useCallback(() => {
    if (prevSection) onOpenSection(bookId, prevSection.id);
  }, [bookId, onOpenSection, prevSection]);
  const goNext = useCallback(() => {
    if (nextSection) onOpenSection(bookId, nextSection.id);
  }, [bookId, nextSection, onOpenSection]);

  // Esc 收起浮层；← / → 翻章；[ 切换目录；B 切换双语；iPadOS 友好的防抖选区监听
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (footnotePreview) setFootnotePreview(null);
        else if (toolbar) setToolbar(null);
        else if (returnScrollTop !== null) setReturnScrollTop(null);
        else if (selectedBlockId && !sourcePinned) setSelectedBlockId(null);
        return;
      }
      if (
        event.altKey ||
        event.metaKey ||
        event.ctrlKey ||
        overlayOpen ||
        isEditableTarget(event.target)
      ) {
        return;
      }
      if (
        (event.key === "ArrowLeft" || event.key === "ArrowRight") &&
        !event.shiftKey &&
        !window.getSelection()?.toString()
      ) {
        event.preventDefault();
        if (event.key === "ArrowLeft") goPrev();
        else goNext();
        return;
      }
      if (event.key === "[" && !event.shiftKey) {
        event.preventDefault();
        if (isWide) onUpdatePrefs({ sidebarCollapsed: !prefs.sidebarCollapsed });
        else setChaptersDrawerOpen((v) => !v);
        return;
      }
      if ((event.key === "b" || event.key === "B") && !window.getSelection()?.toString()) {
        event.preventDefault();
        onUpdatePrefs({ bilingualInline: !prefs.bilingualInline });
      }
    };
    const onSelectionChange = () => {
      if (overlayOpen) return;
      if (selectionTimerRef.current) window.clearTimeout(selectionTimerRef.current);
      selectionTimerRef.current = window.setTimeout(() => {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed || !sel.toString().trim()) {
          setToolbar((curr) => (curr?.mode === "new" ? null : curr));
          return;
        }
        const captured = captureSelectionSegments(sel, blocks);
        if (captured) {
          setFootnotePreview(null);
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
  }, [
    blocks,
    footnotePreview,
    goNext,
    goPrev,
    isWide,
    onUpdatePrefs,
    overlayOpen,
    prefs.bilingualInline,
    prefs.sidebarCollapsed,
    returnScrollTop,
    selectedBlockId,
    sourcePinned,
    toolbar,
  ]);

  const handleProsePointerUp = useCallback(() => {
    window.setTimeout(() => {
      const captured = captureSelectionSegments(window.getSelection(), blocks);
      if (captured) {
        setFootnotePreview(null);
        setToolbar({ mode: "new", segments: captured.segments, rect: captured.rect });
      }
    }, 60);
  }, [blocks]);

  // 手机：轻点正文留白处切换沉浸模式（隐藏 / 显示上下工具栏）
  const handleProseClick = useCallback(
    (event: React.MouseEvent<HTMLElement>) => {
      if (!isPhone) return;
      const target = event.target as HTMLElement;
      if (target.closest(INTERACTIVE_SELECTOR)) return;
      if (window.getSelection()?.toString().trim()) return;
      setChromeHidden((hidden) => !hidden);
    },
    [isPhone],
  );

  const handleSelectBlock = useCallback(
    (block: SourceBlock) => {
      setToolbar(null);
      setFootnotePreview(null);
      setSelectedBlockId((curr) => (curr === block.id && isWide ? null : block.id));
    },
    [isWide],
  );

  const handleStepInspectorBlock = useCallback(
    (nextBlock: SourceBlock) => {
      setSelectedBlockId(nextBlock.id);
      scrollToBlock(nextBlock.id);
    },
    [scrollToBlock],
  );

  const handleClickAnnotation = useCallback(
    (annotationId: string, anchorEl: HTMLElement) => {
      const ann = annotations.find((a) => a.id === annotationId);
      if (!ann) return;
      setFootnotePreview(null);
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
      setAnnotationsOpen(false);
      if (ann.section_id === sectionId) {
        scrollToBlock(firstBlockId);
      } else {
        setPendingFocusBlockId(firstBlockId);
        onOpenSection(bookId, ann.section_id);
      }
    },
    [bookId, onOpenSection, scrollToBlock, sectionId],
  );

  const persistProgress = useCallback(
    (el: HTMLElement, ratio: number) => {
      if (progressTimerRef.current) window.clearTimeout(progressTimerRef.current);
      progressTimerRef.current = window.setTimeout(() => {
        const containerTop = el.getBoundingClientRect().top + 80;
        let visibleBlockId: string | undefined;
        const nodes = el.querySelectorAll<HTMLElement>("[id^='block-']");
        for (const node of nodes) {
          if (node.getBoundingClientRect().bottom >= containerTop) {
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
        if (serverProgressTimerRef.current) window.clearTimeout(serverProgressTimerRef.current);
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
    },
    [bookId, queryClient, sectionId],
  );

  const handleScroll = useCallback(
    (event: React.UIEvent<HTMLElement>) => {
      const el = event.currentTarget;
      if (scrollFrameRef.current) return;
      scrollFrameRef.current = window.requestAnimationFrame(() => {
        scrollFrameRef.current = null;
        const currentTop = el.scrollTop;
        const max = Math.max(0, el.scrollHeight - el.clientHeight);
        const ratio = max > 0 ? Math.min(1, Math.max(0, currentTop / max)) : 0;
        setScrollProgress(ratio * 100);

        if (chapterHeadings.length > 0) {
          const threshold = el.getBoundingClientRect().top + 132;
          let currentHeading: string | null = null;
          for (const h of chapterHeadings) {
            const node = document.getElementById(`block-${h.id}`);
            if (node && node.getBoundingClientRect().top <= threshold) {
              currentHeading = h.id;
            } else if (node) {
              break;
            }
          }
          setActiveHeadingId(currentHeading);
        }

        if (isPhone) {
          const delta = currentTop - lastScrollTopRef.current;
          if (currentTop < 48 || max - currentTop < 80) setChromeHidden(false);
          else if (delta > 12) setChromeHidden(true);
          else if (delta < -14) setChromeHidden(false);
        }
        lastScrollTopRef.current = currentTop;
        if (!dockFloating) {
          setToolbar((curr) => (curr ? null : curr));
          setFootnotePreview((curr) => (curr ? null : curr));
        }
        persistProgress(el, ratio);
      });
    },
    [chapterHeadings, dockFloating, isPhone, persistProgress],
  );

  const selectedBlock = useMemo(
    () => blocks.find((b) => b.id === selectedBlockId) || null,
    [blocks, selectedBlockId],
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

  const remaining = remainingLabel(readingMinutes, scrollProgress / 100);
  const inspectorVisible = isWide && Boolean(selectedBlock || sourcePinned);
  const phoneChromeHidden = chromeHidden && !toolbar && !selectedBlock && !footnotePreview;

  return (
    <div className="relative flex h-dvh flex-col overflow-hidden bg-paper-raised">
      {/* 手机沉浸模式下仍遮住状态栏区域，避免正文与系统时间重叠 */}
      <div
        aria-hidden="true"
        className="pointer-events-none fixed inset-x-0 top-0 z-50 h-[env(safe-area-inset-top,0px)] bg-paper-raised md:hidden"
      />
      <ReaderHeader
        book={book}
        sectionTitle={translatedHeading}
        prefs={prefs}
        progress={scrollProgress}
        remaining={remaining}
        annotationCount={annotations.length}
        hidden={phoneChromeHidden}
        onUpdatePrefs={onUpdatePrefs}
        onGoLibrary={onGoLibrary}
        onOpenBook={() => onOpenBook(bookId)}
        onOpenChaptersDrawer={() => setChaptersDrawerOpen(true)}
        onOpenAnnotations={() => setAnnotationsOpen(true)}
        onOpenTerms={() => setTermsOpen(true)}
      />

      <div id="main-content" tabIndex={-1} className="flex min-h-0 flex-1 overflow-hidden">
        {/* iPad 横屏 / 桌面（>=1024px）：可收起的常驻目录与章内大纲 */}
        <aside
          aria-label="章节目录"
          aria-hidden={prefs.sidebarCollapsed || undefined}
          className={cn(
            "hidden shrink-0 flex-col overflow-hidden border-line bg-sidebar transition-[width,opacity] duration-300 ease-out lg:flex",
            prefs.sidebarCollapsed ? "w-0 border-r-0 opacity-0" : "w-[276px] border-r opacity-100",
          )}
        >
          <div className="w-[276px] border-b border-line-soft px-5 pt-5 pb-4">
            <h2 className="line-clamp-2 font-serif text-[15px] leading-snug font-semibold text-ink">
              {book?.title || "本书"}
            </h2>
            <div className="mt-2.5 flex items-center gap-2 text-[11px] text-ink-faint">
              <div className="h-1 flex-1 overflow-hidden rounded-full bg-line-soft">
                <div
                  className="h-full rounded-full bg-jade"
                  style={{
                    width: `${sections.length ? (translatedSections / sections.length) * 100 : 0}%`,
                  }}
                />
              </div>
              <span className="tabular-nums">
                {formatNumber(translatedSections)}/{formatNumber(sections.length)} 已译
              </span>
            </div>
          </div>
          <ChapterList
            className="w-[276px] flex-1 overflow-y-auto overscroll-contain"
            sections={sections}
            activeId={sectionId}
            activeHeadings={chapterHeadings}
            activeHeadingId={activeHeadingId}
            onSelect={(id) => onOpenSection(bookId, id)}
            onSelectHeading={scrollToBlock}
          />
          <div className="w-[276px] border-t border-line-soft px-3 py-2.5">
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

        {/* 正文 */}
        <section
          ref={mainScrollRef}
          aria-label="中文译文阅读区"
          onScroll={handleScroll}
          onPointerUp={handleProsePointerUp}
          onClick={handleProseClick}
          className="reader-scroll relative min-w-0 flex-1 overflow-y-auto overscroll-contain bg-paper-raised"
        >
          {sectionQuery.isLoading ? (
            <ReaderSkeleton />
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
            <article className="reader-prose" key={sectionId}>
              <header className="reader-doc-head">
                <p className="reader-eyebrow">
                  {sectionIndex >= 0 && (
                    <span className="tabular-nums">
                      {String(sectionIndex + 1).padStart(2, "0")}
                      <span className="text-ink-faint">
                        {" "}
                        / {String(sections.length).padStart(2, "0")}
                      </span>
                    </span>
                  )}
                  <span aria-hidden="true" className="reader-eyebrow-rule" />
                  <span>{roleLabel(section?.role)}</span>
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

                {section?.title && section.title !== translatedHeading && (
                  <p lang="en" className="reader-doc-subtitle">
                    {section.title}
                  </p>
                )}

                <div className="reader-doc-meta">
                  <span className="inline-flex items-center gap-1">
                    <Clock3 className="h-3.5 w-3.5" aria-hidden="true" />约 {readingMinutes} 分钟
                  </span>
                  {!quietTranslatedMode && (
                    <>
                      <span className="reader-meta-dot" aria-hidden="true" />
                      <Badge tone={status.tone} dot>
                        {status.label}
                      </Badge>
                      <span className="tabular-nums">
                        {formatNumber(translatedCount)} / {formatNumber(translatableCount)} 段
                      </span>
                    </>
                  )}
                  {quietTranslatedMode && (
                    <button
                      type="button"
                      className="reader-meta-action"
                      disabled={
                        bookJobActive || !structureConfirmed || translateSectionMutation.isPending
                      }
                      onClick={() => {
                        if (
                          window.confirm(
                            "重新翻译会覆盖本章当前译文（旧版本保留在修订历史中）。继续？",
                          )
                        ) {
                          translateSectionMutation.mutate();
                        }
                      }}
                    >
                      <RefreshCw className="h-3 w-3" aria-hidden="true" />
                      重新翻译
                    </button>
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

                    <span className="text-xs text-ink-faint">
                      {jobRunning ? "后台翻译中，可继续浏览原文" : "整章翻译，逐段对齐写入"}
                    </span>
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
                  onGoFootnote={handleJumpFootnoteWithReturn}
                  onPreviewFootnote={handlePreviewFootnote}
                />
              ) : (
                <div className="rounded-2xl border border-dashed border-line p-10 text-center text-sm text-ink-faint">
                  这一章没有可显示的正文内容。
                </div>
              )}

              {/* 章末：下一章为主行动，上一章为次要入口 */}
              <footer className="reader-chapter-end" aria-label="章节切换">
                <div className="reader-chapter-ornament" aria-hidden="true">
                  <span />◆<span />
                </div>
                {nextSection ? (
                  <button
                    type="button"
                    onClick={goNext}
                    title="下一章（→）"
                    className="group flex w-full items-center justify-between gap-4 rounded-2xl border border-line bg-paper px-5 py-4 text-left transition-all hover:border-accent/60 hover:shadow-[var(--shadow-sm)] cursor-pointer sm:px-6 sm:py-5"
                  >
                    <span className="min-w-0">
                      <span className="block text-xs font-semibold text-accent">
                        继续阅读 · 下一章
                      </span>
                      <strong className="mt-1 block font-serif text-[17px] leading-snug font-semibold text-ink">
                        {sectionDisplayTitle(nextSection, sectionIndex + 1)}
                      </strong>
                      {nextSection.translation_status !== "translated" && (
                        <span className="mt-1 block text-xs text-ink-faint">
                          尚未翻译，可在该章开始翻译
                        </span>
                      )}
                    </span>
                    <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-accent text-white transition-transform group-hover:translate-x-0.5">
                      <ArrowRight className="h-4.5 w-4.5" />
                    </span>
                  </button>
                ) : (
                  <div className="rounded-2xl border border-dashed border-line px-5 py-6 text-center">
                    <p className="font-serif text-base font-semibold text-ink">全书完</p>
                    <Button
                      variant="secondary"
                      size="sm"
                      className="mt-3"
                      onClick={() => onOpenBook(bookId)}
                    >
                      返回书籍概览
                    </Button>
                  </div>
                )}
                {prevSection && (
                  <button
                    type="button"
                    onClick={goPrev}
                    title="上一章（←）"
                    className="mt-3 inline-flex max-w-full items-center gap-1.5 rounded-full px-3 py-2 text-xs font-medium text-ink-faint transition-colors hover:bg-[var(--hover-tint)] hover:text-ink cursor-pointer"
                  >
                    <ArrowLeft className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">
                      上一章：{sectionDisplayTitle(prevSection, sectionIndex - 1)}
                    </span>
                  </button>
                )}
              </footer>
            </article>
          )}
        </section>

        {/* 宽屏（>=1024px）：右侧原文对照栏 */}
        {inspectorVisible && (
          <div className="w-[clamp(320px,28vw,440px)] shrink-0">
            <SourceInspector
              block={selectedBlock}
              allBlocks={blocks}
              pinned={sourcePinned}
              onSelectBlock={handleStepInspectorBlock}
              onTogglePin={() => setSourcePinned((p) => !p)}
              onClose={() => {
                setSourcePinned(false);
                setSelectedBlockId(null);
              }}
            />
          </div>
        )}
      </div>

      {/* 手机沉浸阅读时的角落进度胶囊：被动提示进度，轻点即唤回工具栏 */}
      {isPhone && phoneChromeHidden && (
        <button
          type="button"
          onClick={() => setChromeHidden(false)}
          aria-label={`当前阅读进度 ${Math.round(scrollProgress)}%，点击显示工具栏`}
          className="anim-pop fixed right-3.5 bottom-[calc(env(safe-area-inset-bottom,0px)+12px)] z-30 inline-flex items-center gap-1.5 rounded-full border border-line bg-paper-raised/90 px-3 py-1.5 text-[11px] font-semibold tabular-nums text-ink-soft shadow-[var(--shadow-sm)] backdrop-blur-md active:scale-95 cursor-pointer"
        >
          <SlidersHorizontal className="h-3 w-3 text-accent" />
          <span>{Math.round(scrollProgress)}%</span>
        </button>
      )}

      {/* 跳至章末脚注后的返回胶囊 */}
      {returnScrollTop !== null && (
        <button
          type="button"
          onClick={() => {
            mainScrollRef.current?.scrollTo({ top: returnScrollTop, behavior: "smooth" });
            setReturnScrollTop(null);
          }}
          className="anim-toolbar-docked fixed left-1/2 bottom-[calc(env(safe-area-inset-bottom,0px)+108px)] z-40 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-line bg-ink px-3.5 py-2 text-xs font-semibold text-paper-raised shadow-[var(--shadow-lg)] transition-opacity hover:opacity-92 md:bottom-6 cursor-pointer"
        >
          <CornerUpLeft className="h-3.5 w-3.5" />
          <span>返回刚才阅读处</span>
        </button>
      )}

      <ReaderMobileBar
        hidden={phoneChromeHidden || Boolean(toolbar) || Boolean(selectedBlock) || Boolean(footnotePreview)}
        prefs={prefs}
        progress={scrollProgress}
        chapterIndex={Math.max(0, sectionIndex)}
        chapterCount={sections.length}
        remaining={remaining}
        hasPrev={Boolean(prevSection)}
        hasNext={Boolean(nextSection)}
        onPrev={goPrev}
        onNext={goNext}
        onUpdatePrefs={onUpdatePrefs}
        onOpenChapters={() => setChaptersDrawerOpen(true)}
        onOpenAnnotations={() => setAnnotationsOpen(true)}
        onOpenTerms={() => setTermsOpen(true)}
      />

      {/* 手机底部抽屉 / iPad 竖屏侧抽屉：中英并列原文对照 */}
      {!isWide && selectedBlock && (
        <Sheet
          open
          onOpenChange={(open) => {
            if (!open) setSelectedBlockId(null);
          }}
        >
          <SheetContent
            side={isPhone ? "bottom" : "right"}
            title="原文核对"
            subtitle="中英逐段对齐 · 可切换上下段或查看修订历史"
          >
            <SourceInspector
              embedded
              block={selectedBlock}
              allBlocks={blocks}
              pinned={false}
              onSelectBlock={handleStepInspectorBlock}
              onTogglePin={() => {}}
              onClose={() => setSelectedBlockId(null)}
            />
          </SheetContent>
        </Sheet>
      )}

      {/* 手机 & iPad 竖屏：章节目录与章内大纲抽屉 */}
      <Sheet open={chaptersDrawerOpen} onOpenChange={setChaptersDrawerOpen}>
        <SheetContent
          side="left"
          title={book?.title || "章节目录"}
          subtitle={`${formatNumber(sections.length)} 章 · ${formatNumber(translatedSections)} 章已译`}
        >
          <ChapterList
            className="-mx-4 -my-2"
            sections={sections}
            activeId={sectionId}
            activeHeadings={chapterHeadings}
            activeHeadingId={activeHeadingId}
            onSelect={(id) => {
              setChaptersDrawerOpen(false);
              onOpenSection(bookId, id);
            }}
            onSelectHeading={(blockId) => {
              setChaptersDrawerOpen(false);
              scrollToBlock(blockId);
            }}
          />
        </SheetContent>
      </Sheet>

      {footnotePreview && (
        <FootnotePreviewCard
          block={footnotePreview.block}
          label={footnotePreview.label}
          rect={footnotePreview.rect}
          docked={dockFloating}
          onJumpToEnd={() => handleJumpFootnoteWithReturn(footnotePreview.block.id)}
          onClose={() => setFootnotePreview(null)}
        />
      )}

      {toolbar && (
        <SelectionToolbar
          rect={toolbar.rect}
          mode={toolbar.mode}
          docked={dockFloating}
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

      <AnnotationsDrawer
        open={annotationsOpen}
        bookId={bookId}
        currentSectionId={sectionId}
        sections={sections}
        onOpenChange={setAnnotationsOpen}
        onJump={handleJumpAnnotation}
        onEdit={(ann) => setEditor({ mode: "edit", annotation: ann })}
      />

      <TermsDrawer
        open={termsOpen}
        bookId={bookId}
        currentSectionBlockIds={currentBlockIds}
        onJumpBlock={scrollToBlock}
        onOpenChange={setTermsOpen}
      />
    </div>
  );
}
