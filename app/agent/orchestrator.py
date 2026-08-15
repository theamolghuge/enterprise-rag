"""The agent loop.

Emits events rather than returning a string, so the HTTP layer can stream tokens as they
arrive and the client can show what the agent is doing while it works. The same generator
backs both the SSE endpoint and the buffered JSON one.

No database connection is held across the loop. Connections are acquired inside tool
execution and released before the next completion request, because a generation can run for
tens of seconds and a pool of ten would otherwise serve ten concurrent chats.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import AsyncIterator

import asyncpg

from app.agent.llm import (
    LLMClient,
    PermanentLLMError,
    TextDelta,
    ToolCall,
    TransientLLMError,
    TurnFinished,
)
from app.agent.prompts import build_messages
from app.agent.tools import ToolOutcome, execute_tool, tool_schemas
from app.db import Principal
from app.embeddings import Embedder
from app.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Citation:
    index: int
    chunk_id: str
    document_id: str
    document_title: str
    ordinal: int

    @classmethod
    def of(cls, index: int, chunk: RetrievedChunk) -> "Citation":
        return cls(
            index=index,
            chunk_id=str(chunk.chunk_id),
            document_id=str(chunk.document_id),
            document_title=chunk.document_title,
            ordinal=chunk.ordinal,
        )


@dataclass(frozen=True)
class Status:
    phase: str


@dataclass(frozen=True)
class ToolStarted:
    name: str
    query: str


@dataclass(frozen=True)
class ToolFinished:
    name: str
    result_count: int
    failed: bool = False


@dataclass(frozen=True)
class AnswerDelta:
    text: str


@dataclass(frozen=True)
class Citations:
    items: tuple[Citation, ...]


@dataclass(frozen=True)
class Done:
    finish_reason: str
    steps: int
    grounded: bool


@dataclass(frozen=True)
class Failed:
    message: str
    retryable: bool


AgentEvent = (
    Status | ToolStarted | ToolFinished | AnswerDelta | Citations | Done | Failed
)


@dataclass
class Agent:
    llm: LLMClient
    embedder: Embedder
    pool: asyncpg.Pool
    max_steps: int = 3
    retrieval_limit: int = 6

    async def run(
        self,
        principal: Principal,
        question: str,
        history: list[dict] | None = None,
    ) -> AsyncIterator[AgentEvent]:
        messages = build_messages(question, history)
        tools = tool_schemas()
        tracker = _CitationTracker()
        steps = 0

        try:
            for step in range(1, self.max_steps + 1):
                steps = step
                yield Status(phase="thinking")

                text, turn = "", TurnFinished()
                async for event in self.llm.stream(messages, tools):
                    if isinstance(event, TextDelta):
                        text += event.text
                        yield AnswerDelta(event.text)
                    elif isinstance(event, TurnFinished):
                        turn = event

                if not turn.tool_calls:
                    yield Citations(items=tracker.citations)
                    yield Done(
                        finish_reason=turn.finish_reason,
                        steps=steps,
                        grounded=tracker.any_results,
                    )
                    return

                messages.append(_assistant_turn(text, turn.tool_calls))

                for call in turn.tool_calls:
                    yield ToolStarted(name=call.name, query=_query_of(call))
                    outcome = await execute_tool(
                        call,
                        pool=self.pool,
                        principal=principal,
                        embedder=self.embedder,
                        default_limit=self.retrieval_limit,
                        citation_offset=tracker.count,
                    )
                    tracker.add(outcome.chunks)
                    yield ToolFinished(
                        name=outcome.name,
                        result_count=len(outcome.chunks),
                        failed=outcome.failed,
                    )
                    messages.append(_tool_result(outcome))

            # The model kept asking for tools until the cap. Stopping here bounds cost and
            # latency; the alternative is an unbounded loop billed to the user.
            logger.warning("agent hit max_steps=%s without answering", self.max_steps)
            yield Citations(items=tracker.citations)
            yield Done(
                finish_reason="max_steps", steps=steps, grounded=tracker.any_results
            )
        except (TransientLLMError, PermanentLLMError) as exc:
            yield Failed(
                message=str(exc), retryable=isinstance(exc, TransientLLMError)
            )


@dataclass
class _CitationTracker:
    """Assigns each retrieved chunk a stable number the first time it appears, so a chunk
    returned by two different searches keeps one citation index."""

    _seen: dict[str, Citation] = field(default_factory=dict)
    any_results: bool = False

    @property
    def count(self) -> int:
        return len(self._seen)

    @property
    def citations(self) -> tuple[Citation, ...]:
        return tuple(sorted(self._seen.values(), key=lambda c: c.index))

    def add(self, chunks: tuple[RetrievedChunk, ...]) -> None:
        if chunks:
            self.any_results = True
        for chunk in chunks:
            key = str(chunk.chunk_id)
            if key not in self._seen:
                self._seen[key] = Citation.of(len(self._seen) + 1, chunk)


def _assistant_turn(text: str, calls: tuple[ToolCall, ...]) -> dict:
    return {
        "role": "assistant",
        "content": text or None,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in calls
        ],
    }


def _tool_result(outcome: ToolOutcome) -> dict:
    return {
        "role": "tool",
        "tool_call_id": outcome.call_id,
        "name": outcome.name,
        "content": outcome.content,
    }


def _query_of(call: ToolCall) -> str:
    try:
        parsed = json.loads(call.arguments or "{}")
        return str(parsed.get("query", "")) if isinstance(parsed, dict) else ""
    except json.JSONDecodeError:
        return ""
