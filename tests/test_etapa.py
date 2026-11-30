"""Onde cada pessoa parou: a etapa é lida das falas da Sofia."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem
from app.services import etapa

AGORA = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


_n = 0


async def _conversa(session, falas, horas_atras=5, **kwargs):
    """`falas`: lista de ("p"|"s", texto), em ordem. A última fica `horas_atras`."""
    global _n
    _n += 1
    dados = {"numero_whatsapp": f"55319000{_n:05d}", "estado": "novo", "modo": "bot"}
    dados.update(kwargs)
    c = Conversa(**dados)
    session.add(c)
    await session.flush()
    for i, (quem, texto) in enumerate(falas):
        session.add(
            Mensagem(
                conversa_id=c.id,
                direcao="recebida" if quem == "p" else "enviada",
                origem="paciente" if quem == "p" else "bot",
                tipo="texto",
                texto=texto,
                criada_em=AGORA - timedelta(hours=horas_atras, minutes=len(falas) - i),
            )
        )
    await session.commit()
    return c


PRECO = ("s", "A mensalidade é R$ 250 e cobre as sessões semanais.")
PEDIDO = ("s", "Pra gente achar um horário pra você, me manda, por favor:\n• Seu nome completo")
CONFIRMA = ("s", "Deixa eu confirmar: Ana Lima, 01/02/1990. Tá tudo certo assim?")


async def _etapa(session, c):
    return (await etapa.das_conversas(session, [c], AGORA))[c.id]


@pytest.mark.asyncio
async def test_cada_etapa_e_reconhecida(session):
    chegou = await _conversa(session, [("p", "oi"), ("s", "Oi! Aqui é a Sofia.")])
    preco = await _conversa(session, [("p", "quanto custa?"), PRECO])
    pedimos = await _conversa(session, [("p", "quanto?"), PRECO, ("p", "quero"), PEDIDO])
    mandou = await _conversa(session, [("p", "quero"), PEDIDO, ("p", "Ana Lima, 01/02/1990"), CONFIRMA])
    cadastrada = await _conversa(session, [("p", "oi"), PRECO], paciente_hamilton_id=9, estado="cadastrado")
    assert (await _etapa(session, chegou))["chave"] == etapa.CHEGOU
    assert (await _etapa(session, preco))["chave"] == etapa.PRECO
    assert (await _etapa(session, pedimos))["chave"] == etapa.PEDIMOS
    assert (await _etapa(session, mandou))["chave"] == etapa.MANDOU
    assert (await _etapa(session, cadastrada)) == {"chave": etapa.CADASTRADO, "rotulo": "Cadastrada", "parou": False}


@pytest.mark.asyncio
async def test_dados_anotados_contam_como_mandou(session):
    c = await _conversa(
        session, [("p", "sou Ana Lima, nasci em 01/02/1990")],
        dados_coletados={"nome_completo": "Ana Lima", "data_nascimento": "1990-02-01"},
    )
    assert (await _etapa(session, c))["chave"] == etapa.MANDOU


@pytest.mark.asyncio
async def test_parou_so_quando_a_ultima_fala_foi_nossa_e_faz_tempo(session):
    sumiu = await _conversa(session, [("p", "quanto?"), PRECO], horas_atras=5)
    recente = await _conversa(session, [("p", "quanto?"), PRECO], horas_atras=0)
    esperando_a_gente = await _conversa(session, [PRECO, ("p", "e parcelado?")], horas_atras=5)
    assert (await _etapa(session, sumiu))["parou"] is True
    assert (await _etapa(session, recente))["parou"] is False
    assert (await _etapa(session, esperando_a_gente))["parou"] is False


@pytest.mark.asyncio
async def test_funil_conta_acumulado_e_onde_pararam(session):
    await _conversa(session, [("p", "oi"), ("s", "Oi!")])
    await _conversa(session, [("p", "quanto?"), PRECO])
    await _conversa(session, [("p", "quanto?"), PRECO])
    await _conversa(session, [("p", "quero"), PRECO, PEDIDO])
    await _conversa(session, [("p", "oi")], paciente_hamilton_id=3, estado="cadastrado")
    await _conversa(session, [("p", "oi"), PRECO], eh_terapeuta=True)
    f = await etapa.funil(session, None, AGORA)
    assert f["total"] == 5
    assert {p["chave"]: p["quantas"] for p in f["passos"]} == {
        etapa.PRECO: 4, etapa.PEDIMOS: 2, etapa.MANDOU: 1, etapa.CADASTRADO: 1,
    }
    assert {p["chave"]: p["quantas"] for p in f["pararam"]} == {
        etapa.CHEGOU: 1, etapa.PRECO: 2, etapa.PEDIMOS: 1, etapa.MANDOU: 0,
    }


def test_o_roteiro_ainda_escreve_os_marcadores():
    """Se o roteiro parar de usar estas expressões, a etapa para de ser lida."""
    roteiro = Path("prompt/sofia_v01.txt").read_text(encoding="utf-8").lower()
    for expressoes in etapa.MARCADORES.values():
        assert any(e in roteiro for e in expressoes), expressoes
