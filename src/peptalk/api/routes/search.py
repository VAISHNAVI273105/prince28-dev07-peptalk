"""GET /v1/search embeds the question and returns the nearest chunks."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from peptalk.api.deps import RetrieverDep
from peptalk.ingest.embed import EmbeddingError
from peptalk.retrieval.retriever import SearchUnavailable

router = APIRouter(prefix="/search", tags=["search"])

FILTER_KEY_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
RESERVED_PARAMS = frozenset({"q", "k", "ef_search"})


def extract_filters(params: Any) -> dict[str, str]:
    """Validate and extract metadata filter query parameters."""
    filters: dict[str, str] = {}
    for key, value in params.items():
        if key in RESERVED_PARAMS or not value:
            continue
        if not FILTER_KEY_RE.fullmatch(key):
            raise HTTPException(status_code=400, detail=f"Invalid filter parameter {key!r}.")
        filters[key] = value
    return filters


@router.get("")
async def search(
    request: Request,
    retriever: RetrieverDep,
    q: Annotated[str, Query(min_length=1, max_length=500, description="Search question.")],
    k: Annotated[int, Query(ge=1, le=20, description="Maximum chunks to return.")] = 5,
    ef_search: Annotated[
        int | None, Query(ge=1, le=1000, description="Optional HNSW ef_search override.")
    ] = None,
) -> dict[str, Any]:
    """Embed `q` and return the top `k` nearest chunks, filtered by metadata."""
    cleaned = q.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Query parameter 'q' cannot be blank.")
    filters = extract_filters(request.query_params)
    try:
        hits = await retriever.search(
            cleaned,
            k=k,
            filters=filters or None,
            ef_search=ef_search,
        )
    except (SearchUnavailable, EmbeddingError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        "query": cleaned,
        "count": len(hits),
        "filters": filters,
        "results": [hit.public() for hit in hits],
    }
