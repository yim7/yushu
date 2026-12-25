import { useCallback, useEffect, useState } from "react";
import type {
  ReaderDensity,
  ReaderFont,
  ReaderPrefs,
  ReaderTheme,
  ResolvedTheme,
} from "./types";

const STORAGE_KEY = "yushu:reader-prefs:v1";

export const FONT_SIZE_MIN = 14;
export const FONT_SIZE_MAX = 26;

export const DEFAULT_PREFS: ReaderPrefs = {
  theme: "auto",
  fontSize: 18,
  fontFamily: "serif",
  density: "comfortable",
  sidebarCollapsed: false,
  bilingualInline: false,
};

const THEME_COLORS: Record<ResolvedTheme, string> = {
  paper: "#f7f4ec",
  sepia: "#ede4d2",
  night: "#151412",
};

const LINE_HEIGHTS: Record<ReaderDensity, string> = {
  compact: "1.78",
  comfortable: "1.94",
  airy: "2.1",
};

/** 每行汉字数：随字号等比缩放版心，保证不同字号下行长一致。 */
const MEASURES: Record<ReaderDensity, string> = {
  compact: "40",
  comfortable: "36",
  airy: "32",
};

const FONT_STACKS: Record<ReaderFont, string> = {
  serif: "var(--serif)",
  sans: "var(--sans)",
};

export function normalizePrefs(parsed: Partial<Record<keyof ReaderPrefs, unknown>>): ReaderPrefs {
  const theme: ReaderTheme =
    parsed.theme === "auto" ||
    parsed.theme === "paper" ||
    parsed.theme === "sepia" ||
    parsed.theme === "night"
      ? parsed.theme
      : DEFAULT_PREFS.theme;
  const density: ReaderDensity =
    parsed.density === "compact" || parsed.density === "comfortable" || parsed.density === "airy"
      ? parsed.density
      : DEFAULT_PREFS.density;
  const fontFamily: ReaderFont =
    parsed.fontFamily === "sans" || parsed.fontFamily === "serif"
      ? parsed.fontFamily
      : DEFAULT_PREFS.fontFamily;
  const fontSize =
    typeof parsed.fontSize === "number" && Number.isFinite(parsed.fontSize)
      ? Math.max(FONT_SIZE_MIN, Math.min(FONT_SIZE_MAX, Math.round(parsed.fontSize)))
      : DEFAULT_PREFS.fontSize;
  return {
    theme,
    fontSize,
    fontFamily,
    density,
    sidebarCollapsed: Boolean(parsed.sidebarCollapsed),
    bilingualInline: Boolean(parsed.bilingualInline),
  };
}

function readStoredPrefs(): ReaderPrefs {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_PREFS;
    return normalizePrefs(JSON.parse(raw) as Partial<Record<keyof ReaderPrefs, unknown>>);
  } catch {
    return DEFAULT_PREFS;
  }
}

function systemPrefersDark(): boolean {
  return typeof window !== "undefined" && Boolean(window.matchMedia?.("(prefers-color-scheme: dark)").matches);
}

export function resolveTheme(theme: ReaderTheme, prefersDark = systemPrefersDark()): ResolvedTheme {
  if (theme === "auto") return prefersDark ? "night" : "paper";
  return theme;
}

export function applyPrefsToDocument(prefs: ReaderPrefs, prefersDark = systemPrefersDark()): void {
  const root = document.documentElement;
  const resolved = resolveTheme(prefs.theme, prefersDark);
  root.setAttribute("data-theme", resolved);
  root.style.setProperty("--reader-font-size", `${prefs.fontSize}px`);
  root.style.setProperty("--reader-line-height", LINE_HEIGHTS[prefs.density]);
  root.style.setProperty("--reader-measure-chars", MEASURES[prefs.density]);
  root.style.setProperty("--reader-font", FONT_STACKS[prefs.fontFamily]);
  document
    .querySelectorAll('meta[name="theme-color"]')
    .forEach((meta) => meta.setAttribute("content", THEME_COLORS[resolved]));
}

export function useReaderPrefs() {
  const [prefs, setPrefs] = useState<ReaderPrefs>(readStoredPrefs);
  const [prefersDark, setPrefersDark] = useState(systemPrefersDark);

  useEffect(() => {
    const mql = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (!mql) return;
    const onChange = () => setPrefersDark(mql.matches);
    mql.addEventListener?.("change", onChange);
    return () => mql.removeEventListener?.("change", onChange);
  }, []);

  useEffect(() => {
    applyPrefsToDocument(prefs, prefersDark);
  }, [prefs, prefersDark]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
    } catch {
      // Ignore storage quota / privacy mode errors.
    }
  }, [prefs]);

  const updatePrefs = useCallback((patch: Partial<ReaderPrefs>) => {
    setPrefs((current) => ({ ...current, ...patch }));
  }, []);

  return { prefs, updatePrefs, resolvedTheme: resolveTheme(prefs.theme, prefersDark) };
}
