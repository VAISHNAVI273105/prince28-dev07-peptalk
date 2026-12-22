"""Unit tests for /v1/search and vector search helpers."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from peptalk.api.deps import check_database_readiness, get_retriever
from peptalk.api.main import create_app
from peptalk.config import get_settings
from peptalk.db.models import Chunk
from peptalk.db.repository import _value_candidates
from peptalk.ingest.embed import EmbeddingError, FakeEmbedder
from peptalk.retrieval.retriever import Retriever
from peptalk.retrieval.vector import to_hit, with_filters
from tests.unit.helpers import FakeRetriever, make_hit


def test_search_returns_public_hits(client: TestClient):
    long_text = "Structural pattern matching " + ("clause " * 80)
    retriever = FakeRetriever(
        [
            make_hit(
                chunk_id=42,
                document="PEP 634: Structural Pattern Matching",
                url="https://peps.python.org/pep-0634/",
                page_no=3,
                headings=["Specification", "The match Statement"],
                text=long_text,
                score=0.781234,
            )
        ]
    )
    client.app.dependency_overrides[get_retriever] = lambda: retriever

    res = client.get("/v1/search", params={"q": "structural pattern matching"})
    assert res.status_code == 200
    body = res.json()
    assert body["query"] == "structural pattern matching"
    assert body["count"] == 1
    assert body["filters"] == {}
    hit = body["results"][0]
    assert hit["chunk_id"] == 42
    assert hit["document"] == "PEP 634: Structural Pattern Matching"
    assert hit["page"] == 3
    assert hit["headings"] == ["Specification", "The match Statement"]
    assert hit["score"] == 0.7812
    assert hit["snippet"].endswith("...")
    assert len(hit["snippet"]) <= 303


def test_search_passes_k_ef_search_and_filters(client: TestClient, fake_retriever: FakeRetriever):
    res = client.get(
        "/v1/search?q=match+statement&k=3&ef_search=40&pep_number=634&status=Final&year=2020"
    )
    assert res.status_code == 200
    assert fake_retriever.calls == [
        {
            "query": "match statement",
            "k": 3,
            "filters": {"pep_number": "634", "status": "Final", "year": "2020"},
            "ef_search": 40,
        }
    ]
    assert res.json()["filters"] == {"pep_number": "634", "status": "Final", "year": "2020"}


def test_search_empty_results(client: TestClient):
    client.app.dependency_overrides[get_retriever] = lambda: FakeRetriever([])
    res = client.get("/v1/search", params={"q": "unmatched topic", "doc_kind": "none"})
    assert res.status_code == 200
    assert res.json() == {
        "query": "unmatched topic",
        "count": 0,
        "filters": {"doc_kind": "none"},
        "results": [],
    }


def test_search_rejects_invalid_filter_name_with_400(client: TestClient):
    res = client.get("/v1/search?q=pattern&Bad-Name=1")
    assert res.status_code == 400
    assert "Bad-Name" in res.json()["detail"]


def test_search_rejects_blank_or_invalid_params(client: TestClient):
    assert client.get("/v1/search?q=   ").status_code == 400
    assert client.get("/v1/search?q=").status_code == 422
    assert client.get("/v1/search?q=valid&k=0").status_code == 422
    assert client.get("/v1/search?q=valid&k=99").status_code == 422


def test_search_503_when_no_embedder_configured_and_health_stays_200(monkeypatch):
    monkeypatch.setenv("APP_ENV", "ci")
    monkeypatch.setenv("EMBED_MODEL", "gemini-embedding-001")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("EMBED_API_KEY", "")
    get_settings.cache_clear()
    try:
        app = create_app()
        app.dependency_overrides[check_database_readiness] = lambda: True
        with TestClient(app) as real_client:
            search_res = real_client.get("/v1/search", params={"q": "pattern matching"})
            assert search_res.status_code == 503
            assert "No embedding model is configured" in search_res.json()["detail"]

            health_res = real_client.get("/health")
            assert health_res.status_code == 200
    finally:
        get_settings.cache_clear()


def test_search_503_when_embedder_raises_embedding_error(client: TestClient):
    class FailingRetriever:
        async def search(self, query: str, **kwargs):
            raise EmbeddingError("HTTP 503: upstream down", status=503)

    client.app.dependency_overrides[get_retriever] = lambda: FailingRetriever()
    res = client.get("/v1/search", params={"q": "test"})
    assert res.status_code == 503


def test_hit_row_and_value_candidates():
    hit = make_hit(metadata={"path": "data/raw/peps/pep-0634.rst", "year": 2020})
    row = hit.row()
    assert row["path"] == "data/raw/peps/pep-0634.rst"
    assert row["document_id"] == "pep-0634"
    assert _value_candidates("2020") == ["2020", ["2020"], 2020, [2020]]
    assert _value_candidates("Final") == ["Final", ["Final"]]


def test_to_hit_and_with_filters():
    chunk = Chunk(
        id=99,
        document_id="pep-0703",
        parent_id=None,
        strategy="structure",
        ordinal=2,
        kind="text",
        page_no=4,
        page_end=5,
        headings=["Free Threading"],
        metadata_={"source": "peps", "year": 2023},
        tokens=120,
        sha256="a" * 64,
        text="Making the Global Interpreter Lock optional.",
    )
    hit = to_hit(chunk, "PEP 703", "https://peps.python.org/pep-0703/", 0.77)
    assert hit.chunk_id == 99
    assert hit.document_id == "pep-0703"
    assert hit.headings == ["Free Threading"]
    assert hit.score == 0.77

    filtered = with_filters(select(Chunk), {"year": "2023", "status": "Final"})
    compiled = str(filtered)
    assert "chunks.metadata" in compiled


async def test_retriever_search_uses_embedder_and_sessionmaker():
    chunk = Chunk(
        id=7,
        document_id="pep-0634",
        parent_id=None,
        strategy="structure",
        ordinal=0,
        kind="text",
        page_no=1,
        page_end=1,
        headings=["Abstract"],
        metadata_={"source": "peps"},
        tokens=50,
        sha256="b" * 64,
        text="Structural pattern matching",
    )

    class FakeSession:
        def __init__(self) -> None:
            self.sqls: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def scalar(self, stmt):
            return "0.8.7"

        async def execute(self, stmt, params=None):
            self.sqls.append(str(stmt))
            if len(self.sqls) <= 2 and "SET LOCAL" in self.sqls[-1]:
                return []
            return [(chunk, "PEP 634", "https://peps.python.org/pep-0634/", 0.18)]

    fake_session = FakeSession()
    embedder = FakeEmbedder(dims=4)
    retriever = Retriever(lambda: fake_session, embedder, strategy="structure")
    hits = await retriever.search("match statement", k=3, filters={"source": "peps"}, ef_search=25)

    assert embedder.calls == 1
    assert len(hits) == 1
    assert hits[0].score == pytest_approx(0.82)
    assert any("SET LOCAL hnsw.ef_search = 25" in s for s in fake_session.sqls)
    assert any("SET LOCAL hnsw.iterative_scan = strict_order" in s for s in fake_session.sqls)


def pytest_approx(val: float) -> float:
    import pytest

    return pytest.approx(val, rel=1e-6)
