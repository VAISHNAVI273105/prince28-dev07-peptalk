"""Unit tests for evaluation set loader, expectation matching, and ranking metrics."""

import json
from pathlib import Path

from peptalk.retrieval.evalset import EvalCase, first_hit, load_cases, matches_expect, summarise


def test_load_cases_skips_todos_and_blanks(tmp_path: Path):
    eval_file = tmp_path / "set.jsonl"
    eval_file.write_text(
        "\n".join(
            [
                "",
                json.dumps({"q": "What is PEP 634?", "expect": [{"doc": "pep-0634", "page": 1}]}),
                json.dumps({"q": "TODO: finish later", "expect": [{"doc": "TODO"}]}),
                json.dumps({"q": "Why does server fail?", "expect": []}),
            ]
        ),
        encoding="utf-8",
    )
    cases = load_cases(eval_file)
    assert len(cases) == 2
    assert cases[0].answerable is True
    assert cases[1].answerable is False


def test_matches_expect_checks_title_url_path_and_page_span():
    row = {
        "document": "PEP 8 – Style Guide for Python Code",
        "url": "https://peps.python.org/pep-0008/",
        "path": "data/raw/pep/pep-0008.html",
        "page_no": 2,
        "page_end": 4,
    }
    assert matches_expect({"doc": "PEP-0008", "page": 3}, row) is True
    assert matches_expect({"doc": "style guide", "page": 2}, row) is True
    assert matches_expect({"doc": "pep-0008", "page": 5}, row) is False
    assert matches_expect({"doc": "pep-0008"}, row) is True
    assert matches_expect({"doc": "pep-0634", "page": 3}, row) is False


def test_first_hit_and_summarise():
    case = EvalCase(q="test", expect=[{"doc": "pep-0634", "page": 1}])
    results = [
        {"document": "Other", "url": "", "path": "", "page_no": 1, "page_end": 1},
        {
            "document": "PEP 634",
            "url": "https://peps.python.org/pep-0634/",
            "path": "",
            "page_no": 1,
            "page_end": 2,
        },
    ]
    assert first_hit(case, results) == 2
    assert first_hit(EvalCase(q="unanswerable", expect=[]), results) is None

    summary = summarise([1, 2, None, 6], k=5)
    assert summary["hit"] == 0.5  # 1 and 2 are <= 5 (2 of 4)
    assert summary["mrr"] == (1.0 + 0.5 + 0.0 + (1.0 / 6.0)) / 4
