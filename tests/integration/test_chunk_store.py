"""Integration tests for ChunkRepository against PostgreSQL."""

import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from peptalk.config import Settings
from peptalk.db.base import Base
from peptalk.db.chunks import ChunkRepository
from peptalk.db.models import Chunk, Document, Page
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.chunk import Piece, chunk_pages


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
def repo(db_session: AsyncSession) -> ChunkRepository:
    return ChunkRepository(db_session)


@pytest.fixture
async def sample_doc(db_session: AsyncSession):
    doc_id = f"chunk-doc-{uuid.uuid4().hex[:12]}"
    sha = uuid.uuid4().hex * 2
    doc = Document(
        id=doc_id,
        source_url=f"http://example.com/pep-{doc_id}",
        sha256=sha,
        title="Test Chunk Document",
        doc_type="pep",
        document_metadata={"topics": ["test"], "python_version": "3.13"},
    )
    p1 = Page(
        doc_id=doc_id,
        page_no=1,
        text="# Title\n\nFirst page paragraph with enough text for chunking.",
        headings=["Title"],
    )
    p2 = Page(
        doc_id=doc_id,
        page_no=2,
        text="## Section 2\n\nSecond page paragraph detailing specifications.",
        headings=["Title", "Section 2"],
    )
    db_session.add(doc)
    db_session.add_all([p1, p2])
    await db_session.commit()
    yield doc
    await db_session.execute(delete(Chunk).where(Chunk.document_id == doc_id))
    await db_session.execute(delete(Page).where(Page.doc_id == doc_id))
    await db_session.execute(delete(Document).where(Document.id == doc_id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_replace_is_idempotent(repo: ChunkRepository, sample_doc: Document):
    pages = await repo.pages(sample_doc.id)
    assert len(pages) == 2
    pieces = chunk_pages(pages, strategy="structure", max_tokens=200)

    count1 = await repo.replace(sample_doc, "structure", pieces)
    assert count1 > 0

    # Run again with same pieces: same rows, never doubled
    count2 = await repo.replace(sample_doc, "structure", pieces)
    assert count2 == count1

    chunks = list(
        await repo.session.scalars(
            select(Chunk).where(
                Chunk.document_id == sample_doc.id,
                Chunk.strategy == "structure",
                Chunk.kind != "parent",
            )
        )
    )
    assert len(chunks) == count1


@pytest.mark.asyncio
async def test_replace_sets_parent_relationship(repo: ChunkRepository, sample_doc: Document):
    # Create two pieces with a parent
    parent_piece = Piece(0, "parent", "Parent combined text", 1, 2, ["Title"])
    child1 = Piece(1, "text", "Child one text", 1, 1, ["Title"], parent=0)
    child2 = Piece(2, "text", "Child two text", 2, 2, ["Title"], parent=0)

    count = await repo.replace(sample_doc, "structure", [parent_piece, child1, child2])
    assert count == 2  # non-parent count

    parent_row = await repo.session.scalar(
        select(Chunk).where(Chunk.document_id == sample_doc.id, Chunk.kind == "parent")
    )
    assert parent_row is not None

    children = list(
        await repo.session.scalars(
            select(Chunk).where(Chunk.document_id == sample_doc.id, Chunk.kind == "text")
        )
    )
    assert len(children) == 2
    for child in children:
        assert child.parent_id == parent_row.id


@pytest.mark.asyncio
async def test_refresh_metadata(repo: ChunkRepository, sample_doc: Document):
    pieces = [Piece(0, "text", "Chunk for metadata test", 1, 1, ["Title"])]
    await repo.replace(sample_doc, "fixed", pieces)

    # Mutate document metadata
    sample_doc.metadata_ = {"topics": ["modernized"], "python_version": "3.13"}
    await repo.session.commit()

    await repo.refresh_metadata(sample_doc)

    chunk_row = await repo.session.scalar(
        select(Chunk).where(Chunk.document_id == sample_doc.id, Chunk.strategy == "fixed")
    )
    assert chunk_row is not None
    assert chunk_row.metadata_.get("topics") == ["modernized"]


@pytest.mark.asyncio
async def test_stats_calculation(repo: ChunkRepository, sample_doc: Document):
    pieces = [
        Piece(0, "text", "Short text block " * 10, 1, 1, ["Title"]),
        Piece(1, "text", "Second block text " * 20, 2, 2, ["Title"]),
    ]
    await repo.replace(sample_doc, "structure", pieces)

    stats = await repo.stats("structure", limit_tokens=100)
    assert stats["strategy"] == "structure"
    assert stats["documents"] >= 1
    assert stats["chunks"] >= 2
    assert "median" in stats
    assert len(stats["histogram"]) == 8
