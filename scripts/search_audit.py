"""Read-only HNSW index, selective-filter (iterative_scan), and semantic probe auditor.

    uv run python scripts/search_audit.py

Measures:
  1. pgvector HNSW index footprint vs table heap size and halfvec (16-bit) projection
  2. Selective post-filter behaviour: hnsw.iterative_scan=off vs strict_order
  3. Search-by-meaning (paraphrase queries without exact PEP titles/numbers) vs blind spots
"""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time
from typing import Any

from sqlalchemy import func, select, text

from peptalk.config import get_settings
from peptalk.db.models import Chunk
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.embed import build_embedder
from peptalk.retrieval.vector import pgvector_version, vector_search

SEMANTIC_PROBES: list[dict[str, str]] = [
    {
        "label": "paraphrase_match_case",
        "q": "branching on the shape and values of data structures instead of chained elif",
        "expect": "pep-063",  # matches pep-0634 / pep-0635 / pep-0636 / 3.10
    },
    {
        "label": "paraphrase_nogil",
        "q": "running threads truly in parallel without a single global interpreter mutex",
        "expect": "703",
    },
    {
        "label": "paraphrase_except_star",
        "q": "catching several independent concurrent failures raised together from tasks",
        "expect": "654",
    },
    {
        "label": "paraphrase_union_pipe",
        "q": "writing return types with a vertical bar instead of importing Union",
        "expect": "604",
    },
    {
        "label": "colloquial_walrus",
        "q": "walrus operator inline variable binding inside an if condition",
        "expect": "572",
    },
    {
        "label": "exact_symbol_blindspot",
        "q": "PEP 695 generic type parameter square bracket syntax for functions and classes",
        "expect": "695",
    },
]


def halfvec_savings(num_chunks: int, dims: int) -> dict[str, float]:
    """Compare raw storage (MB) for 32-bit `vector` vs 16-bit `halfvec`."""
    if num_chunks <= 0 or dims <= 0:
        return {"float32_mb": 0.0, "halfvec_mb": 0.0, "saved_mb": 0.0, "reduction_pct": 0.0}
    f32_mb = round(num_chunks * dims * 4 / 1e6, 2)
    f16_mb = round(num_chunks * dims * 2 / 1e6, 2)
    return {
        "float32_mb": f32_mb,
        "halfvec_mb": f16_mb,
        "saved_mb": round(f32_mb - f16_mb, 2),
        "reduction_pct": 50.0,
    }


def filter_selectivity_pct(matching: int, total: int) -> float:
    """Percentage of indexed chunks matching a selective metadata filter."""
    if total <= 0:
        return 0.0
    return round((matching / total) * 100.0, 2)


def summarize_iterative_scan(rows: list[dict[str, Any]], k: int = 5) -> dict[str, Any]:
    """Summarize returned result counts and latency between iterative_scan off vs strict_order."""
    if not rows:
        return {
            "cases": 0,
            "k": k,
            "avg_count_off": 0.0,
            "avg_count_on": 0.0,
            "starved_off": 0,
            "starved_on": 0,
            "median_ms_off": 0.0,
            "median_ms_on": 0.0,
        }
    counts_off = [int(r["count_off"]) for r in rows]
    counts_on = [int(r["count_on"]) for r in rows]
    ms_off = [float(r["ms_off"]) for r in rows]
    ms_on = [float(r["ms_on"]) for r in rows]
    return {
        "cases": len(rows),
        "k": k,
        "avg_count_off": round(statistics.mean(counts_off), 2),
        "avg_count_on": round(statistics.mean(counts_on), 2),
        "starved_off": sum(1 for c in counts_off if c < k),
        "starved_on": sum(1 for c in counts_on if c < k),
        "median_ms_off": round(statistics.median(ms_off), 1),
        "median_ms_on": round(statistics.median(ms_on), 1),
    }


def classify_semantic_probes(
    probes: list[dict[str, Any]], *, cutoff: float = 0.45
) -> dict[str, Any]:
    """Evaluate paraphrase/conceptual probes for expected recall and cutoff survival."""
    if not probes:
        return {"total": 0, "matched": 0, "above_cutoff": 0, "hit_rate_pct": 0.0, "weak": []}
    matched = sum(1 for p in probes if p.get("matched"))
    above = sum(1 for p in probes if float(p.get("top_score", 0.0)) >= cutoff)
    weak = [
        p["label"]
        for p in probes
        if not p.get("matched") or float(p.get("top_score", 0.0)) < cutoff
    ]
    return {
        "total": len(probes),
        "matched": matched,
        "above_cutoff": above,
        "hit_rate_pct": round((matched / len(probes)) * 100.0, 1),
        "weak": weak,
    }


async def run_audit_async() -> int:
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    settings = get_settings()
    if not settings.database_url:
        print("DATABASE_URL is not configured.")
        return 1

    embedder = build_embedder(settings)
    if embedder is None:
        print("No embedder configured.")
        return 1

    engine = make_engine(settings)
    try:
        async with make_sessionmaker(engine)() as session:
            ext_ver = await pgvector_version(session)
            total_indexed = await session.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(Chunk.embedding.is_not(None), Chunk.strategy == settings.chunk_strategy)
            )
            sizes = (
                await session.execute(
                    text(
                        """
                        SELECT
                            pg_relation_size('chunks') AS heap_bytes,
                            pg_relation_size('ix_chunks_embedding_hnsw') AS hnsw_bytes,
                            pg_relation_size('ix_chunks_metadata_gin') AS gin_bytes
                        """
                    )
                )
            ).one()
            await session.commit()

            print(
                f"pgvector={'.'.join(map(str, ext_ver))} indexed={total_indexed:,} "
                f"heap_mb={sizes.heap_bytes / 1e6:.2f} "
                f"hnsw_mb={sizes.hnsw_bytes / 1e6:.2f} "
                f"gin_mb={sizes.gin_bytes / 1e6:.2f}"
            )
            now_hv = halfvec_savings(int(total_indexed or 0), settings.embed_dims)
            full_hv = halfvec_savings(38112, settings.embed_dims)
            print(f"halfvec today ({total_indexed} chunks): {now_hv}")
            print(f"halfvec target (38,112 chunks): {full_hv}")

            # Selective filter iterative_scan A/B comparison
            q_vec = (await embedder.embed(["structural pattern matching types"], query=True))[0]
            filter_specs = [
                ("doc_kind=guideline", {"doc_kind": "guideline"}),
                ("status=Final", {"status": "Final"}),
                ("doc_kind=reference", {"doc_kind": "reference"}),
            ]
            ab_rows: list[dict[str, Any]] = []
            for label, flt in filter_specs:
                match_count = await session.scalar(
                    text(
                        "SELECT count(*) FROM chunks WHERE strategy = :s "
                        "AND embedding IS NOT NULL AND metadata @> CAST(:m AS jsonb)"
                    ),
                    {
                        "s": settings.chunk_strategy,
                        "m": (
                            '{"status": ["Final"]}'
                            if label == "status=Final"
                            else f'{{"doc_kind": "{flt["doc_kind"]}"}}'
                        ),
                    },
                )
                sel_pct = filter_selectivity_pct(int(match_count or 0), int(total_indexed or 1))
                await session.commit()

                async with session.begin():
                    await session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
                    t0 = time.perf_counter()
                    off_stmt = text(
                        """
                        SELECT id FROM chunks
                        WHERE embedding IS NOT NULL AND strategy = :s
                          AND metadata @> CAST(:m AS jsonb)
                        ORDER BY embedding <=> CAST(:q AS vector)
                        LIMIT 5
                        """
                    )
                    m_json = (
                        '{"status": ["Final"]}'
                        if label == "status=Final"
                        else f'{{"doc_kind": "{flt["doc_kind"]}"}}'
                    )
                    off_ids = list(
                        await session.scalars(
                            off_stmt,
                            {"s": settings.chunk_strategy, "m": m_json, "q": str(q_vec)},
                        )
                    )
                    ms_off = (time.perf_counter() - t0) * 1000

                async with session.begin():
                    t0 = time.perf_counter()
                    hits_on = await vector_search(
                        session, q_vec, strategy=settings.chunk_strategy, k=5, filters=flt
                    )
                    ms_on = (time.perf_counter() - t0) * 1000

                row = {
                    "filter": label,
                    "matching": int(match_count or 0),
                    "selectivity_pct": sel_pct,
                    "count_off": len(off_ids),
                    "count_on": len(hits_on),
                    "ms_off": round(ms_off, 1),
                    "ms_on": round(ms_on, 1),
                }
                ab_rows.append(row)
                print("ITERATIVE_SCAN:", row)
            print("ITERATIVE_SUMMARY:", summarize_iterative_scan(ab_rows, k=5))

            # Semantic paraphrase probe
            probe_results: list[dict[str, Any]] = []
            for spec in SEMANTIC_PROBES:
                p_vec = (await embedder.embed([spec["q"]], query=True))[0]
                async with session.begin():
                    hits = await vector_search(
                        session, p_vec, strategy=settings.chunk_strategy, k=5
                    )
                needle = spec["expect"].lower()
                rank = next(
                    (
                        idx
                        for idx, h in enumerate(hits, start=1)
                        if needle in h.document.lower()
                        or needle in (h.url or "").lower()
                        or needle in h.path.lower()
                    ),
                    None,
                )
                top = hits[0] if hits else None
                res = {
                    "label": spec["label"],
                    "rank": rank,
                    "matched": rank is not None,
                    "top_score": round(top.score, 4) if top else 0.0,
                    "top_doc": top.document if top else "",
                    "top_url": top.url if top else "",
                }
                probe_results.append(res)
                print("SEMANTIC_PROBE:", res)
            print("SEMANTIC_SUMMARY:", classify_semantic_probes(probe_results, cutoff=0.45))
    finally:
        await engine.dispose()
        if hasattr(embedder, "aclose"):
            await embedder.aclose()
    return 0


def main() -> int:
    return asyncio.run(run_audit_async())


if __name__ == "__main__":
    sys.exit(main())
