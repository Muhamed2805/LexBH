"""Allow the TITLE_AFTER_OPEN_TEXT diagnostic.

The parser now reads the title of an article that follows an article without a final full stop,
and it reports each such title with this warning. Load the laws again so that their stored
articles get these titles.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_law_diagnostics_code_known"
_PREVIOUS_CODES = (
    "DUPLICATE_ARTICLE",
    "ARTICLE_NUMBER_GAP",
    "ARTICLE_OUT_OF_ORDER",
    "PARAGRAPH_NUMBER_GAP",
    "EMPTY_ARTICLE",
    "UNASSIGNED_TEXT",
    "UNTERMINATED_QUOTE",
    "QUOTED_HEADING",
)
_NEW_CODE = "TITLE_AFTER_OPEN_TEXT"


def _replace_code_check(codes: Sequence[str]) -> None:
    listed = ", ".join(f"'{code}'" for code in codes)
    op.drop_constraint(op.f(_CONSTRAINT), "law_diagnostics", type_="check")
    op.create_check_constraint(op.f(_CONSTRAINT), "law_diagnostics", f"code IN ({listed})")


def upgrade() -> None:
    _replace_code_check((*_PREVIOUS_CODES, _NEW_CODE))


def downgrade() -> None:
    uses = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM law_diagnostics WHERE code = :code"), {"code": _NEW_CODE}
    )
    if uses:
        raise RuntimeError(
            f"{uses} stored diagnostics use {_NEW_CODE}; delete or reload those laws with the "
            "previous parser before downgrading"
        )
    _replace_code_check(_PREVIOUS_CODES)
