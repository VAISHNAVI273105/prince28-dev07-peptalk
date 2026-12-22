"""Integration tests for IngestRepository against PostgreSQL."""

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from peptalk.config import Settings
from peptalk.db.base import Base
from peptalk.db.chunks import ChunkRepository
from peptalk.db.ingest_jobs import IngestRepository
from peptalk.db.models import Chunk, Document, EmbeddingCache, IngestItem, IngestJob, Page
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.chunk import chunk_pages
from peptalk.ingest.embed import FakeEmbedder, embed_chunks
from peptalk.retrieval.vector import index_embeddings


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
def repo(db_session: AsyncSession) -> IngestRepository:
    return IngestRepository(db_session)


@pytest.mark.asyncio
async def test_create_and_progress(repo: IngestRepository):
    records = [
        {"url": "http://example.com/1", "path": "p1"},
        {"url": "http://example.com/2", "path": "p2"},
    ]
    job_id, item_ids = await repo.create(records)
    assert len(item_ids) == 2

    progress = await repo.progress(job_id)
    assert progress is not None
    assert progress["job_id"] == job_id
    assert progress["requested"] == 2
    assert progress["queued"] == 2
    assert progress["done"] == 0


@pytest.mark.asyncio
async def test_progress_unknown_job_returns_none(repo: IngestRepository):
    assert await repo.progress("nonexistent_job_id") is None


@pytest.mark.asyncio
async def test_known_ids(repo: IngestRepository, db_session: AsyncSession):
    doc = Document(
        id="test-doc-id-123",
        source_url="http://example.com/doc",
        sha256="0" * 64,
        title="Test Doc",
        doc_type="pep",
        document_metadata={},
    )
    db_session.add(doc)
    await db_session.commit()

    known = await repo.known_ids()
    assert "test-doc-id-123" in known


@pytest.mark.asyncio
async def test_dead_letter_and_failed_records(repo: IngestRepository, db_session: AsyncSession):
    job = IngestJob(id="job_fail_test", requested=1)
    db_session.add(job)
    item = IngestItem(
        job_id="job_fail_test",
        record={"path": "bad.pdf"},
        status="failed",
        error="parse: corrupt",
        attempts=3,
    )
    db_session.add(item)
    await db_session.commit()

    dead = await repo.dead_letter(limit=10)
    assert any(d["path"] == "bad.pdf" and "corrupt" in d["error"] for d in dead)

    failed = await repo.failed_records()
    assert any(r.get("path") == "bad.pdf" for r in failed)


@pytest.mark.asyncio
async def test_worker_chunks_document(repo: IngestRepository, db_session: AsyncSession):
    import uuid

    doc_id = f"test-chunk-ingest-{uuid.uuid4().hex[:12]}"
    doc = Document(
        id=doc_id,
        source_url=f"http://example.com/chunk-{doc_id}",
        sha256=uuid.uuid4().hex * 2,
        title="Ingest Chunks Test Doc",
        doc_type="pep",
        document_metadata={"pages": 1},
    )
    p = Page(
        doc_id=doc_id,
        page_no=1,
        text="# Title\n\nSome paragraph text to be chunked by worker.",
        headings=["Title"],
    )
    db_session.add(doc)
    db_session.add(p)
    await db_session.commit()

    try:
        chunk_repo = ChunkRepository(db_session)
        assert not await chunk_repo.exists(doc.id, "structure")
        pages = await chunk_repo.pages(doc.id)
        pieces = chunk_pages(pages, strategy="structure")
        await chunk_repo.replace(doc, "structure", pieces)
        assert await chunk_repo.exists(doc.id, "structure")
    finally:
        await db_session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        await db_session.execute(delete(Page).where(Page.doc_id == doc_id))
        await db_session.execute(delete(Document).where(Document.id == doc_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_worker_embeds_document(repo: IngestRepository, db_session: AsyncSession):
    import uuid

    doc_id = f"test-embed-ingest-{uuid.uuid4().hex[:12]}"
    model_name = f"fake-worker-embed-{uuid.uuid4().hex[:8]}"
    doc = Document(
        id=doc_id,
        source_url=f"http://example.com/embed-{doc_id}",
        sha256=uuid.uuid4().hex * 2,
        title="Ingest Embeds Test Doc",
        doc_type="pep",
        document_metadata={"pages": 1},
    )
    p = Page(
        doc_id=doc_id,
        page_no=1,
        text="# Title\n\nSome paragraph text to be chunked and embedded by worker.",
        headings=["Title"],
    )
    db_session.add(doc)
    db_session.add(p)
    await db_session.commit()

    try:
        chunk_repo = ChunkRepository(db_session)
        pages = await chunk_repo.pages(doc.id)
        pieces = chunk_pages(pages, strategy="structure")
        await chunk_repo.replace(doc, "structure", pieces)

        embedder = FakeEmbedder(model=model_name, dims=384)
        first = await embed_chunks(db_session, embedder, "structure", document_id=doc.id)
        assert first["embedded"] == 1
        assert embedder.calls == 1

        indexed = await index_embeddings(
            db_session, embedder.model, embedder.dims, "structure", document_id=doc.id
        )
        assert indexed == 1
        stored = await db_session.scalar(select(Chunk.embedding).where(Chunk.document_id == doc.id))
        assert stored is not None
        assert len(stored) == 384

        second = await embed_chunks(db_session, embedder, "structure", document_id=doc.id)
        assert second["embedded"] == 0
        assert embedder.calls == 1
        reindexed = await index_embeddings(
            db_session, embedder.model, embedder.dims, "structure", document_id=doc.id
        )
        assert reindexed == 0
    finally:
        await db_session.execute(delete(EmbeddingCache).where(EmbeddingCache.model == model_name))
        await db_session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
        await db_session.execute(delete(Page).where(Page.doc_id == doc_id))
        await db_session.execute(delete(Document).where(Document.id == doc_id))
        await db_session.commit()
