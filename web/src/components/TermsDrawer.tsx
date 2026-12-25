import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, ChevronDown, LocateFixed, Plus, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { useToast } from "@/components/ToastRegion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { api } from "@/lib/api";
import { PHONE_QUERY, useMediaQuery } from "@/lib/useMediaQuery";

interface TermsDrawerProps {
  open: boolean;
  bookId: string;
  currentSectionBlockIds?: Set<string>;
  onJumpBlock?: (blockId: string) => void;
  onOpenChange: (open: boolean) => void;
}

export function TermsDrawer({
  open,
  bookId,
  currentSectionBlockIds,
  onJumpBlock,
  onOpenChange,
}: TermsDrawerProps) {
  const queryClient = useQueryClient();
  const { pushToast } = useToast();
  const isPhone = useMediaQuery(PHONE_QUERY);
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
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
      setAdding(false);
      queryClient.invalidateQueries({ queryKey: ["book-terms", bookId] });
      pushToast("术语已加入账本。");
    },
    onError: (err: Error) => pushToast(err.message, "error"),
  });

  const terms = useMemo(() => termsQuery.data || [], [termsQuery.data]);
  const filteredTerms = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return terms;
    return terms.filter(
      (t) =>
        t.source_term.toLowerCase().includes(q) ||
        t.target_term.toLowerCase().includes(q) ||
        (t.note || "").toLowerCase().includes(q),
    );
  }, [query, terms]);

  const showForm = adding || (!termsQuery.isLoading && terms.length === 0);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side={isPhone ? "bottom" : "right"}
        title="术语账本"
        subtitle={`已确认 ${terms.length} 条统一术语；首次出现自动附英文原文标注。`}
      >
        <div className="space-y-4">
          {terms.length > 0 && (
            <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="搜索英文原词或中文译法…"
                  aria-label="搜索术语"
                  className="h-9 rounded-full pl-8.5 text-xs"
                />
              </div>
              <Button
                variant={adding ? "quiet" : "secondary"}
                size="sm"
                onClick={() => setAdding((v) => !v)}
              >
                {adding ? (
                  <>
                    <ChevronDown className="h-3.5 w-3.5 rotate-180" />
                    收起
                  </>
                ) : (
                  <>
                    <Plus className="h-3.5 w-3.5" />
                    补充
                  </>
                )}
              </Button>
            </div>
          )}

          {showForm && (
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
          )}

          {termsQuery.isLoading ? (
            <p className="text-sm text-ink-faint">正在读取术语账本…</p>
          ) : terms.length === 0 ? (
            <p className="py-4 text-center text-xs text-ink-faint">
              本书尚未登记已确认术语，可在上方补充。
            </p>
          ) : filteredTerms.length === 0 ? (
            <p className="py-8 text-center text-xs text-ink-faint">
              没有匹配「{query}」的术语。
            </p>
          ) : (
            <div className="space-y-2">
              {filteredTerms.map((term) => {
                const inCurrentSection =
                  Boolean(term.first_source_block_id) &&
                  Boolean(currentSectionBlockIds?.has(term.first_source_block_id!));
                return (
                  <article
                    key={term.id}
                    className="rounded-xl border border-line bg-paper-raised px-4 py-3"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5 text-sm">
                        <span lang="en" className="font-serif font-semibold text-ink">
                          {term.source_term}
                        </span>
                        <ArrowRight className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                        <span className="font-semibold text-accent">{term.target_term}</span>
                      </div>
                      {inCurrentSection && onJumpBlock && (
                        <button
                          type="button"
                          onClick={() => {
                            onOpenChange(false);
                            onJumpBlock(term.first_source_block_id!);
                          }}
                          className="inline-flex shrink-0 items-center gap-1 rounded-full bg-paper-soft px-2 py-0.5 text-[11px] font-medium text-ink-soft transition-colors hover:bg-accent-wash hover:text-accent cursor-pointer"
                        >
                          <LocateFixed className="h-3 w-3" />
                          <span>本章首现</span>
                        </button>
                      )}
                    </div>
                    {term.note && (
                      <p className="mt-1.5 text-xs leading-relaxed text-ink-soft">{term.note}</p>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
