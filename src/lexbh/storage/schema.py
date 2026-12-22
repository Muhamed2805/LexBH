"""Database tables for parsed laws.

Every ``start_offset`` and ``end_offset`` is a character offset into ``laws.source_text``, so
that each stored element can be cited by its exact span. Elements are deleted together with
their law. The migrations in ``migrations/versions`` must create exactly these tables.
"""

from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.engine import Connection
from sqlalchemy.types import UserDefinedType

from lexbh.ingestion.models import (
    DiagnosticCode,
    DiagnosticSeverity,
    Jurisdiction,
    PointKind,
    StructureKind,
)

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)

# Search folds Cyrillic to Latin, removes diacritics, and lowercases, so that "žalba", "zalba",
# and "жалба" match one another. The function is IMMUTABLE so that a generated column can use
# it; that holds while the unaccent rules file does not change. Translating both letter cases
# keeps the result independent of the database locale.
_CYRILLIC_UPPER = "АБВГДЂЕЖЗИЈКЛМНОПРСТЋУФХЦЧШ"
_LATIN_UPPER = "ABVGDĐEŽZIJKLMNOPRSTĆUFHCČŠ"
_DIGRAPHS = (("Љ", "Lj"), ("Њ", "Nj"), ("Џ", "Dž"), ("љ", "lj"), ("њ", "nj"), ("џ", "dž"))


def _fold_body() -> str:
    expression = "value"
    for cyrillic, latin in _DIGRAPHS:
        expression = f"replace({expression}, '{cyrillic}', '{latin}')"
    cyrillic = _CYRILLIC_UPPER + _CYRILLIC_UPPER.lower()
    latin = _LATIN_UPPER + _LATIN_UPPER.lower()
    expression = f"translate({expression}, '{cyrillic}', '{latin}')"
    return f"lower(public.unaccent('public.unaccent'::regdictionary, {expression}))"


FOLD_FUNCTION = "lexbh_fold"
CREATE_FOLD_FUNCTION = (
    f"CREATE FUNCTION public.{FOLD_FUNCTION}(value text) RETURNS text "
    f"LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE RETURN {_fold_body()}"
)
SEARCH_VECTOR_EXPRESSION = (
    f"setweight(to_tsvector('simple'::regconfig, public.{FOLD_FUNCTION}(context)), 'A') || "
    f"setweight(to_tsvector('simple'::regconfig, public.{FOLD_FUNCTION}(text)), 'B')"
)


@event.listens_for(metadata, "before_create")
def _create_search_function(target: MetaData, connection: Connection, **_: object) -> None:
    """Create what the search vector needs when the tables are created without migrations."""
    connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS unaccent")
    connection.exec_driver_sql(CREATE_FOLD_FUNCTION)


_SOURCE_URL_PATTERN = r"^https?://[A-Za-z0-9.-]+(:[0-9]+)?(/\S*)?$"
_SHA256_PATTERN = "^[0-9a-f]{64}$"
_LAW_ID_PATTERN = "^[a-z0-9]+(-[a-z0-9]+)*$"


def _one_of(column: str, values: type[StrEnum]) -> str:
    listed = ", ".join(f"'{value.value}'" for value in values)
    return f"{column} IN ({listed})"


def _span_checks() -> list[CheckConstraint]:
    return [
        CheckConstraint("start_offset >= 0", name="start_offset_not_negative"),
        CheckConstraint("start_offset <= end_offset", name="offsets_ordered"),
    ]


laws = Table(
    "laws",
    metadata,
    Column("id", Text, primary_key=True),
    Column("title", Text, nullable=False),
    Column("jurisdiction", Text, nullable=False),
    Column("gazette_citation", Text),
    Column("published_on", Date),
    Column("effective_from", Date),
    Column("source_url", Text),
    Column("official", Boolean, nullable=False),
    Column("source_text", Text, nullable=False),
    Column("source_sha256", String(64), nullable=False),
    Column("content_sha256", String(64), nullable=False),
    Column("preamble", Text, nullable=False),
    Column("preamble_end", Integer, nullable=False),
    Column("closing_text", Text, nullable=False),
    Column("closing_start", Integer, nullable=False),
    Column("ingested_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"id ~ '{_LAW_ID_PATTERN}'", name="id_is_slug"),
    CheckConstraint(_one_of("jurisdiction", Jurisdiction), name="jurisdiction_known"),
    CheckConstraint(f"source_sha256 ~ '{_SHA256_PATTERN}'", name="source_sha256_is_hex"),
    CheckConstraint(f"content_sha256 ~ '{_SHA256_PATTERN}'", name="content_sha256_is_hex"),
    CheckConstraint(f"source_url ~ '{_SOURCE_URL_PATTERN}'", name="source_url_is_web_address"),
    CheckConstraint("preamble_end >= 0", name="preamble_end_not_negative"),
    CheckConstraint("closing_start >= preamble_end", name="closing_after_preamble"),
)

structure_headings = Table(
    "structure_headings",
    metadata,
    Column("law_id", Text, ForeignKey("laws.id", ondelete="CASCADE"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("label", Text, nullable=False),
    Column("title", Text),
    Column("start_offset", Integer, nullable=False),
    Column("end_offset", Integer, nullable=False),
    CheckConstraint("position >= 0", name="position_not_negative"),
    CheckConstraint(_one_of("kind", StructureKind), name="kind_known"),
    *_span_checks(),
)

articles = Table(
    "articles",
    metadata,
    Column("id", Text, primary_key=True),
    Column("law_id", Text, ForeignKey("laws.id", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("number", Integer, nullable=False),
    Column("suffix", Text),
    Column("occurrence", Integer, nullable=False),
    Column("label", Text, nullable=False),
    Column("title", Text),
    Column("text", Text, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("end_offset", Integer, nullable=False),
    UniqueConstraint("law_id", "position"),
    # A citation must name one article, so articles with the same number have an occurrence.
    UniqueConstraint(
        "law_id", "number", "suffix", "occurrence", postgresql_nulls_not_distinct=True
    ),
    CheckConstraint("occurrence > 0", name="occurrence_positive"),
    CheckConstraint("position >= 0", name="position_not_negative"),
    CheckConstraint("number >= 0", name="number_not_negative"),
    *_span_checks(),
)

article_structure = Table(
    "article_structure",
    metadata,
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True),
    Column("depth", Integer, primary_key=True),
    Column("law_id", Text, nullable=False),
    Column("heading_position", Integer, nullable=False),
    ForeignKeyConstraint(
        ["law_id", "heading_position"],
        ["structure_headings.law_id", "structure_headings.position"],
        ondelete="CASCADE",
    ),
    Index(None, "law_id", "heading_position"),
    CheckConstraint("depth >= 0", name="depth_not_negative"),
)

article_paragraphs = Table(
    "article_paragraphs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("number", Integer),
    Column("text", Text, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("end_offset", Integer, nullable=False),
    UniqueConstraint("article_id", "position"),
    CheckConstraint("position >= 0", name="position_not_negative"),
    *_span_checks(),
)

article_points = Table(
    "article_points",
    metadata,
    Column("id", Text, primary_key=True),
    Column(
        "paragraph_id",
        Text,
        ForeignKey("article_paragraphs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("position", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("label", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("end_offset", Integer, nullable=False),
    UniqueConstraint("paragraph_id", "position"),
    CheckConstraint("position >= 0", name="position_not_negative"),
    CheckConstraint(_one_of("kind", PointKind), name="kind_known"),
    *_span_checks(),
)

chunks = Table(
    "chunks",
    metadata,
    Column("id", Text, primary_key=True),
    Column("law_id", Text, ForeignKey("laws.id", ondelete="CASCADE"), nullable=False),
    Column("article_id", Text, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("context", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("start_offset", Integer, nullable=False),
    Column("end_offset", Integer, nullable=False),
    Column(
        "search_vector",
        TSVECTOR,
        Computed(SEARCH_VECTOR_EXPRESSION, persisted=True),
        nullable=False,
    ),
    UniqueConstraint("law_id", "position"),
    UniqueConstraint("article_id", "ordinal"),
    Index(None, "article_id"),
    Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),
    CheckConstraint("position >= 0", name="position_not_negative"),
    CheckConstraint("ordinal >= 1", name="ordinal_positive"),
    *_span_checks(),
)

law_diagnostics = Table(
    "law_diagnostics",
    metadata,
    Column("law_id", Text, ForeignKey("laws.id", ondelete="CASCADE"), primary_key=True),
    Column("position", Integer, primary_key=True),
    Column("code", Text, nullable=False),
    Column("severity", Text, nullable=False),
    Column("message", Text, nullable=False),
    Column("line", Integer, nullable=False),
    Column("source_offset", Integer, nullable=False),
    CheckConstraint("position >= 0", name="position_not_negative"),
    CheckConstraint(_one_of("code", DiagnosticCode), name="code_known"),
    CheckConstraint(_one_of("severity", DiagnosticSeverity), name="severity_known"),
    CheckConstraint("line >= 1", name="line_positive"),
    CheckConstraint("source_offset >= 0", name="source_offset_not_negative"),
)


class Vector(UserDefinedType[list[float]]):
    """A pgvector ``vector`` column without a fixed dimension, so models of any size fit.

    Values are written by SQL that casts a text literal such as ``[0.1,0.2]``, and are never
    read back into Python.
    """

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "vector"


# One row per embedding model whose vectors are stored. The repository and revision pin the
# weights, because vectors from different weights cannot be compared with one another.
embedding_models = Table(
    "embedding_models",
    metadata,
    Column("name", Text, primary_key=True),
    Column("repository", Text, nullable=False),
    Column("revision", Text, nullable=False),
    Column("dimensions", Integer, nullable=False),
    Column("registered_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"name ~ '{_LAW_ID_PATTERN}'", name="name_is_slug"),
    CheckConstraint("dimensions > 0", name="dimensions_positive"),
)

# ``input_sha256`` is the SHA-256 of the embedded text, the chunk context and text joined by a
# line break. A vector is written only while its chunk still has that text.
chunk_embeddings = Table(
    "chunk_embeddings",
    metadata,
    Column("chunk_id", Text, ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "model",
        Text,
        ForeignKey("embedding_models.name", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("input_sha256", String(64), nullable=False),
    Column("embedding", Vector, nullable=False),
    Index(None, "model"),
    CheckConstraint(f"input_sha256 ~ '{_SHA256_PATTERN}'", name="input_sha256_is_hex"),
)
