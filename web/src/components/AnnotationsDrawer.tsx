import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PencilLine, Search, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { useToast } from "@/components/ToastRegion";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { api } from "@/lib/api";
import { cn } from "@/lib/cn";
import { sectionDisplayTitle } from "@/lib/format";
import { PHONE_QUERY, useMediaQuery } from "@/lib/useMediaQuery";
import type { Annotation, SectionSummary } from "@/lib/types";

interface AnnotationsDrawerProps {
  open: boolean;
  bookId: string;
  currentSectionId?: string;
  sections: SectionSummary[];
  onOpenChange: (open: boolean) => void;
  onJump: (annotation: Annotation) => void;
  onEdit: (annotation: Annotation) => void;
}

export function AnnotationsDrawer({
  open,
  bookId,
  currentSectionId,
  sections,
  onOpenChange,
  onJump,
  onEdit,
}: AnnotationsDrawerProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();
  const isPhone = useMediaQuery(PHONE_QUERY);
  const [scope, setScope] = useState<"all" | "section">("all");
  const [query, setQuery] = useState("");

  const annotationsQuery = useQuery({
    queryKey: ["book-annotations", bookId],
    queryFn: () => api.listAnnotations(bookId),
    enabled: open && Boolean(bookId),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) => api.deleteAnnotation(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["book-annotations", bookId] });
      queryClient.invalidateQueries({ queryKey: ["section"] });
      pushToast("标记已删除。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const sectionTitleById = useMemo(
    () => new Map(sections.map((s, idx) => [s.id, sectionDisplayTitle(s, idx)])),
    [sections],
  );

  const list = useMemo(() => annotationsQuery.data || [], [annotationsQuery.data]);
  const sectionCount = useMemo(
    () => (currentSectionId ? list.filter((a) => a.section_id === currentSectionId).length : 0),
    [currentSectionId, list],
  );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return list.filter((ann) => {
      if (scope === "section" && currentSectionId && ann.section_id !== currentSectionId) {
        return false;
      }
      if (!q) return true;
      return (
        ann.selected_text.toLowerCase().includes(q) ||
        (ann.note || "").toLowerCase().includes(q)
      );
    });
  }, [currentSectionId, list, query, scope]);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side={isPhone ? "bottom" : "right"}
        title="标记与笔记"
        subtitle={
          annotationsQuery.isLoading
            ? "正在读取整书笔记…"
            : `整书 ${list.length} 条标记${currentSectionId ? ` · 本章 ${sectionCount} 条` : ""}`
        }
      >
        {annotationsQuery.isLoading ? (
          <p className="text-sm text-ink-faint">读取中…</p>
        ) : list.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-line bg-paper p-8 text-center">
            <p className="font-serif text-base font-semibold text-ink">还没有标记或笔记</p>
            <p className="mt-1.5 text-xs leading-relaxed text-ink-faint">
              在正文中划选任意中文文字，即可高亮保存或写下阅读笔记。
            </p>
          </div>
        ) : (
          <div className="space-y-3.5">
            {(Boolean(currentSectionId) || list.length > 3) && (
              <div className="flex flex-wrap items-center gap-2">
                {currentSectionId && (
                  <div className="inline-flex rounded-full border border-line bg-paper-soft p-0.5 text-xs font-semibold">
                    <button
                      type="button"
                      onClick={() => setScope("all")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        scope === "all" ? "bg-paper-raised text-ink shadow-2xs" : "text-ink-faint",
                      )}
                    >
                      整书 ({list.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setScope("section")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        scope === "section"
                          ? "bg-paper-raised text-ink shadow-2xs"
                          : "text-ink-faint",
                      )}
                    >
                      本章 ({sectionCount})
                    </button>
                  </div>
                )}
                {list.length > 3 && (
                  <div className="relative min-w-[160px] flex-1">
                    <Search className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                    <Input
                      type="search"
                      value={query}
                      onChange={(e) => setQuery(e.target.value)}
                      placeholder="搜索摘录或笔记…"
                      aria-label="搜索笔记"
                      className="h-8.5 rounded-full pl-8.5 text-xs"
                    />
                  </div>
                )}
              </div>
            )}

            {filtered.length === 0 ? (
              <p className="py-8 text-center text-xs text-ink-faint">
                {scope === "section" && !query ? "本章还没有标记或笔记。" : "没有匹配的标记或笔记。"}
              </p>
            ) : (
              <div className="space-y-3">
                {filtered.map((ann) => {
                  const title = sectionTitleById.get(ann.section_id) || ann.section_title || "章节";
                  return (
                    <article
                      key={ann.id}
                      className="overflow-hidden rounded-2xl border border-line bg-paper-raised"
                    >
                      <button
                        type="button"
                        onClick={() => {
                          onOpenChange(false);
                          onJump(ann);
                        }}
                        className="grid w-full gap-1.5 bg-amber-wash px-4 py-3.5 text-left transition-opacity hover:opacity-90 cursor-pointer"
                      >
                        <span className="font-serif text-[15px] leading-relaxed font-semibold text-ink whitespace-pre-wrap">
                          {ann.selected_text}
                        </span>
                        <div className="flex items-center justify-between gap-2 text-[11px] text-ink-faint">
                          <span className="truncate">{title}</span>
                          {ann.stale && <Badge tone="muted">旧版本译文</Badge>}
                        </div>
                      </button>

                      {ann.note?.trim() ? (
                        <p className="px-4 pt-3 pb-1 text-sm leading-relaxed text-ink whitespace-pre-wrap">
                          {ann.note}
                        </p>
                      ) : (
                        <p className="px-4 pt-3 pb-1 text-xs italic text-ink-faint">
                          仅高亮，暂无笔记
                        </p>
                      )}

                      <div className="flex items-center justify-end gap-1 px-2 py-2">
                        <Button
                          variant="quiet"
                          size="xs"
                          onClick={() => {
                            onOpenChange(false);
                            onEdit(ann);
                          }}
                        >
                          <PencilLine className="h-3.5 w-3.5" />
                          {ann.note?.trim() ? "编辑" : "写笔记"}
                        </Button>
                        <Button
                          variant="danger"
                          size="xs"
                          disabled={deleteMutation.isPending}
                          onClick={() => deleteMutation.mutate(ann.id)}
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          删除
                        </Button>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
