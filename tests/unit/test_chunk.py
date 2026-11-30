"""Unit tests for chunking strategies: fixed and structure."""

import pytest

from peptalk.ingest.chunk import (
    Block,
    Piece,
    chunk_fixed,
    chunk_pages,
    chunk_structure,
    merge_tiny,
    split_blocks,
    split_long,
    split_rows,
    to_blocks,
    tokens,
)


def test_tokens_calculation():
    assert tokens("") == 1
    assert tokens("abcd") == 1
    assert tokens("abcdefgh") == 2
    assert tokens("a" * 40) == 10


def test_piece_sha256():
    p = Piece(0, "text", "hello world", 1, 1, ["Intro"])
    assert len(p.sha256) == 64
    assert p.tokens == tokens("hello world")


def test_chunk_fixed_overlap_validation():
    pages = [(1, "some text", ["Intro"])]
    with pytest.raises(ValueError, match="overlap must be smaller"):
        chunk_fixed(pages, max_tokens=100, overlap=100)


def test_chunk_fixed_word_boundary():
    # Long text of words
    text = "word " * 500  # 2500 chars = ~625 tokens
    pages = [(1, text, ["Overview"])]
    pieces = chunk_fixed(pages, max_tokens=100, overlap=20)
    assert len(pieces) > 1
    for piece in pieces:
        # Should not start or end with a broken partial word
        assert not piece.text.startswith("ord ")
        assert piece.page_no == 1
        assert piece.page_end == 1
        assert piece.headings == ["Overview"]


def test_chunk_fixed_multi_page_and_headings():
    pages = [
        (1, "# Title\n\nPage one content " * 30, ["Title"]),
        (2, "## Section 2\n\nPage two content " * 40, ["Title", "Section 2"]),
    ]
    pieces = chunk_fixed(pages, max_tokens=100, overlap=20)
    assert len(pieces) >= 2
    assert pieces[0].page_no == 1
    assert any(p.page_end == 2 for p in pieces)


def test_split_blocks_labels_kinds():
    doc = (
        "# Heading 1\n\n"
        "This is normal paragraph text.\n\n"
        "- item 1\n"
        "- item 2\n"
        "  continuation line\n\n"
        "| Col1 | Col2 |\n"
        "|---|---|\n"
        "| Val1 | Val2 |\n\n"
        "```python\n"
        "print('hello')\n"
        "```"
    )
    blocks, in_code = split_blocks(doc)
    assert in_code is False
    kinds = [k for k, _ in blocks]
    assert kinds == ["heading", "text", "list", "table", "code"]


def test_split_blocks_preserves_code_with_comments():
    # A # comment inside code fence must NOT be treated as a markdown heading
    code_text = "```python\n# This is a comment, not a heading\nx = 1\n```"
    blocks, in_code = split_blocks(code_text)
    assert in_code is False
    assert len(blocks) == 1
    assert blocks[0][0] == "code"
    assert "# This is a comment" in blocks[0][1]


def test_split_blocks_across_page_boundary():
    # Code fence starts on page 1 and continues
    p1 = "```python\nline1 = 1"
    blocks1, in_code1 = split_blocks(p1, in_code=False)
    assert in_code1 is True

    p2 = "line2 = 2\n```\n\nNext paragraph."
    blocks2, in_code2 = split_blocks(p2, in_code=in_code1)
    assert in_code2 is False
    assert blocks2[0][0] == "code"
    assert blocks2[1][0] == "text"


def test_to_blocks_attaches_heading_and_section_path():
    pages = [
        (1, "# Main Section\n\nParagraph in main.", []),
        (2, "## Sub Section\n\nParagraph in sub.", ["Main Section"]),
    ]
    blocks = to_blocks(pages)
    assert len(blocks) == 2
    assert blocks[0].headings == ["Main Section"]
    assert "# Main Section" in blocks[0].text
    assert blocks[1].headings == ["Main Section", "Sub Section"]


def test_split_long_breaks_on_sentences():
    sentence = "This is a sentence. " * 30  # ~600 chars = 150 tokens
    parts = split_long(sentence, max_tokens=50)
    assert len(parts) > 1
    for part in parts:
        assert tokens(part) <= 50 or "." in part


def test_split_rows_splits_long_table_repeating_header():
    header = "| Name | Value |\n|---|---|"
    rows = [f"| item_{i} | {i} |" for i in range(100)]
    table_text = "\n".join([header, *rows])
    block = Block("table", table_text, 1, ["Data"])
    parts = split_rows(block, max_tokens=50)
    assert len(parts) > 1
    for part in parts:
        assert part.startswith(header)


def test_chunk_structure_keeps_small_code_or_table_with_intro():
    pages = [
        (
            1,
            "Here is the example table:\n\n| Col1 | Col2 |\n|---|---|\n| A | B |\n\nDone.",
            ["Intro"],
        )
    ]
    pieces = chunk_structure(pages, max_tokens=200)
    # The small table should stay with the introductory paragraph
    assert len(pieces) == 1
    assert "Here is the example table" in pieces[0].text
    assert "| Col1 | Col2 |" in pieces[0].text


def test_merge_tiny_combines_short_scraps():
    units = [
        ("text", "Very short scrap.", 1, 1),
        ("text", "Second sentence that provides full context.", 1, 1),
    ]
    merged = merge_tiny(units, max_tokens=100)
    assert len(merged) == 1
    assert "Very short scrap." in merged[0][1]
    assert "Second sentence" in merged[0][1]


def test_chunk_structure_generates_parent_for_multiple_children():
    # Create several blocks under one heading exceeding max_tokens
    blocks = [(f"Paragraph number {i} with some descriptive words. ") * 10 for i in range(5)]
    text = "\n\n".join(blocks)
    pages = [(1, f"## Section 1\n\n{text}", ["PEP"])]
    pieces = chunk_structure(pages, max_tokens=60)
    # With multiple units in a family, a parent piece should be created
    parent_pieces = [p for p in pieces if p.kind == "parent"]
    assert len(parent_pieces) >= 1
    child_pieces = [p for p in pieces if p.kind != "parent"]
    assert len(child_pieces) > 1
    # Children should point to their parent's ordinal
    for child in child_pieces:
        assert child.parent is not None
        assert pieces[child.parent].kind == "parent"


def test_chunk_pages_strategy_dispatch():
    pages = [(1, "Simple text page for testing strategy dispatcher.", ["Test"])]
    fixed = chunk_pages(pages, strategy="fixed", max_tokens=100)
    assert len(fixed) >= 1

    structure = chunk_pages(pages, strategy="structure", max_tokens=100)
    assert len(structure) >= 1

    with pytest.raises(ValueError, match="unknown strategy 'invalid'"):
        chunk_pages(pages, strategy="invalid")


def test_chunk_structure_table_over_limit_kept_whole():
    # A single table block between max_tokens and 3 * max_tokens is kept whole
    rows = [f"| Key_{i} | Value_{i} |" for i in range(25)]
    table_text = "\n".join(["| Key | Value |", "|---|---|", *rows])
    pages = [(1, f"## Big Table\n\n{table_text}", ["Spec"])]
    # max_tokens=50, table is ~120 tokens (< 150)
    pieces = chunk_structure(pages, max_tokens=50)
    table_pieces = [p for p in pieces if p.kind == "table"]
    assert len(table_pieces) == 1
    assert table_pieces[0].tokens > 50  # Kept whole on purpose
