import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PencilLine, Trash2 } from "lucide-react";
import { useToast } from "@/components/ToastRegion";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { api } from "@/lib/api";
import { sectionDisplayTitle } from "@/lib/format";
import type { Annotation, SectionSummary } from "@/lib/types";

interface AnnotationsDrawerProps {
  open: boolean;
  bookId: string;
  sections: SectionSummary[];
  onOpenChange: (open: boolean) => void;
  onJump: (annotation: Annotation) => void;
  onEdit: (annotation: Annotation) => void;
}

export function AnnotationsDrawer({
  open,
  bookId,
  sections,
  onOpenChange,
  onJump,
  onEdit,
}: AnnotationsDrawerProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();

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

  const sectionTitleById = new Map(
    sections.map((s, idx) => [s.id, sectionDisplayTitle(s, idx)]),
  );

  const list = annotationsQuery.data || [];

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        title="标记与笔记"
        subtitle={
          annotationsQuery.isLoading
            ? "正在读取整书笔记…"
            : `本书共 ${list.length} 条标记；点击摘录可跳转到对应段落。`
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
          <div className="space-y-3">
            {list.map((ann) => {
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
      </SheetContent>
    </Sheet>
  );
}
