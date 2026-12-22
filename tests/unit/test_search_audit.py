"""Unit tests for HNSW iterative_scan, halfvec savings, and semantic probe audit helpers."""

from __future__ import annotations

from scripts.search_audit import (
    classify_semantic_probes,
    filter_selectivity_pct,
    halfvec_savings,
    summarize_iterative_scan,
)


def test_halfvec_savings_calculates_exact_reduction():
    res = halfvec_savings(19742, 384)
    assert res["float32_mb"] == 30.32
    assert res["halfvec_mb"] == 15.16
    assert res["saved_mb"] == 15.16
    assert res["reduction_pct"] == 50.0


def test_halfvec_savings_handles_zero_inputs():
    assert halfvec_savings(0, 384)["float32_mb"] == 0.0
    assert halfvec_savings(100, 0)["saved_mb"] == 0.0


def test_filter_selectivity_pct_handles_normal_and_zero_total():
    assert filter_selectivity_pct(906, 19742) == 4.59
    assert filter_selectivity_pct(10, 0) == 0.0


def test_summarize_iterative_scan_detects_starved_filters():
    rows = [
        {
            "filter": "doc_kind=guideline",
            "count_off": 0,
            "count_on": 5,
            "ms_off": 40.0,
            "ms_on": 65.0,
        },
        {"filter": "status=Final", "count_off": 2, "count_on": 5, "ms_off": 42.0, "ms_on": 55.0},
        {
            "filter": "doc_kind=reference",
            "count_off": 5,
            "count_on": 5,
            "ms_off": 44.0,
            "ms_on": 48.0,
        },
    ]
    summary = summarize_iterative_scan(rows, k=5)
    assert summary["cases"] == 3
    assert summary["starved_off"] == 2
    assert summary["starved_on"] == 0
    assert summary["avg_count_off"] == 2.33
    assert summary["avg_count_on"] == 5.0
    assert summary["median_ms_off"] == 42.0
    assert summary["median_ms_on"] == 55.0


def test_summarize_iterative_scan_empty_input():
    summary = summarize_iterative_scan([], k=5)
    assert summary["cases"] == 0
    assert summary["starved_off"] == 0


def test_classify_semantic_probes_identifies_weak_and_matched():
    probes = [
        {"label": "p1", "matched": True, "top_score": 0.62},
        {"label": "p2", "matched": True, "top_score": 0.41},
        {"label": "p3", "matched": False, "top_score": 0.55},
    ]
    summary = classify_semantic_probes(probes, cutoff=0.45)
    assert summary["total"] == 3
    assert summary["matched"] == 2
    assert summary["above_cutoff"] == 2
    assert summary["hit_rate_pct"] == 66.7
    assert summary["weak"] == ["p2", "p3"]


def test_classify_semantic_probes_empty_input():
    summary = classify_semantic_probes([])
    assert summary["total"] == 0
    assert summary["weak"] == []
