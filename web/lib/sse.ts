/**
 * Server-Sent Events over fetch.
 *
 * The browser's EventSource can only issue GET requests and cannot set an Authorization
 * header, and our chat endpoint is an authenticated POST. So we read the response body
 * ourselves and parse the wire format: records separated by a blank line, fields as
 * `name: value`.
 *
 * The buffer matters. A network chunk can split a record anywhere, including mid-word inside
 * a data field, so we only dispatch once a record terminator has actually arrived.
 */

export type RawEvent = { event: string; data: string };

export async function* readEventStream(
  response: Response,
  signal?: AbortSignal,
): AsyncGenerator<RawEvent> {
  if (!response.body) throw new Error("response has no body to stream");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      if (signal?.aborted) return;

      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });

      let boundary = findBoundary(buffer);
      while (boundary !== -1) {
        const record = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary.length);
        const parsed = parseRecord(record);
        if (parsed) yield parsed;
        boundary = findBoundary(buffer);
      }
    }

    const trailing = parseRecord(buffer);
    if (trailing) yield trailing;
  } finally {
    reader.releaseLock();
  }
}

type Boundary = { index: number; length: number };

function findBoundary(buffer: string): Boundary | -1 {
  const lf = buffer.indexOf("\n\n");
  const crlf = buffer.indexOf("\r\n\r\n");
  if (lf === -1 && crlf === -1) return -1;
  if (crlf !== -1 && (lf === -1 || crlf < lf)) return { index: crlf, length: 4 };
  return { index: lf, length: 2 };
}

function parseRecord(record: string): RawEvent | null {
  let event = "message";
  const data: string[] = [];

  for (const rawLine of record.split(/\r?\n/)) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(":")) continue;

    const separator = line.indexOf(":");
    const field = separator === -1 ? line : line.slice(0, separator);
    // A single leading space after the colon is part of the framing, not the value.
    const value =
      separator === -1 ? "" : line.slice(separator + 1).replace(/^ /, "");

    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }

  if (data.length === 0) return null;
  return { event, data: data.join("\n") };
}
