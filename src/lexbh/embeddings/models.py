"""Embedding models that LexBH can use, each pinned to an exact revision of its weights.

A stored vector can only be compared with a question vector from the same weights, so a model
is never loaded by a moving name such as ``main``. Prompts are the ones each model was trained
with; a model without prompts embeds the text as it is.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EmbeddingModel:
    """A sentence embedding model on the Hugging Face Hub."""

    name: str
    repository: str
    revision: str
    dimensions: int
    query_prompt: str = ""
    document_prompt: str = ""
    max_tokens: int = 512


# Chunks hold at most 1,800 characters. The longest stored chunk reads as 517 tokens in both
# models, well under their limit.
MODELS: dict[str, EmbeddingModel] = {
    model.name: model
    for model in (
        # MIT licence. The best model on data/eval/retrieval.jsonl; see the README.
        EmbeddingModel(
            name="bge-m3",
            repository="BAAI/bge-m3",
            revision="5617a9f61b028005a4858fdac845db406aefb181",
            dimensions=1024,
            max_tokens=1024,
        ),
        # Apache 2.0 licence. Close behind bge-m3, kept for comparison.
        EmbeddingModel(
            name="arctic-embed-l-v2",
            repository="Snowflake/snowflake-arctic-embed-l-v2.0",
            revision="ac6544c8a46e00af67e330e85a9028c66b8cfd9a",
            dimensions=1024,
            query_prompt="query: ",
            max_tokens=1024,
        ),
    )
}

DEFAULT_MODEL = "bge-m3"
