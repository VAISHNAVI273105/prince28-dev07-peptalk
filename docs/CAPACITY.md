# Capacity plan: PEPTalk

Full corpus target: All PEPs + What's New 3.8-latest (1,500+ documents)

<!-- generated:start -->
## Measured on my start corpus (2026-11-23 14:46 UTC)

| What | Value |
|---|---|
| Files | 777 |
| Size on disk | 17.0 MB |
| Pages (PDF pages + 1 per 3,000 characters of text/HTML) | 5,138 |
| Characters of text | 15,414,425 |
| Estimated tokens (characters / 4) | 3,853,606 |
| Tokens per page | 750 |
| PDFs with almost no text (scanned? OCR is Day 7) | 0 |
| Files not measured (zip, xlsx, unreadable) | 0 |

## Estimate for the full corpus (target: 1,500 files)

| What | How | Value |
|---|---|---|
| Scale factor | target / measured | x 1.9 |
| Tokens | measured tokens x scale | 7.44 M |
| Raw files | measured MB x scale | 33 MB |
| Chunks | tokens / 400 x 1.15 overlap | 21,388 |
| Embedding cost, one time | tokens x 1.15 x $0.15 per 1M | $1.28 = Rs 122 |
| Vector storage | chunks x 768 numbers x 4 bytes | 66 MB |
| Text in Postgres | characters x scale x 1.2 | 36 MB |

Assumptions: 4 characters per token, 400-token chunks, 768-dimension embeddings at $0.15 per 1M tokens, Rs 95 per US dollar.
<!-- generated:end -->

## What I conclude

1. Is embedding cost a problem for this product? (1 line, with the number)
No, the one-time embedding cost for the full corpus (~7.44M tokens) is only $1.28 (Rs 122), which is completely negligible.

2. Do the vectors and text fit in my free Postgres? (1 line: compare with the storage limit on my database dashboard)
Yes, combined vector storage (66 MB) and text (36 MB) equals ~102 MB, well below the 500 MB storage limit on Neon free tier.

3. Which number above am I least sure about, and how will I measure it better? (1 line)
The 4 characters per token estimate; I will measure it accurately using the embedding model's actual tokenizer (tiktoken / BPE) in Day 07.

4. What changes if the corpus grows 10 times? (2 lines)
Embedding cost remains affordable (~Rs 1,220), but storage grows to ~1.02 GB, exceeding the free 500 MB Postgres quota.
We will need HNSW/IVFFlat index memory tuning or a tiered storage plan with cold document caching.

## Vectors (Day 12)

<!-- vectors:start -->
Measured today: 19,742 chunks from 777 files = 25.4 chunks per file, 3,618,134 tokens.

| | Today | Full target (1,500 files) |
|---|---|---|
| Chunks | 19,742 | 38,112 |
| Vectors at 768 numbers | 60.6 MB | 117.1 MB |
| The same at 3072 numbers | 242.6 MB | 468.3 MB |
| The same at 256 numbers | 20.2 MB | 39.0 MB |
| Embedding everything once, list price | Rs 51.56 | Rs 99.53 |

Rule: memory = chunks x numbers per vector x 4 bytes. Allow the same again for the index.
For 1,000,000 chunks at 768 numbers: 3.1 GB.
<!-- vectors:end -->

### Day 6 Estimate vs Day 12 Measured (Comparison)
- **Chunk count:** Day 6 estimated `21,388` chunks at 1,500 files (assuming uniform 400-token chunks with 15% overlap). Day 12 measured **25.4 structure chunks/file** (median 153 tokens), scaling to **38,112 chunks** at 1,500 files (~1.78× higher count due to section/code-block preservation).
- **Vector memory & index:** At 768 dims, raw vectors scale from the Day 6 estimate of `66 MB` to **117.1 MB** (~234 MB including HNSW index), still comfortably fitting within Neon Free's 500 MB quota; at 384 or 256 dims, raw vectors drop to **58.5 MB** or **39.0 MB** respectively.
- **One-time embed cost:** Measured list cost at 1,500 files is **Rs 99.53** (lower than the Day 6 estimate of Rs 122 because structure chunks deduplicate headers/boilerplate via SHA-256 `embedding_cache`).
