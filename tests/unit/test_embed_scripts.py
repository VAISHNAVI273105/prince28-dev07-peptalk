"""Unit tests for vector_capacity and compare_embeddings helper functions."""

from peptalk.retrieval.evalset import EvalCase
from scripts.compare_embeddings import report, top
from scripts.vector_capacity import block, megabytes


def test_megabytes_calculation():
    assert megabytes(1000, 768) == 3.072
    assert megabytes(1_000_000, 256) == 1024.0


def test_vector_capacity_block_formats_table_and_cost():
    now = {"chunks": 1000, "tokens": 200_000, "files": 50, "pages": 100}
    out = block(now, "files", 1500, 768, 95.0)
    assert "Measured today: 1,000 chunks from 50 files = 20.0 chunks per file" in out
    assert "| Chunks | 1,000 | 30,000 |" in out
    assert "Vectors at 768 numbers" in out
    assert "For 1,000,000 chunks at 768 numbers: 3.1 GB." in out


def test_top_ranks_by_cosine_and_handles_tie_scores():
    rows = [
        (
            {
                "document": "Doc A",
                "url": "u1",
                "path": "",
                "page_no": 1,
                "page_end": 1,
                "text": "a",
            },
            [1.0, 0.0],
        ),
        (
            {
                "document": "Doc B",
                "url": "u2",
                "path": "",
                "page_no": 1,
                "page_end": 1,
                "text": "b",
            },
            [1.0, 0.0],
        ),
        (
            {
                "document": "Doc C",
                "url": "u3",
                "path": "",
                "page_no": 1,
                "page_end": 1,
                "text": "c",
            },
            [0.0, 1.0],
        ),
    ]
    ranked = top([1.0, 0.0], rows, k=2)
    assert len(ranked) == 2
    assert ranked[0]["score"] == 1.0
    assert ranked[1]["score"] == 1.0


def test_report_renders_comparison_table():
    results = [
        {
            "label": "model-a @ 384",
            "hit": 0.9,
            "mrr": 0.75,
            "chunks": 100,
            "mb": 1.2,
            "ms": 12.0,
            "best_yes": 0.78,
            "best_no": 0.35,
            "ranks": [1],
        }
    ]
    cases = [
        EvalCase(q="What is PEP 634?", expect=[{"doc": "pep-0634"}]),
        EvalCase(q="Unanswerable?", expect=[]),
    ]
    table = report(results, cases, k=5)
    assert "| model-a @ 384 | 90% | 0.75 | 100 | 1.2 | 12 | 0.78 | 0.35 |" in table
    assert "| 1 | What is PEP 634? | 1 |" in table
