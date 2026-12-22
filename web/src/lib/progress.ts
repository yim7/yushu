export interface BookReadingProgress {
  sectionId: string;
  blockId?: string;
  scrollRatio: number;
  updatedAt: number;
}

const STORAGE_KEY = "yushu:reading-progress:v1";

function readAll(): Record<string, BookReadingProgress> {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as Record<string, BookReadingProgress>) : {};
  } catch {
    return {};
  }
}

export function getBookProgress(bookId: string): BookReadingProgress | null {
  if (!bookId) return null;
  const all = readAll();
  const entry = all[bookId];
  if (!entry || typeof entry.sectionId !== "string") return null;
  return entry;
}

export function saveBookProgress(bookId: string, progress: BookReadingProgress): void {
  if (!bookId || !progress.sectionId) return;
  try {
    const all = readAll();
    all[bookId] = {
      sectionId: progress.sectionId,
      blockId: progress.blockId,
      scrollRatio: Math.max(0, Math.min(1, Number(progress.scrollRatio) || 0)),
      updatedAt: progress.updatedAt || Date.now(),
    };
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
  } catch {
    // Ignore storage quota or private-mode errors.
  }
}
