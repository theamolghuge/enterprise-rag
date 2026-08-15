"""The agent's tools.

Every tool executes with the caller's principal. The agent holds no credentials of its own,
so a prompt injection in a retrieved document cannot make it read more than the user could
read directly -- the worst it can do is waste the user's own quota.

Note what the schema does not expose: there is no `tenant_id` or `role_level` parameter. The
model cannot ask to search another tenant, and if it invents those arguments anyway they are
ignored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

from app.agent.llm import ToolCall
from app.db import Principal
from app.embeddings import Embedder
from app.retrieval import RetrievedChunk, search_for_query

SEARCH_TOOL = "search_knowledge_base"
MAX_TOOL_LIMIT = 20


def tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": SEARCH_TOOL,
                "description": (
                    "Search the company's internal knowledge base and return the most "
                    "relevant excerpts. Use it for any question about internal policy, "
                    "documentation, or process. Prefer specific queries, and call it again "
                    "with different wording if the first results are not relevant."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "What to look for, in natural language. "
                            "Include exact identifiers such as error codes verbatim.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum excerpts to return.",
                            "minimum": 1,
                            "maximum": MAX_TOOL_LIMIT,
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        }
    ]


@dataclass(frozen=True)
class ToolOutcome:
    call_id: str
    name: str
    content: str
    """What the model sees: a JSON string of numbered excerpts."""
    chunks: tuple[RetrievedChunk, ...] = ()
    failed: bool = False


async def execute_tool(
    call: ToolCall,
    *,
    pool: asyncpg.Pool,
    principal: Principal,
    embedder: Embedder,
    default_limit: int = 6,
    citation_offset: int = 0,
) -> ToolOutcome:
    if call.name != SEARCH_TOOL:
        return _failure(call, f"unknown tool '{call.name}'")

    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError:
        # Hand the error back as a tool result rather than raising: the model can usually
        # recover on the next step, and a crashed stream cannot.
        return _failure(call, "arguments were not valid JSON")

    if not isinstance(arguments, dict):
        return _failure(call, "arguments must be a JSON object")

    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return _failure(call, "'query' must be a non-empty string")

    limit = arguments.get("limit", default_limit)
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = default_limit
    limit = max(1, min(limit, MAX_TOOL_LIMIT))

    # Acquired here and released before the next LLM call, so a long generation never pins
    # a pooled connection.
    async with pool.acquire() as conn:
        chunks = await search_for_query(
            conn, principal, query=query.strip(), embedder=embedder, limit=limit
        )

    return ToolOutcome(
        call_id=call.id,
        name=call.name,
        content=_render(chunks, query.strip(), citation_offset),
        chunks=tuple(chunks),
    )


def _render(
    chunks: tuple[RetrievedChunk, ...] | list[RetrievedChunk],
    query: str,
    citation_offset: int,
) -> str:
    if not chunks:
        return json.dumps(
            {
                "query": query,
                "results": [],
                "note": "No documents in this user's permitted corpus matched. Do not "
                "answer from general knowledge; say the knowledge base has nothing on it.",
            }
        )

    return json.dumps(
        {
            "query": query,
            "results": [
                {
                    "source": citation_offset + position,
                    "title": chunk.document_title,
                    "excerpt": chunk.content,
                }
                for position, chunk in enumerate(chunks, start=1)
            ],
        }
    )


def _failure(call: ToolCall, message: str) -> ToolOutcome:
    return ToolOutcome(
        call_id=call.id,
        name=call.name,
        content=json.dumps({"error": message}),
        failed=True,
    )
