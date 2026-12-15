"""Sofia-2: máquina de etapas."""

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.sofia2 import estado as est
from app.sofia2.etapas import Etapa, etapa_de, tratar_evento
from app.sofia2.modelos import EventoFunil

EXEMPLO = {
    "exemplo": {
        "inicio": Etapa({"botao": "decisao", "desvio": ("outro", "entrada")}),
        "decisao": Etapa({"pagou": "fim"}),
        "fim": Etapa(pergunta_pendente=False),
    },
    "outro": {"entrada": Etapa()},
}


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add(Conversa(numero_whatsapp="5531900000001"))
        await s.commit()
        e = await est.obter_ou_criar(s, 1)
        await est.mudar_etapa(s, e, "exemplo", "inicio", "chegada")
        await s.commit()
        yield s
    await engine.dispose()


async def _eventos(db):
    return (await db.execute(select(EventoFunil).order_by(EventoFunil.id))).scalars().all()


async def _estado(db):
    return await est.obter_ou_criar(db, 1)


async def test_evento_avanca_a_etapa_e_grava_o_evento_do_funil(db):
    assert await tratar_evento(db, 1, "botao", "botao", {"botao": "Tudo certo"}, EXEMPLO)
    e = await _estado(db)
    assert (e.fluxo, e.etapa) == ("exemplo", "decisao")
    ultimo = (await _eventos(db))[-1]
    assert (ultimo.origem, ultimo.etapa, ultimo.dados) == (
        "botao", "decisao", {"botao": "Tudo certo", "evento": "botao", "de": "inicio"},
    )


async def test_evento_sem_transicao_na_etapa_atual_e_recusado_sem_mudar_nada(db):
    antes = len(await _eventos(db))
    assert not await tratar_evento(db, 1, "pagou", "asaas", fluxos=EXEMPLO)
    assert not await tratar_evento(db, 1, "inexistente", "botao", fluxos=EXEMPLO)
    e = await _estado(db)
    assert (e.fluxo, e.etapa) == ("exemplo", "inicio")
    assert len(await _eventos(db)) == antes


async def test_o_mesmo_evento_repetido_so_vale_uma_vez(db):
    assert await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)
    assert not await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)
    assert (await _estado(db)).etapa == "decisao"


async def test_sequencia_de_eventos_percorre_o_fluxo(db):
    await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)
    await tratar_evento(db, 1, "pagou", "asaas", fluxos=EXEMPLO)
    assert (await _estado(db)).etapa == "fim"
    assert [v.etapa for v in await _eventos(db)] == ["inicio", "decisao", "fim"]


async def test_transicao_pode_levar_a_outro_fluxo(db):
    assert await tratar_evento(db, 1, "desvio", "ferramenta", fluxos=EXEMPLO)
    e = await _estado(db)
    assert (e.fluxo, e.etapa) == ("outro", "entrada")


async def test_etapa_nova_zera_o_lembrete_da_anterior(db):
    e = await _estado(db)
    e.lembrete_etapa_em = e.criado_em
    await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)
    assert e.lembrete_etapa_em is None


async def test_conversa_sem_fluxo_recusa_qualquer_evento(db):
    e = await _estado(db)
    e.fluxo = e.etapa = None
    assert etapa_de(e, EXEMPLO) is None
    assert not await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)


async def test_estado_e_lido_com_trava_de_linha(db):
    # O SQLite ignora FOR UPDATE; no Postgres (produção) o segundo evento da conversa espera.
    capturado = []
    original = db.execute

    async def espiar(stmt, *a, **k):
        capturado.append(stmt)
        return await original(stmt, *a, **k)

    db.execute = espiar
    await tratar_evento(db, 1, "botao", "botao", fluxos=EXEMPLO)
    sqls = [str(s.compile(dialect=postgresql.dialect())) for s in capturado if hasattr(s, "compile")]
    assert any("FOR UPDATE" in s and "sofia2_estado" in s for s in sqls)
