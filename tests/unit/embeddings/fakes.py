"""A fictional embedding model for tests. It needs no weights and is not a real model.

Each word adds weight to one of a few dimensions chosen by a hash of its first four folded
letters, so texts that share words get similar vectors.
"""

import hashlib
import math
import re
import unicodedata
from collections.abc import Sequence

from lexbh.embeddings.models import EmbeddingModel

FAKE_MODEL = EmbeddingModel(
    name="fiktivni-model",
    repository="lexbh/fictional-hash-embedder",
    revision="0" * 40,
    dimensions=32,
    query_prompt="pitanje: ",
    document_prompt="dokument: ",
)

_WORD_RE = re.compile(r"[a-z0-9]+")
_PROMPT_WORDS = frozenset({"pitanje", "dokument"})


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.lower().replace("đ", "dj"))
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def fake_vector(value: str, dimensions: int = FAKE_MODEL.dimensions) -> list[float]:
    vector = [0.0] * dimensions
    for word in _WORD_RE.findall(_fold(value)):
        if word in _PROMPT_WORDS or len(word) < 3:
            continue
        digest = hashlib.sha256(word[:4].encode()).digest()
        vector[digest[0] % dimensions] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        vector[0] = 1.0
        return vector
    return [value / norm for value in vector]


class FakeEmbedder:
    """Embeds with :func:`fake_vector` and records every text it was given."""

    def __init__(self, model: EmbeddingModel = FAKE_MODEL) -> None:
        self._model = model
        self.documents: list[str] = []
        self.queries: list[str] = []

    @property
    def model(self) -> EmbeddingModel:
        return self._model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.documents.extend(texts)
        return [fake_vector(self._model.document_prompt + text) for text in texts]

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        self.queries.extend(texts)
        return [fake_vector(self._model.query_prompt + text) for text in texts]
