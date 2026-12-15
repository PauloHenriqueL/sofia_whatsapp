"""sofia2: registro de acesso às conversas no painel

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d2e3f4a5b6c7"
down_revision: Union[str, None] = "c1d2e3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sofia2_acesso_conversa",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "conversa_id",
            sa.Integer,
            sa.ForeignKey("conversa.id", ondelete="SET NULL"),
        ),
        sa.Column("usuario", sa.String(100), nullable=False),
        sa.Column("em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_sofia2_acesso_conversa_conversa_id", "sofia2_acesso_conversa", ["conversa_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_sofia2_acesso_conversa_conversa_id", table_name="sofia2_acesso_conversa")
    op.drop_table("sofia2_acesso_conversa")
