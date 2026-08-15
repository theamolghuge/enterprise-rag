from __future__ import annotations

from app.chunking import chunk_document

TARGET = 400
MAX = 600
OVERLAP = 50


def chunk(text: str, **kwargs):
    params = dict(target_chars=TARGET, max_chars=MAX, overlap_chars=OVERLAP)
    params.update(kwargs)
    return chunk_document(text, **params)


def test_empty_and_blank_documents_yield_no_chunks():
    assert chunk("") == []
    assert chunk("   \n\n \t \n") == []


def test_short_document_is_a_single_chunk():
    chunks = chunk("A single short paragraph about invoicing.")
    assert len(chunks) == 1
    assert chunks[0].ordinal == 0
    assert "invoicing" in chunks[0].content


def test_ordinals_are_contiguous_and_start_at_zero():
    text = "\n\n".join(f"Paragraph {i} " + "filler text. " * 20 for i in range(12))
    chunks = chunk(text)
    assert len(chunks) > 3
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_no_chunk_exceeds_max_chars():
    # One unbroken wall of prose with no blank lines, plus a very long word, so the
    # sentence and word fallbacks both have to fire.
    text = "sentence number one is here. " * 200 + "x" * 5000
    chunks = chunk(text)
    assert chunks
    assert max(len(c.content) for c in chunks) <= MAX


def test_heading_change_starts_a_new_chunk():
    text = (
        "# Expenses\n\nReimbursement is processed weekly.\n\n"
        "# Payroll\n\nSalaries are paid monthly.\n"
    )
    chunks = chunk(text)
    assert len(chunks) == 2
    assert chunks[0].heading == "# Expenses"
    assert chunks[1].heading == "# Payroll"


def test_heading_is_repeated_into_every_chunk_of_its_section():
    body = "\n\n".join(f"Clause {i}. " + "detail " * 40 for i in range(8))
    chunks = chunk(f"## Travel Policy\n\n{body}")
    assert len(chunks) > 1
    assert all(c.content.startswith("## Travel Policy") for c in chunks)
    assert all(c.heading == "## Travel Policy" for c in chunks)


def test_consecutive_chunks_overlap():
    """A fact sitting on a boundary should be retrievable from the later chunk too."""
    text = "\n\n".join(f"Item {i} describes " + "something " * 30 for i in range(10))
    chunks = chunk(text)
    assert len(chunks) > 1

    first_tail_words = chunks[0].content.split()[-3:]
    assert " ".join(first_tail_words) in chunks[1].content


def test_paragraphs_are_packed_rather_than_emitted_one_by_one():
    text = "\n\n".join(f"Tiny note {i}." for i in range(40))
    chunks = chunk(text)
    assert len(chunks) < 40
    assert "Tiny note 0." in chunks[0].content
    assert "Tiny note 1." in chunks[0].content


def test_chunking_is_deterministic():
    text = "\n\n".join(f"Section {i} " + "content. " * 25 for i in range(15))
    assert [c.content for c in chunk(text)] == [c.content for c in chunk(text)]


def test_crlf_and_cr_line_endings_are_normalized():
    chunks = chunk("# Title\r\n\r\nFirst line.\rSecond line.\r\n")
    assert len(chunks) == 1
    assert "\r" not in chunks[0].content


def test_text_before_the_first_heading_is_kept():
    chunks = chunk("Preamble text that precedes any heading.\n\n# Later\n\nBody.")
    assert any("Preamble" in c.content for c in chunks)
    assert chunks[0].heading is None
