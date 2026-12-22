"""Helpers and fake retrievers for unit tests."""

from __future__ import annotations

from typing import Any

from peptalk.retrieval.vector import Hit


def make_hit(
    *,
    chunk_id: int = 1,
    document_id: str = "pep-0634",
    document: str = "PEP 634: Structural Pattern Matching",
    url: str | None = "https://peps.python.org/pep-0634/",
    page_no: int = 1,
    page_end: int = 1,
    headings: list[str] | None = None,
    kind: str = "text",
    text: str = "Structural pattern matching introduces match and case statements.",
    score: float = 0.85,
    metadata: dict[str, Any] | None = None,
    parent_id: int | None = None,
    ranks: dict[str, int] | None = None,
) -> Hit:
    return Hit(
        chunk_id=chunk_id,
        document_id=document_id,
        document=document,
        url=url,
        page_no=page_no,
        page_end=page_end,
        headings=headings if headings is not None else ["Abstract"],
        kind=kind,
        text=text,
        score=score,
        metadata=metadata if metadata is not None else {"pep_number": ["634"], "status": ["Final"]},
        parent_id=parent_id,
        ranks=ranks if ranks is not None else {},
    )


class FakeRetriever:
    """In-memory stand-in for Retriever that records queries and filters."""

    def __init__(self, hits: list[Hit] | None = None) -> None:
        self.hits = hits if hits is not None else [make_hit()]
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        query: str,
        *,
        k: int = 5,
        filters: dict[str, str] | None = None,
        ef_search: int | None = None,
    ) -> list[Hit]:
        self.calls.append({"query": query, "k": k, "filters": filters, "ef_search": ef_search})
        return self.hits[:k]
