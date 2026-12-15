"""Relógio interno da Sofia-2: uma volta do agendador a cada 60 segundos, dentro do app.

Lista `numeros_sofia2` vazia: a volta nem abre o banco. No Postgres, cada volta roda dentro
de uma transação com `pg_try_advisory_xact_lock`: com mais de um processo (dois workers, ou
o app velho e o novo durante um deploy no Render), só um faz a volta e os outros pulam. A
trava é da transação, não da conexão, então funciona atrás do pooler do Neon e se solta
sozinha se o processo morrer. No SQLite do desenvolvimento não há trava.
"""

import asyncio
import logging
from asyncio import sleep as _dormir  # imune a mocks de asyncio.sleep

from sqlalchemy import text

from app.database import engine
from app.services import config_negocio, hamilton_client
from app.sofia2 import agendador, mensalidades

INTERVALO = 60
_TRAVA = 2_000_002  # chave do advisory lock: só este relógio a usa

logger = logging.getLogger(__name__)


async def _volta() -> None:
    if not str(config_negocio.valor("numeros_sofia2") or "").strip():
        return
    hamilton = hamilton_client.get_hamilton_client()
    if engine.dialect.name != "postgresql":
        await agendador.rodar_relogio(hamilton)
        await mensalidades.rodar_do_dia(hamilton)
        return
    async with engine.begin() as conexao:
        if await conexao.scalar(
            text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": _TRAVA}
        ):
            await agendador.rodar_relogio(hamilton)
            await mensalidades.rodar_do_dia(hamilton)


async def _laco() -> None:
    while True:
        try:
            await _volta()
        except Exception as exc:  # noqa: BLE001 — uma volta ruim não para o relógio
            logger.error("Relógio da Sofia-2: a volta falhou (%s)", type(exc).__name__)
        await _dormir(INTERVALO)


def iniciar() -> asyncio.Task:
    return asyncio.create_task(_laco(), name="relogio_sofia2")
