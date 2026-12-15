"""Agendador: quando sai o lembrete da etapa e a retomada combinada, e quais já venceram;
e a resposta à conferência de vaga das faixas, 5 minutos depois do toque.

O lembrete e a retomada só são calculados e consultados; quem os envia é outro código. Tudo no fuso de São Paulo
(`relogios.md`; especificação do núcleo, Lembrete a quem parou de responder e Retomada
combinada).
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.services.hamilton_client import HamiltonError
from app.sofia2 import faixas, relogio, turno
from app.sofia2.efeito import Contexto
from app.sofia2.etapas import FLUXOS, Etapa, etapa_de
from app.sofia2.modelos import EstadoConversa

ESPERA_LEMBRETE = timedelta(hours=23)
JANELA_WHATSAPP = timedelta(hours=24)
HORA_FALLBACK = time(18)
DIA_DO_SALARIO = 10
# O mais cedo que um lembrete pode vencer é 11 h depois da mensagem (às 18h, quando as
# 23 h caem de madrugada); serve só para o banco descartar o que certamente não venceu.
_MAIS_CEDO = timedelta(hours=11)
_TETO_POR_CHAMADA = 200

logger = logging.getLogger(__name__)

Retomada = Literal["amanha", "semana", "mes", "dia"]


@dataclass(frozen=True)
class Vencido:
    conversa_id: int
    tipo: Literal["lembrete", "retomada"]
    em: datetime


def _com_fuso(momento: datetime) -> datetime:
    """O SQLite dos testes devolve datas sem fuso (gravadas em UTC); o Postgres, com."""
    return momento if momento.tzinfo else momento.replace(tzinfo=UTC)


def momento_do_lembrete(ultima_mensagem: datetime) -> datetime:
    """23 h depois da última mensagem; se cair das 22h (inclusive) às 6h (exclusive), às 18h
    mais próxima antes disso (22h-24h: o mesmo dia; 0h-6h: o dia anterior), que ainda está
    na janela de 24 h e depois da mensagem."""
    momento = (ultima_mensagem + ESPERA_LEMBRETE).astimezone(relogio.FUSO)
    if momento.time() >= time(22):
        return datetime.combine(momento.date(), HORA_FALLBACK, tzinfo=relogio.FUSO)
    if momento.time() < time(6):
        return datetime.combine(momento.date() - timedelta(days=1), HORA_FALLBACK, tzinfo=relogio.FUSO)
    return momento


def momento_da_retomada(
    respondeu_em: datetime, quando: Retomada, dia: date | None = None
) -> datetime:
    """Quando sai a retomada combinada. `quando="dia"` usa o `dia` que a pessoa escreveu
    (fim de semana vale); nos outros, quem escolhe a data é a Sofia e o fim de semana passa
    para a segunda-feira. No horário em que a pessoa respondeu; fora das 9h-21h, às 18h."""
    respondeu_em = respondeu_em.astimezone(relogio.FUSO)
    hoje = respondeu_em.date()
    if quando == "dia":
        alvo = dia
    else:
        if quando == "amanha":
            alvo = hoje + timedelta(days=1)
        elif quando == "semana":
            alvo = hoje + timedelta(days=7)
        else:
            ano, mes = (hoje.year + 1, 1) if hoje.month == 12 else (hoje.year, hoje.month + 1)
            alvo = date(ano, mes, DIA_DO_SALARIO)
        if alvo.weekday() >= 5:
            alvo += timedelta(days=7 - alvo.weekday())
    momento = datetime.combine(alvo, respondeu_em.timetz())
    return momento if relogio.pode_enviar(quando=momento) else datetime.combine(
        alvo, HORA_FALLBACK, tzinfo=relogio.FUSO
    )


def lembrete_bloqueado(estado: EstadoConversa, etapa: Etapa | None) -> bool:
    """Quando o lembrete não sai: conversa na coordenadora, retomada combinada marcada,
    "não vou seguir", etapa sem pergunta pendente (ou desconhecida) ou lembrete já enviado."""
    return bool(
        estado.na_coordenadora_desde
        or estado.retomada_em
        or estado.nao_vai_seguir_em
        or estado.lembrete_etapa_em
        or not etapa
        or not etapa.pergunta_pendente
    )


async def vencidos(
    db: AsyncSession,
    agora: datetime | None = None,
    fluxos: Mapping[str, Mapping[str, Etapa]] = FLUXOS,
) -> list[Vencido]:
    """Conversas com lembrete ou retomada vencidos, do mais antigo ao mais novo; não envia.

    Lembrete que já passou da janela de 24 h não vem: sem modelo da Meta não há como enviá-lo.
    A retomada combinada também espera a conversa sair da coordenadora."""
    agora = (agora or relogio.agora()).astimezone(UTC)
    estados = (
        await db.execute(
            select(EstadoConversa)
            .where(
                EstadoConversa.na_coordenadora_desde.is_(None),
                (EstadoConversa.retomada_em <= agora)
                | (
                    EstadoConversa.retomada_em.is_(None)
                    & EstadoConversa.lembrete_etapa_em.is_(None)
                    & EstadoConversa.nao_vai_seguir_em.is_(None)
                    & (EstadoConversa.ultima_mensagem_em <= agora - _MAIS_CEDO)
                    & (EstadoConversa.ultima_mensagem_em > agora - JANELA_WHATSAPP)
                ),
            )
            .order_by(EstadoConversa.ultima_mensagem_em)
            .limit(_TETO_POR_CHAMADA)
        )
    ).scalars()
    achados = []
    for e in estados:
        if e.retomada_em:
            achados.append(Vencido(e.conversa_id, "retomada", _com_fuso(e.retomada_em)))
            continue
        ultima = _com_fuso(e.ultima_mensagem_em)
        em = momento_do_lembrete(ultima)
        if not lembrete_bloqueado(e, etapa_de(e, fluxos)) and em <= agora:
            achados.append(Vencido(e.conversa_id, "lembrete", em))
    return sorted(achados, key=lambda v: v.em)


async def responder_verificacoes_de_faixa(
    db: AsyncSession, hamilton, agora: datetime | None = None
) -> int:
    """Responde `faixas.verificando` nas conversas com `_verificar_faixa_em` vencido e
    envia as falas; devolve quantas respondeu. Falha do Hamilton fica para a próxima rodada."""
    from app.routers import webhook  # o webhook importa o turno: no topo, import circular

    agora = agora or relogio.agora()
    estados = (
        await db.execute(
            select(EstadoConversa).where(
                EstadoConversa.campos_fluxo["_verificar_faixa_em"].as_string().is_not(None),
                EstadoConversa.na_coordenadora_desde.is_(None),
            )
        )
    ).scalars().all()
    respondidas = 0
    for estado in estados:
        if datetime.fromisoformat(estado.campos_fluxo["_verificar_faixa_em"]) > agora:
            continue
        conversa = await db.get(Conversa, estado.conversa_id)
        ctx = Contexto(session=db, conversa=conversa, estado=estado, hamilton=hamilton)
        try:
            efeito = await faixas.responder_verificacao(ctx, agora)
        except HamiltonError:
            logger.warning("Conferência de vaga da conversa %s falhou", estado.conversa_id)
            continue
        falas = await turno.aplicar_efeito(ctx, efeito, "responder_verificacao")
        await db.commit()
        for texto, botoes in falas:
            await webhook._enviar_em_bolhas(
                db, conversa, conversa.numero_whatsapp, texto, botoes=botoes
            )
        respondidas += 1
    return respondidas
