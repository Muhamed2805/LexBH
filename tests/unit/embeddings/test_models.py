"""Unit tests for the registry of embedding models."""

import re

import pytest

from lexbh.embeddings.models import DEFAULT_MODEL, MODELS, EmbeddingModel


def test_default_model_is_registered() -> None:
    assert MODELS[DEFAULT_MODEL].name == DEFAULT_MODEL == "bge-m3"


@pytest.mark.parametrize("model", MODELS.values(), ids=list(MODELS))
def test_models_are_pinned_to_a_commit(model: EmbeddingModel) -> None:
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", model.name)
    assert re.fullmatch(r"[0-9a-f]{40}", model.revision)
    assert model.dimensions > 0
    assert model.max_tokens > 0
