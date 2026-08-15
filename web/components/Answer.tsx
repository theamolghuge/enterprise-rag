"use client";

import { Fragment, type ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { citationSegments } from "@/lib/citations";

/**
 * Renders an answer as Markdown, because the model writes Markdown: headings, lists and bold
 * runs arrive as syntax, and displaying them literally made answers read as `**Infosys**`.
 *
 * Raw HTML is deliberately not enabled. The text is model output derived from documents any
 * tenant can upload, so treating it as markup would let an uploaded file inject script into
 * another user's page. `react-markdown` escapes HTML unless `rehype-raw` is added — do not add
 * it. Link targets are also filtered by its default URL transform, which drops `javascript:`.
 *
 * Inline `[1]` markers become buttons that reveal the passage they point at, which is the
 * difference between a citation you can check and a number you have to trust.
 */
export function Answer({
  text,
  onCite,
  streaming,
}: {
  text: string;
  onCite?: (index: number) => void;
  streaming?: boolean;
}) {
  return (
    <div className={`text-sm leading-relaxed break-words ${streaming ? "caret" : ""}`}>
      <Markdown remarkPlugins={[remarkGfm]} components={markdownComponents(onCite)}>
        {text}
      </Markdown>
    </div>
  );
}

/**
 * Turns `[1]` inside a text run into a chip. Only strings are touched: nested elements are
 * left alone because their own renderer below decorates their children in turn, which avoids
 * cloning elements to reach inside them.
 */
function decorate(children: ReactNode, onCite?: (index: number) => void): ReactNode {
  if (typeof children === "string") return chips(children, onCite);
  if (Array.isArray(children)) {
    return children.map((child, i) =>
      typeof child === "string" ? (
        <Fragment key={i}>{chips(child, onCite)}</Fragment>
      ) : (
        child
      ),
    );
  }
  return children;
}

function chips(text: string, onCite?: (index: number) => void): ReactNode {
  if (!text.includes("[")) return text;
  const segments = citationSegments(text);
  if (segments.every((segment) => "text" in segment)) return text;

  return segments.map((segment, i) =>
    "text" in segment ? (
      <Fragment key={i}>{segment.text}</Fragment>
    ) : (
      <button
        key={i}
        type="button"
        onClick={() => onCite?.(segment.citation)}
        title={`Show source ${segment.citation}`}
        className="mx-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded bg-accent/15 px-1 align-super font-mono text-[10px] text-accent transition hover:bg-accent/30"
      >
        {segment.citation}
      </button>
    ),
  );
}

function markdownComponents(onCite?: (index: number) => void): Components {
  const inline = (children: ReactNode) => decorate(children, onCite);

  return {
    p: ({ children }) => <p className="mb-3 last:mb-0">{inline(children)}</p>,
    strong: ({ children }) => (
      <strong className="font-semibold text-white">{inline(children)}</strong>
    ),
    em: ({ children }) => <em className="italic">{inline(children)}</em>,
    ul: ({ children }) => (
      <ul className="mb-3 list-disc space-y-1.5 pl-5 marker:text-muted last:mb-0">
        {children}
      </ul>
    ),
    ol: ({ children }) => (
      <ol className="mb-3 list-decimal space-y-1.5 pl-5 marker:text-muted last:mb-0">
        {children}
      </ol>
    ),
    li: ({ children }) => <li className="pl-1">{inline(children)}</li>,
    h1: ({ children }) => (
      <h3 className="mt-4 mb-2 text-sm font-semibold first:mt-0">{inline(children)}</h3>
    ),
    h2: ({ children }) => (
      <h3 className="mt-4 mb-2 text-sm font-semibold first:mt-0">{inline(children)}</h3>
    ),
    h3: ({ children }) => (
      <h4 className="mt-3 mb-1.5 text-[13px] font-semibold first:mt-0">
        {inline(children)}
      </h4>
    ),
    a: ({ children, href }) => (
      <a
        href={href}
        target="_blank"
        rel="noreferrer noopener"
        className="text-accent underline decoration-accent/40 underline-offset-2 hover:decoration-accent"
      >
        {children}
      </a>
    ),
    code: ({ children, className }) => {
      const fenced = typeof className === "string" && className.includes("language-");
      if (fenced) return <code className="font-mono text-xs">{children}</code>;
      return (
        <code className="rounded bg-edge/70 px-1 py-0.5 font-mono text-[12px]">
          {children}
        </code>
      );
    },
    pre: ({ children }) => (
      <pre className="mb-3 overflow-x-auto rounded-lg border border-edge bg-surface p-3 last:mb-0">
        {children}
      </pre>
    ),
    blockquote: ({ children }) => (
      <blockquote className="mb-3 border-l-2 border-edge pl-3 text-muted last:mb-0">
        {children}
      </blockquote>
    ),
    hr: () => <hr className="my-3 border-edge" />,
    table: ({ children }) => (
      <div className="mb-3 overflow-x-auto last:mb-0">
        <table className="w-full border-collapse text-xs">{children}</table>
      </div>
    ),
    th: ({ children }) => (
      <th className="border border-edge bg-panel px-2 py-1 text-left font-medium">
        {inline(children)}
      </th>
    ),
    td: ({ children }) => (
      <td className="border border-edge px-2 py-1 align-top">{inline(children)}</td>
    ),
  };
}
