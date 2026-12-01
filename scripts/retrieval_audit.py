"""Audit embedding cache vector integrity, small-to-big parent coverage, and refusal thresholds."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from peptalk.config import get_settings
from peptalk.db.models import Chunk, Document, EmbeddingCache
from peptalk.db.session import make_engine, make_sessionmaker
from peptalk.ingest.embed import build_embedder, cosine
from peptalk.retrieval.evalset import load_cases

DEFAULT_THRESHOLDS = [0.35, 0.40, 0.45, 0.50, 0.55, 0.60]


def audit_vector_norms(
    rows: list[tuple[str, int, list[float]]], *, tolerance: float = 1e-3
) -> dict[str, Any]:
    """Verify stored embedding vectors are finite, exact-dimension, and unit L2-normalized."""
    checked = len(rows)
    if checked == 0:
        return {
            "checked": 0,
            "valid_norms": 0,
            "valid_pct": 100.0,
            "dim_mismatches": 0,
            "non_finite": 0,
            "min_norm": 0.0,
            "max_norm": 0.0,
        }

    valid_norms = 0
    dim_mismatches = 0
    non_finite = 0
    norms: list[float] = []

    for _, expected_dims, vector in rows:
        if len(vector) != expected_dims:
            dim_mismatches += 1
        if not all(math.isfinite(x) for x in vector):
            non_finite += 1
            continue
        norm = math.sqrt(math.sumprod(vector, vector))
        norms.append(norm)
        if len(vector) == expected_dims and abs(norm - 1.0) <= tolerance:
            valid_norms += 1

    return {
        "checked": checked,
        "valid_norms": valid_norms,
        "valid_pct": round(100.0 * valid_norms / checked, 2),
        "dim_mismatches": dim_mismatches,
        "non_finite": non_finite,
        "min_norm": round(min(norms), 5) if norms else 0.0,
        "max_norm": round(max(norms), 5) if norms else 0.0,
    }


def sweep_refusal_thresholds(
    answerable_scores: list[float],
    unanswerable_scores: list[float],
    thresholds: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Measure answerable recall, refusal specificity, and accuracy across score cutoffs."""
    cutoffs = thresholds if thresholds is not None else DEFAULT_THRESHOLDS
    total = len(answerable_scores) + len(unanswerable_scores)
    rows: list[dict[str, Any]] = []

    for threshold in cutoffs:
        tp = sum(1 for s in answerable_scores if s >= threshold)
        fn = len(answerable_scores) - tp
        tn = sum(1 for s in unanswerable_scores if s < threshold)
        fp = len(unanswerable_scores) - tn
        acc = (tp + tn) / total if total else 1.0
        rows.append(
            {
                "threshold": threshold,
                "answerable_kept": tp,
                "false_refusals": fn,
                "unanswerable_refused": tn,
                "false_answers": fp,
                "accuracy": round(acc, 4),
            }
        )
    return rows


def optimal_threshold(
    answerable_scores: list[float], unanswerable_scores: list[float]
) -> dict[str, float]:
    """Compute separation margin and recommended midpoint cutoff between answerable & OOD."""
    min_yes = min(answerable_scores) if answerable_scores else 0.0
    max_no = max(unanswerable_scores) if unanswerable_scores else 0.0
    margin = min_yes - max_no
    midpoint = (min_yes + max_no) / 2.0
    return {
        "min_answerable": round(min_yes, 4),
        "max_unanswerable": round(max_no, 4),
        "separation_margin": round(margin, 4),
        "recommended_cutoff": round(midpoint, 3),
    }


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = make_engine(settings)

    try:
        async with make_sessionmaker(engine)() as session:
            # 1. Audit cache coverage and vector norms per model in embedding_cache
            models_stmt = (
                select(
                    EmbeddingCache.model,
                    EmbeddingCache.dims,
                    func.count(EmbeddingCache.sha256),
                )
                .group_by(EmbeddingCache.model, EmbeddingCache.dims)
                .order_by(func.count(EmbeddingCache.sha256).desc())
            )
            model_groups = (await session.execute(models_stmt)).all()

            print("=== 1. Embedding Cache Vector Integrity Audit ===")
            for model, dims, total_rows in model_groups:
                vec_stmt = (
                    select(EmbeddingCache.sha256, EmbeddingCache.dims, EmbeddingCache.vector)
                    .where(EmbeddingCache.model == model, EmbeddingCache.dims == dims)
                    .limit(args.sample)
                )
                sample_rows = [
                    (r[0], r[1], list(r[2])) for r in (await session.execute(vec_stmt)).all()
                ]
                report = audit_vector_norms(sample_rows)
                print(
                    f"- {model} @ {dims}: total={total_rows:,} | audited={report['checked']:,} | "
                    f"unit-norm={report['valid_pct']}% "
                    f"[{report['min_norm']}, {report['max_norm']}] | "
                    f"dim_err={report['dim_mismatches']} | non_finite={report['non_finite']}"
                )

            # 2. Small-to-big parent coverage on chosen strategy
            total_chunks = await session.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(Chunk.strategy == settings.chunk_strategy, Chunk.kind != "parent")
            )
            with_parent = await session.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(
                    Chunk.strategy == settings.chunk_strategy,
                    Chunk.kind != "parent",
                    Chunk.parent_id.is_not(None),
                )
            )
            parent_pct = (100.0 * (with_parent or 0) / total_chunks) if total_chunks else 0.0
            print(
                f"\n=== 2. Small-to-Big Parent Coverage ({settings.chunk_strategy}) ===\n"
                f"- Chunks with parent context: {with_parent:,} / {total_chunks:,} "
                f"({parent_pct:.1f}%)"
            )

            # 3. Empirical threshold sweep using primary model + eval/retrieval_set.jsonl
            spec = args.model or f"{settings.embed_model}@{settings.embed_dims}"
            name, _, size = spec.partition("@")
            embedder = build_embedder(settings, name, int(size) if size else None)
            if embedder is None:
                print("\nSkipping threshold sweep (no embedder key configured).")
                return 0

            cases = load_cases(Path(args.set))
            vec_query = (
                select(Chunk.parent_id, EmbeddingCache.vector, Document.title)
                .join(Document, Document.id == Chunk.document_id)
                .join(EmbeddingCache, EmbeddingCache.sha256 == Chunk.sha256)
                .where(
                    Chunk.strategy == settings.chunk_strategy,
                    Chunk.kind != "parent",
                    EmbeddingCache.model == embedder.model,
                    EmbeddingCache.dims == embedder.dims,
                )
            )
            chunk_rows = (await session.execute(vec_query)).all()

            if not chunk_rows:
                if hasattr(embedder, "aclose"):
                    await embedder.aclose()
                print(f"\nNo cached vectors found for {embedder.model} @ {embedder.dims}.")
                return 0

            q_vecs = await embedder.embed([c.q for c in cases], query=True)
            if hasattr(embedder, "aclose"):
                await embedder.aclose()
            yes_scores: list[float] = []
            no_scores: list[float] = []
            top_has_parent = 0

            for case, qv in zip(cases, q_vecs, strict=True):
                best_score = -1.0
                best_parent = None
                for parent_id, cv, _ in chunk_rows:
                    sc = cosine(qv, cv)
                    if sc > best_score:
                        best_score = sc
                        best_parent = parent_id
                if case.answerable:
                    yes_scores.append(best_score)
                    if best_parent is not None:
                        top_has_parent += 1
                else:
                    no_scores.append(best_score)

            gap = optimal_threshold(yes_scores, no_scores)
            sweep = sweep_refusal_thresholds(yes_scores, no_scores)
            print(
                f"\n=== 3. Refusal Threshold Sweep ({embedder.model} @ {embedder.dims}) ===\n"
                f"- Min answerable={gap['min_answerable']:.3f}, "
                f"Max unanswerable={gap['max_unanswerable']:.3f}, "
                f"Separation margin=+{gap['separation_margin']:.3f}, "
                f"Recommended cutoff={gap['recommended_cutoff']:.3f}\n"
                f"- Top-1 answerable chunks backed by small-to-big parent: "
                f"{top_has_parent}/{len(yes_scores)}"
            )
            for row in sweep:
                print(
                    f"  cutoff={row['threshold']:.2f} | kept={row['answerable_kept']} | "
                    f"false_refusals={row['false_refusals']} | "
                    f"ood_refused={row['unanswerable_refused']} | acc={row['accuracy']:.0%}"
                )
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--sample", type=int, default=2000, help="Vectors per model to audit")
    parser.add_argument("--set", default="eval/retrieval_set.jsonl")
    parser.add_argument("--model", help="Optional model[@dims] override")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
