"""Integration tests for pgvector indexing and vector search against PostgreSQL."""

from __future__ import annotations

import math
import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from peptalk.config import Settings
from peptalk.db.base import Base
from peptalk.db.chunks import ChunkRepository
from peptalk.db.models import Chunk, Document, EmbeddingCache, Page
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.chunk import Piece
from peptalk.retrieval.retriever import Retriever
from peptalk.retrieval.vector import index_embeddings, pgvector_version, vector_search


def _unit_vec(axis: int, dims: int = 384, bias: float = 0.0) -> list[float]:
    vec = [0.0] * dims
    vec[axis] = 1.0
    if bias and axis != 0:
        vec[0] = bias
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


@pytest.fixture
async def pg_sessionmaker(database_url: str):
    """Yield an async_sessionmaker on a database with the vector extension enabled."""
    engine = make_engine(Settings(app_env="ci", database_url=database_url, _env_file=None))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
    factory = make_sessionmaker(engine)
    yield factory
    await engine.dispose()


async def _seed_docs(
    session: AsyncSession, tag: str, model_name: str
) -> tuple[list[str], list[int]]:
    doc1 = f"test-vec-a-{tag}"
    doc2 = f"test-vec-b-{tag}"
    for doc_id, title, meta in [
        (
            doc1,
            "PEP 634 Pattern Matching",
            {"year": 2020, "pep_number": ["634"], "test_tag": tag},
        ),
        (
            doc2,
            "What's New 3.13 Free Threading",
            {"year": 2024, "pep_number": ["703"], "test_tag": tag},
        ),
    ]:
        session.add(
            Document(
                id=doc_id,
                source_url=f"https://example.com/{doc_id}",
                sha256=uuid.uuid4().hex * 2,
                title=title,
                doc_type="pep",
                document_metadata=meta,
            )
        )
        session.add(Page(doc_id=doc_id, page_no=1, text=title, headings=["Title"]))
    await session.flush()

    repo = ChunkRepository(session)
    d1 = await session.get(Document, doc1)
    d2 = await session.get(Document, doc2)
    assert d1 is not None and d2 is not None

    p1 = Piece(
        ordinal=0,
        kind="text",
        text="Structural pattern matching uses match and case.",
        page_no=1,
        page_end=1,
        headings=["Match"],
    )
    p2 = Piece(
        ordinal=0,
        kind="text",
        text="Free threaded CPython disables the GIL.",
        page_no=1,
        page_end=1,
        headings=["GIL"],
    )
    await repo.replace(d1, "structure", [p1])
    await repo.replace(d2, "structure", [p2])
    session.add_all(
        [
            EmbeddingCache(sha256=p1.sha256, model=model_name, dims=384, vector=_unit_vec(10)),
            EmbeddingCache(sha256=p2.sha256, model=model_name, dims=384, vector=_unit_vec(20)),
        ]
    )
    await session.commit()
    rows = await session.scalars(select(Chunk.id).where(Chunk.document_id.in_([doc1, doc2])))
    return [doc1, doc2], list(rows)


async def _cleanup(session: AsyncSession, doc_ids: list[str], model_name: str) -> None:
    await session.execute(delete(EmbeddingCache).where(EmbeddingCache.model == model_name))
    await session.execute(delete(Chunk).where(Chunk.document_id.in_(doc_ids)))
    await session.execute(delete(Page).where(Page.doc_id.in_(doc_ids)))
    await session.execute(delete(Document).where(Document.id.in_(doc_ids)))
    await session.commit()


@pytest.mark.asyncio
async def test_index_embeddings_copies_from_cache_and_is_idempotent(pg_sessionmaker):
    tag = uuid.uuid4().hex[:10]
    model = f"test-vec-model-{tag}"
    async with pg_sessionmaker() as session:
        doc_ids, _ = await _seed_docs(session, tag, model)
        try:
            first = await index_embeddings(session, model, 384, "structure")
            assert first == 2
            second = await index_embeddings(session, model, 384, "structure")
            assert second == 0
        finally:
            await _cleanup(session, doc_ids, model)


@pytest.mark.asyncio
async def test_vector_search_orders_by_cosine_similarity(pg_sessionmaker):
    tag = uuid.uuid4().hex[:10]
    model = f"test-vec-model-{tag}"
    async with pg_sessionmaker() as session:
        doc_ids, _ = await _seed_docs(session, tag, model)
        try:
            await index_embeddings(session, model, 384, "structure")
            hits = await vector_search(
                session,
                _unit_vec(20),
                strategy="structure",
                k=5,
                filters={"pep_number": "703", "test_tag": tag},
                ef_search=40,
            )
            assert len(hits) == 1
            assert hits[0].document_id == doc_ids[1]
            assert hits[0].score > 0.99
        finally:
            await _cleanup(session, doc_ids, model)


@pytest.mark.asyncio
async def test_vector_search_handles_scalar_and_list_filters(pg_sessionmaker):
    tag = uuid.uuid4().hex[:10]
    model = f"test-vec-model-{tag}"
    async with pg_sessionmaker() as session:
        doc_ids, _ = await _seed_docs(session, tag, model)
        try:
            await index_embeddings(session, model, 384, "structure")
            # Scalar int 'year': 2020 matched via string filter "2020"
            hits_2020 = await vector_search(
                session,
                _unit_vec(10),
                strategy="structure",
                k=5,
                filters={"year": "2020", "pep_number": "634", "test_tag": tag},
            )
            assert [h.document_id for h in hits_2020] == [doc_ids[0]]

            empty = await vector_search(
                session,
                _unit_vec(10),
                strategy="structure",
                k=5,
                filters={"year": "1991"},
            )
            assert empty == []
        finally:
            await _cleanup(session, doc_ids, model)


@pytest.mark.asyncio
async def test_retriever_and_pgvector_version(pg_sessionmaker):
    tag = uuid.uuid4().hex[:10]
    model = f"test-vec-model-{tag}"

    class FixedEmbedder:
        def __init__(self) -> None:
            self.model = model
            self.dims = 384

        async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
            return [_unit_vec(10) for _ in texts]

    async with pg_sessionmaker() as session:
        doc_ids, _ = await _seed_docs(session, tag, model)
        try:
            await index_embeddings(session, model, 384, "structure")
            ver = await pgvector_version(session)
            assert ver >= (0, 5)

            retriever = Retriever(pg_sessionmaker, FixedEmbedder(), strategy="structure")
            hits = await retriever.search(
                "pattern matching", k=3, filters={"year": "2020", "test_tag": tag}
            )
            assert len(hits) == 1
            assert hits[0].document == "PEP 634 Pattern Matching"
        finally:
            await _cleanup(session, doc_ids, model)
