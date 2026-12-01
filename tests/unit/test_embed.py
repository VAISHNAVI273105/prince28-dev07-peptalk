"""Unit tests for embeddings, normalization, batching, retries, pacing, and FakeEmbedder."""

import json
import math

import httpx
import pytest

from peptalk.config import Settings
from peptalk.ingest.embed import (
    MAX_INPUT_CHARS,
    ApiEmbedder,
    EmbeddingError,
    FakeEmbedder,
    TokenPace,
    build_embedder,
    cosine,
    fit,
)


def test_fit_truncates_and_normalizes_to_unit_length():
    vec = fit([3.0, 4.0, 99.0, 100.0], dims=2)
    assert len(vec) == 2
    assert pytest.approx(vec[0], rel=1e-6) == 0.6
    assert pytest.approx(vec[1], rel=1e-6) == 0.8
    assert pytest.approx(math.hypot(*vec), rel=1e-6) == 1.0


def test_fit_raises_when_model_returns_fewer_dimensions():
    with pytest.raises(EmbeddingError, match="returned 2 numbers, EMBED_DIMS wants 4"):
        fit([1.0, 2.0], dims=4)


def test_cosine_computes_dot_product_of_unit_vectors():
    a = fit([1.0, 0.0, 0.0], dims=3)
    b = fit([1.0, 0.0, 0.0], dims=3)
    c = fit([0.0, 1.0, 0.0], dims=3)
    assert pytest.approx(cosine(a, b), rel=1e-6) == 1.0
    assert pytest.approx(cosine(a, c), rel=1e-6) == 0.0


def test_fake_embedder_hashes_shared_words_close_and_empty_text():
    fake = FakeEmbedder(dims=64)
    v_empty = fake.one("")
    assert len(v_empty) == 64
    assert v_empty[0] == 1.0

    # Order-independent bag-of-words hashing means identical words yield cosine 1.0
    v1 = fake.one("structural pattern matching PEP 634")
    v2 = fake.one("PEP 634 pattern matching structural")
    assert pytest.approx(cosine(v1, v2), rel=1e-6) == 1.0

    v_other = fake.one("unrelated banana recipe")
    assert cosine(v1, v_other) < cosine(v1, v2)


@pytest.mark.asyncio
async def test_api_embedder_batches_and_sorts_by_index():
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_bodies.append(body)
        # Return embeddings in reverse index order to verify sorting
        data = [
            {"index": i, "embedding": [float(i + 1), 0.0, 0.0, 0.0]}
            for i in reversed(range(len(body["input"])))
        ]
        return httpx.Response(200, json={"data": data})

    client = httpx.AsyncClient(
        base_url="https://api.example.com/v1",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com/v1",
        "test-key",
        "gemini-embedding-001",
        dims=2,
        batch=2,
        client=client,
    )
    vectors = await embedder.embed(["first", "second", "third"])
    assert embedder.requests == 2
    assert len(vectors) == 3
    assert seen_bodies[0]["dimensions"] == 2
    assert len(seen_bodies[0]["input"]) == 2
    assert len(seen_bodies[1]["input"]) == 1
    assert all(pytest.approx(math.hypot(*v), rel=1e-6) == 1.0 for v in vectors)
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_embedder_applies_model_template_and_truncation():
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.extend(body["input"])
        return httpx.Response(
            200,
            json={
                "data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(body["input"]))]
            },
        )

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "k",
        "gemini-embedding-2",
        dims=2,
        client=client,
    )
    long_doc = "x" * (MAX_INPUT_CHARS + 500)
    await embedder.embed([long_doc], query=False)
    await embedder.embed(["what is PEP 634?"], query=True)

    assert captured[0].startswith("title: none | text: ")
    assert len(captured[0]) == len("title: none | text: ") + MAX_INPUT_CHARS
    assert captured[1] == "task: search result | query: what is PEP 634?"
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_embedder_retries_on_429_and_respects_retry_after():
    calls = 0
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": "3"}, text="rate limited")
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]})

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "k",
        "gemini-embedding-001",
        dims=2,
        client=client,
        sleep=fake_sleep,
    )
    vectors = await embedder.embed(["hello"])
    assert len(vectors) == 1
    assert calls == 2
    assert sleeps == [3.0]
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_embedder_stops_immediately_on_401():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, text="invalid api key")

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "bad-key",
        "gemini-embedding-001",
        dims=2,
        client=client,
    )
    with pytest.raises(EmbeddingError) as exc_info:
        await embedder.embed(["hello"])
    assert exc_info.value.status == 401
    assert calls == 1
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_embedder_falls_back_to_batch_1_on_400():
    batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        batch_sizes.append(len(body["input"]))
        if len(body["input"]) > 1:
            return httpx.Response(400, text="only single input supported")
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "k",
        "gemini-embedding-001",
        dims=2,
        batch=4,
        client=client,
    )
    vectors = await embedder.embed(["a", "b", "c"])
    assert len(vectors) == 3
    assert batch_sizes == [3, 1, 1, 1]
    assert embedder.batch == 1
    await embedder.aclose()


@pytest.mark.asyncio
async def test_api_embedder_retries_network_transport_error():
    calls = 0
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise httpx.ConnectTimeout("timed out")
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.0, 1.0]}]})

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "k",
        "gemini-embedding-001",
        dims=2,
        max_attempts=4,
        client=client,
        sleep=fake_sleep,
    )
    vectors = await embedder.embed(["retry me"])
    assert len(vectors) == 1
    assert sleeps == [2.0, 4.0]
    await embedder.aclose()


def test_build_embedder_returns_none_without_key():
    settings = Settings(app_env="ci", gemini_api_key="", embed_api_key="", _env_file=None)
    assert build_embedder(settings) is None

    settings_with_key = Settings(
        app_env="ci",
        gemini_api_key="test-fake-key",  # pragma: allowlist secret
        embed_api_key="",
        _env_file=None,
    )
    embedder = build_embedder(settings_with_key)
    assert isinstance(embedder, ApiEmbedder)
    assert embedder.model == "gemini-embedding-001"
    assert embedder.dims == 768


@pytest.mark.asyncio
async def test_api_embedder_handles_missing_index_field():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = [{"embedding": [float(i + 1), 0.0]} for i in range(len(body["input"]))]
        return httpx.Response(200, json={"data": data})

    client = httpx.AsyncClient(
        base_url="https://api.example.com",
        transport=httpx.MockTransport(handler),
    )
    embedder = ApiEmbedder(
        "https://api.example.com",
        "k",
        "gemini-embedding-001",
        dims=2,
        batch=4,
        client=client,
    )
    vectors = await embedder.embed(["first", "second"])
    assert len(vectors) == 2
    assert embedder.batch == 4
    await embedder.aclose()


@pytest.mark.asyncio
async def test_token_pace_throttles_when_over_budget():
    now = 100.0
    slept: list[float] = []

    def clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        slept.append(seconds)
        now += seconds

    pace = TokenPace(600.0, clock=clock, sleep=fake_sleep)  # 10 tokens/sec
    await pace.wait(100)  # advances _next to 110.0, no sleep yet
    await pace.wait(50)  # must wait 10.0s before advancing
    assert slept == [10.0]
