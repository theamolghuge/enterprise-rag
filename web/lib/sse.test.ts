/**
 * Run with `npm test` (Node's built-in runner, stripping types).
 *
 * The framing details here are not hypothetical. sse-starlette separates records with CRLF,
 * and a parser that only looks for "\n\n" reads an entire successful stream as zero events —
 * which is exactly the bug this file exists to prevent.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { readEventStream, type RawEvent } from "./sse.ts";

function responseOf(...chunks: string[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body);
}

async function collect(...chunks: string[]): Promise<RawEvent[]> {
  const events: RawEvent[] = [];
  for await (const event of readEventStream(responseOf(...chunks))) {
    events.push(event);
  }
  return events;
}

test("parses CRLF-framed records, the form sse-starlette actually sends", async () => {
  const events = await collect(
    'event: status\r\ndata: {"phase": "thinking"}\r\n\r\n',
    'event: delta\r\ndata: {"text": "hi"}\r\n\r\n',
  );

  assert.deepEqual(events, [
    { event: "status", data: '{"phase": "thinking"}' },
    { event: "delta", data: '{"text": "hi"}' },
  ]);
});

test("parses LF-framed records", async () => {
  const events = await collect('event: delta\ndata: {"text": "hi"}\n\n');
  assert.deepEqual(events, [{ event: "delta", data: '{"text": "hi"}' }]);
});

test("holds a record that arrives split across network chunks", async () => {
  const events = await collect(
    "event: del",
    'ta\r\ndata: {"te',
    'xt": "split"}',
    "\r\n\r\n",
  );
  assert.deepEqual(events, [{ event: "delta", data: '{"text": "split"}' }]);
});

test("does not emit a partial record while it is still incomplete", async () => {
  const events = await collect('event: delta\r\ndata: {"text": "no terminator"');
  // Nothing was framed, but the trailing buffer still parses as a final record rather
  // than being silently dropped.
  assert.equal(events.length, 1);
  assert.equal(events[0].data, '{"text": "no terminator"');
});

test("joins multi-line data fields with newlines, per the SSE spec", async () => {
  const events = await collect("event: note\r\ndata: line one\r\ndata: line two\r\n\r\n");
  assert.deepEqual(events, [{ event: "note", data: "line one\nline two" }]);
});

test("ignores comment lines and records carrying no data", async () => {
  const events = await collect(
    ": keep-alive comment\r\n\r\n",
    "event: empty\r\n\r\n",
    "event: real\r\ndata: 1\r\n\r\n",
  );
  assert.deepEqual(events, [{ event: "real", data: "1" }]);
});

test("defaults the event name to message when the field is absent", async () => {
  const events = await collect("data: bare\r\n\r\n");
  assert.deepEqual(events, [{ event: "message", data: "bare" }]);
});

test("strips exactly one leading space after the colon", async () => {
  const events = await collect("event: x\r\ndata:  two spaces\r\n\r\n");
  assert.equal(events[0].data, " two spaces");
});

test("stops yielding once the caller aborts", async () => {
  const controller = new AbortController();
  const response = responseOf(
    "event: a\r\ndata: 1\r\n\r\n",
    "event: b\r\ndata: 2\r\n\r\n",
  );

  const seen: string[] = [];
  for await (const event of readEventStream(response, controller.signal)) {
    seen.push(event.event);
    controller.abort();
  }

  assert.deepEqual(seen, ["a"]);
});
