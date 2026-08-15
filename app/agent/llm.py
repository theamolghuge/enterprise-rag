"""LLM clients that stream text and request tool calls.

Two implementations behind one protocol, the same arrangement as `app/embeddings.py`.
`OpenAIChatClient` is production. `ScriptedLLMClient` replays a fixed sequence of events and
records the messages it was given, which is what lets the agent tests assert on the loop's
behaviour without a network call or an API key.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import AsyncIterator, Iterable, Protocol, Sequence

from app.openai_errors import is_quota_exhausted


class TransientLLMError(RuntimeError):
    """A rate limit or a 5xx: worth retrying."""


class PermanentLLMError(RuntimeError):
    """A rejected key or a malformed request: retrying cannot help."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str
    """Raw JSON as the model produced it. Parsed by the tool, which must tolerate garbage:
    a model can and does emit invalid JSON."""


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class TurnFinished:
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = "stop"


LLMEvent = TextDelta | TurnFinished


class LLMClient(Protocol):
    model: str

    def stream(
        self, messages: Sequence[dict], tools: Sequence[dict] = ()
    ) -> AsyncIterator[LLMEvent]: ...


@dataclass
class ScriptedLLMClient:
    """Replays `turns`, one per call to `stream`, and keeps every message list it saw."""

    turns: list[list[LLMEvent]]
    model: str = "scripted"
    seen_messages: list[list[dict]] = field(default_factory=list)
    seen_tools: list[list[dict]] = field(default_factory=list)

    async def stream(
        self, messages: Sequence[dict], tools: Sequence[dict] = ()
    ) -> AsyncIterator[LLMEvent]:
        self.seen_messages.append([dict(m) for m in messages])
        self.seen_tools.append([dict(t) for t in tools])

        if not self.turns:
            raise AssertionError("ScriptedLLMClient ran out of scripted turns")

        for event in self.turns.pop(0):
            yield event


@dataclass
class CannedLLMClient:
    """Development only: searches once for whatever was asked, then streams a fixed answer.

    It reasons about nothing, so never mistake its output for model quality. What it is for
    is exercising the real SSE contract -- event names, ordering, token-by-token delivery,
    citations -- so a frontend can be built and the streaming path verified without an API
    key or a token budget.
    """

    model: str = "canned"

    async def stream(
        self, messages: Sequence[dict], tools: Sequence[dict] = ()
    ) -> AsyncIterator[LLMEvent]:
        searched = any(message.get("role") == "tool" for message in messages)

        if tools and not searched:
            question = next(
                (
                    m.get("content", "")
                    for m in reversed(messages)
                    if m.get("role") == "user"
                ),
                "",
            )
            import json as _json

            yield TurnFinished(
                tool_calls=(
                    ToolCall(
                        id="canned_call_1",
                        name=tools[0]["function"]["name"],
                        arguments=_json.dumps({"query": question}),
                    ),
                ),
            )
            return

        found = searched and '"results": []' not in str(
            next(m for m in reversed(messages) if m.get("role") == "tool").get("content")
        )
        sentence = (
            "Based on the retrieved excerpts, here is what the knowledge base says [1]."
            if found
            else "The knowledge base has no information on that."
        )
        for word in sentence.split(" "):
            await asyncio.sleep(0.02)
            yield TextDelta(word + " ")
        yield TurnFinished()


class OpenAIChatClient:
    def __init__(
        self,
        model: str,
        api_key: str,
        temperature: float = 0.2,
        max_attempts: int = 4,
        base_url: str | None = None,
        default_headers: dict[str, str] | None = None,
    ) -> None:
        from openai import AsyncOpenAI

        self.model = model
        self.temperature = temperature
        self.max_attempts = max_attempts
        # `base_url` is what lets an OpenAI-compatible gateway such as OpenRouter reuse this
        # client wholesale: same wire format, same streaming semantics, same tool-call
        # fragmentation, different host and model catalogue.
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            default_headers=default_headers or None,
        )

    async def stream(
        self, messages: Sequence[dict], tools: Sequence[dict] = ()
    ) -> AsyncIterator[LLMEvent]:
        stream = await self._open(messages, tools)

        # Tool calls arrive fragmented across deltas: an id in one chunk, the name in
        # another, the JSON arguments a few characters at a time. Accumulate by index.
        partial: dict[int, dict[str, str]] = {}
        finish_reason = "stop"

        async for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta

            if delta is not None and delta.content:
                yield TextDelta(delta.content)

            if delta is not None and delta.tool_calls:
                for fragment in delta.tool_calls:
                    slot = partial.setdefault(
                        fragment.index, {"id": "", "name": "", "arguments": ""}
                    )
                    if fragment.id:
                        slot["id"] = fragment.id
                    if fragment.function is not None:
                        if fragment.function.name:
                            slot["name"] = fragment.function.name
                        if fragment.function.arguments:
                            slot["arguments"] += fragment.function.arguments

            if choice.finish_reason:
                finish_reason = choice.finish_reason

        yield TurnFinished(
            tool_calls=tuple(
                ToolCall(
                    id=partial[index]["id"] or f"call_{index}",
                    name=partial[index]["name"],
                    arguments=partial[index]["arguments"] or "{}",
                )
                for index in sorted(partial)
            ),
            finish_reason=finish_reason,
        )

    async def _open(self, messages: Sequence[dict], tools: Sequence[dict]):
        from openai import APIConnectionError, APIStatusError, RateLimitError

        for attempt in range(1, self.max_attempts + 1):
            try:
                return await self._client.chat.completions.create(
                    model=self.model,
                    messages=list(messages),
                    tools=list(tools) or None,
                    temperature=self.temperature,
                    stream=True,
                )
            except RateLimitError as exc:
                if is_quota_exhausted(exc):
                    raise PermanentLLMError(
                        "OpenAI rejected the request: the account has no credits "
                        "remaining. Add credits, or set LLM_PROVIDER=canned to work "
                        "offline. Retrying cannot help."
                    ) from exc
                await self._backoff(attempt, exc)
            except APIConnectionError as exc:
                await self._backoff(attempt, exc)
            except APIStatusError as exc:
                if exc.status_code < 500:
                    raise PermanentLLMError(str(exc)) from exc
                await self._backoff(attempt, exc)
        raise TransientLLMError("unreachable")

    async def _backoff(self, attempt: int, exc: Exception) -> None:
        if attempt >= self.max_attempts:
            raise TransientLLMError(
                f"completion failed after {attempt} attempts: {exc}"
            ) from exc
        await asyncio.sleep(min(2.0**attempt, 20.0) * (0.5 + random.random()))


def collect_text(events: Iterable[LLMEvent]) -> str:
    return "".join(e.text for e in events if isinstance(e, TextDelta))
