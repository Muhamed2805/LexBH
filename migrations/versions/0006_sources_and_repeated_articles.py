"""Store the source of each law, and allow articles that a law repeats.

A law can print two articles with the same number. ``occurrence`` tells them apart, in the order
of the text. Like 0002, this revision spells out its DDL instead of importing it. Load the laws
again to store their sources.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_UNIQUE = "uq_articles_law_id_number_suffix"
_NEW_UNIQUE = "uq_articles_law_id_number_suffix_occurrence"


def upgrade() -> None:
    op.add_column("laws", sa.Column("source_url", sa.Text(), nullable=True))
    # Laws that are already stored count as unofficial until they are loaded again.
    op.add_column(
        "laws", sa.Column("official", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.alter_column("laws", "official", server_default=None)
    op.create_check_constraint(
        op.f("ck_laws_source_url_is_web_address"),
        "laws",
        r"source_url ~ '^https?://[A-Za-z0-9.-]+(:[0-9]+)?(/\S*)?$'",
    )
    op.add_column(
        "articles", sa.Column("occurrence", sa.Integer(), nullable=False, server_default="1")
    )
    op.alter_column("articles", "occurrence", server_default=None)
    op.create_check_constraint(
        op.f("ck_articles_occurrence_positive"), "articles", "occurrence > 0"
    )
    op.drop_constraint(op.f(_OLD_UNIQUE), "articles", type_="unique")
    op.create_unique_constraint(
        op.f(_NEW_UNIQUE),
        "articles",
        ["law_id", "number", "suffix", "occurrence"],
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    repeated = op.get_bind().scalar(sa.text("SELECT count(*) FROM articles WHERE occurrence > 1"))
    if repeated:
        raise RuntimeError(
            f"{repeated} stored articles repeat the number of another article; delete those laws "
            "before downgrading"
        )
    op.drop_constraint(op.f(_NEW_UNIQUE), "articles", type_="unique")
    op.create_unique_constraint(
        op.f(_OLD_UNIQUE),
        "articles",
        ["law_id", "number", "suffix"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_constraint(op.f("ck_articles_occurrence_positive"), "articles", type_="check")
    op.drop_column("articles", "occurrence")
    op.drop_constraint(op.f("ck_laws_source_url_is_web_address"), "laws", type_="check")
    op.drop_column("laws", "official")
    op.drop_column("laws", "source_url")
