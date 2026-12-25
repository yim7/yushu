import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/input";

interface AnnotationEditorDialogProps {
  open: boolean;
  quote: string;
  initialNote: string;
  saving: boolean;
  isEdit: boolean;
  onOpenChange: (open: boolean) => void;
  onSave: (note: string) => void;
}

export function AnnotationEditorDialog({
  open,
  quote,
  initialNote,
  saving,
  isEdit,
  onOpenChange,
  onSave,
}: AnnotationEditorDialogProps) {
  const [note, setNote] = useState(initialNote);

  useEffect(() => {
    if (open) setNote(initialNote);
  }, [open, initialNote]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title={isEdit ? "编辑笔记" : "写一条阅读笔记"}
        description="笔记与当前译文版本绑定，保存在本机书库中。"
      >
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            onSave(note.trim());
          }}
        >
          <blockquote className="max-h-36 overflow-y-auto rounded-r-xl border-l-3 border-amber bg-amber-wash px-4 py-3 font-serif text-sm leading-relaxed text-ink-soft whitespace-pre-wrap">
            {quote}
          </blockquote>

          <div className="space-y-1.5">
            <div className="flex items-baseline justify-between gap-2">
              <label htmlFor="annotation-note-input" className="text-xs font-semibold text-ink-soft">
                笔记内容（可留空仅保留高亮）
              </label>
              <span className="hidden text-[11px] text-ink-faint sm:inline">
                ⌘ / Ctrl + Enter 保存
              </span>
            </div>
            <Textarea
              id="annotation-note-input"
              rows={5}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              onKeyDown={(e) => {
                if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !saving) {
                  e.preventDefault();
                  onSave(note.trim());
                }
              }}
              placeholder="记录你的理解、疑问或交叉引用…"
              autoFocus
            />
          </div>

          <div className="flex justify-end gap-2 pt-1">
            <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={saving}>
              取消
            </Button>
            <Button type="submit" variant="primary" disabled={saving}>
              {saving ? "保存中…" : "保存"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
