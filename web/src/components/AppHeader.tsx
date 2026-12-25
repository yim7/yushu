import { BookOpen, Plus, Type } from "lucide-react";
import { AppearancePopover } from "@/components/AppearancePopover";
import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/button";
import type { Book, ReaderPrefs } from "@/lib/types";

interface AppHeaderProps {
  book?: Book | null;
  prefs: ReaderPrefs;
  onUpdatePrefs: (patch: Partial<ReaderPrefs>) => void;
  onGoLibrary: () => void;
  onOpenBook?: (bookId: string) => void;
  onFocusUpload?: () => void;
}

/** 书架页与书籍概览页共用的顶栏；阅读页使用独立的 ReaderHeader。 */
export function AppHeader({
  book,
  prefs,
  onUpdatePrefs,
  onGoLibrary,
  onOpenBook,
  onFocusUpload,
}: AppHeaderProps) {
  return (
    <header className="sticky top-0 z-40 border-b border-line bg-[var(--header-bg)] pt-[env(safe-area-inset-top,0px)] backdrop-blur-md">
      <div className="flex h-[var(--header-height)] items-center justify-between gap-3 px-3.5 sm:px-7">
        <BrandMark onClick={onGoLibrary} showTagline />
        <div className="flex shrink-0 items-center gap-2">
          <AppearancePopover
            prefs={prefs}
            onChange={onUpdatePrefs}
            trigger={
              <Button variant="secondary" aria-label="阅读外观设置">
                <Type className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">外观</span>
              </Button>
            }
          />
          {onFocusUpload && (
            <Button variant="secondary" onClick={onFocusUpload}>
              <Plus className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">导入书籍</span>
            </Button>
          )}
          {book && onOpenBook && (
            <Button variant="quiet" onClick={() => onOpenBook(book.id)}>
              <BookOpen className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">书籍概览</span>
            </Button>
          )}
        </div>
      </div>
    </header>
  );
}
