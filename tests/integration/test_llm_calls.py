"""Integration test for LlmCall persistence and UsageRepository against live PostgreSQL."""

import pytest
from sqlalchemy import text

from peptalk.config import Settings
from peptalk.db.base import Base
from peptalk.db.llm_calls import UsageRepository
from peptalk.db.models import LlmCall
from peptalk.db.session import make_engine, make_sessionmaker


@pytest.fixture
async def session(database_url):
    engine = make_engine(Settings(app_env="ci", database_url=database_url, _env_file=None))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
    async with make_sessionmaker(engine)() as db:
        await db.execute(LlmCall.__table__.delete())
        await db.commit()
        yield db
    await engine.dispose()


async def test_record_and_query_daily_usage(session):
    call = LlmCall(
        request_id="req-test-1",
        provider="gemini",
        model="gemini-3.8-flash",
        purpose="chat",
        prompt_version="chat_system_v1",
        status="ok",
        tokens_in=100,
        tokens_out=50,
        latency_ms=1200,
        cost_inr=0.045,
        fallback_used=False,
    )
    session.add(call)
    await session.commit()

    repo = UsageRepository(session)
    days = await repo.by_day(7)

    assert len(days) >= 1
    today = days[0]
    assert today["calls"] == 1
    assert today["tokens_in"] == 100
    assert today["tokens_out"] == 50
    assert today["cost_inr"] == 0.045
    assert today["fallbacks"] == 0
    assert today["errors"] == 0


async def test_query_latency_percentiles(session):
    # Add multiple calls with varying latencies
    calls = [
        LlmCall(
            request_id=f"req-p-{i}",
            provider="gemini",
            model="gemini-3.8-flash",
            purpose="chat",
            status="ok",
            tokens_in=50,
            tokens_out=20,
            latency_ms=lat,
            cost_inr=0.01,
            fallback_used=False,
        )
        for i, lat in enumerate([500, 1000, 1500, 2000, 3000])
    ]
    session.add_all(calls)
    await session.commit()

    repo = UsageRepository(session)
    stats = await repo.latency_percentiles(7)

    assert stats["count"] == 5
    assert stats["min_ms"] == 500
    assert stats["max_ms"] == 3000
    assert stats["p50_ms"] == 1500.0
    assert stats["meets_p95_target"] is True
