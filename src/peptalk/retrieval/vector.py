"""Vector search inside Postgres (pgvector): the chunks nearest to the query.

`<=>` is cosine distance: 0 = same direction, 1 = unrelated, 2 = opposite.
We report similarity = 1 - distance, so a higher score is a better match.
Filters follow the same rules as /v1/documents (_value_candidates from repository.py).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from peptalk.db.models import Chunk, Document
from peptalk.db.repository import _value_candidates

_VERSION: dict[str, tuple[int, ...]] = {}


@dataclass
class Hit:
    chunk_id: int
    document_id: str
    document: str  # the document's title
    url: str | None
    page_no: int
    page_end: int
    headings: list[str]
    kind: str
    text: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)
    parent_id: int | None = None
    ranks: dict[str, int] = field(default_factory=dict)  # filled by hybrid search

    @property
    def path(self) -> str:
        return str(self.metadata.get("path", ""))

    def row(self) -> dict[str, Any]:
        """The shape retrieval/evalset.py compares with an expected place."""
        return {**asdict(self), "path": self.path}

    def public(self, snippet: int = 300) -> dict[str, Any]:
        """What the API shows: a snippet, not the whole chunk."""
        body = " ".join(self.text.split())
        return {
            "chunk_id": self.chunk_id,
            "document": self.document,
            "url": self.url,
            "page": self.page_no,
            "headings": self.headings,
            "kind": self.kind,
            "score": round(self.score, 4),
            "snippet": body[:snippet] + ("..." if len(body) > snippet else ""),
            **({"ranks": self.ranks} if self.ranks else {}),
        }


def to_hit(chunk: Chunk, title: str, url: str | None, score: float) -> Hit:
    return Hit(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document=title,
        url=url,
        page_no=chunk.page_no,
        page_end=chunk.page_end,
        headings=list(chunk.headings or []),
        kind=chunk.kind,
        text=chunk.text,
        score=float(score),
        metadata=dict(chunk.metadata_ or {}),
        parent_id=chunk.parent_id,
    )


def with_filters(stmt: Any, filters: dict[str, str] | None) -> Any:
    """metadata @> '{"key": value}' for every filter: uses the GIN index on chunks."""
    for key, value in (filters or {}).items():
        options = (Chunk.metadata_.contains({key: v}) for v in _value_candidates(value))
        stmt = stmt.where(or_(*options))
    return stmt


async def pgvector_version(session: AsyncSession) -> tuple[int, ...]:
    if "v" not in _VERSION:
        found = await session.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )
        nums = [int(part) for part in re.findall(r"\d+", str(found or "0"))]
        _VERSION["v"] = tuple(nums) if nums else (0,)
    return _VERSION["v"]


async def index_embeddings(
    session: AsyncSession,
    model: str,
    dims: int,
    strategy: str,
    document_id: str | None = None,
) -> int:
    """Copy vectors from embedding_cache onto their chunks. Pure SQL: no model call."""
    sql = text(
        """
        UPDATE chunks AS c SET embedding = CAST(e.vector AS vector)
        FROM embedding_cache AS e
        WHERE e.sha256 = c.sha256 AND e.model = :model AND e.dims = :dims
          AND c.strategy = :strategy AND c.kind <> 'parent' AND c.embedding IS NULL
          AND (CAST(:document_id AS text) IS NULL OR c.document_id = :document_id)
        """
    )
    values = {"model": model, "dims": dims, "strategy": strategy, "document_id": document_id}
    result = await session.execute(sql, values)
    await session.commit()
    return result.rowcount or 0


async def clear_embeddings(session: AsyncSession) -> int:
    """Forget every indexed vector: needed before switching to another model or size."""
    result = await session.execute(
        text("UPDATE chunks SET embedding = NULL WHERE embedding IS NOT NULL")
    )
    await session.commit()
    return result.rowcount or 0


async def vector_search(
    session: AsyncSession,
    query: list[float],
    *,
    strategy: str,
    k: int = 5,
    filters: dict[str, str] | None = None,
    ef_search: int | None = None,
) -> list[Hit]:
    """Return the k chunks whose vectors point closest to `query`."""
    if ef_search:  # how many candidates the index keeps while walking the HNSW graph
        await session.execute(text(f"SET LOCAL hnsw.ef_search = {int(ef_search)}"))
    if filters and await pgvector_version(session) >= (0, 8):
        # Filters are applied after the index scan; this keeps scanning until k rows match
        await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    distance = Chunk.embedding.cosine_distance(query)
    stmt = (
        select(Chunk, Document.title, Document.source_url, distance.label("dist"))
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.embedding.is_not(None), Chunk.strategy == strategy)
        .order_by(distance)
        .limit(k)
    )
    rows = await session.execute(with_filters(stmt, filters))
    return [to_hit(chunk, title, url, 1 - dist) for chunk, title, url, dist in rows]
