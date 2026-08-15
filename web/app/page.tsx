"use client";

import { useEffect, useState } from "react";
import { Chat } from "@/components/Chat";
import { KnowledgePanel } from "@/components/KnowledgePanel";
import { SessionPanel } from "@/components/SessionPanel";
import { API_BASE, checkReady } from "@/lib/api";
import { useSession } from "@/lib/session";

export default function Home() {
  const state = useSession();
  const [ready, setReady] = useState<boolean | null>(null);

  useEffect(() => {
    void checkReady().then(setReady);
  }, []);

  // h-dvh rather than h-screen: on mobile browsers 100vh includes the retracting toolbar, so
  // the composer would sit below the fold.
  return (
    <main className="flex h-dvh">
      <aside className="scrollable flex w-80 shrink-0 flex-col gap-4 overflow-y-auto border-r border-edge bg-panel/40 p-4">
        <header>
          <h1 className="text-base font-semibold">Enterprise RAG</h1>
          <p className="mt-1 text-xs text-muted">
            Role-aware retrieval over internal knowledge
          </p>
        </header>

        <SessionPanel state={state} />
        <KnowledgePanel session={state.session} />

        <footer className="mt-auto text-[11px] text-muted">
          <p className="flex items-center gap-1.5">
            <span
              className={`inline-block size-1.5 rounded-full ${
                ready === null
                  ? "bg-muted"
                  : ready
                    ? "bg-emerald-400"
                    : "bg-red-400"
              }`}
            />
            {ready === null
              ? "Checking API…"
              : ready
                ? "API ready"
                : "API unreachable"}
          </p>
          <p className="mt-1 truncate opacity-70">{API_BASE}</p>
        </footer>
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center justify-between gap-4 border-b border-edge px-6 py-3">
          <div className="min-w-0">
            <h2 className="text-sm font-medium">Chat</h2>
            <p className="text-[11px] text-muted">
              Answers are drawn only from documents your session can see
            </p>
          </div>
          {state.session && (
            <span
              className="shrink-0 rounded-full border border-edge bg-panel px-3 py-1 text-xs whitespace-nowrap text-muted"
              title="Retrieval is scoped to this tenant and clearance"
            >
              {state.session.label}
            </span>
          )}
        </div>
        <Chat session={state.session} />
      </section>
    </main>
  );
}
