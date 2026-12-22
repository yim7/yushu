import type { SectionSummary, TranslationStatus } from "./types";

export const numberFormatter = new Intl.NumberFormat("zh-CN");

export function formatNumber(value: number | null | undefined): string {
  return numberFormatter.format(Number(value || 0));
}

export function sourceFormatLabel(filename: string | null | undefined): string {
  const lower = String(filename || "").toLowerCase();
  if (lower.endsWith(".epub")) return "EPUB";
  if (lower.endsWith(".pdf")) return "PDF";
  return "BOOK";
}

export function roleLabel(role: string | null | undefined): string {
  if (role === "frontmatter") return "前置";
  if (role === "backmatter") return "后置";
  return "正文";
}

export function translationStatusInfo(status: TranslationStatus | string | undefined): {
  label: string;
  tone: "ready" | "amber" | "muted";
} {
  if (status === "translated") return { label: "已译可读", tone: "ready" };
  if (status === "partial") return { label: "部分已译", tone: "amber" };
  return { label: "未翻译", tone: "muted" };
}

export function sectionDisplayTitle(section: SectionSummary | null | undefined, index = 0): string {
  if (!section) return `章节 ${index + 1}`;
  if (section.translated_title) return section.translated_title;
  const fallback: Record<string, string> = {
    "front matter": "卷首",
    "title page": "扉页",
    copyright: "版权页",
    contents: "目录",
    preface: "前言",
    references: "参考文献",
    bibliography: "参考文献",
    index: "索引",
  };
  const key = (section.title || "").trim().toLowerCase();
  return fallback[key] || section.title || `章节 ${index + 1}`;
}

export function blockCountLabels(counts: Record<string, number> | undefined): string[] {
  if (!counts || typeof counts !== "object") return [];
  const labels: Record<string, string> = {
    heading: "标题",
    paragraph: "段",
    code: "代码",
    image: "图",
    table: "表",
    caption: "图注",
    footnote: "脚注",
    list_item: "列表",
    quote: "引文",
  };
  return Object.entries(counts)
    .filter(([, count]) => Number(count) > 0)
    .map(([kind, count]) => `${formatNumber(count)} ${labels[kind] || kind}`);
}

export function blockRiskDescription(risk: string | Record<string, unknown> | null | undefined): string {
  if (!risk) return "";
  if (typeof risk === "string") return risk;
  const parts = [risk.summary, risk.reason, risk.detail, risk.message]
    .filter((v): v is string => typeof v === "string" && v.trim().length > 0);
  return parts.join("；");
}

export function revisionSourceLabel(source: string | null | undefined): string {
  if (!source) return "未知来源";
  if (source === "manual-correction") return "人工定向修订";
  if (source.startsWith("gemini:")) return `${source.slice("gemini:".length)}（Gemini API）`;
  if (source.startsWith("openai:")) return `${source.slice("openai:".length)}（OpenAI API）`;
  return source;
}
