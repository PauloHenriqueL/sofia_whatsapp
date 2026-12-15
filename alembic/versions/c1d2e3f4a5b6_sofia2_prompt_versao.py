"""sofia2: versões dos prompts e textos editadas no painel

Revision ID: c1d2e3f4a5b6
Revises: b7d4e9a1c2f6
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, None] = "b7d4e9a1c2f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sofia2_prompt_versao",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("chave", sa.String(80), nullable=False),
        sa.Column("tipo", sa.String(10), nullable=False),
        sa.Column("conteudo", sa.Text),
        sa.Column("autor", sa.String(100), nullable=False),
        sa.Column("hash_arquivo", sa.String(64), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_sofia2_prompt_versao_chave", "sofia2_prompt_versao", ["chave"])


def downgrade() -> None:
    op.drop_index("ix_sofia2_prompt_versao_chave", table_name="sofia2_prompt_versao")
    op.drop_table("sofia2_prompt_versao")
