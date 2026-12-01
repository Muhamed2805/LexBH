"""Add retrieval chunks with a full-text search vector.

Like 0002, this revision spells out its DDL instead of importing it, and an integration test
checks that the migrated database matches ``lexbh.storage.schema``.

Laws stored before this revision have no chunks. Load them again to create their chunks; their
content hash now covers chunks, so the load replaces them.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CREATE_FOLD_FUNCTION = (
    "CREATE FUNCTION public.lexbh_fold(value text) RETURNS text "
    "LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE RETURN "
    "lower(public.unaccent('public.unaccent'::regdictionary, translate("
    "replace(replace(replace(replace(replace(replace(value, "
    "'Љ', 'Lj'), 'Њ', 'Nj'), 'Џ', 'Dž'), 'љ', 'lj'), 'њ', 'nj'), 'џ', 'dž'), "
    "'АБВГДЂЕЖЗИЈКЛМНОПРСТЋУФХЦЧШабвгдђежзијклмнопрстћуфхцчш', "
    "'ABVGDĐEŽZIJKLMNOPRSTĆUFHCČŠabvgdđežzijklmnoprstćufhcčš')))"
)

SEARCH_VECTOR_EXPRESSION = (
    "setweight(to_tsvector('simple'::regconfig, public.lexbh_fold(context)), 'A') || "
    "setweight(to_tsvector('simple'::regconfig, public.lexbh_fold(text)), 'B')"
)


def _check(sqltext: str, name: str) -> sa.CheckConstraint:
    # op.f() marks the name as final, so the naming convention does not prefix it again.
    return sa.CheckConstraint(sqltext, name=op.f(name))


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    op.execute(CREATE_FOLD_FUNCTION)
    op.create_table(
        "chunks",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("law_id", sa.Text(), nullable=False),
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("context", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column(
            "search_vector",
            TSVECTOR(),
            sa.Computed(SEARCH_VECTOR_EXPRESSION, persisted=True),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        sa.ForeignKeyConstraint(
            ["law_id"], ["laws.id"], name="fk_chunks_law_id_laws", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name="fk_chunks_article_id_articles",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("law_id", "position", name="uq_chunks_law_id_position"),
        sa.UniqueConstraint("article_id", "ordinal", name="uq_chunks_article_id_ordinal"),
        _check("position >= 0", "ck_chunks_position_not_negative"),
        _check("ordinal >= 1", "ck_chunks_ordinal_positive"),
        _check("start_offset >= 0", "ck_chunks_start_offset_not_negative"),
        _check("start_offset <= end_offset", "ck_chunks_offsets_ordered"),
    )
    op.create_index("ix_chunks_article_id", "chunks", ["article_id"])
    op.create_index("ix_chunks_search_vector", "chunks", ["search_vector"], postgresql_using="gin")


def downgrade() -> None:
    op.drop_index("ix_chunks_search_vector", table_name="chunks")
    op.drop_index("ix_chunks_article_id", table_name="chunks")
    op.drop_table("chunks")
    op.execute("DROP FUNCTION public.lexbh_fold(text)")
    # No CASCADE: the downgrade must fail rather than silently drop objects that use unaccent.
    op.execute("DROP EXTENSION IF EXISTS unaccent")
