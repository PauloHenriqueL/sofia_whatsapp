"""Máquina de etapas: cada fluxo declara as suas etapas e, em cada uma, o que cada evento faz.

A conversa só avança por evento (toque em botão, ferramenta, pagamento confirmado, resposta
da equipe). Evento sem transição na etapa atual é recusado e nada muda. As etapas reais
de cada fluxo são declaradas em `FLUXOS` pelo módulo do fluxo.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.sofia2 import estado as est
from app.sofia2.modelos import EstadoConversa

# Etapa do mesmo fluxo, ou (fluxo, etapa) quando o evento leva a outro fluxo.
Destino = str | tuple[str, str]


@dataclass(frozen=True)
class Etapa:
    transicoes: Mapping[str, Destino] = field(default_factory=dict)
    # Etapa sem pergunta pendente (a pessoa já recebeu o que pediu) não tem lembrete.
    pergunta_pendente: bool = True


FLUXOS: dict[str, dict[str, Etapa]] = {}


def etapa_de(estado: EstadoConversa, fluxos: Mapping[str, Mapping[str, Etapa]] = FLUXOS) -> Etapa | None:
    return fluxos.get(estado.fluxo, {}).get(estado.etapa)


async def tratar_evento(
    db: AsyncSession,
    conversa_id: int,
    evento: str,
    origem: str,
    dados: dict | None = None,
    fluxos: Mapping[str, Mapping[str, Etapa]] = FLUXOS,
) -> bool:
    """Aplica o evento à conversa; False (sem mudar nada) se a etapa atual não o aceita.

    O estado é lido com `FOR UPDATE`: dois eventos da mesma conversa, mesmo em processos
    diferentes, esperam um ao outro até o commit de quem chegou primeiro e o segundo
    já vê a etapa nova.
    """
    await est.obter_ou_criar(db, conversa_id)
    estado = (
        await db.execute(
            select(EstadoConversa)
            .where(EstadoConversa.conversa_id == conversa_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    etapa = etapa_de(estado, fluxos)
    destino = etapa.transicoes.get(evento) if etapa else None
    if destino is None:
        return False
    fluxo, nova = destino if isinstance(destino, tuple) else (estado.fluxo, destino)
    await est.mudar_etapa(db, estado, fluxo, nova, origem, {**(dados or {}), "evento": evento})
    return True
