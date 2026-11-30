"""Cut every parsed document in the corpus and store its chunks."""

import argparse
import asyncio
import time

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from peptalk.config import get_settings
from peptalk.db.chunks import ChunkRepository
from peptalk.db.session import create_async_db_engine
from peptalk.ingest.chunk import chunk_pages


async def main() -> None:
    parser = argparse.ArgumentParser(description="Chunk parsed documents into the database.")
    parser.add_argument(
        "--strategy",
        choices=["structure", "fixed"],
        default="structure",
        help="Chunking strategy (default: structure)",
    )
    parser.add_argument(
        "--tokens",
        type=int,
        default=400,
        help="Target maximum chunk size in tokens (default: 400)",
    )
    parser.add_argument(
        "--overlap",
        type=int,
        default=60,
        help="Token overlap between neighboring chunks (fixed only, default: 60)",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Re-chunk documents that already have chunks of this strategy",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Optional limit on number of documents to chunk",
    )
    args = parser.parse_args()

    settings = get_settings()
    engine = create_async_db_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        repo = ChunkRepository(session)
        todo = await repo.todo(args.strategy, rebuild=args.rebuild)
        if args.limit > 0:
            todo = todo[: args.limit]

        if not todo:
            print("Nothing to do.")
            return

        start_time = time.monotonic()
        total_chunks = 0
        for doc in todo:
            pages = await repo.pages(doc.id)
            if not pages:
                continue
            pieces = chunk_pages(
                pages,
                strategy=args.strategy,
                max_tokens=args.tokens,
                overlap=args.overlap,
            )
            count = await repo.replace(doc, args.strategy, pieces)
            total_chunks += count

        duration = time.monotonic() - start_time
        print(
            f"{args.strategy}: {len(todo)} document(s) -> "
            f"{total_chunks} chunk(s) in {duration:.1f} s"
        )


if __name__ == "__main__":
    asyncio.run(main())
