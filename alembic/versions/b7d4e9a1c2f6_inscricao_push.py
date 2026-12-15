"""inscrição de notificação push (Web Push) do painel

Revision ID: b7d4e9a1c2f6
Revises: a5e0c1d2f3b4
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b7d4e9a1c2f6"
down_revision: Union[str, None] = "a5e0c1d2f3b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inscricao_push",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "usuario_id",
            sa.Integer,
            sa.ForeignKey("usuario.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("endpoint", sa.Text, nullable=False, unique=True),
        sa.Column("p256dh", sa.String(255), nullable=False),
        sa.Column("auth", sa.String(255), nullable=False),
        sa.Column(
            "criada_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_inscricao_push_usuario_id", "inscricao_push", ["usuario_id"])


def downgrade() -> None:
    op.drop_index("ix_inscricao_push_usuario_id", table_name="inscricao_push")
    op.drop_table("inscricao_push")
