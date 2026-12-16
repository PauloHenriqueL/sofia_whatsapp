"""apaga as tabelas da Sofia-2 (ela virou o projeto sofia_v2)

Os dados foram salvos fora do git antes (backup de 16/12/2026).

Revision ID: ed236ffc7b27
Revises: d2e3f4a5b6c7
Create Date: 2026-12-16
"""

import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "ed236ffc7b27"
down_revision: Union[str, None] = "d2e3f4a5b6c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CRIARAM = (
    "a5e0c1d2f3b4_sofia2_estado_eventos_avisos",
    "c1d2e3f4a5b6_sofia2_prompt_versao",
    "d2e3f4a5b6c7_sofia2_acesso_conversa",
)


def upgrade() -> None:
    for tabela in (
        "sofia2_acesso_conversa",
        "sofia2_prompt_versao",
        "sofia2_aviso_tratado",
        "sofia2_evento",
        "sofia2_estado",
    ):
        op.drop_table(tabela)


def downgrade() -> None:
    """Recria as tabelas vazias pelas migrações que as criaram."""
    for nome in _CRIARAM:
        spec = importlib.util.spec_from_file_location(nome, Path(__file__).parent / f"{nome}.py")
        migracao = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migracao)
        migracao.upgrade()
