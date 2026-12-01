"""Evaluation set loader and ranking metrics (hit@k, MRR)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EvalCase:
    """One question and the document/page references expected to answer it."""

    q: str
    expect: list[dict[str, Any]]

    @property
    def answerable(self) -> bool:
        return len(self.expect) > 0


def load_cases(path: Path) -> list[EvalCase]:
    """Read evaluation cases from JSONL, skipping empty lines or unresolved TODOs."""
    cases: list[EvalCase] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or "TODO" in line:
            continue
        item = json.loads(line)
        cases.append(EvalCase(q=item["q"], expect=item.get("expect", [])))
    return cases


def matches_expect(expect: dict[str, Any], row: dict[str, Any]) -> bool:
    """Check whether a retrieved chunk matches an expected document and optional page."""
    needle = str(expect.get("doc", "")).lower()
    if not needle:
        return False
    haystacks = (
        str(row.get("document") or "").lower(),
        str(row.get("url") or "").lower(),
        str(row.get("path") or "").lower(),
    )
    if not any(needle in h for h in haystacks):
        return False

    page = expect.get("page")
    if page is None:
        return True
    page_no = int(row.get("page_no") or 0)
    page_end = int(row.get("page_end") or page_no)
    return page_no <= int(page) <= page_end


def first_hit(case: EvalCase, results: list[dict[str, Any]]) -> int | None:
    """1-based rank of the first retrieved chunk matching any expected place, or None."""
    if not case.answerable:
        return None
    for rank, row in enumerate(results, start=1):
        if any(matches_expect(exp, row) for exp in case.expect):
            return rank
    return None


def summarise(ranks: list[int | None], k: int = 5) -> dict[str, float]:
    """Compute hit@k and Mean Reciprocal Rank (MRR) over answerable questions."""
    if not ranks:
        return {"hit": 0.0, "mrr": 0.0}
    hits = sum(1 for rank in ranks if rank is not None and rank <= k)
    rr = sum((1.0 / rank) for rank in ranks if rank is not None)
    return {
        "hit": hits / len(ranks),
        "mrr": rr / len(ranks),
    }
