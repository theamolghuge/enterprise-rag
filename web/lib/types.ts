export type Citation = {
  index: number;
  chunk_id: string;
  document_id: string;
  document_title: string;
  ordinal: number;
};

/** Mirrors the event names emitted by app/api/routes/chat.py. */
export type AgentEvent =
  | { event: "status"; data: { phase: string } }
  | { event: "tool_call"; data: { name: string; query: string } }
  | {
      event: "tool_result";
      data: { name: string; result_count: number; failed: boolean };
    }
  | { event: "delta"; data: { text: string } }
  | { event: "citations"; data: { items: Citation[] } }
  | {
      event: "done";
      data: { finish_reason: string; steps: number; grounded: boolean };
    }
  | { event: "error"; data: { message: string; retryable: boolean } };

export type Session = {
  token: string;
  tenantId: string;
  userId: string;
  roleLevel: number;
  label: string;
};

export type JobStatus = {
  job_id: string;
  status: "pending" | "running" | "succeeded" | "failed";
  title: string;
  source_uri: string;
  attempts: number;
  chunk_count: number | null;
  document_id: string | null;
  error: string | null;
};

export type DocumentSummary = {
  id: string;
  title: string;
  role_level: number;
  source_uri: string;
  chunk_count: number;
  created_at: string;
};

export type SearchHit = {
  chunk_id: string;
  document_id: string;
  document_title: string;
  ordinal: number;
  content: string;
  score: number;
  semantic_rank: number | null;
  keyword_rank: number | null;
  citation: string;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  citations: Citation[];
  /** What the agent did, in order. Collapsed behind a summary once the turn finishes. */
  activity: string[];
  /** Counted from the events rather than parsed back out of `activity` strings. */
  searches: number;
  passages: number;
  grounded?: boolean;
  finishReason?: string;
  error?: string;
  streaming?: boolean;
};
