"""Measure chunking statistics across strategies and inspect spot check samples."""

import argparse
import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from peptalk.config import get_settings
from peptalk.db.chunks import BUCKETS, ChunkRepository
from peptalk.db.session import create_async_db_engine


def format_table(fixed: dict, struct: dict) -> str:
    f_p10_p90 = f"{fixed['p10']} - {fixed['p90']} tokens"
    s_p10_p90 = f"{struct['p10']} - {struct['p90']} tokens"
    f_min_max = f"{fixed['min']} - {fixed['max']} tokens"
    s_min_max = f"{struct['min']} - {struct['max']} tokens"

    lines = [
        "<!-- chunks:start -->",
        "| Metric | Fixed (400, overlap 60) | Structure (400) |",
        "|---|---|---|",
        f"| Documents | {fixed['documents']} | {struct['documents']} |",
        f"| Chunks | {fixed['chunks']} | {struct['chunks']} |",
        f"| Parents (small-to-big) | {fixed['parents']} | {struct['parents']} |",
        f"| Median size | {fixed['median']} tokens | {struct['median']} tokens |",
        f"| 10th - 90th percentile | {f_p10_p90} | {s_p10_p90} |",
        f"| Min - Max | {f_min_max} | {s_min_max} |",
        f"| Over 400 tokens | {fixed['over']} | {struct['over']} |",
        f"| Tiny (< 20 tokens) | {fixed['tiny']} | {struct['tiny']} |",
        f"| Duplicates | {fixed['duplicates']} | {struct['duplicates']} |",
        f"| Biggest document | {fixed['biggest']} | {struct['biggest']} |",
        "",
        "### Token size histogram",
        "",
        "| Range (tokens) | Fixed | Structure |",
        "|---|---|---|",
    ]
    edges = [*BUCKETS, 10**9]
    for i, (low, high) in enumerate(zip(edges, edges[1:], strict=False)):
        label = f"{low}+" if high >= 10**9 else f"{low} - {high}"
        f_count = fixed["histogram"][i] if i < len(fixed["histogram"]) else 0
        s_count = struct["histogram"][i] if i < len(struct["histogram"]) else 0
        lines.append(f"| {label} | {f_count} | {s_count} |")
    lines.append("<!-- chunks:end -->")
    return "\n".join(lines)


def update_notes(table_md: str) -> None:
    notes_file = Path("NOTES.md")
    if not notes_file.is_file():
        return
    content = notes_file.read_text(encoding="utf-8")
    start_tag = "<!-- chunks:start -->"
    end_tag = "<!-- chunks:end -->"
    if start_tag in content and end_tag in content:
        before = content.split(start_tag)[0]
        after = content.split(end_tag)[1]
        new_content = before + table_md + after
    else:
        new_content = content.rstrip() + "\n\n" + table_md + "\n"
    notes_file.write_text(new_content, encoding="utf-8")
    print("Written to NOTES.md between the chunks markers.")


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report chunking statistics and spot check samples."
    )
    parser.add_argument("--spot", type=int, default=0, help="Number of random chunks to spot check")
    parser.add_argument(
        "--strategy",
        choices=["structure", "fixed"],
        default="structure",
        help="Strategy to spot check (default: structure)",
    )
    parser.add_argument(
        "--seed", type=int, default=11, help="Random seed for sampling (default: 11)"
    )
    parser.add_argument(
        "--tokens", type=int, default=400, help="Token limit threshold (default: 400)"
    )
    args = parser.parse_args()

    settings = get_settings()
    engine = create_async_db_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        repo = ChunkRepository(session)

        if args.spot > 0:
            samples = await repo.sample(args.strategy, args.spot, args.seed)
            for i, chunk in enumerate(samples, 1):
                path_str = " > ".join(chunk["headings"]) if chunk["headings"] else "none"
                print(
                    f"\n--- Spot Check {i}/{len(samples)} [{args.strategy}] ---\n"
                    f"ID: {chunk['id']} | Document: {chunk['document']}\n"
                    f"Page: {chunk['page']} | Section: {path_str}\n"
                    f"Kind: {chunk['kind']} | Tokens: {chunk['tokens']}\n"
                    f"Text:\n{chunk['text']}\n"
                )
            return

        fixed = await repo.stats("fixed", args.tokens)
        struct = await repo.stats("structure", args.tokens)

        print("\n=== Fixed Strategy Stats ===")
        print(
            f"Chunks: {fixed['chunks']} | Median: {fixed['median']} | "
            f"P10-P90: {fixed['p10']}-{fixed['p90']} | "
            f"Over: {fixed['over']} | Tiny: {fixed['tiny']}"
        )
        print("\n=== Structure Strategy Stats ===")
        print(
            f"Chunks: {struct['chunks']} (Parents: {struct['parents']}) | "
            f"Median: {struct['median']} | P10-P90: {struct['p10']}-{struct['p90']} | "
            f"Over: {struct['over']} | Tiny: {struct['tiny']}"
        )

        table_md = format_table(fixed, struct)
        print("\n" + table_md + "\n")
        update_notes(table_md)


if __name__ == "__main__":
    asyncio.run(main())
