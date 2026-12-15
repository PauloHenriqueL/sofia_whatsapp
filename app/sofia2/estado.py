"""Estado da conversa, eventos do funil e avisos já tratados.

As funções fazem `flush`, nunca `commit`: quem chama decide a transação. Assim um aviso
marcado como tratado volta atrás junto com o resto se o tratamento falhar.
"""

import json
import re

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.sofia2.modelos import AvisoTratado, EstadoConversa, EventoFunil

# A Sofia pede o CPF de quem paga na conversa (A38): ele vai só para o Hamilton e o
# Asaas; o que for gravado no estado ou nos eventos sai mascarado.
_CPF = re.compile(r"(?<!\d)\d{3}[.\s]?\d{3}[.\s]?\d{3}[-.\s]?\d{2}(?!\d)")


def sem_cpf(valor):
    """Troca qualquer CPF, em texto ou dentro de lista/dicionário, por [CPF]."""
    if isinstance(valor, str):
        return _CPF.sub("[CPF]", valor)
    if isinstance(valor, list):
        return [sem_cpf(v) for v in valor]
    if isinstance(valor, dict):
        return {k: sem_cpf(v) for k, v in valor.items()}
    return valor


def _insert(db: AsyncSession, modelo):
    """INSERT com ON CONFLICT DO NOTHING, que Postgres (produção) e SQLite (teste) têm."""
    dialeto = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    return dialeto.insert(modelo).on_conflict_do_nothing()


async def obter_ou_criar(db: AsyncSession, conversa_id: int) -> EstadoConversa:
    await db.execute(_insert(db, EstadoConversa).values(conversa_id=conversa_id))
    return (
        await db.execute(select(EstadoConversa).where(EstadoConversa.conversa_id == conversa_id))
    ).scalar_one()


async def registrar_evento(
    db: AsyncSession,
    conversa_id: int | None,
    origem: str,
    fluxo: str | None,
    etapa: str | None,
    dados: dict | None = None,
) -> EventoFunil:
    evento = EventoFunil(
        conversa_id=conversa_id, origem=origem, fluxo=fluxo, etapa=etapa, dados=sem_cpf(dados or {})
    )
    db.add(evento)
    await db.flush()
    return evento


async def mudar_etapa(
    db: AsyncSession,
    estado: EstadoConversa,
    fluxo: str,
    etapa: str,
    origem: str,
    dados: dict | None = None,
) -> EventoFunil:
    """Muda fluxo e etapa e grava o evento; a etapa nova pode ter o seu lembrete."""
    de = estado.etapa
    estado.fluxo, estado.etapa, estado.lembrete_etapa_em = fluxo, etapa, None
    return await registrar_evento(
        db, estado.conversa_id, origem, fluxo, etapa, {**(dados or {}), "de": de}
    )


def anotar(estado: EstadoConversa, nota: str) -> None:
    estado.notas = [*estado.notas, sem_cpf(nota)]


def registrar_campos(estado: EstadoConversa, **campos) -> None:
    """Grava no estado os campos que o fluxo declara (reatribui: JSON não detecta mutação)."""
    estado.campos_fluxo = {**estado.campos_fluxo, **sem_cpf(campos)}


def apagar_do_resumo(estado: EstadoConversa, *campos: str) -> None:
    """Pedido de apagar: o campo para de ir ao modelo na hora (a exclusão é feita pela equipe)."""
    estado.campos_apagados = sorted({*estado.campos_apagados, *campos})


def resumo(estado: EstadoConversa) -> str:
    """Resumo curto que vai ao modelo a cada turno: identificação, onde a conversa está,
    notas, pendências e os campos do fluxo (menos os de controle, com "_"). Fichas, horários, coordenadora e o que a pessoa
    pediu para apagar ficam de fora."""
    itens = {
        "nome": estado.nome,
        "idade": estado.idade,
        "para_quem": estado.para_quem,
        "fluxo": estado.fluxo,
        "etapa": estado.etapa,
        "notas": estado.notas,
        "pendencias": [p.get("tipo") if isinstance(p, dict) else p for p in estado.pendencias],
        **estado.campos_fluxo,
    }
    linhas = []
    for chave, valor in itens.items():
        if chave.startswith("_") or chave in estado.campos_apagados or valor in (None, "", [], {}):
            continue
        texto = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)
        linhas.append(f"- {chave}: {texto}")
    return "\n".join(linhas)


async def ja_tratado(db: AsyncSession, origem: str, aviso_id: str) -> bool:
    """True se o aviso já foi tratado; senão registra e devolve False, em uma operação só.
    A restrição única decide a corrida: só um dos avisos simultâneos insere."""
    resultado = await db.execute(
        _insert(db, AvisoTratado).values(origem=origem, aviso_id=aviso_id)
    )
    return resultado.rowcount == 0
