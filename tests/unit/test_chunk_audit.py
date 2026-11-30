"""Unit tests for chunk syntax, table integrity, and quality auditor."""

from scripts.audit_chunks import audit_chunk_syntax, audit_chunks_sample


def test_audit_chunk_syntax_clean_text():
    text = "Python 3.10 introduced structural pattern matching. It is specified in PEP 634."
    res = audit_chunk_syntax(text)
    assert res["code_fences_balanced"] is True
    assert res["has_table_rows"] is False
    assert res["ends_cleanly"] is True


def test_audit_chunk_syntax_unbalanced_code_fence():
    text = "Here is an incomplete example:\n```python\ndef test():\n    return 42\n"
    res = audit_chunk_syntax(text)
    assert res["code_fences_balanced"] is False


def test_audit_chunk_syntax_balanced_code_fence():
    text = "Complete example:\n```python\ndef test():\n    return 42\n```\n"
    res = audit_chunk_syntax(text)
    assert res["code_fences_balanced"] is True
    assert res["ends_cleanly"] is True


def test_audit_chunk_syntax_table_with_and_without_header():
    table_with_header = "| Command | Description |\n|---|---|\n| build | Run build |"
    res_with = audit_chunk_syntax(table_with_header)
    assert res_with["has_table_rows"] is True
    assert res_with["has_table_header"] is True

    table_without_header = "| test | Run test suite |\n| deploy | Deploy to prod |"
    res_without = audit_chunk_syntax(table_without_header)
    assert res_without["has_table_rows"] is True
    assert res_without["has_table_header"] is False


def test_audit_chunks_sample_aggregation():
    chunks = [
        {"text": "Clean sentence ending in period."},
        {"text": "```python\nfoo()\n```"},
        {"text": "Starts cleanly but truncates mid sentence without punctuation"},
        {"text": "| Col A | Col B |\n|---|---|\n| Val 1 | Val 2 |"},
    ]
    report = audit_chunks_sample(chunks)
    assert report["total"] == 4
    assert report["fence_integrity_pct"] == 100.0
    assert report["clean_ending_pct"] == 75.0  # 3 of 4 end cleanly
    assert report["tables_found"] == 1
    assert report["table_header_retention_pct"] == 100.0
