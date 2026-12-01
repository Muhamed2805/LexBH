"""Retrieval metrics at article level.

Search returns chunks, but a citation names an article, so each ranking is reduced to distinct
articles in the order in which their best chunk appears.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from lexbh.evaluation.dataset import EvalCase


def distinct_articles(article_ids: Iterable[str]) -> list[str]:
    """Keep the first occurrence of each article, in order."""
    return list(dict.fromkeys(article_ids))


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The articles that retrieval returned for one case, best first."""

    case: EvalCase
    ranking: tuple[str, ...]

    @property
    def first_relevant_rank(self) -> int | None:
        """1-based rank of the best ranked relevant article, or None if none was found."""
        relevant = set(self.case.relevant)
        for rank, article_id in enumerate(self.ranking, start=1):
            if article_id in relevant:
                return rank
        return None

    def hit_at(self, k: int) -> bool:
        rank = self.first_relevant_rank
        return rank is not None and rank <= k

    def recall_at(self, k: int) -> float:
        found = set(self.ranking[:k]) & set(self.case.relevant)
        return len(found) / len(self.case.relevant)

    @property
    def reciprocal_rank(self) -> float:
        rank = self.first_relevant_rank
        return 0.0 if rank is None else 1.0 / rank


@dataclass(frozen=True, slots=True)
class Summary:
    """Mean metrics over a group of cases."""

    label: str
    cases: int
    hit_at: dict[int, float]
    recall_at: dict[int, float]
    mrr: float


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def summarize(label: str, results: Sequence[CaseResult], ks: Sequence[int]) -> Summary:
    """Average the metrics of ``results``, which must not be empty."""
    if not results:
        raise ValueError("cannot summarize an empty group of results")
    return Summary(
        label=label,
        cases=len(results),
        hit_at={k: _mean([float(result.hit_at(k)) for result in results]) for k in ks},
        recall_at={k: _mean([result.recall_at(k) for result in results]) for k in ks},
        mrr=_mean([result.reciprocal_rank for result in results]),
    )


def summarize_by_tag(results: Sequence[CaseResult], ks: Sequence[int]) -> list[Summary]:
    """One summary for all cases, then one per tag in alphabetical order."""
    tags = sorted({tag for result in results for tag in result.case.tags})
    return [summarize("all", results, ks)] + [
        summarize(tag, [result for result in results if tag in result.case.tags], ks)
        for tag in tags
    ]
