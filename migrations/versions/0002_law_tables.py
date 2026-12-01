"""Create the tables for parsed laws.

The DDL is written out here, not imported from ``lexbh.storage.schema``, so that this revision
keeps creating the same tables after the schema module changes. An integration test checks that
the migrated database matches the schema module.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.schema import SchemaItem

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JURISDICTIONS = ("BIH", "FBIH", "RS", "BD")
_STRUCTURE_KINDS = ("part", "subpart", "division", "chapter", "section", "subsection")
_POINT_KINDS = ("letter", "number", "dash")
_SEVERITIES = ("warning", "error")
_DIAGNOSTIC_CODES = (
    "DUPLICATE_ARTICLE",
    "ARTICLE_NUMBER_GAP",
    "ARTICLE_OUT_OF_ORDER",
    "PARAGRAPH_NUMBER_GAP",
    "EMPTY_ARTICLE",
    "UNASSIGNED_TEXT",
    "UNTERMINATED_QUOTE",
    "QUOTED_HEADING",
)


def _one_of(column: str, values: Sequence[str]) -> str:
    listed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({listed})"


def _check(sqltext: str, name: str) -> sa.CheckConstraint:
    # op.f() marks the name as final, so the naming convention does not prefix it again.
    return sa.CheckConstraint(sqltext, name=op.f(name))


def _span_columns() -> list[SchemaItem]:
    return [
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
    ]


def _span_checks(table: str) -> list[SchemaItem]:
    return [
        _check("start_offset >= 0", name=f"ck_{table}_start_offset_not_negative"),
        _check("start_offset <= end_offset", name=f"ck_{table}_offsets_ordered"),
    ]


def upgrade() -> None:
    op.create_table(
        "laws",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("jurisdiction", sa.Text(), nullable=False),
        sa.Column("gazette_citation", sa.Text(), nullable=True),
        sa.Column("published_on", sa.Date(), nullable=True),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("preamble", sa.Text(), nullable=False),
        sa.Column("preamble_end", sa.Integer(), nullable=False),
        sa.Column("closing_text", sa.Text(), nullable=False),
        sa.Column("closing_start", sa.Integer(), nullable=False),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_laws"),
        _check("id ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_laws_id_is_slug"),
        _check(_one_of("jurisdiction", _JURISDICTIONS), name="ck_laws_jurisdiction_known"),
        _check("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_laws_source_sha256_is_hex"),
        _check("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_laws_content_sha256_is_hex"),
        _check("preamble_end >= 0", name="ck_laws_preamble_end_not_negative"),
        _check("closing_start >= preamble_end", name="ck_laws_closing_after_preamble"),
    )

    op.create_table(
        "structure_headings",
        sa.Column("law_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        *_span_columns(),
        sa.PrimaryKeyConstraint("law_id", "position", name="pk_structure_headings"),
        sa.ForeignKeyConstraint(
            ["law_id"],
            ["laws.id"],
            name="fk_structure_headings_law_id_laws",
            ondelete="CASCADE",
        ),
        _check("position >= 0", name="ck_structure_headings_position_not_negative"),
        _check(_one_of("kind", _STRUCTURE_KINDS), name="ck_structure_headings_kind_known"),
        *_span_checks("structure_headings"),
    )

    op.create_table(
        "articles",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("law_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("suffix", sa.Text(), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        *_span_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_articles"),
        sa.ForeignKeyConstraint(
            ["law_id"], ["laws.id"], name="fk_articles_law_id_laws", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("law_id", "position", name="uq_articles_law_id_position"),
        sa.UniqueConstraint(
            "law_id",
            "number",
            "suffix",
            name="uq_articles_law_id_number_suffix",
            postgresql_nulls_not_distinct=True,
        ),
        _check("position >= 0", name="ck_articles_position_not_negative"),
        _check("number >= 0", name="ck_articles_number_not_negative"),
        *_span_checks("articles"),
    )

    op.create_table(
        "article_structure",
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("law_id", sa.Text(), nullable=False),
        sa.Column("heading_position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("article_id", "depth", name="pk_article_structure"),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name="fk_article_structure_article_id_articles",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["law_id", "heading_position"],
            ["structure_headings.law_id", "structure_headings.position"],
            name="fk_article_structure_law_id_heading_position_structure_headings",
            ondelete="CASCADE",
        ),
        _check("depth >= 0", name="ck_article_structure_depth_not_negative"),
    )
    op.create_index(
        "ix_article_structure_law_id_heading_position",
        "article_structure",
        ["law_id", "heading_position"],
    )

    op.create_table(
        "article_paragraphs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("article_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        *_span_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_article_paragraphs"),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name="fk_article_paragraphs_article_id_articles",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "article_id", "position", name="uq_article_paragraphs_article_id_position"
        ),
        _check("position >= 0", name="ck_article_paragraphs_position_not_negative"),
        *_span_checks("article_paragraphs"),
    )

    op.create_table(
        "article_points",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("paragraph_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        *_span_columns(),
        sa.PrimaryKeyConstraint("id", name="pk_article_points"),
        sa.ForeignKeyConstraint(
            ["paragraph_id"],
            ["article_paragraphs.id"],
            name="fk_article_points_paragraph_id_article_paragraphs",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "paragraph_id", "position", name="uq_article_points_paragraph_id_position"
        ),
        _check("position >= 0", name="ck_article_points_position_not_negative"),
        _check(_one_of("kind", _POINT_KINDS), name="ck_article_points_kind_known"),
        *_span_checks("article_points"),
    )

    op.create_table(
        "law_diagnostics",
        sa.Column("law_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("source_offset", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("law_id", "position", name="pk_law_diagnostics"),
        sa.ForeignKeyConstraint(
            ["law_id"], ["laws.id"], name="fk_law_diagnostics_law_id_laws", ondelete="CASCADE"
        ),
        _check("position >= 0", name="ck_law_diagnostics_position_not_negative"),
        _check(_one_of("code", _DIAGNOSTIC_CODES), name="ck_law_diagnostics_code_known"),
        _check(_one_of("severity", _SEVERITIES), name="ck_law_diagnostics_severity_known"),
        _check("line >= 1", name="ck_law_diagnostics_line_positive"),
        _check("source_offset >= 0", name="ck_law_diagnostics_source_offset_not_negative"),
    )


def downgrade() -> None:
    op.drop_table("law_diagnostics")
    op.drop_table("article_points")
    op.drop_table("article_paragraphs")
    op.drop_index("ix_article_structure_law_id_heading_position", table_name="article_structure")
    op.drop_table("article_structure")
    op.drop_table("articles")
    op.drop_table("structure_headings")
    op.drop_table("laws")
