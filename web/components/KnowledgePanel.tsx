"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  deleteDocument,
  listDocuments,
  readJob,
  uploadDocument,
} from "@/lib/api";
import { CLEARANCES } from "@/lib/session";
import type { DocumentSummary, JobStatus, Session } from "@/lib/types";

/** Ingestion is asynchronous, so the UI polls the job it was handed. */
const POLL_INTERVAL_MS = 900;
const POLL_TIMEOUT_MS = 120_000;

type Tracked = {
  jobId: string;
  title: string;
  status: JobStatus["status"] | "uploading";
  error: string | null;
};

export function KnowledgePanel({ session }: { session: Session | null }) {
  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [jobs, setJobs] = useState<Tracked[]>([]);
  const [dragging, setDragging] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const timers = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

  useEffect(
    () => () => {
      timers.current.forEach(clearTimeout);
      timers.current.clear();
    },
    [],
  );

  const refresh = useCallback(async (active: Session) => {
    try {
      const { documents } = await listDocuments(active);
      setDocuments(documents);
      setListError(null);
    } catch (cause) {
      setListError(cause instanceof ApiError ? cause.humanMessage : String(cause));
    }
  }, []);

  // The list is per identity: changing tenant or clearance changes what exists.
  useEffect(() => {
    if (!session) {
      setDocuments([]);
      return;
    }
    setConfirming(null);
    void refresh(session);
  }, [session, refresh]);

  const poll = useCallback(
    (active: Session, jobId: string, startedAt: number) => {
      const tick = async () => {
        try {
          const job = await readJob(active, jobId);
          setJobs((current) =>
            current.map((tracked) =>
              tracked.jobId === jobId
                ? { ...tracked, status: job.status, title: job.title, error: job.error }
                : tracked,
            ),
          );

          if (job.status === "succeeded") {
            await refresh(active);
            // The document now appears in the list below, so stop tracking the job.
            setJobs((current) => current.filter((t) => t.jobId !== jobId));
            return;
          }
          if (job.status === "failed") return;

          if (Date.now() - startedAt > POLL_TIMEOUT_MS) {
            setJobs((current) =>
              current.map((tracked) =>
                tracked.jobId === jobId
                  ? {
                      ...tracked,
                      error: "Still pending after two minutes. Is the worker running?",
                    }
                  : tracked,
              ),
            );
            return;
          }

          const timer = setTimeout(tick, POLL_INTERVAL_MS);
          timers.current.add(timer);
        } catch (cause) {
          const message =
            cause instanceof ApiError ? cause.humanMessage : String(cause);
          setJobs((current) =>
            current.map((tracked) =>
              tracked.jobId === jobId ? { ...tracked, error: message } : tracked,
            ),
          );
        }
      };
      void tick();
    },
    [refresh],
  );

  const send = useCallback(
    async (files: FileList | null) => {
      if (!session || !files?.length) return;

      for (const file of Array.from(files)) {
        const placeholder: Tracked = {
          jobId: `pending:${file.name}:${Date.now()}`,
          title: file.name,
          status: "uploading",
          error: null,
        };
        setJobs((current) => [placeholder, ...current]);

        try {
          const accepted = await uploadDocument(session, file);
          setJobs((current) =>
            current.map((tracked) =>
              tracked.jobId === placeholder.jobId
                ? {
                    ...tracked,
                    jobId: accepted.job_id,
                    title: accepted.title,
                    status: "pending",
                  }
                : tracked,
            ),
          );
          poll(session, accepted.job_id, Date.now());
        } catch (cause) {
          const message =
            cause instanceof ApiError ? cause.humanMessage : String(cause);
          setJobs((current) =>
            current.map((tracked) =>
              tracked.jobId === placeholder.jobId
                ? { ...tracked, status: "failed", error: message }
                : tracked,
            ),
          );
        }
      }
    },
    [session, poll],
  );

  const remove = useCallback(
    async (documentId: string) => {
      if (!session) return;
      setDeleting(documentId);
      try {
        await deleteDocument(session, documentId);
        setDocuments((current) => current.filter((d) => d.id !== documentId));
        setConfirming(null);
      } catch (cause) {
        setListError(
          cause instanceof ApiError ? cause.humanMessage : String(cause),
        );
      } finally {
        setDeleting(null);
      }
    },
    [session],
  );

  return (
    <section className="rounded-xl border border-edge bg-panel p-4">
      <h2 className="mb-3 text-sm font-semibold tracking-wide">Knowledge</h2>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void send(e.dataTransfer.files);
        }}
        onClick={() => input.current?.click()}
        className={`cursor-pointer rounded-lg border border-dashed p-4 text-center text-xs transition ${
          dragging
            ? "border-accent bg-accent/10 text-ink"
            : "border-edge text-muted hover:border-muted/60"
        }`}
      >
        <input
          ref={input}
          type="file"
          multiple
          accept=".pdf,.docx,.txt,.md"
          className="hidden"
          onChange={(e) => {
            void send(e.target.files);
            e.target.value = "";
          }}
        />
        <p className="font-medium text-ink">Drop a document</p>
        <p className="mt-1">PDF, DOCX, TXT, MD</p>
      </div>

      <p className="mt-3 text-xs leading-relaxed text-muted">
        Uploads inherit your current clearance, so a document added as Executive
        is invisible to an Employee.
      </p>

      {jobs.length > 0 && (
        <ul className="mt-3 space-y-2">
          {jobs.map((job) => (
            <li
              key={job.jobId}
              className="rounded-lg border border-edge bg-surface px-3 py-2 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-medium" title={job.title}>
                  {job.title}
                </span>
                <StatusBadge status={job.status} />
              </div>
              {job.error && <p className="mt-1 text-red-300">{job.error}</p>}
            </li>
          ))}
        </ul>
      )}

      <div className="mt-4 border-t border-edge pt-3">
        <div className="mb-2 flex items-baseline justify-between">
          <h3 className="text-xs font-medium text-ink">
            Visible to you
            {documents.length > 0 && (
              <span className="ml-1 text-muted">({documents.length})</span>
            )}
          </h3>
          {session && (
            <button
              type="button"
              onClick={() => void refresh(session)}
              className="text-[10px] text-muted transition hover:text-ink"
            >
              refresh
            </button>
          )}
        </div>

        {listError && (
          <p className="mb-2 rounded-lg border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-300">
            {listError}
          </p>
        )}

        {documents.length === 0 ? (
          <p className="text-xs text-muted">
            Nothing here yet at this tenant and clearance.
          </p>
        ) : (
          <ul className="space-y-2">
            {documents.map((document) => (
              <li
                key={document.id}
                className="rounded-lg border border-edge bg-surface px-3 py-2 text-xs"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate font-medium" title={document.title}>
                      {document.title}
                    </p>
                    <p className="mt-0.5 text-[10px] text-muted">
                      {document.chunk_count} chunk
                      {document.chunk_count === 1 ? "" : "s"} ·{" "}
                      {clearanceLabel(document.role_level)}
                    </p>
                  </div>

                  {confirming === document.id ? (
                    <div className="flex shrink-0 items-center gap-1">
                      <button
                        type="button"
                        disabled={deleting === document.id}
                        onClick={() => void remove(document.id)}
                        className="rounded border border-red-500/40 bg-red-500/10 px-2 py-0.5 text-[10px] text-red-300 transition hover:bg-red-500/20 disabled:opacity-50"
                      >
                        {deleting === document.id ? "deleting…" : "confirm"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirming(null)}
                        className="rounded border border-edge px-2 py-0.5 text-[10px] text-muted transition hover:text-ink"
                      >
                        cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirming(document.id)}
                      aria-label={`Delete ${document.title}`}
                      className="shrink-0 rounded border border-edge px-2 py-0.5 text-[10px] text-muted transition hover:border-red-500/40 hover:text-red-300"
                    >
                      delete
                    </button>
                  )}
                </div>

                {confirming === document.id && (
                  <p className="mt-2 text-[10px] leading-relaxed text-amber-300/90">
                    Removes the document, its chunks and embeddings, and the
                    uploaded file. This cannot be undone.
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

function clearanceLabel(level: number): string {
  const known = CLEARANCES.find((c) => c.level === level);
  return known ? known.label : `level ${level}`;
}

function StatusBadge({ status }: { status: Tracked["status"] }) {
  const styles: Record<Tracked["status"], string> = {
    uploading: "border-edge text-muted",
    pending: "border-amber-500/30 bg-amber-500/10 text-amber-300",
    running: "border-accent/40 bg-accent/10 text-accent",
    succeeded: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
    failed: "border-red-500/30 bg-red-500/10 text-red-300",
  };
  return (
    <span
      className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] ${styles[status]}`}
    >
      {status}
    </span>
  );
}
