import { Highlighter, PencilLine, Trash2, X } from "lucide-react";

interface SelectionToolbarProps {
  rect: DOMRect;
  mode: "new" | "existing";
  hasNote?: boolean;
  docked?: boolean;
  onHighlight?: () => void;
  onWriteNote: () => void;
  onDelete?: () => void;
  onDismiss?: () => void;
}

export function SelectionToolbar({
  rect,
  mode,
  hasNote,
  docked = false,
  onHighlight,
  onWriteNote,
  onDelete,
  onDismiss,
}: SelectionToolbarProps) {
  const left = Math.max(120, Math.min(window.innerWidth - 120, rect.left + rect.width / 2));
  // 选区贴近顶栏时改为显示在选区下方，避免被顶栏遮住
  const placeBelow = rect.top < 120;
  const top = placeBelow ? rect.bottom + 10 : rect.top - 10;

  const positionClass = docked
    ? "anim-toolbar-docked fixed left-1/2 bottom-[calc(env(safe-area-inset-bottom,0px)+20px)] z-50 flex -translate-x-1/2 items-center overflow-hidden rounded-full border border-white/15 bg-[#2d2b27]/95 text-white shadow-[0_14px_38px_rgba(20,16,12,0.42)] backdrop-blur-md"
    : `anim-pop fixed z-50 flex -translate-x-1/2 items-center overflow-hidden rounded-xl border border-white/15 bg-[#2d2b27] text-white shadow-[0_14px_36px_rgba(25,20,14,0.34)] ${placeBelow ? "" : "-translate-y-full"}`;

  const btnPadding = docked ? "px-4 py-3 text-sm" : "px-3.5 py-2.5 text-xs";

  return (
    <div
      role="toolbar"
      aria-label={mode === "new" ? "划词标记" : "管理当前标记"}
      onMouseDown={(e) => e.preventDefault()}
      style={docked ? undefined : { left: `${left}px`, top: `${top}px` }}
      className={positionClass}
    >
      {mode === "new" ? (
        <>
          <button
            type="button"
            onClick={onHighlight}
            className={`flex items-center gap-1.5 font-medium hover:bg-white/10 cursor-pointer ${btnPadding}`}
          >
            <Highlighter className="h-4 w-4 text-[#f0c766]" />
            <span>标记</span>
          </button>
          <button
            type="button"
            onClick={onWriteNote}
            className={`flex items-center gap-1.5 border-l border-white/15 font-medium hover:bg-white/10 cursor-pointer ${btnPadding}`}
          >
            <PencilLine className="h-4 w-4 text-[#e8a28f]" />
            <span>写笔记</span>
          </button>
        </>
      ) : (
        <>
          <button
            type="button"
            onClick={onWriteNote}
            className={`flex items-center gap-1.5 font-medium hover:bg-white/10 cursor-pointer ${btnPadding}`}
          >
            <PencilLine className="h-4 w-4 text-[#f0c766]" />
            <span>{hasNote ? "编辑笔记" : "写笔记"}</span>
          </button>
          <button
            type="button"
            onClick={onDelete}
            className={`flex items-center gap-1.5 border-l border-white/15 font-medium text-[#ffbcb1] hover:bg-white/10 cursor-pointer ${btnPadding}`}
          >
            <Trash2 className="h-4 w-4" />
            <span>删除</span>
          </button>
        </>
      )}
      {docked && onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="收起工具栏"
          className="flex items-center justify-center border-l border-white/15 px-3 py-3 text-white/70 hover:bg-white/10 hover:text-white cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      )}
    </div>
  );
}
