"""Add embedding models and chunk embeddings.

Like 0002, this revision spells out its DDL instead of importing it, and an integration test
checks that the migrated database matches ``lexbh.storage.schema``. Embeddings can always be
computed again, so the downgrade drops them.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


class _Vector(sa.types.UserDefinedType[list[float]]):
    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "vector"


def _check(sqltext: str, name: str) -> sa.CheckConstraint:
    # op.f() marks the name as final, so the naming convention does not prefix it again.
    return sa.CheckConstraint(sqltext, name=op.f(name))


def upgrade() -> None:
    op.create_table(
        "embedding_models",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("repository", sa.Text(), nullable=False),
        sa.Column("revision", sa.Text(), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column(
            "registered_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("name", name="pk_embedding_models"),
        _check("name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", "ck_embedding_models_name_is_slug"),
        _check("dimensions > 0", "ck_embedding_models_dimensions_positive"),
    )
    op.create_table(
        "chunk_embeddings",
        sa.Column("chunk_id", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("embedding", _Vector(), nullable=False),
        sa.PrimaryKeyConstraint("chunk_id", "model", name="pk_chunk_embeddings"),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["chunks.id"],
            name="fk_chunk_embeddings_chunk_id_chunks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model"],
            ["embedding_models.name"],
            name="fk_chunk_embeddings_model_embedding_models",
            ondelete="CASCADE",
        ),
        _check("input_sha256 ~ '^[0-9a-f]{64}$'", "ck_chunk_embeddings_input_sha256_is_hex"),
    )
    op.create_index("ix_chunk_embeddings_model", "chunk_embeddings", ["model"])


def downgrade() -> None:
    op.drop_index("ix_chunk_embeddings_model", table_name="chunk_embeddings")
    op.drop_table("chunk_embeddings")
    op.drop_table("embedding_models")
