"""Audit syntax, table integrity, and boundary quality of chunks across strategies."""

import argparse
import asyncio
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from peptalk.config import get_settings
from peptalk.db.models import Chunk
from peptalk.db.session import create_async_db_engine

TABLE_ROW = re.compile(r"^\s*(?:\|.*\||\+[-=+]+\+|[=]{2,}\s+[=]{2,})\s*$")
TABLE_SEP = re.compile(r"^\s*(?:\|(?:\s*:?-+:?\s*\|)+|\+[-=+]+\+|[=]{2,}\s+[=]{2,})\s*$")
CLEAN_PUNCTUATION = (
    ".",
    "!",
    "?",
    ":",
    '"""',
    "'''",
    ")",
    "]",
    "}",
    "```",
    ">",
    "|",
)


def audit_chunk_syntax(text: str) -> dict[str, Any]:
    """Audit structural and syntactical completeness of a single chunk."""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        return {
            "code_fences_balanced": True,
            "has_table_rows": False,
            "has_table_header": False,
            "ends_cleanly": True,
        }

    # 1. Code fence balance (``` must open and close within chunk)
    fence_count = sum(1 for line in lines if line.startswith("```"))
    fences_balanced = (fence_count % 2) == 0

    # 2. Table row and header detection
    table_rows = [line for line in lines if TABLE_ROW.match(line)]
    has_table = len(table_rows) > 0
    has_header = any(TABLE_SEP.match(line) for line in table_rows) if has_table else False

    # 3. Sentence / block termination check
    last_line = lines[-1]
    ends_cleanly = any(last_line.endswith(p) for p in CLEAN_PUNCTUATION)

    return {
        "code_fences_balanced": fences_balanced,
        "has_table_rows": has_table,
        "has_table_header": has_header,
        "ends_cleanly": ends_cleanly,
    }


def audit_chunks_sample(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate syntax audit metrics across a collection of chunk records."""
    total = len(chunks)
    if total == 0:
        return {
            "total": 0,
            "fence_integrity_pct": 100.0,
            "table_header_retention_pct": 100.0,
            "clean_ending_pct": 100.0,
            "tables_found": 0,
            "tables_missing_header": 0,
            "severed_code_blocks": 0,
        }

    balanced_fences = 0
    tables_found = 0
    tables_with_header = 0
    clean_endings = 0

    for ch in chunks:
        res = audit_chunk_syntax(ch.get("text", ""))
        if res["code_fences_balanced"]:
            balanced_fences += 1
        if res["has_table_rows"]:
            tables_found += 1
            if res["has_table_header"]:
                tables_with_header += 1
        if res["ends_cleanly"]:
            clean_endings += 1

    table_header_pct = (
        round(100.0 * tables_with_header / tables_found, 1) if tables_found else 100.0
    )

    return {
        "total": total,
        "fence_integrity_pct": round(100.0 * balanced_fences / total, 1),
        "table_header_retention_pct": table_header_pct,
        "clean_ending_pct": round(100.0 * clean_endings / total, 1),
        "tables_found": tables_found,
        "tables_missing_header": tables_found - tables_with_header,
        "severed_code_blocks": total - balanced_fences,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Audit chunk quality and structural integrity.")
    parser.add_argument("--limit", type=int, default=500, help="Number of chunks to sample (500)")
    args = parser.parse_args()

    settings = get_settings()
    engine = create_async_db_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    print(f"Auditing sample of {args.limit} chunks per strategy from database...\n")

    async with session_factory() as session:
        for strat in ["structure", "fixed"]:
            stmt = (
                select(Chunk.id, Chunk.kind, Chunk.text)
                .where(Chunk.strategy == strat, Chunk.kind != "parent")
                .limit(args.limit)
            )
            result = await session.execute(stmt)
            rows = [{"id": r[0], "kind": r[1], "text": r[2]} for r in result.all()]
            report = audit_chunks_sample(rows)

            print(f"=== Strategy: {strat.upper()} ({report['total']} chunks audited) ===")
            print(
                f"- Code fence integrity:        {report['fence_integrity_pct']}% "
                f"({report['severed_code_blocks']} severed)"
            )
            print(
                f"- Table header retention:      {report['table_header_retention_pct']}% "
                f"({report['tables_missing_header']} headless / "
                f"{report['tables_found']} tables)"
            )
            print(f"- Clean sentence termination:  {report['clean_ending_pct']}%\n")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
