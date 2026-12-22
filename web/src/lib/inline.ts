import type {
  Annotation,
  AnnotationSegment,
  BlockMetadata,
  InlineCodeSpan,
  InlineFootnoteRef,
  InlineMathSpan,
  SourceBlock,
} from "./types";

const INLINE_TOKEN_RE = /(\[\[(?:fnref|code|math):[^\]]+\]\])/g;

export type InlinePiece =
  | { kind: "text"; text: string; rawStart: number }
  | { kind: "math"; span: InlineMathSpan; rawStart: number; rawEnd: number }
  | { kind: "code"; span: InlineCodeSpan; rawStart: number; rawEnd: number }
  | { kind: "fnref"; ref: InlineFootnoteRef; rawStart: number; rawEnd: number };

export interface BlockAnnotationSpan {
  annotationId: string;
  hasNote: boolean;
  start: number;
  end: number;
}

export interface HighlightedSlice {
  text: string;
  rawStart: number;
  annotationId?: string;
  hasNote?: boolean;
}

export function trustedMathMLMarkup(math: { markup?: string; sanitizer_version?: number } | null | undefined): string {
  if (!math || math.sanitizer_version !== 1 || typeof math.markup !== "string") return "";
  return math.markup.trim();
}

export function tokenizeInlineText(
  rawText: string,
  metadata: BlockMetadata | undefined,
  extraMathSpans?: InlineMathSpan[],
): InlinePiece[] {
  const mathByToken = new Map<string, InlineMathSpan>();
  for (const span of extraMathSpans || metadata?.inline_math_spans || []) {
    if (span?.token) mathByToken.set(span.token, span);
  }
  const codeByToken = new Map<string, InlineCodeSpan>();
  for (const span of metadata?.inline_code_spans || []) {
    if (span?.token) codeByToken.set(span.token, span);
  }
  const fnByToken = new Map<string, InlineFootnoteRef>();
  for (const ref of metadata?.inline_refs || []) {
    if (ref?.token) fnByToken.set(ref.token, ref);
  }

  const pieces: InlinePiece[] = [];
  INLINE_TOKEN_RE.lastIndex = 0;
  let cursor = 0;
  let match: RegExpExecArray | null;
  while ((match = INLINE_TOKEN_RE.exec(rawText)) !== null) {
    const token = match[0];
    const start = match.index;
    const end = start + token.length;
    if (start > cursor) {
      pieces.push({ kind: "text", text: rawText.slice(cursor, start), rawStart: cursor });
    }
    const math = mathByToken.get(token);
    const code = codeByToken.get(token);
    const fn = fnByToken.get(token);
    if (math) {
      pieces.push({ kind: "math", span: math, rawStart: start, rawEnd: end });
    } else if (code) {
      pieces.push({ kind: "code", span: code, rawStart: start, rawEnd: end });
    } else if (fn) {
      pieces.push({ kind: "fnref", ref: fn, rawStart: start, rawEnd: end });
    } else {
      pieces.push({ kind: "text", text: token, rawStart: start });
    }
    cursor = end;
  }
  if (cursor < rawText.length) {
    pieces.push({ kind: "text", text: rawText.slice(cursor), rawStart: cursor });
  }
  return pieces;
}

export function splitTextByAnnotations(
  text: string,
  rawStart: number,
  spans: BlockAnnotationSpan[],
): HighlightedSlice[] {
  const rawEnd = rawStart + text.length;
  const overlapping = spans
    .filter((span) => span.end > rawStart && span.start < rawEnd)
    .sort((a, b) => a.start - b.start || a.end - b.end);

  if (overlapping.length === 0) {
    return [{ text, rawStart }];
  }

  const boundaries = new Set<number>([rawStart, rawEnd]);
  for (const span of overlapping) {
    boundaries.add(Math.max(rawStart, span.start));
    boundaries.add(Math.min(rawEnd, span.end));
  }
  const points = [...boundaries].sort((a, b) => a - b);
  const result: HighlightedSlice[] = [];

  for (let i = 0; i < points.length - 1; i += 1) {
    const from = points[i];
    const to = points[i + 1];
    if (to <= from) continue;
    const cover = overlapping.find((span) => span.start <= from && span.end >= to);
    result.push({
      text: text.slice(from - rawStart, to - rawStart),
      rawStart: from,
      annotationId: cover?.annotationId,
      hasNote: cover?.hasNote,
    });
  }
  return result;
}

export function blockAnnotationSpansFor(
  block: SourceBlock,
  annotations: Annotation[],
): BlockAnnotationSpan[] {
  const spans: BlockAnnotationSpan[] = [];
  if (!block.translation_revision_id) return spans;
  for (const annotation of annotations) {
    if (annotation.stale) continue;
    const hasNote = Boolean(annotation.note?.trim());
    for (const seg of annotation.segments || []) {
      if (
        seg.source_block_id === block.id &&
        Number(seg.translation_revision_id) === Number(block.translation_revision_id)
      ) {
        spans.push({
          annotationId: annotation.id,
          hasNote,
          start: seg.start_offset,
          end: seg.end_offset,
        });
      }
    }
  }
  return spans;
}

export function footnoteBodyWithOffset(
  text: string,
  metadata: BlockMetadata | undefined,
): { body: string; offset: number; label: string } {
  const label = String(metadata?.footnote_label || "").trim();
  if (!label) return { body: text, offset: 0, label: "" };
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = new RegExp(`^\\s*${escaped}(?:[.)\\]]|\\s)+`).exec(text);
  if (match) {
    return { body: text.slice(match[0].length), offset: match[0].length, label };
  }
  return { body: text, offset: 0, label };
}

export function displayGroupDescriptor(
  block: SourceBlock | null | undefined,
): { id: string; kind: string; index?: number; size?: number } | null {
  if (!block) return null;
  const group = block.metadata?.display_group;
  if (group && typeof group === "object") {
    const id = String(group.id || "");
    if (!id) return null;
    if (group.kind === "media_text") return { id, kind: group.kind };
    if (group.kind === "mathml") {
      const index = Number(group.index);
      const size = Number(group.size);
      if (Number.isInteger(index) && index >= 0 && Number.isInteger(size) && size >= 1 && index < size) {
        return { id, kind: "mathml", index, size };
      }
      return null;
    }
    return null;
  }
  if (block.metadata?.verbatim_kind === "mathml" && block.metadata?.mathml) {
    const id = String(block.metadata?.layout_group?.id || block.id || "");
    if (id) return { id, kind: "mathml", index: 0, size: 1 };
  }
  return null;
}

export function tableCellMathSpans(
  metadata: BlockMetadata | undefined,
  rowIndex: number,
  cellIndex: number,
): InlineMathSpan[] {
  const spans = Array.isArray(metadata?.table_math_spans) ? metadata.table_math_spans : [];
  return spans.filter(
    (span) =>
      span?.scope === "cell" &&
      Number(span.row_index) === rowIndex &&
      Number(span.cell_index) === cellIndex,
  );
}

export function tableCaptionMathSpans(metadata: BlockMetadata | undefined): InlineMathSpan[] {
  const spans = Array.isArray(metadata?.table_math_spans) ? metadata.table_math_spans : [];
  return spans.filter((span) => span?.scope === "caption");
}

function resolveRawOffset(node: Node, offset: number): { blockId: string; rawOffset: number } | null {
  const element = node.nodeType === Node.TEXT_NODE ? node.parentElement : (node as Element | null);
  const textHost = element?.closest?.<HTMLElement>("[data-text-start]");
  const blockHost = element?.closest?.<HTMLElement>("[data-annotatable-block]");
  if (!textHost || !blockHost) return null;
  const blockId = blockHost.dataset.annotatableBlock;
  const base = Number(textHost.dataset.textStart);
  if (!blockId || !Number.isFinite(base)) return null;
  const charOffset = node.nodeType === Node.TEXT_NODE ? offset : 0;
  return { blockId, rawOffset: base + charOffset };
}

export function captureSelectionSegments(
  selection: Selection | null,
  blocks: SourceBlock[],
): { segments: AnnotationSegment[]; rect: DOMRect } | null {
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) return null;
  const text = selection.toString().trim();
  if (!text) return null;

  const range = selection.getRangeAt(0);
  const startInfo = resolveRawOffset(range.startContainer, range.startOffset);
  const endInfo = resolveRawOffset(range.endContainer, range.endOffset);
  if (!startInfo || !endInfo) return null;

  const blockIndexById = new Map(blocks.map((b, idx) => [b.id, idx]));
  const startIdx = blockIndexById.get(startInfo.blockId);
  const endIdx = blockIndexById.get(endInfo.blockId);
  if (startIdx === undefined || endIdx === undefined) return null;

  const firstIdx = Math.min(startIdx, endIdx);
  const lastIdx = Math.max(startIdx, endIdx);
  const segments: AnnotationSegment[] = [];

  for (let i = firstIdx; i <= lastIdx; i += 1) {
    const block = blocks[i];
    if (!block.translatable || !block.translated_text || !block.translation_revision_id) continue;
    const raw = block.translated_text;
    let s = 0;
    let e = raw.length;
    if (block.id === startInfo.blockId && block.id === endInfo.blockId) {
      s = Math.min(startInfo.rawOffset, endInfo.rawOffset);
      e = Math.max(startInfo.rawOffset, endInfo.rawOffset);
    } else if (block.id === startInfo.blockId) {
      s = startInfo.rawOffset;
    } else if (block.id === endInfo.blockId) {
      e = endInfo.rawOffset;
    }
    s = Math.max(0, Math.min(raw.length, s));
    e = Math.max(s, Math.min(raw.length, e));
    const slice = raw.slice(s, e);
    if (!slice.trim()) continue;
    segments.push({
      source_block_id: block.id,
      start_offset: s,
      end_offset: e,
      selected_text: slice,
      translation_revision_id: block.translation_revision_id,
    });
  }

  if (segments.length === 0) return null;
  const rect = range.getBoundingClientRect();
  return { segments, rect };
}
