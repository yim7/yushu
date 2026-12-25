import { Fragment } from "react";
import {
  splitTextByAnnotations,
  tokenizeInlineText,
  trustedMathMLMarkup,
  type BlockAnnotationSpan,
} from "@/lib/inline";
import type { BlockMetadata, InlineMathSpan } from "@/lib/types";

interface InlineContentProps {
  text: string;
  metadata?: BlockMetadata;
  extraMathSpans?: InlineMathSpan[];
  baseOffset?: number;
  annotationSpans?: BlockAnnotationSpan[];
  activeAnnotationId?: string | null;
  onClickAnnotation?: (annotationId: string, anchorEl: HTMLElement) => void;
  onGoFootnote?: (noteBlockId: string) => void;
  onPreviewFootnote?: (noteBlockId: string, anchorEl: HTMLElement, label: string) => void;
}

export function InlineContent({
  text,
  metadata,
  extraMathSpans,
  baseOffset = 0,
  annotationSpans = [],
  activeAnnotationId = null,
  onClickAnnotation,
  onGoFootnote,
  onPreviewFootnote,
}: InlineContentProps) {
  const pieces = tokenizeInlineText(text, metadata, extraMathSpans);

  return (
    <>
      {pieces.map((piece, idx) => {
        if (piece.kind === "math") {
          const markup = trustedMathMLMarkup(piece.span);
          const alt = piece.span.alttext || piece.span.fallback_text || "数学公式";
          return (
            <span
              key={`m-${idx}-${piece.rawStart}`}
              className="mathml-inline"
              role="math"
              aria-label={alt}
              dangerouslySetInnerHTML={
                markup
                  ? { __html: markup }
                  : undefined
              }
            >
              {markup ? null : <span className="mathml-fallback">{alt}</span>}
            </span>
          );
        }

        if (piece.kind === "code") {
          return (
            <code key={`c-${idx}-${piece.rawStart}`} className="inline-code">
              {piece.span.text}
            </code>
          );
        }

        if (piece.kind === "fnref") {
          const label = piece.ref.label || "*";
          const noteId = piece.ref.note_block_id;
          return (
            <button
              key={`f-${idx}-${piece.rawStart}`}
              type="button"
              className="footnote-ref"
              title={noteId ? `查看脚注 ${label}` : `脚注 ${label}`}
              onClick={(event) => {
                event.stopPropagation();
                if (!noteId) return;
                if (onPreviewFootnote) {
                  onPreviewFootnote(noteId, event.currentTarget, label);
                } else {
                  onGoFootnote?.(noteId);
                }
              }}
            >
              {label}
            </button>
          );
        }

        const absoluteStart = baseOffset + piece.rawStart;
        const slices = splitTextByAnnotations(piece.text, absoluteStart, annotationSpans);

        return (
          <Fragment key={`t-${idx}-${piece.rawStart}`}>
            {slices.map((slice, sIdx) => {
              if (slice.annotationId) {
                const annId = slice.annotationId;
                const isActive = activeAnnotationId === annId;
                return (
                  <mark
                    key={`a-${sIdx}-${slice.rawStart}`}
                    data-annotation-id={annId}
                    data-text-start={slice.rawStart}
                    className={`reader-annotation${slice.hasNote ? " has-note" : ""}${isActive ? " is-active" : ""}`}
                    onClick={(event) => {
                      event.stopPropagation();
                      onClickAnnotation?.(annId, event.currentTarget);
                    }}
                  >
                    {slice.text}
                  </mark>
                );
              }
              return (
                <span key={`p-${sIdx}-${slice.rawStart}`} data-text-start={slice.rawStart}>
                  {slice.text}
                </span>
              );
            })}
          </Fragment>
        );
      })}
    </>
  );
}
