"""Chamar de volta: o combinado tem que aparecer no painel e não pode se perder.

Nas conversas de produção de 15 a 29/11/2026, três pessoas disseram quando
conseguiriam começar ("mês que vem", "janeiro ou fevereiro", "quando arranjar
emprego") e em nenhuma a Sofia combinou de chamar. A ferramenta existia; faltava
aceitar "só o mês" e mostrar o combinado na tela Hoje.
"""

from datetime import date, datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem, MensagemProgramada
from app.services import hoje, programadas, tools

AGORA = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _conversa(db, numero="5531988887777", **campos) -> Conversa:
    c = Conversa(numero_whatsapp=numero, dados_coletados={"nome_completo": "Ana Lima"}, **campos)
    db.add(c)
    await db.flush()
    return c


async def _programada(db, conversa, enviar_em, **campos) -> MensagemProgramada:
    p = MensagemProgramada(
        conversa_id=conversa.id, texto="Oi, Ana!", enviar_em=enviar_em, criada_por="sofia", **campos
    )
    db.add(p)
    await db.flush()
    return p


class TestDataCombinada:
    def test_dia_completo(self):
        assert programadas.data_combinada("2027-02-18") == date(2027, 2, 18)

    def test_so_o_mes_cai_no_dia_5(self):
        """'Em fevereiro' não pode travar o combinado por falta de dia."""
        assert programadas.data_combinada("2027-02") == date(2027, 2, 5)

    @pytest.mark.parametrize("ruim", ["", "fevereiro", "2027-13", "05/02/2027"])
    def test_o_resto_e_recusado(self, ruim):
        with pytest.raises(ValueError):
            programadas.data_combinada(ruim)

    def test_a_ferramenta_ensina_o_formato_do_mes(self):
        tool = next(
            t["function"] for t in tools.TOOLS if t["function"]["name"] == tools.PROGRAMAR_RETOMADA
        )
        assert "AAAA-MM" in tool["parameters"]["properties"]["data"]["description"]
        assert "nunca diga que não consegue" in tool["description"]


class TestCombinadoApareceNoPainel:
    @pytest.mark.asyncio
    async def test_o_que_ainda_vai_acontecer_fica_em_de_olho(self, db):
        c = await _conversa(db)
        await _programada(db, c, AGORA + timedelta(days=30))
        itens = await hoje._retomadas_marcadas(db, AGORA)
        assert [i["tipo"] for i in itens] == ["retomada_marcada"]
        assert "a Sofia combinou de chamar em" in itens[0]["texto"]
        assert itens[0]["rotulo"] == "Combinado"

    @pytest.mark.asyncio
    async def test_cancelada_ou_ja_enviada_nao_aparece(self, db):
        c = await _conversa(db)
        await _programada(db, c, AGORA + timedelta(days=3), cancelada_em=AGORA)
        await _programada(db, c, AGORA + timedelta(days=4), enviada_em=AGORA)
        assert await hoje._retomadas_marcadas(db, AGORA) == []


class TestChamouENinguemRespondeu:
    @pytest.mark.asyncio
    async def test_vira_pendencia_depois_de_24h_sem_resposta(self, db):
        c = await _conversa(db)
        await _programada(
            db, c, AGORA - timedelta(days=2), enviada_em=AGORA - timedelta(days=2)
        )
        itens = await hoje._retomadas_sem_resposta(db, AGORA)
        assert [i["tipo"] for i in itens] == ["retomada_sem_resposta"]
        assert "não respondeu" in itens[0]["texto"]

    @pytest.mark.asyncio
    async def test_dentro_das_24h_ainda_nao_e_pendencia(self, db):
        c = await _conversa(db)
        await _programada(
            db, c, AGORA - timedelta(hours=3), enviada_em=AGORA - timedelta(hours=3)
        )
        assert await hoje._retomadas_sem_resposta(db, AGORA) == []

    @pytest.mark.asyncio
    async def test_quem_respondeu_sai_da_fila(self, db):
        c = await _conversa(db)
        enviada = AGORA - timedelta(days=2)
        await _programada(db, c, enviada, enviada_em=enviada)
        db.add(
            Mensagem(
                conversa_id=c.id, direcao="recebida", origem="paciente", tipo="texto",
                texto="oi, quero sim", criada_em=enviada + timedelta(hours=5),
            )
        )
        await db.flush()
        assert await hoje._retomadas_sem_resposta(db, AGORA) == []

    @pytest.mark.asyncio
    async def test_mensagem_que_nao_saiu_avisa_para_chamar_a_mao(self, db):
        c = await _conversa(db)
        await _programada(
            db, c, AGORA - timedelta(hours=2), tentativas=programadas.TENTATIVAS_MAXIMAS
        )
        itens = await hoje._retomadas_sem_resposta(db, AGORA)
        assert "chame à mão" in itens[0]["texto"]

    @pytest.mark.asyncio
    async def test_quem_ja_foi_cadastrada_nao_volta_pra_fila(self, db):
        c = await _conversa(db, paciente_hamilton_id=77)
        enviada = AGORA - timedelta(days=2)
        await _programada(db, c, enviada, enviada_em=enviada)
        assert await hoje._retomadas_sem_resposta(db, AGORA) == []

    def test_os_dois_tipos_tem_rotulo_e_prioridade(self):
        for tipo in ("retomada_sem_resposta", "retomada_marcada"):
            assert tipo in hoje.ROTULOS
            assert tipo in hoje.PRIORIDADE


class TestUmCombinadoPorConversa:
    """No laboratório o modelo chamou a ferramenta a cada "ok" da pessoa."""

    @pytest.mark.asyncio
    async def test_chamar_de_novo_com_a_mesma_data_nao_duplica(self, db):
        from sqlalchemy import func, select

        c = await _conversa(db)
        futuro = (programadas.em_brasilia(programadas.agora_utc()).date() + timedelta(days=40))
        args = {"data": futuro.isoformat(), "mensagem": "Oi, Ana! Como combinamos."}
        primeira = await programadas.programar_pela_sofia(db, c, args)
        segunda = await programadas.programar_pela_sofia(db, c, args)
        total = (
            await db.execute(select(func.count()).select_from(MensagemProgramada))
        ).scalar_one()
        assert primeira["status"] == "programada"
        assert segunda["status"] == "ja_programada"
        assert total == 1

    @pytest.mark.asyncio
    async def test_data_nova_atualiza_o_combinado(self, db):
        from sqlalchemy import select

        c = await _conversa(db)
        hoje_br = programadas.em_brasilia(programadas.agora_utc()).date()
        await programadas.programar_pela_sofia(
            db, c, {"data": (hoje_br + timedelta(days=40)).isoformat(), "mensagem": "Oi!"}
        )
        nova = hoje_br + timedelta(days=60)
        r = await programadas.programar_pela_sofia(
            db, c, {"data": nova.isoformat(), "mensagem": "Oi de novo!"}
        )
        linhas = (await db.execute(select(MensagemProgramada))).scalars().all()
        assert r["status"] == "programada"
        assert len(linhas) == 1
        assert programadas.em_brasilia(linhas[0].enviar_em).date() == nova
        assert linhas[0].texto == "Oi de novo!"
