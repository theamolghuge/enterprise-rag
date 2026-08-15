/**
 * Splitting `[1]` markers out of an answer, kept apart from the renderer so it can be tested
 * under Node's test runner, which cannot parse JSX.
 *
 * The markers arrive mid-stream, so this runs against partial text on every token: a trailing
 * `[1` is not yet a citation and must stay literal until its closing bracket arrives, or the
 * chip would flicker into existence a character early.
 */

// Indices are 1-based upstream, so `[0]` is never a citation and a leading zero never appears.
// Requiring 1-9 first keeps ordinary bracketed text — `array[0]` — from turning into a chip.
// Inline code is not scanned at all, since the renderer does not decorate `code` children.
//
// Global, so only ever used with matchAll, which does not touch lastIndex. Calling .test() or
// .exec() on this would carry state between calls and return alternating answers.
const CITATION = /\[([1-9]\d?)\]/g;

export type Segment = { text: string } | { citation: number };

export function citationSegments(text: string): Segment[] {
  const segments: Segment[] = [];
  let cursor = 0;

  for (const match of text.matchAll(CITATION)) {
    const at = match.index ?? 0;
    if (at > cursor) segments.push({ text: text.slice(cursor, at) });
    segments.push({ citation: Number(match[1]) });
    cursor = at + match[0].length;
  }
  if (cursor < text.length) segments.push({ text: text.slice(cursor) });

  return segments;
}
