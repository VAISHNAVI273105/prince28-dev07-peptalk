"""Integration tests for embedding_cache table, missing(), embed_chunks(), and cache_counts()."""

import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession

from peptalk.config import Settings
from peptalk.db.base import Base
from peptalk.db.models import Chunk, Document, EmbeddingCache
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.embed import FakeEmbedder, cache_counts, embed_chunks, missing


@pytest.fixture
async def db_session(database_url: str):
    """Yield an isolated test session; skip if TEST_DATABASE_URL is not set."""
    engine = make_engine(Settings(app_env="ci", database_url=database_url, _env_file=None))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
    async with make_sessionmaker(engine)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def sample_chunks(db_session: AsyncSession):
    """Insert a unique document with two identical-text chunks and one distinct chunk."""
    doc_id = f"embed-test-doc-{uuid.uuid4().hex[:12]}"
    sha_doc = uuid.uuid4().hex * 2
    sha_a = f"a_{uuid.uuid4().hex[:60]}"
    sha_b = f"b_{uuid.uuid4().hex[:60]}"
    model_name = f"fake-embed-{uuid.uuid4().hex[:8]}"

    doc = Document(
        id=doc_id,
        source_url=f"http://example.com/{doc_id}",
        sha256=sha_doc,
        title="Embed Cache Test Doc",
        doc_type="pep",
        document_metadata={},
    )
    chunks = [
        Chunk(
            document_id=doc_id,
            strategy="structure",
            ordinal=0,
            kind="text",
            page_no=1,
            page_end=1,
            headings=["Intro"],
            metadata_={},
            tokens=10,
            sha256=sha_a,
            text="Structural pattern matching uses match and case.",
        ),
        Chunk(
            document_id=doc_id,
            strategy="structure",
            ordinal=1,
            kind="text",
            page_no=1,
            page_end=1,
            headings=["Intro"],
            metadata_={},
            tokens=10,
            sha256=sha_a,  # duplicate text hash: should be embedded only once
            text="Structural pattern matching uses match and case.",
        ),
        Chunk(
            document_id=doc_id,
            strategy="structure",
            ordinal=2,
            kind="text",
            page_no=2,
            page_end=2,
            headings=["Details"],
            metadata_={},
            tokens=12,
            sha256=sha_b,
            text="PEP 634 specifies pattern matching syntax.",
        ),
        Chunk(
            document_id=doc_id,
            strategy="structure",
            ordinal=3,
            kind="parent",  # parents must not be embedded
            page_no=1,
            page_end=2,
            headings=["Intro"],
            metadata_={},
            tokens=32,
            sha256=f"p_{uuid.uuid4().hex[:60]}",
            text="Parent chunk text",
        ),
    ]
    db_session.add(doc)
    await db_session.flush()
    db_session.add_all(chunks)
    await db_session.commit()

    yield {"doc_id": doc_id, "model": model_name, "shas": [sha_a, sha_b]}

    await db_session.execute(delete(EmbeddingCache).where(EmbeddingCache.model == model_name))
    await db_session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
    await db_session.execute(delete(Document).where(Document.id == doc_id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_embed_chunks_embeds_once_and_skips_parents_and_duplicates(
    db_session: AsyncSession, sample_chunks: dict
):
    embedder = FakeEmbedder(model=sample_chunks["model"], dims=32)
    doc_id = sample_chunks["doc_id"]

    todo = await missing(db_session, embedder, "structure", document_id=doc_id)
    assert len(todo) == 2

    first = await embed_chunks(db_session, embedder, "structure", batch=16, document_id=doc_id)
    assert first["embedded"] == 2
    assert embedder.calls == 1

    # Second run is a 100% cache hit: zero missing, zero API/embedder calls
    second = await embed_chunks(db_session, embedder, "structure", batch=16, document_id=doc_id)
    assert second["embedded"] == 0
    assert embedder.calls == 1


@pytest.mark.asyncio
async def test_separate_model_or_dims_never_mix_cache_rows(
    db_session: AsyncSession, sample_chunks: dict
):
    doc_id = sample_chunks["doc_id"]
    m1 = FakeEmbedder(model=sample_chunks["model"], dims=16)
    m2 = FakeEmbedder(model=sample_chunks["model"], dims=32)

    res1 = await embed_chunks(db_session, m1, "structure", document_id=doc_id)
    res2 = await embed_chunks(db_session, m2, "structure", document_id=doc_id)
    assert res1["embedded"] == 2
    assert res2["embedded"] == 2  # different dims -> embedded independently


@pytest.mark.asyncio
async def test_cache_counts_reports_cached_and_missing(
    db_session: AsyncSession, sample_chunks: dict
):
    doc_id = sample_chunks["doc_id"]
    embedder = FakeEmbedder(model=sample_chunks["model"], dims=16)

    before = await cache_counts(db_session, embedder, "structure")
    assert before["missing"] >= 2

    await embed_chunks(db_session, embedder, "structure", document_id=doc_id)
    after = await cache_counts(db_session, embedder, "structure")
    assert after["cached"] - before["cached"] == 2
    assert before["missing"] - after["missing"] == 2
