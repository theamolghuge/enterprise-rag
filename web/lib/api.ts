/**
 * Typed client for the RAG API.
 *
 * Every call carries the session's bearer token. The token is never a long-lived secret
 * baked into the bundle: in development it comes from POST /v1/dev/token, and in a real
 * deployment it would come from the identity provider.
 */

import { readEventStream } from "./sse";
import type {
  AgentEvent,
  DocumentSummary,
  JobStatus,
  SearchHit,
  Session,
} from "./types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** Turns the API's status codes into something a person can act on. */
  get humanMessage(): string {
    if (this.status === 401) return "Session expired or the token is invalid.";
    if (this.status === 403)
      return "Your role does not grant this. Raise clearance in the session panel.";
    if (this.status === 429)
      return "Rate limit reached. Wait for the window to reset and retry.";
    if (this.status === 503)
      return "The agent is not configured: the API has no LLM provider. Set OPENAI_API_KEY or LLM_PROVIDER=canned.";
    return this.message;
  }
}

async function request<T>(
  path: string,
  init: RequestInit & { token?: string } = {},
): Promise<T> {
  const { token, headers, ...rest } = init;
  const response = await fetch(`${API_BASE}${path}`, {
    ...rest,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
  });

  if (!response.ok) throw new ApiError(response.status, await detail(response));
  return (await response.json()) as T;
}

async function detail(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") return body.detail;
    return JSON.stringify(body);
  } catch {
    return `${response.status} ${response.statusText}`;
  }
}

export async function mintDevToken(input: {
  tenantId: string;
  userId: string;
  roleLevel: number;
}): Promise<{ token: string }> {
  return request<{ token: string }>("/v1/dev/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      tenant_id: input.tenantId,
      user_id: input.userId,
      role_level: input.roleLevel,
    }),
  });
}

export async function search(
  session: Session,
  query: string,
  limit = 10,
): Promise<{ results: SearchHit[]; count: number }> {
  return request("/v1/search", {
    method: "POST",
    token: session.token,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, limit }),
  });
}

export async function uploadDocument(
  session: Session,
  file: File,
  title?: string,
): Promise<{ job_id: string; status: string; title: string }> {
  const form = new FormData();
  form.append("file", file);
  if (title) form.append("title", title);

  // No Content-Type header: the browser must set the multipart boundary itself.
  return request("/v1/documents", {
    method: "POST",
    token: session.token,
    body: form,
  });
}

export async function listDocuments(
  session: Session,
): Promise<{ count: number; documents: DocumentSummary[] }> {
  return request("/v1/documents", { token: session.token });
}

export async function deleteDocument(
  session: Session,
  documentId: string,
): Promise<void> {
  const response = await fetch(`${API_BASE}/v1/documents/${documentId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${session.token}` },
  });
  // 204 carries no body, so this cannot go through request().
  if (!response.ok) throw new ApiError(response.status, await detail(response));
}

export async function readJob(
  session: Session,
  jobId: string,
): Promise<JobStatus> {
  return request(`/v1/documents/jobs/${jobId}`, { token: session.token });
}

export async function checkReady(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE}/readyz`);
    return response.ok;
  } catch {
    return false;
  }
}

/**
 * Streams one chat turn. Yields decoded agent events as they arrive; a non-2xx response
 * still raises, so auth and rate-limit failures surface before any stream begins.
 */
export async function* streamChat(
  session: Session,
  message: string,
  history: { role: "user" | "assistant"; content: string }[],
  signal: AbortSignal,
): AsyncGenerator<AgentEvent> {
  const response = await fetch(`${API_BASE}/v1/chat/stream`, {
    method: "POST",
    signal,
    headers: {
      Authorization: `Bearer ${session.token}`,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({ message, history }),
  });

  if (!response.ok) throw new ApiError(response.status, await detail(response));

  for await (const raw of readEventStream(response, signal)) {
    // sse-starlette sends its own keep-alive pings; they carry no agent payload.
    if (raw.event === "ping") continue;
    try {
      yield { event: raw.event, data: JSON.parse(raw.data) } as AgentEvent;
    } catch {
      // A malformed record should not kill an otherwise good stream.
      continue;
    }
  }
}
