import { useCallback, useEffect, useState } from "react";
import type { ReaderDensity, ReaderPrefs, ReaderTheme } from "./types";

const STORAGE_KEY = "yushu:reader-prefs:v1";

const DEFAULT_PREFS: ReaderPrefs = {
  theme: "paper",
  fontSize: 18,
  density: "comfortable",
  sidebarCollapsed: false,
  bilingualInline: false,
};

function readStoredPrefs(): ReaderPrefs {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_PREFS;
    const parsed = JSON.parse(raw) as Partial<ReaderPrefs>;
    const theme: ReaderTheme =
      parsed.theme === "paper" || parsed.theme === "sepia" || parsed.theme === "night"
        ? parsed.theme
        : DEFAULT_PREFS.theme;
    const density: ReaderDensity =
      parsed.density === "compact" || parsed.density === "comfortable" || parsed.density === "airy"
        ? parsed.density
        : DEFAULT_PREFS.density;
    const fontSize =
      typeof parsed.fontSize === "number" && Number.isFinite(parsed.fontSize)
        ? Math.max(15, Math.min(23, Math.round(parsed.fontSize)))
        : DEFAULT_PREFS.fontSize;
    const sidebarCollapsed = Boolean(parsed.sidebarCollapsed);
    const bilingualInline = Boolean(parsed.bilingualInline);
    return { theme, fontSize, density, sidebarCollapsed, bilingualInline };
  } catch {
    return DEFAULT_PREFS;
  }
}

export function applyPrefsToDocument(prefs: ReaderPrefs): void {
  const root = document.documentElement;
  root.setAttribute("data-theme", prefs.theme);
  const lineHeights: Record<ReaderDensity, string> = {
    compact: "1.78",
    comfortable: "1.94",
    airy: "2.1",
  };
  const measures: Record<ReaderDensity, string> = {
    compact: "820px",
    comfortable: "760px",
    airy: "700px",
  };
  root.style.setProperty("--reader-font-size", `${prefs.fontSize}px`);
  root.style.setProperty("--reader-line-height", lineHeights[prefs.density]);
  root.style.setProperty("--reader-measure", measures[prefs.density]);
  const themeColors: Record<ReaderTheme, string> = {
    paper: "#f7f4ec",
    sepia: "#ede4d2",
    night: "#151412",
  };
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", themeColors[prefs.theme]);
}

export function useReaderPrefs() {
  const [prefs, setPrefs] = useState<ReaderPrefs>(readStoredPrefs);

  useEffect(() => {
    applyPrefsToDocument(prefs);
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
    } catch {
      // Ignore storage quota / privacy mode errors.
    }
  }, [prefs]);

  const updatePrefs = useCallback((patch: Partial<ReaderPrefs>) => {
    setPrefs((current) => ({ ...current, ...patch }));
  }, []);

  return { prefs, updatePrefs };
}
