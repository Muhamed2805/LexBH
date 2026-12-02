"""Unit tests for embedders, without model weights."""

import dataclasses
import math
import os
import sys
import types
from typing import Any, ClassVar

import pytest

from lexbh.cli_support import EmbedderLoadError, load_embedder
from lexbh.embeddings import EmbeddingError, LocalEmbedder, document_text
from lexbh.embeddings.embedder import _load_sentence_transformer, checked_vectors, text_sha256
from lexbh.embeddings.models import EmbeddingModel
from lexbh.embeddings.store import vector_literal
from tests.unit.embeddings.fakes import FAKE_MODEL, FakeEmbedder

SMALL = EmbeddingModel(
    name="mali-model",
    repository="lexbh/fictional",
    revision="1" * 40,
    dimensions=2,
    query_prompt="q: ",
    document_prompt="d: ",
    max_tokens=64,
)


class Rows(list[list[float]]):
    """Stands in for the numpy array that sentence-transformers returns."""

    def tolist(self) -> list[list[float]]:
        return list(self)


class RecordingEncoder:
    def __init__(self, rows: list[list[float]] | None = None) -> None:
        self.rows = rows
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def encode(self, inputs: list[str], /, **options: Any) -> Any:
        self.calls.append((inputs, options))
        rows = self.rows if self.rows is not None else [[0.6, 0.8] for _ in inputs]
        return Rows(rows)


def local(encoder: RecordingEncoder, **options: Any) -> LocalEmbedder:
    loads: list[tuple[EmbeddingModel, str]] = []

    def load(model: EmbeddingModel, device: str) -> RecordingEncoder:
        loads.append((model, device))
        return encoder

    embedder = LocalEmbedder(SMALL, load=load, **options)
    assert loads == [(SMALL, options.get("device", "cpu"))]
    return embedder


def test_each_side_gets_its_prompt() -> None:
    encoder = RecordingEncoder()
    embedder = local(encoder, batch_size=3)

    assert embedder.embed_documents(["Prvi.", "Drugi."]) == [
        pytest.approx([0.6, 0.8]),
        pytest.approx([0.6, 0.8]),
    ]
    embedder.embed_queries(["Ko?"])

    assert [sentences for sentences, _ in encoder.calls] == [["d: Prvi.", "d: Drugi."], ["q: Ko?"]]
    assert encoder.calls[0][1] == {
        "batch_size": 3,
        "normalize_embeddings": True,
        "convert_to_numpy": True,
        "show_progress_bar": False,
    }
    assert embedder.model is SMALL


def test_vectors_are_plain_floats() -> None:
    (vector,) = local(RecordingEncoder()).embed_queries(["Ko?"])

    assert all(type(value) is float for value in vector)


def test_no_texts_need_no_model_call() -> None:
    encoder = RecordingEncoder()

    assert local(encoder).embed_documents([]) == []
    assert encoder.calls == []


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([[0.6, 0.8], [0.6, 0.8]], "mali-model returned 2 vectors for 1 texts"),
        ([[1.0, 0.0, 0.0]], "mali-model returned 3 dimensions, expected 2"),
        ([[math.nan, 1.0]], "mali-model returned a vector with a non-finite value"),
        ([[math.inf, 1.0]], "mali-model returned a vector with a non-finite value"),
    ],
)
def test_unusable_vectors_are_rejected(rows: list[list[float]], message: str) -> None:
    with pytest.raises(EmbeddingError, match=f"^{message}$"):
        local(RecordingEncoder(rows)).embed_queries(["Ko?"])


def test_checked_vectors_accepts_matching_rows() -> None:
    assert checked_vectors(SMALL, [[1, 0]], 1) == [[1.0, 0.0]]


def test_missing_library_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(EmbeddingError, match=r'pip install -e "\.\[embeddings\]"'):
        LocalEmbedder(SMALL)


def test_document_text_and_hash() -> None:
    assert document_text("Zakon, Član 4", "Registar vodi ured.") == (
        "Zakon, Član 4\nRegistar vodi ured."
    )
    assert text_sha256("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_vector_literal_is_pgvector_text() -> None:
    assert vector_literal([0.25, -1, 3e-08]) == "[0.25,-1.0,3e-08]"


def test_load_embedder_reports_lexbh_errors() -> None:
    def broken(model: EmbeddingModel) -> FakeEmbedder:
        raise EmbeddingError("no weights")

    with pytest.raises(EmbedderLoadError, match=r"^cannot load fiktivni-model: no weights$"):
        load_embedder(broken, FAKE_MODEL)


def test_load_embedder_names_only_the_type_of_other_errors() -> None:
    def offline(model: EmbeddingModel) -> FakeEmbedder:
        raise OSError("https://example.invalid/secret-token")

    with pytest.raises(EmbedderLoadError) as caught:
        load_embedder(offline, FAKE_MODEL)

    assert str(caught.value) == (
        "cannot load fiktivni-model (lexbh/fictional-hash-embedder at revision "
        f"{'0' * 40}): OSError"
    )


def test_load_embedder_returns_the_embedder() -> None:
    embedder = FakeEmbedder()

    assert load_embedder(lambda model: embedder, FAKE_MODEL) is embedder


class FakeSentenceTransformer:
    """Records how the loader builds a model. Its limit is 128 tokens, like a small encoder."""

    built: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    conversion_disabled: ClassVar[list[str | None]] = []

    def __init__(self, repository: str, **options: Any) -> None:
        self.built.append((repository, options))
        self.conversion_disabled.append(os.environ.get("DISABLE_SAFETENSORS_CONVERSION"))
        self.max_seq_length: int | None = 128


@pytest.fixture
def fake_library(monkeypatch: pytest.MonkeyPatch) -> type[FakeSentenceTransformer]:
    library = types.ModuleType("sentence_transformers")
    library.SentenceTransformer = FakeSentenceTransformer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", library)
    monkeypatch.setattr(FakeSentenceTransformer, "built", [])
    monkeypatch.setattr(FakeSentenceTransformer, "conversion_disabled", [])
    # Setting it first makes monkeypatch restore the value the loader changes.
    monkeypatch.setenv("DISABLE_SAFETENSORS_CONVERSION", "0")
    return FakeSentenceTransformer


def test_loader_pins_the_revision_and_refuses_remote_code(
    fake_library: type[FakeSentenceTransformer],
) -> None:
    encoder = _load_sentence_transformer(SMALL, "cpu")

    assert fake_library.built == [
        (
            "lexbh/fictional",
            {
                "revision": "1" * 40,
                "device": "cpu",
                "trust_remote_code": False,
                "model_kwargs": {"dtype": "float32"},
            },
        )
    ]
    assert isinstance(encoder, FakeSentenceTransformer)
    assert encoder.max_seq_length == 64


def test_loader_turns_off_the_background_weight_download(
    fake_library: type[FakeSentenceTransformer],
) -> None:
    _load_sentence_transformer(SMALL, "cpu")

    assert fake_library.conversion_disabled == ["1"]


def test_loader_refuses_more_tokens_than_the_model_reads(
    fake_library: type[FakeSentenceTransformer],
) -> None:
    greedy = dataclasses.replace(SMALL, max_tokens=129)

    with pytest.raises(
        EmbeddingError, match=r"^mali-model reads at most 128 tokens, but its entry asks for 129$"
    ):
        _load_sentence_transformer(greedy, "cpu")


def test_loader_accepts_the_model_limit(fake_library: type[FakeSentenceTransformer]) -> None:
    encoder = _load_sentence_transformer(dataclasses.replace(SMALL, max_tokens=128), "cpu")

    assert isinstance(encoder, FakeSentenceTransformer)
    assert encoder.max_seq_length == 128
