"""Hybrid retrieval: does it find the right thing, and can it leak?

The corpus here is ingested through the real pipeline so chunk text and embeddings are
produced the way production produces them.
"""

from __future__ import annotations

import pytest

from app.embeddings import HashingEmbedder
from app.ingestion.pipeline import ingest_file
from app.retrieval import hybrid_search, search_for_query
from conftest import PUBLIC_LEVEL, SECRET_LEVEL, TENANT_A, TENANT_B, USER_B, principal

TRAVEL = """# Travel Policy

Economy flights need no pre-approval below two thousand. Business class requires director
sign-off recorded before booking.

## Receipts

Receipts must be submitted within thirty days of return.
"""

INCIDENTS = """# Incident Response

On-call engineers acknowledge a page within five minutes. A Sev-1 incident requires error
code E4471 to be quoted in the timeline.
"""

RESTRICTED = """# Board Compensation

Executive bonus multipliers are set annually by the remuneration committee.
"""


@pytest.fixture
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


@pytest.fixture
async def corpus(app_conn, clean_db, tmp_path, embedder):
    """Tenant A holds two public documents and one restricted; tenant B holds a copy of the
    travel policy, so a leak would be visible as a foreign document id."""
    written = {}
    for name, text, level in [
        ("travel", TRAVEL, PUBLIC_LEVEL),
        ("incidents", INCIDENTS, PUBLIC_LEVEL),
        ("board-comp", RESTRICTED, SECRET_LEVEL),
    ]:
        path = tmp_path / f"{name}.md"
        path.write_text(text)
        result = await ingest_file(
            app_conn, principal(role_level=level), path=path, embedder=embedder
        )
        written[name] = result.document_id

    other = tmp_path / "travel-b.md"
    other.write_text(TRAVEL + "\nTenant B specific addendum.\n")
    written["tenant_b_travel"] = (
        await ingest_file(
            app_conn,
            principal(tenant_id=TENANT_B, user_id=USER_B),
            path=other,
            embedder=embedder,
        )
    ).document_id
    return written


async def test_keyword_branch_finds_an_exact_identifier(app_conn, corpus, embedder):
    """The case vector search alone gets wrong: an error code has no useful embedding, but
    it is exactly what a support engineer types."""
    hits = await search_for_query(
        app_conn,
        principal(),
        query="E4471",
        embedder=embedder,
        limit=5,
    )
    assert hits
    assert any("E4471" in hit.content for hit in hits)
    assert hits[0].document_id == corpus["incidents"]


async def test_results_carry_citations(app_conn, corpus, embedder):
    hits = await search_for_query(
        app_conn, principal(), query="receipts within thirty days", embedder=embedder
    )
    assert hits
    hit = hits[0]
    assert hit.document_title in {"travel", "incidents", "board-comp"}
    assert hit.citation == f"{hit.document_title} #{hit.ordinal}"


async def test_search_never_returns_another_tenants_document(
    app_conn, corpus, embedder
):
    hits = await search_for_query(
        app_conn, principal(), query="travel policy receipts", embedder=embedder, limit=50
    )
    assert hits
    returned = {hit.document_id for hit in hits}
    assert corpus["tenant_b_travel"] not in returned


async def test_search_respects_the_clearance_ceiling(app_conn, corpus, embedder):
    query = "executive bonus multipliers remuneration committee"

    low = await search_for_query(
        app_conn, principal(role_level=PUBLIC_LEVEL), query=query, embedder=embedder
    )
    high = await search_for_query(
        app_conn, principal(role_level=SECRET_LEVEL), query=query, embedder=embedder
    )

    assert corpus["board-comp"] not in {hit.document_id for hit in low}
    assert corpus["board-comp"] in {hit.document_id for hit in high}


async def test_scores_are_ordered_descending(app_conn, corpus, embedder):
    hits = await search_for_query(
        app_conn, principal(), query="approval for flights", embedder=embedder, limit=10
    )
    assert hits
    assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)


async def test_a_hit_found_by_both_branches_outranks_a_single_branch_hit(
    app_conn, corpus, embedder
):
    """Reciprocal rank fusion should reward agreement between the two retrievers."""
    hits = await search_for_query(
        app_conn, principal(), query="receipts submitted within thirty days",
        embedder=embedder, limit=10,
    )
    both = [h for h in hits if h.semantic_rank and h.keyword_rank]
    single = [h for h in hits if not (h.semantic_rank and h.keyword_rank)]
    if both and single:
        assert min(h.score for h in both) > max(h.score for h in single)


async def test_empty_corpus_returns_no_hits(app_conn, clean_db, embedder):
    hits = await search_for_query(
        app_conn, principal(), query="anything at all", embedder=embedder
    )
    assert hits == []


async def test_limit_is_honoured(app_conn, corpus, embedder):
    hits = await search_for_query(
        app_conn, principal(role_level=SECRET_LEVEL), query="policy", embedder=embedder,
        limit=2,
    )
    assert len(hits) <= 2


async def test_unbound_search_returns_nothing(app_conn, corpus, embedder):
    """Retrieval carries no tenant predicate of its own, so this is the proof that the
    predicate it lacks is supplied by RLS and not by luck."""
    (embedding,) = await embedder.embed(["travel policy"])
    rows = await app_conn.fetch(
        "SELECT id FROM chunks ORDER BY embedding <=> $1 LIMIT 10", embedding
    )
    assert rows == []


async def test_hnsw_index_is_used_for_vector_search(owner_conn, clean_db, embedder):
    """Guards the operator pairing: `<->` against a cosine index silently falls back to a
    sequential scan, which is correct-looking and unusably slow at scale."""
    doc_id = await owner_conn.fetchval(
        """
        INSERT INTO documents (tenant_id, role_level, title, uploaded_by)
        VALUES ($1, $2, 'bulk', $3) RETURNING id
        """,
        TENANT_A, PUBLIC_LEVEL, principal().user_id,
    )
    (embedding,) = await embedder.embed(["bulk filler content"])
    await owner_conn.execute(
        """
        INSERT INTO chunks (document_id, tenant_id, role_level, ordinal, content,
                            embedding)
        SELECT $1, $2, $3, g, 'filler chunk ' || g, $4
        FROM generate_series(1, 2000) g
        """,
        doc_id, TENANT_A, PUBLIC_LEVEL, embedding,
    )
    await owner_conn.execute("ANALYZE chunks")

    rows = await owner_conn.fetch(
        "EXPLAIN SELECT id FROM chunks ORDER BY embedding <=> $1 LIMIT 10", embedding
    )
    plan = "\n".join(row[0] for row in rows)
    assert "chunks_embedding_hnsw" in plan, plan


async def test_candidate_pool_bounds_the_fusion_input(app_conn, corpus, embedder):
    (embedding,) = await embedder.embed(["policy"])
    hits = await hybrid_search(
        app_conn,
        principal(role_level=SECRET_LEVEL),
        query="policy",
        embedding=embedding,
        limit=50,
        candidates=1,
    )
    assert len(hits) <= 2  # at most one candidate from each branch
