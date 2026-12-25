import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Loader2, Plus, Search, Upload } from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { AppHeader } from "@/components/AppHeader";
import { useToast } from "@/components/ToastRegion";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { formatNumber, sourceFormatLabel } from "@/lib/format";
import { getBookProgress } from "@/lib/progress";
import type { Book, ReaderPrefs } from "@/lib/types";

interface LibraryPageProps {
  prefs: ReaderPrefs;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onOpenBook: (bookId: string) => void;
  onOpenSection?: (bookId: string, sectionId: string) => void;
}

export function LibraryPage({
  prefs,
  onUpdatePrefs,
  onOpenBook,
  onOpenSection,
}: LibraryPageProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();
  const [query, setQuery] = useState("");
  const [dragging, setDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const uploadSectionRef = useRef<HTMLElement | null>(null);

  const booksQuery = useQuery({
    queryKey: ["books"],
    queryFn: api.listBooks,
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => api.uploadBook(file),
    onSuccess: (payload) => {
      queryClient.invalidateQueries({ queryKey: ["books"] });
      pushToast(`《${payload.book.title}》已导入，请检查章节结构。`);
      onOpenBook(payload.book.id);
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const books = booksQuery.data || [];
  const filteredBooks = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return books;
    return books.filter(
      (b) =>
        (b.title || "").toLowerCase().includes(q) ||
        (b.author || "").toLowerCase().includes(q),
    );
  }, [books, query]);

  const handleFile = (file: File | undefined) => {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".epub") && !lower.endsWith(".pdf")) {
      pushToast("目前支持导入 .epub 或文字型 .pdf 文件。", "error");
      return;
    }
    uploadMutation.mutate(file);
  };

  return (
    <div className="min-h-screen">
      <AppHeader
        prefs={prefs}
        onUpdatePrefs={onUpdatePrefs}
        onGoLibrary={() => window.scrollTo({ top: 0, behavior: "smooth" })}
        onFocusUpload={() => {
          uploadSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
          window.setTimeout(() => fileInputRef.current?.click(), 180);
        }}
      />

      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-[1280px] px-4 pt-5 pb-[calc(64px+env(safe-area-inset-bottom,0px))] sm:px-10 sm:pt-10"
      >
        {/* File input kept mounted for both mobile header button & desktop dropzone */}
        <input
          ref={fileInputRef}
          type="file"
          accept=".epub,.pdf,application/epub+zip,application/pdf"
          className="hidden"
          onChange={(e) => {
            handleFile(e.target.files?.[0]);
            e.target.value = "";
          }}
        />

        <section className="mb-10 hidden items-center gap-6 md:grid lg:grid-cols-[1.35fr_0.75fr] lg:gap-12">
          <div>
            <p className="mb-2.5 text-[11px] font-bold tracking-[0.16em] text-accent uppercase">
              Local Bilingual Reader
            </p>
            <h1 className="mb-3 font-serif text-3xl leading-[1.18] font-semibold tracking-tight text-ink sm:text-[42px]">
              读懂原作，不必迁就译文。
            </h1>
            <p className="max-w-xl text-[15px] leading-[1.8] text-ink-soft">
              从真实 EPUB 或文字型 PDF 建立段落级中英对应。默认安静阅读中文，需要核对时，一次点击回到严格对应的英文原文。
            </p>
          </div>

          <section
            ref={uploadSectionRef}
            aria-labelledby="upload-title"
            className="rounded-2xl border border-line bg-[var(--card-surface)] p-4 shadow-[var(--shadow-sm)]"
          >
            <div
              onDragEnter={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={(e) => {
                e.preventDefault();
                setDragging(false);
              }}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                handleFile(e.dataTransfer.files?.[0]);
              }}
              className={cn(
                "flex flex-col items-center justify-center rounded-xl border border-dashed px-5 py-6 text-center transition-colors",
                dragging
                  ? "border-accent bg-accent-wash"
                  : "border-line bg-paper/40",
                uploadMutation.isPending && "pointer-events-none opacity-65",
              )}
            >
              <div className="mb-2.5 grid h-10 w-10 place-items-center rounded-full bg-accent-wash text-accent">
                {uploadMutation.isPending ? (
                  <Loader2 className="h-5 w-5 animate-spin" />
                ) : (
                  <Upload className="h-4 w-4" />
                )}
              </div>
              <p id="upload-title" className="text-sm font-semibold text-ink">
                {uploadMutation.isPending ? "正在验证并解析书籍结构…" : "导入英文 EPUB 或 PDF"}
              </p>
              <p className="mt-1 mb-3.5 text-xs leading-relaxed text-ink-faint">
                仅保存在本机；PDF 需含文字层，扫描版可先用命令行生成 Book IR 导入。
              </p>
              <Button
                variant="primary"
                size="sm"
                disabled={uploadMutation.isPending}
                onClick={() => fileInputRef.current?.click()}
              >
                <Plus className="h-3.5 w-3.5" />
                选择文件
              </Button>
            </div>
          </section>
        </section>

        <section aria-labelledby="shelf-heading">
          <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
            <div>
              <h2 id="shelf-heading" className="font-serif text-2xl font-semibold text-ink">
                你的书架
              </h2>
              <p className="mt-0.5 text-xs text-ink-faint">
                {booksQuery.isLoading
                  ? "正在加载书架…"
                  : books.length > 0
                    ? `本机保存了 ${formatNumber(books.length)} 本书`
                    : "导入一本书开始阅读与翻译"}
              </p>
            </div>

            {books.length > 3 && (
              <div className="relative w-full sm:w-64">
                <Search className="pointer-events-none absolute top-1/2 left-3.5 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="筛选书名或作者…"
                  className="rounded-full pl-9 text-xs"
                  aria-label="筛选书名或作者"
                />
              </div>
            )}
          </div>

          {booksQuery.isError ? (
            <div className="rounded-2xl border border-danger/30 bg-accent-wash p-6 text-sm text-danger">
              加载书架失败：{(booksQuery.error as Error).message}
            </div>
          ) : booksQuery.isLoading ? (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {Array.from({ length: 4 }).map((_, i) => (
                <div
                  key={i}
                  className="h-52 animate-pulse rounded-2xl border border-line-soft bg-paper-raised/60"
                />
              ))}
            </div>
          ) : filteredBooks.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-line bg-paper-raised/50 p-12 text-center">
              <p className="font-serif text-lg font-semibold text-ink">
                {books.length === 0 ? "书架还是空的" : "没有找到匹配的书籍"}
              </p>
              <p className="mt-1.5 text-xs text-ink-faint">
                {books.length === 0
                  ? "拖拽或选择一本英文 EPUB / PDF 开始。"
                  : "试试更换关键词或清空搜索框。"}
              </p>
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
              {filteredBooks.map((book) => (
                <BookCard
                  key={book.id}
                  book={book}
                  onOpen={onOpenBook}
                  onResume={onOpenSection}
                />
              ))}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}

function BookCard({
  book,
  onOpen,
  onResume,
}: {
  book: Book;
  onOpen: (id: string) => void;
  onResume?: (bookId: string, sectionId: string) => void;
}) {
  const format = sourceFormatLabel(book.filename);
  const confirmed = Boolean(book.structure_confirmed);
  const progress = getBookProgress(book.id);
  return (
    <article
      tabIndex={0}
      role="button"
      onClick={() => onOpen(book.id)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onOpen(book.id);
        }
      }}
      aria-label={`打开《${book.title}》`}
      className="group relative flex min-h-[156px] flex-col justify-between overflow-hidden rounded-2xl border border-line bg-[var(--card-surface)] p-4 pl-5 transition-all duration-150 hover:-translate-y-1 hover:border-accent/40 hover:shadow-[var(--shadow-sm)] sm:min-h-[208px] sm:p-5 sm:pl-6 cursor-pointer"
    >
      <span
        aria-hidden="true"
        className="absolute inset-y-0 left-0 w-1 bg-accent/85 transition-all group-hover:w-1.5 group-hover:bg-accent"
      />
      <div>
        <div className="flex items-center justify-between gap-2">
          <p className="text-[10px] font-bold tracking-[0.12em] text-ink-faint uppercase">
            {(book.language || "EN").toUpperCase()} · {format}
          </p>
          {progress && onResume && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onResume(book.id, progress.sectionId);
              }}
              className="inline-flex items-center gap-1 rounded-full bg-accent-wash px-2.5 py-0.5 text-[11px] font-semibold text-accent transition-colors hover:bg-accent hover:text-white cursor-pointer"
            >
              <BookOpen className="h-3 w-3" />
              <span>继续读</span>
            </button>
          )}
        </div>
        <h3 className="mt-2 line-clamp-3 font-serif text-[19px] leading-[1.35] font-semibold text-ink transition-colors group-hover:text-accent">
          {book.title || "未命名书籍"}
        </h3>
        <p className="mt-1.5 truncate text-xs text-ink-soft">
          {book.author || "作者未知"}
        </p>
      </div>

      <div className="mt-5 flex items-center justify-between gap-2 border-t border-line-soft pt-3 text-xs text-ink-faint">
        <span>{formatNumber(book.sections_count)} 个章节</span>
        <Badge tone={confirmed ? "ready" : "muted"} dot>
          {confirmed ? "结构已确认" : "待确认结构"}
        </Badge>
      </div>
    </article>
  );
}
