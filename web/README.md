# Web client

Next.js 16 App Router, TypeScript, Tailwind 4. Chat with streaming answers and citations,
document upload with job polling, and a session switcher for tenant and clearance.

## Running

The API must be up first, with dev tokens enabled and this origin allowed through CORS —
`make api-dev` from the repository root does both:

```bash
npm install
npm run dev      # http://localhost:3000
```

Point elsewhere with `NEXT_PUBLIC_API_BASE` (see `.env.local.example`); whatever you set must
also appear in the API's `CORS_ORIGINS`.

```bash
npm test         # SSE parser and citation splitting, via Node's built-in runner
npm run typecheck
npm run build
```

## How it is put together

```
lib/sse.ts        SSE parsing over fetch, plus its tests
lib/api.ts        Typed API client; every request carries the session bearer token
lib/session.ts    Tenant and clearance selection, minting a dev token per change
lib/citations.ts  Splits [1] markers out of answer text, plus its tests
lib/types.ts      Mirrors the agent event payloads emitted by app/api/routes/chat.py
components/       Chat transcript, answer renderer, knowledge panel, session panel
```

Three constraints worth knowing before changing anything here.

**This client renders; it does not authorise.** It shows the session's tenant and clearance,
but never filters results by them. Row-Level Security already decided what the API could
return, and a second filter in TypeScript could only ever drift from the first. If something
should be hidden, hide it in the database.

**SSE goes through `readEventStream`, not `EventSource`.** `EventSource` only issues GET
requests and cannot set an `Authorization` header, while `/v1/chat/stream` is an authenticated
POST. Reading the `fetch` body directly also makes cancellation work: pressing Stop aborts the
request and the server abandons the generation. Note that `sse-starlette` frames records with
CRLF — splitting on `\n\n` alone silently yields zero events from a healthy stream, which is
why `lib/sse.test.ts` exists.

**Answers are Markdown, and must never be rendered as HTML.** The model writes Markdown, so
`components/Answer.tsx` renders it with `react-markdown`; before that, answers read as
`**Infosys**`. That text is model output derived from documents any tenant can upload, which
makes it untrusted input. `react-markdown` escapes embedded HTML by default and filters
`javascript:` URLs — **do not add `rehype-raw`**, and do not reach for
`dangerouslySetInnerHTML`, or an uploaded file becomes a script injection into another user's
page.

Inline `[1]` markers are turned into buttons that highlight the source they point at. The
splitting lives in `lib/citations.ts` rather than the component because it runs against every
prefix of a streaming answer — a half-arrived `[1` must stay literal until its bracket closes —
and because Node's test runner cannot parse JSX.
