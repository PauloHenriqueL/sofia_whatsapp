"""Notificação no celular (Web Push) de quem usa o painel.

Toda mensagem nova de WhatsApp toca o aparelho de quem ativou as notificações.
A notificação aparece com a tela bloqueada, então não leva texto, nome nem
telefone: só "Nova mensagem"; o link da conversa vai no `data` e só o painel o lê.
"""

import asyncio
import json
import logging

from pywebpush import WebPushException, webpush
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import async_session
from app.models import InscricaoPush

logger = logging.getLogger(__name__)

# O asyncio só guarda referência fraca das tarefas; sem isto o envio podia sumir.
_tarefas: set[asyncio.Task] = set()


def ativo() -> bool:
    return settings.push_notificacoes_ativas and bool(
        settings.push_vapid_publica and settings.push_vapid_privada
    )


async def salvar_inscricao(
    db: AsyncSession, usuario_id: int, endpoint: str, p256dh: str, auth: str
) -> None:
    """Grava o aparelho; o mesmo endpoint passa a valer para quem o enviou por último."""
    inscricao = (
        await db.execute(select(InscricaoPush).where(InscricaoPush.endpoint == endpoint))
    ).scalar_one_or_none()
    if inscricao is None:
        inscricao = InscricaoPush(endpoint=endpoint)
        db.add(inscricao)
    inscricao.usuario_id = usuario_id
    inscricao.p256dh = p256dh
    inscricao.auth = auth
    await db.commit()


async def apagar_inscricao(db: AsyncSession, endpoint: str, usuario_id: int | None = None) -> None:
    consulta = delete(InscricaoPush).where(InscricaoPush.endpoint == endpoint)
    if usuario_id is not None:
        consulta = consulta.where(InscricaoPush.usuario_id == usuario_id)
    await db.execute(consulta)
    await db.commit()


def disparar(conversa_id: int) -> None:
    """Agenda o envio e volta na hora: o push nunca atrasa nem derruba a resposta."""
    if not ativo():
        return
    tarefa = asyncio.create_task(_notificar(conversa_id))
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)


async def _notificar(conversa_id: int) -> None:
    try:
        async with async_session() as db:
            inscricoes = (await db.execute(select(InscricaoPush))).scalars().all()
            conteudo = json.dumps(
                {
                    "titulo": "Sofia",
                    "corpo": "Nova mensagem",
                    "tag": f"conversa-{conversa_id}",
                    "url": f"/painel/conversas/{conversa_id}/",
                }
            )
            for inscricao in inscricoes:
                if await _enviar(inscricao, conteudo):
                    await db.delete(inscricao)
            await db.commit()
    except Exception:
        logger.exception("Falha ao enviar notificação push da conversa %s", conversa_id)


async def _enviar(inscricao: InscricaoPush, conteudo: str) -> bool:
    """Envia a um aparelho. Devolve True se o serviço de push o descartou (404/410)."""
    try:
        await asyncio.to_thread(
            webpush,
            subscription_info={
                "endpoint": inscricao.endpoint,
                "keys": {"p256dh": inscricao.p256dh, "auth": inscricao.auth},
            },
            data=conteudo,
            vapid_private_key=settings.push_vapid_privada,
            vapid_claims={"sub": settings.push_vapid_contato},
            ttl=3600,
        )
    except WebPushException as erro:
        status = erro.response.status_code if erro.response is not None else None
        if status in (404, 410):
            return True
        logger.warning("Push recusado (inscrição %s, status %s)", inscricao.id, status)
    return False
