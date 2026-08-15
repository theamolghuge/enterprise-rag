"""Chat endpoints.

`/v1/chat/stream` is the real one: tokens reach the client as the model produces them, which
is the difference between a usable assistant and a blank screen for twenty seconds.
`/v1/chat` buffers the same generator for clients that cannot consume SSE.

Neither handler takes a database connection. The agent acquires one per tool call and
releases it before the next completion, so a slow generation does not pin the pool.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from typing import Annotated, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sse_starlette.sse import EventSourceResponse

from app.agent.orchestrator import (
    Agent,
    AgentEvent,
    AnswerDelta,
    Citations,
    Done,
    Failed,
    Status,
    ToolFinished,
    ToolStarted,
)
from app.api.deps import require_scopes
from app.api.schemas import ChatRequest, ChatResponse, CitationOut
from app.api.security import AuthContext
from app.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])

EVENT_NAMES = {
    Status: "status",
    ToolStarted: "tool_call",
    ToolFinished: "tool_result",
    AnswerDelta: "delta",
    Citations: "citations",
    Done: "done",
    Failed: "error",
}


def _agent(request: Request) -> Agent:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="the agent is not configured on this deployment",
        )
    settings = get_settings()
    return Agent(
        llm=llm,
        embedder=request.app.state.embedder,
        pool=request.app.state.pool,
        max_steps=settings.agent_max_steps,
        retrieval_limit=settings.agent_retrieval_limit,
    )


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_scopes("search"))],
) -> EventSourceResponse:
    agent = _agent(request)

    async def publish() -> AsyncIterator[dict]:
        async for event in agent.run(
            auth.principal, payload.message, history=_history(payload)
        ):
            # Stop generating when the client hangs up, rather than finishing an answer
            # nobody will read and billing the tenant for it.
            if await request.is_disconnected():
                logger.info("client disconnected, abandoning generation")
                return
            yield {"event": EVENT_NAMES[type(event)], "data": json.dumps(asdict(event))}

    return EventSourceResponse(publish())


@router.post("/chat", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    request: Request,
    auth: Annotated[AuthContext, Depends(require_scopes("search"))],
) -> ChatResponse:
    agent = _agent(request)

    answer: list[str] = []
    citations: tuple = ()
    searches = 0
    results = 0
    done: Done | None = None

    async for event in agent.run(
        auth.principal, payload.message, history=_history(payload)
    ):
        answer, citations, searches, results, done = _fold(
            event, answer, citations, searches, results, done
        )
        if isinstance(event, Failed):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY
                if event.retryable
                else status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=event.message,
            )

    return ChatResponse(
        message="".join(answer),
        citations=[CitationOut(**asdict(c)) for c in citations],
        searches=searches,
        retrieved=results,
        grounded=done.grounded if done else False,
        finish_reason=done.finish_reason if done else "unknown",
        steps=done.steps if done else 0,
    )


def _fold(event: AgentEvent, answer, citations, searches, results, done):
    if isinstance(event, AnswerDelta):
        answer.append(event.text)
    elif isinstance(event, ToolStarted):
        searches += 1
    elif isinstance(event, ToolFinished):
        results += event.result_count
    elif isinstance(event, Citations):
        citations = event.items
    elif isinstance(event, Done):
        done = event
    return answer, citations, searches, results, done


def _history(payload: ChatRequest) -> list[dict]:
    return [turn.model_dump() for turn in payload.history]
