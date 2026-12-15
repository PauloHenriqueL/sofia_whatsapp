"""sofia-2: estado da conversa, eventos do funil e avisos já tratados

Revision ID: a5e0c1d2f3b4
Revises: f1b2c3d4e5a6
Create Date: 2026-12-15
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a5e0c1d2f3b4"
down_revision: Union[str, None] = "f1b2c3d4e5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _tz() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "sofia2_estado",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "conversa_id", sa.Integer, sa.ForeignKey("conversa.id", ondelete="CASCADE"),
            nullable=False, unique=True,
        ),
        sa.Column("fluxo", sa.String(30)),
        sa.Column("etapa", sa.String(60)),
        sa.Column("modo", sa.String(10), nullable=False),
        sa.Column("nome", sa.String(120)),
        sa.Column("idade", sa.Integer),
        sa.Column("para_quem", sa.String(10)),
        sa.Column("ultima_mensagem_em", _tz()),
        sa.Column("lembrete_etapa_em", _tz()),
        sa.Column("retomada_em", _tz()),
        sa.Column("na_coordenadora_desde", _tz()),
        sa.Column("aviso_na_coordenadora", sa.Boolean, nullable=False),
        sa.Column("nao_vai_seguir_em", _tz()),
        sa.Column("notas", JSONType, nullable=False),
        sa.Column("pendencias", JSONType, nullable=False),
        sa.Column("fichas", JSONType, nullable=False),
        sa.Column("campos_apagados", JSONType, nullable=False),
        sa.Column("campos_fluxo", JSONType, nullable=False),
        sa.Column("criado_em", _tz(), server_default=sa.func.now(), nullable=False),
        sa.Column("atualizado_em", _tz(), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "sofia2_evento",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("em", _tz(), server_default=sa.func.now(), nullable=False),
        sa.Column("conversa_id", sa.Integer, sa.ForeignKey("conversa.id", ondelete="SET NULL")),
        sa.Column("origem", sa.String(30), nullable=False),
        sa.Column("fluxo", sa.String(30)),
        sa.Column("etapa", sa.String(60)),
        sa.Column("dados", JSONType, nullable=False),
    )
    op.create_index("ix_sofia2_evento_conversa_id", "sofia2_evento", ["conversa_id"])
    op.create_table(
        "sofia2_aviso_tratado",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("origem", sa.String(20), nullable=False),
        sa.Column("aviso_id", sa.String(200), nullable=False),
        sa.Column("tratado_em", _tz(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("origem", "aviso_id"),
    )


def downgrade() -> None:
    op.drop_table("sofia2_aviso_tratado")
    op.drop_index("ix_sofia2_evento_conversa_id", table_name="sofia2_evento")
    op.drop_table("sofia2_evento")
    op.drop_table("sofia2_estado")
