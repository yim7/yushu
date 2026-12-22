import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Plus } from "lucide-react";
import { useState } from "react";
import { useToast } from "@/components/ToastRegion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { api } from "@/lib/api";

interface TermsDrawerProps {
  open: boolean;
  bookId: string;
  onOpenChange: (open: boolean) => void;
}

export function TermsDrawer({ open, bookId, onOpenChange }: TermsDrawerProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();
  const [sourceTerm, setSourceTerm] = useState("");
  const [targetTerm, setTargetTerm] = useState("");
  const [note, setNote] = useState("");

  const termsQuery = useQuery({
    queryKey: ["book-terms", bookId],
    queryFn: () => api.listTerms(bookId),
    enabled: open && Boolean(bookId),
  });

  const addMutation = useMutation({
    mutationFn: () => api.addTerm(bookId, sourceTerm.trim(), targetTerm.trim(), note.trim()),
    onSuccess: () => {
      setSourceTerm("");
      setTargetTerm("");
      setNote("");
      queryClient.invalidateQueries({ queryKey: ["book-terms", bookId] });
      pushToast("术语已加入账本。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const terms = termsQuery.data || [];

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        title="术语账本"
        subtitle={`已确认 ${terms.length} 条全书统一术语；首次出现自动附英文原文标注。`}
      >
        <div className="space-y-6">
          <form
            className="space-y-2.5 rounded-2xl border border-line bg-paper p-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!sourceTerm.trim() || !targetTerm.trim()) return;
              addMutation.mutate();
            }}
          >
            <p className="text-xs font-semibold text-ink-soft">手动补充术语</p>
            <div className="grid grid-cols-2 gap-2">
              <Input
                value={sourceTerm}
                onChange={(e) => setSourceTerm(e.target.value)}
                placeholder="英文原词"
                required
              />
              <Input
                value={targetTerm}
                onChange={(e) => setTargetTerm(e.target.value)}
                placeholder="中文译法"
                required
              />
            </div>
            <Input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="备注说明（可选）"
            />
            <div className="flex justify-end pt-1">
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={addMutation.isPending || !sourceTerm.trim() || !targetTerm.trim()}
              >
                <Plus className="h-3.5 w-3.5" />
                {addMutation.isPending ? "保存中…" : "加入账本"}
              </Button>
            </div>
          </form>

          {termsQuery.isLoading ? (
            <p className="text-sm text-ink-faint">正在读取术语账本…</p>
          ) : terms.length === 0 ? (
            <p className="text-center text-sm text-ink-faint py-6">本书尚未登记已确认术语。</p>
          ) : (
            <div className="space-y-2.5">
              {terms.map((term) => (
                <article
                  key={term.id}
                  className="rounded-xl border border-line bg-paper-raised px-4 py-3"
                >
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span lang="en" className="font-serif font-semibold text-ink">
                      {term.source_term}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5 text-ink-faint" />
                    <span className="font-semibold text-accent">{term.target_term}</span>
                  </div>
                  {term.note && (
                    <p className="mt-1.5 text-xs leading-relaxed text-ink-soft">{term.note}</p>
                  )}
                </article>
              ))}
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
