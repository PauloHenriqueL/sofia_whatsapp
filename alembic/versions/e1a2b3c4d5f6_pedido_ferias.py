"""pedido de férias dos terapeutas (colhido pela Sofia)

Revision ID: e1a2b3c4d5f6
Revises: b5d3f8e2a6c1
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e1a2b3c4d5f6"
down_revision: Union[str, None] = "b5d3f8e2a6c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pedido_ferias",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "conversa_id",
            sa.Integer(),
            sa.ForeignKey("conversa.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("terapeuta_id", sa.Integer(), nullable=True),
        sa.Column("terapeuta_nome", sa.String(150), nullable=True),
        sa.Column("data_inicio", sa.Date(), nullable=False),
        sa.Column("data_fim", sa.Date(), nullable=False),
        sa.Column("conversou_supervisor", sa.Boolean(), nullable=False),
        sa.Column("conversou_pacientes", sa.Boolean(), nullable=False),
        sa.Column("observacao", sa.Text(), nullable=True),
        sa.Column("status", sa.String(10), server_default="pendente", nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decidido_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decidido_por", sa.String(50), nullable=True),
    )
    op.create_index("ix_pedido_ferias_conversa_id", "pedido_ferias", ["conversa_id"])
    op.create_index("ix_pedido_ferias_terapeuta_id", "pedido_ferias", ["terapeuta_id"])
    op.create_index("ix_pedido_ferias_status", "pedido_ferias", ["status"])


def downgrade() -> None:
    op.drop_index("ix_pedido_ferias_status", table_name="pedido_ferias")
    op.drop_index("ix_pedido_ferias_terapeuta_id", table_name="pedido_ferias")
    op.drop_index("ix_pedido_ferias_conversa_id", table_name="pedido_ferias")
    op.drop_table("pedido_ferias")
