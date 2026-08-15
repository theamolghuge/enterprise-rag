"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Answer } from "@/components/Answer";
import { ApiError, streamChat } from "@/lib/api";
import type { ChatMessage, Citation, Session } from "@/lib/types";

/**
 * The transcript is the source of truth for history sent upstream. The API accepts prior
 * user and assistant turns only — tool results are not replayed — so we send exactly that.
 */
const HISTORY_LIMIT = 20;

/** Autoscroll only while the reader is already at the bottom, so scrolling up to re-read
 * something is not yanked back down by the next token. */
const NEAR_BOTTOM_PX = 120;

export function Chat({ session }: { session: Session | null }) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [adrift, setAdrift] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const box = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (pinned.current) {
      const node = scroller.current;
      // Instant, not smooth: a smooth scroll restarts on every token and never catches up.
      node?.scrollTo({ top: node.scrollHeight });
    }
  }, [messages]);

  const jumpToLatest = useCallback(() => {
    const node = scroller.current;
    if (!node) return;
    pinned.current = true;
    setAdrift(false);
    node.scrollTo({ top: node.scrollHeight, behavior: "smooth" });
  }, []);

  useEffect(() => () => abort.current?.abort(), []);

  // Grow the composer with its content instead of showing a scrollbar in one row.
  useEffect(() => {
    const node = box.current;
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${Math.min(node.scrollHeight, 200)}px`;
  }, [draft]);

  const patch = useCallback((id: string, change: Partial<ChatMessage>) => {
    setMessages((current) =>
      current.map((message) =>
        message.id === id ? { ...message, ...change } : message,
      ),
    );
  }, []);

  /** Appends to the turn's activity log, collapsing an immediate repeat. */
  const appendActivity = useCallback((id: string, line: string) => {
    setMessages((current) =>
      current.map((message) => {
        if (message.id !== id) return message;
        if (message.activity[message.activity.length - 1] === line) return message;
        return { ...message, activity: [...message.activity, line] };
      }),
    );
  }, []);

  const send = useCallback(async () => {
    const question = draft.trim();
    if (!question || !session || busy) return;

    const turnId = crypto.randomUUID();
    const history = messages
      .filter((message) => !message.error && message.text)
      .slice(-HISTORY_LIMIT)
      .map((message) => ({ role: message.role, content: message.text }));

    setDraft("");
    setBusy(true);
    // Asking a question is an explicit request to follow along, wherever the reader had scrolled.
    pinned.current = true;
    setAdrift(false);
    setMessages((current) => [
      ...current,
      {
        id: `${turnId}-q`,
        role: "user",
        text: question,
        citations: [],
        activity: [],
        searches: 0,
        passages: 0,
      },
      {
        id: turnId,
        role: "assistant",
        text: "",
        citations: [],
        activity: [],
        searches: 0,
        passages: 0,
        streaming: true,
      },
    ]);

    const controller = new AbortController();
    abort.current = controller;

    try {
      for await (const event of streamChat(
        session,
        question,
        history,
        controller.signal,
      )) {
        switch (event.event) {
          case "status":
            appendActivity(turnId, labelForPhase(event.data.phase));
            break;
          case "tool_call":
            appendActivity(
              turnId,
              `Searching the knowledge base for “${event.data.query}”`,
            );
            setMessages((current) =>
              current.map((message) =>
                message.id === turnId
                  ? { ...message, searches: message.searches + 1 }
                  : message,
              ),
            );
            break;
          case "tool_result":
            appendActivity(
              turnId,
              event.data.failed
                ? "Search failed"
                : `Retrieved ${event.data.result_count} passage${
                    event.data.result_count === 1 ? "" : "s"
                  }`,
            );
            setMessages((current) =>
              current.map((message) =>
                message.id === turnId
                  ? {
                      ...message,
                      passages: message.passages + event.data.result_count,
                    }
                  : message,
              ),
            );
            break;
          case "delta":
            setMessages((current) =>
              current.map((message) =>
                message.id === turnId
                  ? { ...message, text: message.text + event.data.text }
                  : message,
              ),
            );
            break;
          case "citations":
            patch(turnId, { citations: event.data.items });
            break;
          case "done":
            patch(turnId, {
              grounded: event.data.grounded,
              finishReason: event.data.finish_reason,
              streaming: false,
            });
            break;
          case "error":
            patch(turnId, { error: event.data.message, streaming: false });
            break;
        }
      }
    } catch (cause) {
      if (controller.signal.aborted) {
        patch(turnId, { streaming: false, error: "Stopped." });
      } else {
        patch(turnId, {
          streaming: false,
          error: cause instanceof ApiError ? cause.humanMessage : String(cause),
        });
      }
    } finally {
      patch(turnId, { streaming: false });
      setBusy(false);
      abort.current = null;
    }
  }, [draft, session, busy, messages, patch, appendActivity]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      {messages.length > 0 && (
        <div className="flex items-center justify-end border-b border-edge/60 px-6 py-1.5">
          <button
            type="button"
            onClick={() => {
              abort.current?.abort();
              setMessages([]);
            }}
            className="text-[11px] text-muted transition hover:text-ink"
          >
            Clear conversation
          </button>
        </div>
      )}

      <div className="relative min-h-0 flex-1">
        <div
          ref={scroller}
          onScroll={(e) => {
            const node = e.currentTarget;
            const atBottom =
              node.scrollHeight - node.scrollTop - node.clientHeight < NEAR_BOTTOM_PX;
            pinned.current = atBottom;
            // Only a ref would not repaint the jump button, and only state would rerun the
            // autoscroll effect on every scroll event, so the flag is kept in both.
            setAdrift(!atBottom && node.scrollHeight > node.clientHeight);
          }}
          className="scrollable h-full overflow-y-auto px-6 py-6"
        >
          {messages.length === 0 ? (
            <Empty onPick={setDraft} disabled={!session} />
          ) : (
            <div className="mx-auto max-w-3xl space-y-7">
              {messages.map((message) =>
                message.role === "user" ? (
                  <UserTurn key={message.id} message={message} />
                ) : (
                  <AssistantTurn key={message.id} message={message} />
                ),
              )}
            </div>
          )}
        </div>

        {adrift && messages.length > 0 && (
          <button
            type="button"
            onClick={jumpToLatest}
            className="absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-edge bg-panel/95 px-3 py-1.5 text-xs text-muted shadow-lg backdrop-blur transition hover:text-ink"
          >
            {busy ? "Still answering" : "Jump to latest"}
            <span aria-hidden>↓</span>
          </button>
        )}
      </div>

      <div className="border-t border-edge bg-panel/60 px-6 py-4">
        <div className="mx-auto flex max-w-3xl items-end gap-3">
          <textarea
            ref={box}
            rows={1}
            value={draft}
            disabled={!session}
            placeholder={
              session ? "Ask about your documents…" : "Waiting for a session…"
            }
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            className="scrollable max-h-52 flex-1 resize-none overflow-y-auto rounded-xl border border-edge bg-surface px-4 py-3 text-sm outline-none transition placeholder:text-muted focus:border-accent/70 focus:ring-1 focus:ring-accent/20 disabled:opacity-50"
          />
          {busy ? (
            <button
              type="button"
              onClick={() => abort.current?.abort()}
              className="rounded-xl border border-edge px-4 py-3 text-sm text-muted transition hover:border-red-500/40 hover:text-red-300"
            >
              Stop
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void send()}
              disabled={!session || !draft.trim()}
              className="rounded-xl bg-accent px-5 py-3 text-sm font-medium text-surface transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              Ask
            </button>
          )}
        </div>
        <p className="mx-auto mt-2 max-w-3xl text-[11px] text-muted">
          Answers cite retrieved passages. Enter sends, Shift+Enter adds a line.
        </p>
      </div>
    </div>
  );
}

function labelForPhase(phase: string): string {
  if (phase === "thinking") return "Deciding what to look up";
  if (phase === "answering") return "Writing the answer";
  return phase;
}

const EXAMPLES = [
  "Summarise the key points",
  "What does the document say about deadlines?",
  "Who is mentioned and in what role?",
];

function Empty({
  onPick,
  disabled,
}: {
  onPick: (question: string) => void;
  disabled: boolean;
}) {
  return (
    <div className="mx-auto mt-20 max-w-md text-center">
      <h2 className="text-lg font-medium">Ask your internal knowledge</h2>
      <p className="mt-2 text-sm leading-relaxed text-muted">
        Upload a document, then ask a question about it. The agent searches first and
        cites what it used; retrieval is scoped to the tenant and clearance in your
        session.
      </p>
      <div className="mt-5 flex flex-wrap justify-center gap-2">
        {EXAMPLES.map((example) => (
          <button
            key={example}
            type="button"
            disabled={disabled}
            onClick={() => onPick(example)}
            className="rounded-full border border-edge px-3 py-1.5 text-xs text-muted transition hover:border-accent/50 hover:text-ink disabled:opacity-40"
          >
            {example}
          </button>
        ))}
      </div>
    </div>
  );
}

function UserTurn({ message }: { message: ChatMessage }) {
  return (
    <div className="flex justify-end">
      <p className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-accent/15 px-4 py-2.5 text-sm">
        {message.text}
      </p>
    </div>
  );
}

function AssistantTurn({ message }: { message: ChatMessage }) {
  const [highlight, setHighlight] = useState<number | null>(null);
  const sources = useRef<HTMLDivElement>(null);

  const reveal = useCallback((index: number) => {
    setHighlight(index);
    sources.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, []);

  return (
    <div>
      <Activity message={message} />

      <div className="rounded-2xl rounded-bl-sm border border-edge bg-panel px-4 py-3.5">
        {message.text ? (
          <Answer
            text={message.text}
            onCite={reveal}
            streaming={message.streaming}
          />
        ) : (
          message.streaming && !message.error && <Thinking />
        )}

        {message.error && (
          <p className="mt-2 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-300">
            {message.error}
          </p>
        )}

        {!message.streaming && (message.grounded !== undefined || message.text) && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-edge pt-3">
            {message.grounded === true && (
              <Badge tone="good">
                grounded in {message.citations.length} source
                {message.citations.length === 1 ? "" : "s"}
              </Badge>
            )}
            {message.grounded === false && (
              <Badge tone="warn">not grounded — no passage retrieved</Badge>
            )}
            {message.finishReason && message.finishReason !== "stop" && (
              <Badge tone="muted">{message.finishReason}</Badge>
            )}
            <CopyButton text={message.text} />
          </div>
        )}

        {message.citations.length > 0 && (
          <Sources
            ref={sources}
            citations={message.citations}
            highlight={highlight}
            onDismiss={() => setHighlight(null)}
          />
        )}
      </div>
    </div>
  );
}

/**
 * The agent's steps, which used to print as a stack of grey lines above every answer — seven
 * of them for two searches, competing with the answer for attention. While the turn runs the
 * live step is what matters; afterwards it is reference material, so it collapses to one line.
 */
function Activity({ message }: { message: ChatMessage }) {
  const [open, setOpen] = useState(false);
  if (message.activity.length === 0) return null;

  if (message.streaming) {
    return (
      <p className="mb-2 flex items-center gap-2 pl-1 text-[11px] text-muted">
        <Spinner />
        {message.activity[message.activity.length - 1]}
      </p>
    );
  }

  const summary = [
    message.searches > 0 &&
      `${message.searches} search${message.searches === 1 ? "" : "es"}`,
    message.passages > 0 &&
      `${message.passages} passage${message.passages === 1 ? "" : "s"} read`,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="mb-2 pl-1">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex items-center gap-1.5 text-[11px] text-muted transition hover:text-ink"
      >
        <span
          className={`transition-transform ${open ? "rotate-90" : ""}`}
          aria-hidden
        >
          ▸
        </span>
        {summary || "How this answer was found"}
      </button>
      {open && (
        <ol className="mt-1.5 space-y-1 border-l border-edge pl-3">
          {message.activity.map((line, index) => (
            <li key={index} className="text-[11px] text-muted">
              {line}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function Sources({
  ref,
  citations,
  highlight,
  onDismiss,
}: {
  ref: React.Ref<HTMLDivElement>;
  citations: Citation[];
  highlight: number | null;
  onDismiss: () => void;
}) {
  // One document usually contributes several chunks; grouping stops the list reading as
  // "Resume, Resume, Resume" and shows which parts of it were used.
  const byDocument = new Map<string, Citation[]>();
  for (const citation of citations) {
    const group = byDocument.get(citation.document_title) ?? [];
    group.push(citation);
    byDocument.set(citation.document_title, group);
  }

  return (
    <div ref={ref} className="mt-3 border-t border-edge pt-3">
      <div className="mb-2 flex items-center justify-between">
        <h4 className="text-[11px] font-medium tracking-wide text-muted uppercase">
          Sources
        </h4>
        {highlight !== null && (
          <button
            type="button"
            onClick={onDismiss}
            className="text-[10px] text-muted transition hover:text-ink"
          >
            clear highlight
          </button>
        )}
      </div>
      <ul className="space-y-1.5">
        {[...byDocument.entries()].map(([title, group]) => (
          <li
            key={title}
            className={`flex items-baseline gap-2 rounded-lg px-2 py-1.5 text-xs transition ${
              group.some((c) => c.index === highlight)
                ? "bg-accent/10 ring-1 ring-accent/40"
                : "bg-surface/60"
            }`}
          >
            <span className="flex shrink-0 gap-1">
              {group.map((citation) => (
                <span
                  key={citation.chunk_id}
                  className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                    citation.index === highlight
                      ? "bg-accent text-surface"
                      : "bg-edge text-ink"
                  }`}
                >
                  {citation.index}
                </span>
              ))}
            </span>
            <span className="min-w-0 flex-1 truncate text-ink" title={title}>
              {title}
            </span>
            <span className="shrink-0 text-[10px] text-muted">
              {group.length === 1
                ? `part ${group[0].ordinal + 1}`
                : `${group.length} parts`}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  if (!text) return null;

  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        });
      }}
      className="ml-auto text-[10px] text-muted transition hover:text-ink"
    >
      {copied ? "copied" : "copy"}
    </button>
  );
}

function Thinking() {
  return (
    <span className="flex gap-1 py-1" aria-label="Waiting for the first token">
      {[0, 1, 2].map((i) => (
        <span
          key={i}
          className="size-1.5 rounded-full bg-muted"
          style={{ animation: `pulse-dot 1.2s ${i * 0.15}s ease-in-out infinite` }}
        />
      ))}
    </span>
  );
}

function Spinner() {
  return (
    <span
      className="size-2.5 shrink-0 animate-spin rounded-full border border-edge border-t-accent"
      aria-hidden
    />
  );
}

function Badge({
  tone,
  children,
}: {
  tone: "good" | "warn" | "muted";
  children: React.ReactNode;
}) {
  const styles = {
    good: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    warn: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    muted: "border-edge text-muted",
  } as const;
  return (
    <span className={`rounded-full border px-2 py-0.5 text-[10px] ${styles[tone]}`}>
      {children}
    </span>
  );
}
