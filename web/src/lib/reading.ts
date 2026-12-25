import { tokenizeInlineText } from "./inline";
import type { SourceBlock } from "./types";

/** 中文阅读速度（字/分钟），偏保守，适合技术与学术译著。 */
const CJK_CHARS_PER_MINUTE = 380;
/** 英文原文速度（词/分钟），用于尚未翻译的段落。 */
const EN_WORDS_PER_MINUTE = 200;

export interface ChapterHeadingItem {
  id: string;
  title: string;
  /** 归一化后的章内层级：2 为一级小节（如 4.1），3 为二级小节（如 4.1.1）。 */
  level: 2 | 3 | 4;
}

/** 估算整章阅读分钟数（至少 1 分钟）。 */
export function estimateReadingMinutes(blocks: SourceBlock[]): number {
  let minutes = 0;
  for (const block of blocks) {
    if (block.kind === "image" || block.kind === "code") continue;
    const zh = block.translatable ? block.translated_text?.trim() : "";
    if (zh) {
      const cjk = zh.match(/[\u3400-\u9fff]/g)?.length || 0;
      const latinWords = zh.replace(/[\u3400-\u9fff]/g, " ").split(/\s+/).filter(Boolean).length;
      minutes += cjk / CJK_CHARS_PER_MINUTE + latinWords / EN_WORDS_PER_MINUTE;
    } else {
      const words = (block.source_text || "").split(/\s+/).filter(Boolean).length;
      minutes += words / EN_WORDS_PER_MINUTE;
    }
  }
  return Math.max(1, Math.round(minutes));
}

/** 根据阅读进度给出剩余时间文案。 */
export function remainingLabel(totalMinutes: number, ratio: number): string {
  const clamped = Math.max(0, Math.min(1, ratio));
  if (clamped >= 0.985) return "本章已读完";
  const left = Math.max(1, Math.ceil(totalMinutes * (1 - clamped)));
  return `剩 ${left} 分钟`;
}

/** 将块内小节标题还原为干净的纯文本，供目录大纲展示。 */
export function plainHeadingText(block: SourceBlock): string {
  const raw = (block.translatable ? block.translated_text : "")?.trim() || block.source_text || "";
  const pieces = tokenizeInlineText(raw, block.metadata);
  return pieces
    .map((p) => {
      if (p.kind === "text") return p.text;
      if (p.kind === "code") return p.span.text;
      if (p.kind === "math") return p.span.alttext || p.span.fallback_text || "";
      return "";
    })
    .join("")
    .replace(/\s+/g, " ")
    .trim();
}

export function normalizeHeadingLevel(rawLevel: number | undefined): 2 | 3 | 4 {
  if (typeof rawLevel !== "number" || !Number.isFinite(rawLevel) || rawLevel <= 2) return 2;
  if (rawLevel === 3) return 3;
  return 4;
}

/** 提取当前章内的各级小节标题，用于侧栏/抽屉内嵌大纲导航。 */
export function extractChapterHeadings(bodyBlocks: SourceBlock[]): ChapterHeadingItem[] {
  const items: ChapterHeadingItem[] = [];
  for (const block of bodyBlocks) {
    if (block.kind !== "heading") continue;
    const title = plainHeadingText(block);
    if (!title) continue;
    items.push({
      id: block.id,
      title,
      level: normalizeHeadingLevel(block.metadata?.heading_level),
    });
  }
  return items;
}
