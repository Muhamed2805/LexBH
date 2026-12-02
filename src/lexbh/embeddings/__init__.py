"""Embedding models and the chunk vectors they produce."""

from lexbh.embeddings.embedder import (
    Embedder,
    EmbeddingError,
    LocalEmbedder,
    document_text,
)
from lexbh.embeddings.models import DEFAULT_MODEL, MODELS, EmbeddingModel
from lexbh.embeddings.store import (
    EmbeddingModelMismatchError,
    EmbeddingsNotReadyError,
    IndexOutcome,
    delete_model,
    index_chunks,
    pending_chunks,
    require_current_vectors,
)

__all__ = [
    "DEFAULT_MODEL",
    "MODELS",
    "Embedder",
    "EmbeddingError",
    "EmbeddingModel",
    "EmbeddingModelMismatchError",
    "EmbeddingsNotReadyError",
    "IndexOutcome",
    "LocalEmbedder",
    "delete_model",
    "document_text",
    "index_chunks",
    "pending_chunks",
    "require_current_vectors",
]
