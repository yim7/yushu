import type {
  Annotation,
  AnnotationSegment,
  BlockRevision,
  Book,
  BookDetailResponse,
  Job,
  SectionDetailResponse,
  Term,
  TermCandidate,
} from "./types";

async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.headers || {}),
    },
  });
  const text = await response.text();
  let payload: Record<string, unknown> = {};
  if (text) {
    try {
      payload = JSON.parse(text) as Record<string, unknown>;
    } catch {
      payload = { message: text };
    }
  }
  if (!response.ok) {
    const message =
      (typeof payload.error === "string" && payload.error) ||
      (typeof payload.detail === "string" && payload.detail) ||
      (typeof payload.message === "string" && payload.message) ||
      `请求失败（${response.status}）`;
    throw new Error(message);
  }
  return payload as T;
}

export const api = {
  listBooks: () => apiRequest<{ books: Book[] }>("/api/books").then((r) => r.books || []),

  uploadBook: async (file: File): Promise<BookDetailResponse> => {
    const lower = file.name.toLowerCase();
    const mediaType = lower.endsWith(".pdf") ? "application/pdf" : "application/epub+zip";
    return apiRequest<BookDetailResponse>("/api/books", {
      method: "POST",
      headers: {
        "Content-Type": mediaType,
        "X-Filename": encodeURIComponent(file.name),
      },
      body: file,
    });
  },

  getBook: (bookId: string) =>
    apiRequest<BookDetailResponse>(`/api/books/${encodeURIComponent(bookId)}`),

  confirmStructure: (bookId: string) =>
    apiRequest<{ book: Book }>(`/api/books/${encodeURIComponent(bookId)}/confirm`, {
      method: "POST",
    }),

  recommendSample: (bookId: string) =>
    apiRequest<{ section_id: string; reason?: string }>(
      `/api/books/${encodeURIComponent(bookId)}/recommend`,
      { method: "POST" },
    ),

  startBookAnalysis: (bookId: string) =>
    apiRequest<{ job: Job }>(`/api/books/${encodeURIComponent(bookId)}/analysis/jobs`, {
      method: "POST",
    }).then((r) => r.job),

  startBookTranslation: (bookId: string) =>
    apiRequest<{ job: Job }>(`/api/books/${encodeURIComponent(bookId)}/translation/jobs`, {
      method: "POST",
    }).then((r) => r.job),

  getJob: (jobId: string) =>
    apiRequest<{ job: Job }>(`/api/jobs/${encodeURIComponent(jobId)}`).then((r) => r.job),

  pauseJob: (jobId: string) =>
    apiRequest<{ job: Job }>(`/api/jobs/${encodeURIComponent(jobId)}/pause`, {
      method: "POST",
    }).then((r) => r.job),

  resumeJob: (jobId: string) =>
    apiRequest<{ job: Job }>(`/api/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: "POST",
    }).then((r) => r.job),

  saveTermCandidate: (candidateId: string, targetTerm: string) =>
    apiRequest<{ candidate: TermCandidate }>(
      `/api/term-candidates/${encodeURIComponent(candidateId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_term: targetTerm }),
      },
    ),

  confirmTermCandidate: (candidateId: string, targetTerm?: string) =>
    apiRequest<{ term: Term }>(`/api/term-candidates/${encodeURIComponent(candidateId)}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(targetTerm !== undefined ? { target_term: targetTerm } : {}),
    }),

  confirmAllTermCandidates: (
    bookId: string,
    candidates: Array<{ id: string; target_term: string }>,
  ) =>
    apiRequest<{ terms: Term[] }>(
      `/api/books/${encodeURIComponent(bookId)}/term-candidates/confirm`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ candidates }),
      },
    ),

  getSection: (sectionId: string) =>
    apiRequest<SectionDetailResponse>(`/api/sections/${encodeURIComponent(sectionId)}`),

  startSectionTranslation: (sectionId: string) =>
    apiRequest<{ job: Job }>(`/api/sections/${encodeURIComponent(sectionId)}/jobs`, {
      method: "POST",
    }).then((r) => r.job),

  getBlockRevisions: (blockId: string) =>
    apiRequest<{ revisions: BlockRevision[] }>(
      `/api/blocks/${encodeURIComponent(blockId)}/revisions`,
    ).then((r) => r.revisions || []),

  listTerms: (bookId: string) =>
    apiRequest<{ terms: Term[] }>(`/api/books/${encodeURIComponent(bookId)}/terms`).then(
      (r) => r.terms || [],
    ),

  addTerm: (bookId: string, source_term: string, target_term: string, note: string) =>
    apiRequest<{ term: Term }>(`/api/books/${encodeURIComponent(bookId)}/terms`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_term, target_term, note }),
    }).then((r) => r.term),

  listAnnotations: (bookId: string) =>
    apiRequest<{ annotations: Annotation[] }>(
      `/api/books/${encodeURIComponent(bookId)}/annotations`,
    ).then((r) => r.annotations || []),

  createAnnotation: (bookId: string, segments: AnnotationSegment[], note: string) =>
    apiRequest<{ annotation: Annotation }>(
      `/api/books/${encodeURIComponent(bookId)}/annotations`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ segments, note }),
      },
    ).then((r) => r.annotation),

  updateAnnotation: (annotationId: string, note: string) =>
    apiRequest<{ annotation: Annotation }>(
      `/api/annotations/${encodeURIComponent(annotationId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ note }),
      },
    ).then((r) => r.annotation),

  deleteAnnotation: (annotationId: string) =>
    apiRequest<void>(`/api/annotations/${encodeURIComponent(annotationId)}`, {
      method: "DELETE",
    }),

  getReadingProgress: (bookId: string) =>
    apiRequest<{
      progress: {
        book_id: string;
        section_id: string;
        block_id: string | null;
        scroll_ratio: number;
        updated_at: string;
      } | null;
    }>(`/api/books/${encodeURIComponent(bookId)}/progress`).then((r) => r.progress),

  saveReadingProgress: (
    bookId: string,
    payload: { section_id: string; block_id?: string | null; scroll_ratio: number },
  ) =>
    apiRequest<{ progress: Record<string, unknown> }>(
      `/api/books/${encodeURIComponent(bookId)}/progress`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    ),
};
