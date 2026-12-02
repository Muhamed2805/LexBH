"""Unit tests for reciprocal rank fusion."""

import pytest

from lexbh.retrieval.semantic import RRF_K, reciprocal_rank_fusion


def test_scores_add_up_over_rankings() -> None:
    fused = dict(reciprocal_rank_fusion([["a", "b"], ["b", "c"]]))

    assert fused == {
        "a": pytest.approx(1 / (RRF_K + 1)),
        "b": pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1)),
        "c": pytest.approx(1 / (RRF_K + 2)),
    }


def test_best_fused_score_comes_first() -> None:
    assert [item for item, _ in reciprocal_rank_fusion([["a", "b"], ["b", "c"]])] == [
        "b",
        "a",
        "c",
    ]


def test_equal_scores_keep_first_appearance() -> None:
    assert [item for item, _ in reciprocal_rank_fusion([["a", "b"], ["c", "d"]])] == [
        "a",
        "c",
        "b",
        "d",
    ]


def test_k_sets_the_damping() -> None:
    assert reciprocal_rank_fusion([["a"]], k=0) == [("a", 1.0)]


def test_no_rankings_give_nothing() -> None:
    assert reciprocal_rank_fusion([]) == []
    assert reciprocal_rank_fusion([[], []]) == []
