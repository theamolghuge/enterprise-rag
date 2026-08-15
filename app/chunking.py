"""Split documents into retrievable chunks.

Boundaries follow the document's own structure rather than a fixed character offset,
because a chunk cut mid-argument retrieves badly: the half that matches the query no
longer contains the conclusion. Blocks are packed up to a target size, a heading change
forces a new chunk, and each chunk repeats a little of its predecessor's tail so a fact
straddling a boundary is still findable.

Sizes are in characters, not tokens. That is an approximation, but it avoids a tokenizer
dependency in the hot path and the target is well inside the embedding model's limit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(\S.*?)\s*#*\s*$")
SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
MIN_BUDGET = 200


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    content: str
    heading: str | None


def chunk_document(
    text: str,
    *,
    target_chars: int = 1200,
    max_chars: int = 2000,
    overlap_chars: int = 150,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    ordinal = 0

    for heading, bodies in _sections(text):
        # The heading is repeated into every chunk of its section, so a chunk retrieved on
        # its own still says what it is about. Its cost comes out of the size budget.
        prefix = f"{heading}\n\n" if heading else ""
        budget = max(target_chars - len(prefix) - overlap_chars, MIN_BUDGET)
        hard_cap = max(max_chars - len(prefix) - overlap_chars, budget)

        tail = ""
        for piece in _pack(bodies, budget, hard_cap):
            body = f"{tail}{piece}" if tail else piece
            chunks.append(Chunk(ordinal=ordinal, content=prefix + body, heading=heading))
            ordinal += 1
            tail = _tail(piece, overlap_chars)

    return chunks


def _sections(text: str) -> list[tuple[str | None, list[str]]]:
    """Group blocks under the heading in force when they appear."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    sections: list[tuple[str | None, list[str]]] = []
    heading: str | None = None
    bodies: list[str] = []
    block: list[str] = []

    def flush_block() -> None:
        joined = "\n".join(block).strip()
        block.clear()
        if joined:
            bodies.append(joined)

    def flush_section() -> None:
        flush_block()
        if bodies:
            sections.append((heading, list(bodies)))
        bodies.clear()

    for line in normalized.split("\n"):
        if HEADING_RE.match(line):
            flush_section()
            heading = line.strip()
        elif not line.strip():
            flush_block()
        else:
            block.append(line.rstrip())

    flush_section()
    return sections


def _pack(bodies: list[str], budget: int, hard_cap: int) -> list[str]:
    """Greedily combine blocks up to `budget`, splitting any block that alone exceeds
    `hard_cap`."""
    pieces: list[str] = []
    current = ""

    for body in bodies:
        for part in _split_oversized(body, budget, hard_cap):
            if not current:
                current = part
            elif len(current) + 2 + len(part) <= budget:
                current = f"{current}\n\n{part}"
            else:
                pieces.append(current)
                current = part

    if current:
        pieces.append(current)
    return pieces


def _split_oversized(body: str, budget: int, hard_cap: int) -> list[str]:
    if len(body) <= hard_cap:
        return [body]

    parts: list[str] = []
    current = ""
    for sentence in SENTENCE_END_RE.split(body):
        for unit in _split_unbroken(sentence, budget):
            if not current:
                current = unit
            elif len(current) + 1 + len(unit) <= budget:
                current = f"{current} {unit}"
            else:
                parts.append(current)
                current = unit
    if current:
        parts.append(current)
    return parts


def _split_unbroken(sentence: str, budget: int) -> list[str]:
    """Last resort for text with no sentence punctuation at all, such as a long table row
    or minified data: break on whitespace, then mid-word if even that fails."""
    if len(sentence) <= budget:
        return [sentence]

    units: list[str] = []
    current = ""
    for word in sentence.split():
        while len(word) > budget:
            if current:
                units.append(current)
                current = ""
            units.append(word[:budget])
            word = word[budget:]
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= budget:
            current = f"{current} {word}"
        else:
            units.append(current)
            current = word
    if current:
        units.append(current)
    return units


def _tail(piece: str, overlap_chars: int) -> str:
    """The trailing slice of a chunk, cut at a word boundary, used to overlap the next."""
    if overlap_chars <= 0 or len(piece) <= overlap_chars:
        return ""
    window = piece[-overlap_chars:]
    space = window.find(" ")
    if space != -1:
        window = window[space + 1 :]
    return f"{window.strip()}\n\n" if window.strip() else ""
