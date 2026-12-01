"""Unit tests for embedding cache integrity auditor and refusal threshold sweep."""

import math

from scripts.retrieval_audit import (
    audit_vector_norms,
    optimal_threshold,
    sweep_refusal_thresholds,
)


def test_audit_vector_norms_passes_valid_unit_vectors():
    v1 = [1.0, 0.0, 0.0]
    v2 = [1.0 / math.sqrt(2), 1.0 / math.sqrt(2), 0.0]
    report = audit_vector_norms([("sha1", 3, v1), ("sha2", 3, v2)])
    assert report["checked"] == 2
    assert report["valid_norms"] == 2
    assert report["valid_pct"] == 100.0
    assert report["dim_mismatches"] == 0
    assert report["non_finite"] == 0


def test_audit_vector_norms_flags_unnormalized_mismatched_and_nan():
    rows = [
        ("ok", 2, [0.6, 0.8]),  # norm = 1.0
        ("bad_norm", 2, [3.0, 4.0]),  # norm = 5.0
        ("bad_dims", 3, [0.6, 0.8]),  # length 2 != 3
        ("bad_nan", 2, [float("nan"), 1.0]),
    ]
    report = audit_vector_norms(rows)
    assert report["checked"] == 4
    assert report["valid_norms"] == 1
    assert report["dim_mismatches"] == 1
    assert report["non_finite"] == 1


def test_audit_vector_norms_handles_empty_input():
    report = audit_vector_norms([])
    assert report["checked"] == 0
    assert report["valid_pct"] == 100.0


def test_sweep_refusal_thresholds_computes_confusion_and_accuracy():
    yes = [0.76, 0.70, 0.52]
    no = [0.38]
    rows = sweep_refusal_thresholds(yes, no, thresholds=[0.35, 0.45, 0.60])

    # At 0.35: unanswerable 0.38 leaks through (1 false answer -> 3/4 = 75%)
    assert rows[0]["false_answers"] == 1
    assert rows[0]["accuracy"] == 0.75

    # At 0.45: 100% clean separation (3 kept, 1 refused -> 100%)
    assert rows[1]["answerable_kept"] == 3
    assert rows[1]["unanswerable_refused"] == 1
    assert rows[1]["accuracy"] == 1.0

    # At 0.60: answerable 0.52 is falsely refused (1 false refusal -> 75%)
    assert rows[2]["false_refusals"] == 1
    assert rows[2]["accuracy"] == 0.75


def test_optimal_threshold_computes_margin_and_midpoint():
    res = optimal_threshold([0.522, 0.771], [0.376])
    assert res["min_answerable"] == 0.522
    assert res["max_unanswerable"] == 0.376
    assert res["separation_margin"] == 0.146
    assert res["recommended_cutoff"] == 0.449


def test_optimal_threshold_detects_negative_margin_on_overlap():
    res = optimal_threshold([0.42, 0.70], [0.46])
    assert res["separation_margin"] < 0
