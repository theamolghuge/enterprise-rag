"""Extract plain text from uploaded documents.

Parsers are imported lazily so a worker that only ever sees Markdown does not pay for the
PDF and Word libraries, and so the test suite does not need them installed.
"""

from __future__ import annotations

import io
from pathlib import Path

PLAIN_SUFFIXES = {".txt", ".md", ".markdown", ".rst", ".text"}


class UnsupportedDocumentError(ValueError):
    pass


class EmptyDocumentError(ValueError):
    pass


def extract_text(path: Path, data: bytes | None = None) -> str:
    """Return the document's text. `data` avoids a second read when the caller has already
    loaded the bytes to hash them."""
    suffix = path.suffix.lower()
    if data is None:
        data = path.read_bytes()

    if suffix in PLAIN_SUFFIXES:
        text = data.decode("utf-8", errors="replace")
    elif suffix == ".pdf":
        text = _extract_pdf(data)
    elif suffix == ".docx":
        text = _extract_docx(data)
    else:
        raise UnsupportedDocumentError(
            f"cannot extract text from '{suffix or path.name}'; supported: "
            f"{', '.join(sorted(PLAIN_SUFFIXES | {'.pdf', '.docx'}))}"
        )

    if not text.strip():
        # A scanned PDF parses to nothing. Failing loudly beats storing an empty document
        # that silently never matches a query.
        raise EmptyDocumentError(f"no extractable text in {path.name}")
    return text


def _extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n\n".join(page.extract_text() or "" for page in reader.pages)


def _extract_docx(data: bytes) -> str:
    import docx

    document = docx.Document(io.BytesIO(data))
    blocks = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            blocks.append("\t".join(cell.text for cell in row.cells))
    return "\n\n".join(b for b in blocks if b.strip())
