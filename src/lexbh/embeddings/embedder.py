"""Turn text into embedding vectors.

Search compares a question vector with chunk vectors, so both must come from the same model
with the same weights, and each side must get the prompt that the model was trained with.
"""

import hashlib
import math
import os
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from lexbh.embeddings.models import EmbeddingModel


class EmbeddingError(RuntimeError):
    """Raised when a model cannot be loaded or returns unusable vectors."""


class Embedder(Protocol):
    """Embeds documents and questions with one model. Calls block, so run them in a thread."""

    @property
    def model(self) -> EmbeddingModel: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]: ...


def document_text(context: str, text: str) -> str:
    """The text embedded for a chunk: its context line, a line break, and its text."""
    return f"{context}\n{text}"


def text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def checked_vectors(
    model: EmbeddingModel, rows: Sequence[Sequence[float]], count: int
) -> list[list[float]]:
    """Return the rows as plain floats, after checking their number, size, and values."""
    if len(rows) != count:
        raise EmbeddingError(f"{model.name} returned {len(rows)} vectors for {count} texts")
    vectors = [[float(value) for value in row] for row in rows]
    for vector in vectors:
        if len(vector) != model.dimensions:
            raise EmbeddingError(
                f"{model.name} returned {len(vector)} dimensions, expected {model.dimensions}"
            )
        if not all(math.isfinite(value) for value in vector):
            raise EmbeddingError(f"{model.name} returned a vector with a non-finite value")
    return vectors


class _Encoder(Protocol):
    def encode(
        self,
        inputs: list[str],
        /,
        *,
        batch_size: int,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> Any: ...


def _load_sentence_transformer(model: EmbeddingModel, device: str) -> _Encoder:
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise EmbeddingError(
            'local embedding models need the embeddings extra: pip install -e ".[embeddings]"'
        ) from None
    # Without this, transformers downloads a second copy of weights that are not stored as
    # safetensors, from an unpinned revision, and never uses it.
    os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "1"
    # Remote code stays disabled: a model repository must never run code on this machine.
    # Some repositories store bfloat16 weights, which run many times slower on most CPUs.
    loaded = SentenceTransformer(
        model.repository,
        revision=model.revision,
        device=device,
        trust_remote_code=False,
        model_kwargs={"dtype": "float32"},
    )
    limit = loaded.max_seq_length
    if limit is not None and model.max_tokens > limit:
        raise EmbeddingError(
            f"{model.name} reads at most {limit} tokens, but its entry asks for {model.max_tokens}"
        )
    loaded.max_seq_length = model.max_tokens
    encoder: _Encoder = loaded
    return encoder


class LocalEmbedder:
    """Runs a sentence-transformers model on this machine. Vectors are L2-normalized."""

    def __init__(
        self,
        model: EmbeddingModel,
        *,
        device: str = "cpu",
        batch_size: int = 8,
        load: Callable[[EmbeddingModel, str], _Encoder] = _load_sentence_transformer,
    ) -> None:
        self._model = model
        self._batch_size = batch_size
        self._encoder = load(model, device)

    @property
    def model(self) -> EmbeddingModel:
        return self._model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode(texts, self._model.document_prompt)

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return self._encode(texts, self._model.query_prompt)

    def _encode(self, texts: Sequence[str], prompt: str) -> list[list[float]]:
        if not texts:
            return []
        rows = self._encoder.encode(
            [prompt + text for text in texts],
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return checked_vectors(self._model, rows.tolist(), len(texts))
