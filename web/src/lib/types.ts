export type SectionRole = "frontmatter" | "body" | "backmatter";

export type TranslationStatus = "untranslated" | "partial" | "translated";

export type JobStatus = "queued" | "running" | "paused" | "completed" | "failed";

export interface Book {
  id: string;
  filename: string;
  title: string;
  author: string | null;
  language: string | null;
  publisher: string | null;
  published_at: string | null;
  imported_at: string;
  sample_section_id: string | null;
  sections_count: number;
  structure_confirmed: boolean;
  source_format: string;
}

export interface SectionSummary {
  id: string;
  book_id: string;
  ordinal: number;
  title: string;
  role: SectionRole;
  source_href: string;
  word_count: number;
  blocks_count: number;
  translation_status: TranslationStatus;
  translatable_count: number;
  translated_count: number;
  block_counts: Record<string, number>;
  translated_title: string | null;
  is_recommended: boolean;
  recommendation_reason?: string | null;
  analysis?: Record<string, unknown> | null;
}

export interface TermCandidate {
  id: string;
  source_term: string;
  target_term: string;
  status: "pending" | "confirmed";
  priority?: string;
  note?: string;
  evidence_source_text?: string;
  first_source_block_id?: string | null;
}

export interface BookAnalysis {
  revision?: number;
  summary?: string;
  translation_principles?: string[];
  risks?: string[];
  candidates?: TermCandidate[];
  validation_warnings?: string[];
}

export interface JobState {
  section_ids?: string[];
  completed_section_ids?: string[];
  next_index?: number;
  total_sections?: number;
  current_section_id?: string;
}

export interface Job {
  id: string;
  kind: string;
  target_id: string;
  status: JobStatus;
  progress: number;
  pause_requested?: boolean;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
  state?: JobState;
}

export interface EpubExportStatus {
  ready: boolean;
  reason: string | null;
}

export interface BookDetailResponse {
  book: Book;
  sections: SectionSummary[];
  analysis: BookAnalysis | null;
  translation_job: Job | null;
  epub_export: EpubExportStatus;
}

export interface MathMLPayload {
  display?: string;
  alttext?: string;
  fallback_text?: string;
  equation_tag?: string;
  markup?: string;
  sanitizer_version?: number;
}

export interface InlineMathSpan extends MathMLPayload {
  token: string;
  scope?: string;
  row_index?: number;
  cell_index?: number;
}

export interface InlineCodeSpan {
  token: string;
  text: string;
}

export interface InlineFootnoteRef {
  token: string;
  label?: string;
  note_block_id?: string;
}

export interface DisplayGroup {
  kind: "mathml" | "media_text" | string;
  id: string;
  size?: number;
  index?: number;
}

export interface TableCellSpan {
  colspan?: number;
  rowspan?: number;
}

export interface BlockMetadata {
  heading_level?: number;
  alt?: string;
  verbatim?: boolean;
  verbatim_kind?: string;
  inline_source_text?: string;
  inline_math_spans?: InlineMathSpan[];
  inline_code_spans?: InlineCodeSpan[];
  inline_refs?: InlineFootnoteRef[];
  footnote_label?: string;
  backref_block_id?: string;
  mathml?: MathMLPayload;
  display_group?: DisplayGroup;
  layout_group?: { kind?: string; id?: string; role?: string };
  inline_with_next?: boolean;
  table_caption?: string;
  caption_block_id?: string;
  table_caption_for?: string;
  table_math_spans?: InlineMathSpan[];
  spans?: TableCellSpan[][];
}

export interface SourceBlock {
  id: string;
  section_id: string;
  ordinal: number;
  kind: "heading" | "paragraph" | "list_item" | "quote" | "code" | "caption" | "image" | "footnote" | "table" | string;
  source_text: string;
  translated_text: string | null;
  translatable: boolean;
  asset_id: string | null;
  asset_url: string | null;
  translation_revision_id: number | null;
  revision: number | null;
  risk: string | Record<string, unknown> | null;
  locator: Record<string, unknown>;
  metadata: BlockMetadata;
}

export interface AnnotationSegment {
  source_block_id: string;
  start_offset: number;
  end_offset: number;
  selected_text: string;
  translation_revision_id: number;
}

export interface Annotation {
  id: string;
  book_id: string;
  section_id: string;
  section_title?: string;
  selected_text: string;
  note: string;
  stale?: boolean;
  created_at?: string;
  updated_at?: string;
  segments: AnnotationSegment[];
}

export interface SectionDetailResponse {
  section: SectionSummary;
  blocks: SourceBlock[];
  annotations: Annotation[];
}

export interface BlockRevision {
  id: number;
  revision: number;
  source: string;
  target_text: string;
  created_at?: string;
  reason?: string;
}

export interface Term {
  id: string;
  source_term: string;
  target_term: string;
  note: string;
  first_source_block_id?: string | null;
}

/** 实际渲染用的纸张主题。 */
export type ResolvedTheme = "paper" | "sepia" | "night";
/** 用户选择的主题；"auto" 跟随系统明暗切换宣纸 / 暗夜。 */
export type ReaderTheme = "auto" | ResolvedTheme;
export type ReaderDensity = "compact" | "comfortable" | "airy";
/** 正文字体：宋体（衬线）或黑体（无衬线）。 */
export type ReaderFont = "serif" | "sans";

export interface ReaderPrefs {
  theme: ReaderTheme;
  fontSize: number;
  fontFamily: ReaderFont;
  density: ReaderDensity;
  sidebarCollapsed: boolean;
  bilingualInline: boolean;
}
