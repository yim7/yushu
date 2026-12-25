import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  Download,
  Loader2,
  Pause,
  Play,
  Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { useToast } from "@/components/ToastRegion";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import {
  blockCountLabels,
  formatNumber,
  roleLabel,
  sectionDisplayTitle,
  sourceFormatLabel,
  translationStatusInfo,
} from "@/lib/format";
import { getBookProgress } from "@/lib/progress";
import type { BookAnalysis, Job, ReaderPrefs, TermCandidate } from "@/lib/types";

interface BookPageProps {
  bookId: string;
  prefs: ReaderPrefs;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onGoLibrary: () => void;
  onOpenSection: (bookId: string, sectionId: string) => void;
}

export function BookPage({
  bookId,
  prefs,
  onUpdatePrefs,
  onGoLibrary,
  onOpenSection,
}: BookPageProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();
  const contentsRef = useRef<HTMLElement | null>(null);
  const [analysisJobId, setAnalysisJobId] = useState<string | null>(null);
  const [analysisExpanded, setAnalysisExpanded] = useState<boolean>(false);
  const [termDrafts, setTermDrafts] = useState<Record<string, string>>({});

  const bookQuery = useQuery({
    queryKey: ["book", bookId],
    queryFn: () => api.getBook(bookId),
    refetchInterval: (query) => {
      const status = query.state.data?.translation_job?.status;
      return status === "queued" || status === "running" ? 2500 : false;
    },
  });

  const progressQuery = useQuery({
    queryKey: ["book-progress", bookId],
    queryFn: () => api.getReadingProgress(bookId),
    enabled: Boolean(bookId),
  });

  const analysisJobQuery = useQuery({
    queryKey: ["job", analysisJobId],
    queryFn: () => api.getJob(analysisJobId!),
    enabled: Boolean(analysisJobId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (!status || status === "queued" || status === "running") return 2000;
      return false;
    },
  });

  useEffect(() => {
    const job = analysisJobQuery.data;
    if (!job) return;
    if (job.status === "completed") {
      setAnalysisJobId(null);
      setAnalysisExpanded(true);
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("整书翻译前分析已完成，请审阅术语候选。");
    } else if (job.status === "failed") {
      setAnalysisJobId(null);
      pushToast(job.error || "整书分析失败。", "error");
    }
  }, [analysisJobQuery.data, bookId, pushToast, queryClient]);

  const confirmMutation = useMutation({
    mutationFn: () => api.confirmStructure(bookId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("目录结构已确认。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const recommendMutation = useMutation({
    mutationFn: () => api.recommendSample(bookId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("样章已推荐，可以先检查该章的译文体验。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const startAnalysisMutation = useMutation({
    mutationFn: () => api.startBookAnalysis(bookId),
    onSuccess: (job) => {
      setAnalysisJobId(job.id);
      pushToast("整书翻译前分析已启动。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const saveCandidateMutation = useMutation({
    mutationFn: ({ id, target }: { id: string; target: string }) =>
      api.saveTermCandidate(id, target),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("候选译法已保存。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const confirmCandidateMutation = useMutation({
    mutationFn: ({ id, target }: { id: string; target?: string }) =>
      api.confirmTermCandidate(id, target),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("术语已确认加入账本。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const confirmAllMutation = useMutation({
    mutationFn: (candidates: Array<{ id: string; target_term: string }>) =>
      api.confirmAllTermCandidates(bookId, candidates),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("全部待定术语已确认。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const pauseJobMutation = useMutation({
    mutationFn: (jobId: string) => api.pauseJob(jobId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("已登记在本章完成后暂停。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const resumeJobMutation = useMutation({
    mutationFn: (jobId: string) => api.resumeJob(jobId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book", bookId] });
      pushToast("整书翻译已恢复。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  if (bookQuery.isLoading) {
    return (
      <div className="min-h-screen">
        <AppHeader
          prefs={prefs}
          onUpdatePrefs={onUpdatePrefs}
          onGoLibrary={onGoLibrary}
        />
        <main className="grid min-h-[70vh] place-items-center text-sm text-ink-faint">
          <div className="flex items-center gap-2">
            <Loader2 className="h-4 w-4 animate-spin text-accent" />
            正在读取书籍结构…
          </div>
        </main>
      </div>
    );
  }

  if (bookQuery.isError || !bookQuery.data) {
    return (
      <div className="min-h-screen">
        <AppHeader
          prefs={prefs}
          onUpdatePrefs={onUpdatePrefs}
          onGoLibrary={onGoLibrary}
        />
        <main className="mx-auto max-w-lg px-6 py-20 text-center">
          <p className="font-serif text-xl font-semibold text-ink">无法加载本书</p>
          <p className="mt-2 text-sm text-ink-soft">
            {(bookQuery.error as Error)?.message || "书籍不存在或服务暂时不可用。"}
          </p>
          <div className="mt-6 flex justify-center gap-2">
            <Button variant="primary" onClick={() => bookQuery.refetch()}>
              重试
            </Button>
            <Button variant="secondary" onClick={onGoLibrary}>
              返回书架
            </Button>
          </div>
        </main>
      </div>
    );
  }

  const { book, sections, analysis, translation_job: bookJob, epub_export: epubExport } =
    bookQuery.data;
  const confirmed = Boolean(book.structure_confirmed);
  const translatedSections = sections.filter((s) => s.translation_status === "translated").length;
  const firstBodySection = sections.find((s) => s.role === "body") || sections[0];
  const localProgress = getBookProgress(book.id);
  const effectiveSectionId = progressQuery.data?.section_id || localProgress?.sectionId || null;
  const resumeSection = effectiveSectionId
    ? sections.find((s) => s.id === effectiveSectionId) || null
    : null;
  const primaryReadSection = resumeSection || firstBodySection;
  const sampleSection = sections.find(
    (s) => s.is_recommended || s.id === book.sample_section_id,
  );
  const bookCompleted =
    epubExport.ready && !["queued", "running", "paused", "failed"].includes(bookJob?.status || "");
  const format = sourceFormatLabel(book.filename);
  const analysisRunning = Boolean(
    analysisJobId &&
      (!analysisJobQuery.data || ["queued", "running"].includes(analysisJobQuery.data.status)),
  );
  const pendingCandidates = (analysis?.candidates || []).filter((c) => c.status === "pending");

  return (
    <div className="min-h-screen">
      <AppHeader
        book={book}
        prefs={prefs}
        onUpdatePrefs={onUpdatePrefs}
        onGoLibrary={onGoLibrary}
      />

      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-[1200px] px-5 pt-7 pb-24 sm:px-10"
      >
        {/* Editorial Book Hero */}
        <section className="mb-6 grid items-center gap-7 rounded-3xl border border-line bg-[var(--card-surface)] p-6 shadow-[var(--shadow-sm)] md:grid-cols-[152px_1fr] sm:p-8">
          <div
            aria-hidden="true"
            className="relative hidden aspect-[3/4] overflow-hidden rounded-[4px_12px_12px_4px] border border-line bg-gradient-to-br from-paper-raised to-paper-soft shadow-[0_12px_28px_rgba(35,28,18,0.12)] md:grid"
          >
            <span className="absolute inset-y-0 left-0 w-2 bg-accent" />
            <div className="flex flex-col justify-between p-4 pl-5">
              <span className="text-[10px] font-bold tracking-[0.12em] text-ink-faint uppercase">
                {(book.language || "EN").toUpperCase()} · {format}
              </span>
              <strong className="line-clamp-4 font-serif text-[15px] leading-snug font-semibold text-ink">
                {book.title}
              </strong>
              <span className="truncate text-[11px] text-ink-soft">
                {book.author || "作者未知"}
              </span>
            </div>
          </div>

          <div className="min-w-0">
            <p className="mb-2 text-[11px] font-bold tracking-[0.16em] text-accent uppercase">
              {bookCompleted
                ? "Ready to Read"
                : confirmed
                  ? "Structure Confirmed"
                  : "Check Before Translating"}
            </p>
            <h1 className="font-serif text-2xl leading-tight font-semibold text-ink sm:text-4xl">
              {book.title || "未命名书籍"}
            </h1>
            <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-ink-soft">
              <span>{book.author || "作者未知"}</span>
              <span className="h-1 w-1 rounded-full bg-line" aria-hidden="true" />
              <span>{formatNumber(sections.length)} 个目录项</span>
              <span className="h-1 w-1 rounded-full bg-line" aria-hidden="true" />
              <span>
                已译 {formatNumber(translatedSections)} / {formatNumber(sections.length)} 章
              </span>
            </div>

            <div className="mt-5 flex flex-wrap items-center gap-2.5">
              {bookCompleted && primaryReadSection ? (
                <Button
                  variant="primary"
                  onClick={() => onOpenSection(book.id, primaryReadSection.id)}
                >
                  <BookOpen className="h-4 w-4" />
                  {resumeSection ? "继续阅读" : "开始阅读"}
                </Button>
              ) : confirmed ? (
                <Button
                  variant="primary"
                  disabled={recommendMutation.isPending}
                  onClick={() => recommendMutation.mutate()}
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  {sampleSection ? "重新推荐样章" : "推荐样章"}
                </Button>
              ) : (
                <Button
                  variant="primary"
                  disabled={confirmMutation.isPending}
                  onClick={() => confirmMutation.mutate()}
                >
                  <Check className="h-4 w-4" />
                  确认目录结构
                </Button>
              )}

              {!bookCompleted && (resumeSection || translatedSections > 0) && primaryReadSection && (
                <Button
                  variant="secondary"
                  onClick={() => onOpenSection(book.id, primaryReadSection.id)}
                >
                  <BookOpen className="h-3.5 w-3.5" />
                  {resumeSection ? "继续阅读" : "阅读已译章节"}
                </Button>
              )}

              {epubExport.ready ? (
                <Button variant="secondary" asChild>
                  <a href={`/api/books/${encodeURIComponent(book.id)}/export.epub`} download>
                    <Download className="h-3.5 w-3.5" />
                    导出 EPUB
                  </a>
                </Button>
              ) : (
                <Button
                  variant="secondary"
                  disabled
                  title={epubExport.reason || "当前书籍暂不能导出"}
                >
                  <Download className="h-3.5 w-3.5" />
                  导出 EPUB
                </Button>
              )}

              <Button
                variant="secondary"
                onClick={() => contentsRef.current?.scrollIntoView({ behavior: "smooth" })}
              >
                查看目录
              </Button>

              <Button variant="quiet" onClick={onGoLibrary}>
                <ArrowLeft className="h-3.5 w-3.5" />
                返回书架
              </Button>
            </div>
          </div>
        </section>

        {/* Compact Status / Active Workflow Strip */}
        {bookCompleted ? (
          <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-line bg-[var(--card-surface)] px-5 py-3.5">
            <div className="flex flex-wrap items-center gap-3">
              <Badge tone="ready" dot>
                全书翻译已完成（100%）
              </Badge>
              <span className="text-xs text-ink-soft">
                共 {formatNumber(sections.length)} 章均已就绪，可直接阅读或导出中文 EPUB 3。
              </span>
            </div>
            {analysis && (
              <Button
                variant="quiet"
                size="xs"
                onClick={() => setAnalysisExpanded((v) => !v)}
              >
                <span>
                  整书分析与术语（{formatNumber((analysis.candidates || []).length)} 条）
                </span>
                <ChevronDown
                  className={cn(
                    "h-3.5 w-3.5 transition-transform",
                    analysisExpanded && "rotate-180",
                  )}
                />
              </Button>
            )}
          </div>
        ) : (
          <div className="mb-5 space-y-4">
            <div
              className={cn(
                "flex items-center gap-2.5 rounded-2xl border px-4 py-3 text-sm",
                confirmed
                  ? "border-jade/30 bg-jade-wash text-jade"
                  : "border-line bg-paper-raised text-ink-soft",
              )}
            >
              <span>{confirmed ? "✓" : "!"}</span>
              <span>
                {confirmed
                  ? "目录结构已确认。可运行整书分析、确认核心术语并先审阅样章。"
                  : "请先核对下方章节顺序、正文范围与特殊内容，确认无误后再开始翻译。"}
              </span>
            </div>

            {bookJob && (
              <BookJobCard
                job={bookJob}
                sections={sections}
                pausing={pauseJobMutation.isPending}
                resuming={resumeJobMutation.isPending}
                onPause={() => pauseJobMutation.mutate(bookJob.id)}
                onResume={() => resumeJobMutation.mutate(bookJob.id)}
              />
            )}

            {sampleSection && (
              <section className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-accent/25 bg-accent-wash/60 px-5 py-4">
                <div>
                  <p className="text-xs font-semibold text-accent">推荐样章</p>
                  <p className="mt-0.5 font-serif text-base font-semibold text-ink">
                    {sectionDisplayTitle(sampleSection)}
                  </p>
                  {sampleSection.recommendation_reason && (
                    <p className="mt-1 text-xs text-ink-soft">
                      {sampleSection.recommendation_reason}
                    </p>
                  )}
                </div>
                <Button
                  variant="primary"
                  size="sm"
                  onClick={() => onOpenSection(book.id, sampleSection.id)}
                >
                  打开样章
                  <ArrowRight className="h-3.5 w-3.5" />
                </Button>
              </section>
            )}
          </div>
        )}

        {/* Analysis & Term Candidates Panel */}
        {!analysis && !bookCompleted ? (
          <section className="mb-6 flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-[var(--card-surface)] px-5 py-4">
            <div>
              <p className="text-[11px] font-bold tracking-[0.14em] text-accent uppercase">
                Translation Preflight
              </p>
              <h2 className="mt-0.5 font-serif text-lg font-semibold text-ink">
                整书翻译前分析
              </h2>
              <p className="mt-0.5 text-xs text-ink-soft">
                采样分析文体、风险与核心术语，供整书翻译统一沿用。
              </p>
            </div>
            <Button
              variant="primary"
              size="sm"
              disabled={!confirmed || analysisRunning || startAnalysisMutation.isPending}
              onClick={() => startAnalysisMutation.mutate()}
            >
              {analysisRunning ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  分析中…
                </>
              ) : (
                "分析全书"
              )}
            </Button>
          </section>
        ) : analysis && (!bookCompleted || analysisExpanded) ? (
          <AnalysisPanel
            analysis={analysis}
            pendingCandidates={pendingCandidates}
            termDrafts={termDrafts}
            onChangeDraft={(id, val) => setTermDrafts((prev) => ({ ...prev, [id]: val }))}
            onSaveCandidate={(id, target) => saveCandidateMutation.mutate({ id, target })}
            onConfirmCandidate={(id, target) => confirmCandidateMutation.mutate({ id, target })}
            onConfirmAll={() =>
              confirmAllMutation.mutate(
                pendingCandidates.map((c) => ({
                  id: c.id,
                  target_term: (termDrafts[c.id] ?? c.target_term).trim(),
                })),
              )
            }
            busy={
              saveCandidateMutation.isPending ||
              confirmCandidateMutation.isPending ||
              confirmAllMutation.isPending
            }
          />
        ) : null}

        {/* Editorial Table of Contents */}
        <section
          id="book-contents"
          ref={contentsRef}
          tabIndex={-1}
          aria-label="书籍目录"
          className="overflow-hidden rounded-2xl border border-line bg-[var(--card-surface)] shadow-[var(--shadow-sm)]"
        >
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-line text-[11px] font-semibold tracking-wider text-ink-faint uppercase">
                  <th className="px-4 py-3 sm:px-5 sm:py-3.5">目录</th>
                  <th className="hidden px-4 py-3.5 sm:table-cell">范围</th>
                  <th className="hidden px-4 py-3.5 sm:table-cell">长度</th>
                  <th className="hidden px-4 py-3.5 md:table-cell">内容构成</th>
                  <th className="px-3 py-3 sm:px-4 sm:py-3.5">状态</th>
                  <th className="px-3 py-3 text-right sm:px-4 sm:py-3.5">
                    <span className="sr-only">阅读</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sections.map((section, idx) => {
                  const status = translationStatusInfo(section.translation_status);
                  const recommended =
                    section.is_recommended || section.id === book.sample_section_id;
                  const counts = blockCountLabels(section.block_counts);
                  return (
                    <tr
                      key={section.id}
                      onClick={() => onOpenSection(book.id, section.id)}
                      className={cn(
                        "border-b border-line-soft last:border-b-0 transition-colors hover:bg-[var(--hover-tint)] cursor-pointer",
                        recommended && "bg-accent-wash/35",
                      )}
                    >
                      <td className="px-4 py-3.5 sm:px-5">
                        <div className="flex items-start gap-2.5 sm:items-center sm:gap-3">
                          <span className="w-5 shrink-0 pt-0.5 text-xs font-medium tabular-nums text-ink-faint sm:w-6 sm:pt-0">
                            {String(idx + 1).padStart(2, "0")}
                          </span>
                          <div className="min-w-0 flex-1">
                            <span className="font-serif text-[15px] leading-snug font-semibold text-ink">
                              {sectionDisplayTitle(section, idx)}
                            </span>
                            {recommended && (
                              <Badge tone="accent" className="ml-2 align-middle">
                                样章
                              </Badge>
                            )}
                          </div>
                        </div>
                      </td>
                      <td className="hidden px-4 py-3.5 sm:table-cell">
                        <Badge tone="muted">{roleLabel(section.role)}</Badge>
                      </td>
                      <td className="hidden px-4 py-3.5 text-xs tabular-nums text-ink-soft whitespace-nowrap sm:table-cell">
                        {formatNumber(section.word_count)} 词
                      </td>
                      <td className="hidden px-4 py-3.5 md:table-cell">
                        <div className="flex flex-wrap gap-1">
                          {counts.map((c) => (
                            <span
                              key={c}
                              className="rounded-md bg-paper-soft px-1.5 py-0.5 text-[11px] text-ink-faint"
                            >
                              {c}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="px-3 py-3.5 whitespace-nowrap sm:px-4">
                        <Badge tone={status.tone} dot>
                          {status.label}
                        </Badge>
                      </td>
                      <td className="px-3 py-3.5 text-right whitespace-nowrap sm:px-4">
                        <span className="inline-flex items-center gap-1 text-xs font-semibold text-ink-soft">
                          <span className="hidden sm:inline">阅读</span>
                          <ArrowRight className="h-3.5 w-3.5" />
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
  );
}

function BookJobCard({
  job,
  sections,
  pausing,
  resuming,
  onPause,
  onResume,
}: {
  job: Job;
  sections: { id: string; title: string }[];
  pausing: boolean;
  resuming: boolean;
  onPause: () => void;
  onResume: () => void;
}) {
  const running = job.status === "queued" || job.status === "running";
  const paused = job.status === "paused";
  const failed = job.status === "failed";
  const done = job.state?.completed_section_ids?.length || 0;
  const total = job.state?.total_sections || sections.length;
  const current = sections.find((s) => s.id === job.state?.current_section_id);
  const progress = Math.max(0, Math.min(100, Number(job.progress || 0)));

  return (
    <section className="rounded-2xl border border-line bg-[var(--card-surface)] p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-[11px] font-bold tracking-[0.14em] text-accent uppercase">
            Full Book Translation
          </p>
          <h2 className="mt-0.5 font-serif text-xl font-semibold text-ink">
            {running ? "整书翻译进行中" : paused ? "整书翻译已暂停" : "整书翻译中断"}
          </h2>
          <p className="mt-1 text-xs text-ink-soft">
            已完成 {done} / {total} 章{current ? ` · 当前：${current.title}` : ""}
          </p>
        </div>
        <Badge tone={failed ? "danger" : running ? "amber" : "muted"}>{progress}%</Badge>
      </div>

      <div className="mt-4 h-2 overflow-hidden rounded-full bg-paper-deep">
        <div
          className="h-full rounded-full bg-accent transition-all duration-300"
          style={{ width: `${progress}%` }}
        />
      </div>

      {failed && job.error && (
        <div className="mt-3 rounded-xl border border-danger/30 bg-accent-wash px-3.5 py-2.5 text-xs text-danger">
          {job.error}
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-2">
        {running && (
          <Button
            variant="secondary"
            size="sm"
            disabled={pausing || Boolean(job.pause_requested)}
            onClick={onPause}
          >
            <Pause className="h-3.5 w-3.5" />
            {job.pause_requested ? "等待本章完成…" : "本章完成后暂停"}
          </Button>
        )}
        {(paused || failed) && (
          <Button variant="primary" size="sm" disabled={resuming} onClick={onResume}>
            <Play className="h-3.5 w-3.5" />
            {failed ? "从失败章节恢复" : "继续整书翻译"}
          </Button>
        )}
      </div>
    </section>
  );
}

function AnalysisPanel({
  analysis,
  pendingCandidates,
  termDrafts,
  onChangeDraft,
  onSaveCandidate,
  onConfirmCandidate,
  onConfirmAll,
  busy,
}: {
  analysis: BookAnalysis;
  pendingCandidates: TermCandidate[];
  termDrafts: Record<string, string>;
  onChangeDraft: (id: string, val: string) => void;
  onSaveCandidate: (id: string, target: string) => void;
  onConfirmCandidate: (id: string, target?: string) => void;
  onConfirmAll: () => void;
  busy: boolean;
}) {
  const candidates = analysis.candidates || [];
  return (
    <section className="mb-6 space-y-5 rounded-2xl border border-line bg-[var(--card-surface)] p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-[11px] font-bold tracking-[0.14em] text-accent uppercase">
            Book Analysis · v{analysis.revision || 1}
          </p>
          <h2 className="mt-0.5 font-serif text-xl font-semibold text-ink">
            整书翻译前分析与术语决策
          </h2>
          {analysis.summary && (
            <p className="mt-2 max-w-3xl text-sm leading-relaxed text-ink-soft">
              {analysis.summary}
            </p>
          )}
        </div>
        {pendingCandidates.length > 0 && (
          <Button variant="primary" size="sm" disabled={busy} onClick={onConfirmAll}>
            <Check className="h-3.5 w-3.5" />
            确认全部 {pendingCandidates.length} 条待定术语
          </Button>
        )}
      </div>

      {candidates.length > 0 && (
        <div className="grid gap-2.5 md:grid-cols-2">
          {candidates.map((c) => {
            const pending = c.status === "pending";
            const draft = termDrafts[c.id] ?? c.target_term;
            return (
              <article
                key={c.id}
                className="flex flex-col justify-between gap-2.5 rounded-xl border border-line-soft bg-paper-raised p-3.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span lang="en" className="font-serif font-semibold text-ink">
                      {c.source_term}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5 text-ink-faint" />
                    {pending ? (
                      <Input
                        value={draft}
                        onChange={(e) => onChangeDraft(c.id, e.target.value)}
                        className="h-8 w-40 text-xs font-semibold"
                        aria-label={`${c.source_term} 的候选译法`}
                      />
                    ) : (
                      <span className="font-semibold text-accent">{c.target_term}</span>
                    )}
                  </div>
                  {!pending && <Badge tone="ready">已确认</Badge>}
                </div>

                {c.note && <p className="text-xs leading-relaxed text-ink-faint">{c.note}</p>}

                {pending && (
                  <div className="flex justify-end gap-2 pt-1">
                    <Button
                      variant="secondary"
                      size="xs"
                      disabled={busy}
                      onClick={() => onSaveCandidate(c.id, draft)}
                    >
                      保存
                    </Button>
                    <Button
                      variant="primary"
                      size="xs"
                      disabled={busy}
                      onClick={() => onConfirmCandidate(c.id, draft)}
                    >
                      确认采用
                    </Button>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
