"""Unit tests for article-level retrieval metrics."""

import pytest

from lexbh.evaluation import CaseResult, EvalCase, summarize, summarize_by_tag
from lexbh.evaluation.metrics import distinct_articles
from lexbh.evaluation.run import build_retriever, lexical_articles


def result(relevant: list[str], ranking: list[str], tags: tuple[str, ...] = ()) -> CaseResult:
    case = EvalCase(
        id="slucaj",
        question="Fiktivno pitanje?",
        relevant=tuple(f"z:cl-{number}" for number in relevant),
        tags=tags,
    )
    return CaseResult(case=case, ranking=tuple(f"z:cl-{number}" for number in ranking))


def test_distinct_articles_keep_the_first_occurrence() -> None:
    assert distinct_articles(["a", "b", "a", "c", "b"]) == ["a", "b", "c"]


def test_first_relevant_rank_is_one_based() -> None:
    assert result(["3"], ["1", "2", "3"]).first_relevant_rank == 3
    assert result(["3", "1"], ["1", "2", "3"]).first_relevant_rank == 1
    assert result(["9"], ["1", "2"]).first_relevant_rank is None
    assert result(["9"], []).first_relevant_rank is None


@pytest.mark.parametrize(("k", "hit"), [(1, False), (2, True), (5, True)])
def test_hit_at_k_includes_rank_k(k: int, hit: bool) -> None:
    assert result(["2"], ["1", "2", "3"]).hit_at(k) is hit


def test_recall_counts_every_relevant_article_in_the_top_k() -> None:
    case = result(["2", "4", "9"], ["1", "2", "3", "4"])

    assert case.recall_at(1) == 0
    assert case.recall_at(2) == pytest.approx(1 / 3)
    assert case.recall_at(4) == pytest.approx(2 / 3)
    assert case.recall_at(10) == pytest.approx(2 / 3)


def test_reciprocal_rank() -> None:
    assert result(["4"], ["1", "2", "3", "4"]).reciprocal_rank == 0.25
    assert result(["9"], ["1"]).reciprocal_rank == 0


def test_summary_averages_over_cases() -> None:
    results = [result(["1"], ["1", "2"]), result(["2"], ["1", "2"]), result(["9"], ["1"])]

    summary = summarize("sve", results, [1, 2])

    assert summary.label == "sve"
    assert summary.cases == 3
    assert summary.hit_at == {1: pytest.approx(1 / 3), 2: pytest.approx(2 / 3)}
    assert summary.recall_at == {1: pytest.approx(1 / 3), 2: pytest.approx(2 / 3)}
    assert summary.mrr == pytest.approx((1 + 0.5 + 0) / 3)


def test_summary_of_nothing_is_an_error() -> None:
    with pytest.raises(ValueError, match="empty"):
        summarize("sve", [], [1])


def test_summaries_by_tag_follow_the_overall_summary() -> None:
    results = [
        result(["1"], ["1"], ("zup", "keyword")),
        result(["1"], ["2"], ("rad", "keyword")),
        result(["1"], ["1"], ("rad",)),
    ]

    summaries = summarize_by_tag(results, [1])

    assert [(summary.label, summary.cases, summary.hit_at[1]) for summary in summaries] == [
        ("all", 3, pytest.approx(2 / 3)),
        ("keyword", 2, 0.5),
        ("rad", 2, 0.5),
        ("zup", 1, 1.0),
    ]


def test_retrievers_that_embed_need_an_embedder() -> None:
    with pytest.raises(ValueError, match=r"^semantic retrieval needs an embedder$"):
        build_retriever("semantic")
    with pytest.raises(ValueError, match=r"^unknown retriever 'guess'$"):
        build_retriever("guess")
    assert build_retriever("lexical") is lexical_articles
