"""pedido de férias: tipo (férias ou recesso)

Revision ID: f1b2c3d4e5a6
Revises: e1a2b3c4d5f6
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f1b2c3d4e5a6"
down_revision: Union[str, None] = "e1a2b3c4d5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pedido_ferias",
        sa.Column("tipo", sa.String(10), server_default="ferias", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("pedido_ferias", "tipo")
