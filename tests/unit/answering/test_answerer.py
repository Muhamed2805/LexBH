"""Unit tests for building an answerer. The embedding model is fictional."""

import math

import pytest

from lexbh.answering import MIN_SCORES, Answerer, load_answerer
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS, EmbeddingModel
from tests.unit.embeddings.fakes import FakeEmbedder


def test_the_default_model_has_a_measured_minimum_score() -> None:
    assert DEFAULT_MODEL in MIN_SCORES
    assert set(MIN_SCORES) <= set(MODELS)
    assert all(0 < score < 1 for score in MIN_SCORES.values())


@pytest.mark.parametrize("score", [math.nan, math.inf, -math.inf])
def test_rejects_a_minimum_score_that_is_not_finite(score: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        Answerer(FakeEmbedder(), score)


def test_loads_the_default_model() -> None:
    loaded: list[EmbeddingModel] = []

    def loader(model: EmbeddingModel) -> FakeEmbedder:
        loaded.append(model)
        return FakeEmbedder(model)

    load_answerer(loader)

    assert loaded == [MODELS[DEFAULT_MODEL]]
