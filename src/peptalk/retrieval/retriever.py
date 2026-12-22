"""Embed a user question and return the nearest chunks from Postgres."""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from peptalk.db.session import get_session_factory
from peptalk.ingest.embed import Embedder
from peptalk.retrieval.vector import Hit, vector_search


class SearchUnavailable(Exception):
    """Raised when vector search is requested without a configured embedding model."""


class RetrieverProtocol(Protocol):
    async def search(
        self,
        query: str,
        *,
        k: int = 5,
        filters: dict[str, str] | None = None,
        ef_search: int | None = None,
    ) -> list[Hit]: ...


class Retriever:
    """Embed the query once, then run pgvector search over indexed chunks."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession] | None,
        embedder: Embedder | None,
        *,
        strategy: str = "structure",
        ef_search: int | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self.embedder = embedder
        self.strategy = strategy
        self.ef_search = ef_search

    async def search(
        self,
        query: str,
        *,
        k: int = 5,
        filters: dict[str, str] | None = None,
        ef_search: int | None = None,
    ) -> list[Hit]:
        if self.embedder is None:
            raise SearchUnavailable("No embedding model is configured.")
        vectors = await self.embedder.embed([query], query=True)
        factory = self._sessionmaker or get_session_factory()
        async with factory() as session:
            return await vector_search(
                session,
                vectors[0],
                strategy=self.strategy,
                k=k,
                filters=filters,
                ef_search=ef_search if ef_search is not None else self.ef_search,
            )
