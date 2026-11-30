"""Anotação do que a pessoa contou, antes do cadastro.

O que precisa ficar de pé: anota ficha pela metade, não relê a mesma conversa
sem mensagem nova, não apaga o que já estava anotado, não mexe na ordem da lista
e não cadastra ninguém.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem
from app.services import anotacao, cadastro, llm_client, serializacao

AGORA = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def session():
    serializacao.limpar()
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()
    serializacao.limpar()


async def _conversa(session, minutos_de_silencio=15, mensagens=2, **kwargs):
    dados = {"numero_whatsapp": "5531999990000", "estado": "novo", "modo": "bot"}
    dados.update(kwargs)
    conversa = Conversa(**dados)
    session.add(conversa)
    await session.flush()
    for i in range(mensagens):
        session.add(
            Mensagem(
                conversa_id=conversa.id,
                direcao="recebida",
                origem="paciente",
                tipo="texto",
                texto="queria psicanálise, posso terça à noite",
                criada_em=AGORA - timedelta(minutes=minutos_de_silencio + i),
            )
        )
    await session.commit()
    return conversa


def _llm(texto):
    cliente = AsyncMock()
    cliente.gerar_resposta.return_value = SimpleNamespace(texto=texto, tool_calls=[])
    return cliente


class TestQuemERelido:
    @pytest.mark.asyncio
    async def test_conversa_fria_entra(self, session):
        c = await _conversa(session)
        assert [x.id for x in await anotacao.buscar_frias(session, AGORA)] == [c.id]

    @pytest.mark.asyncio
    async def test_quem_acabou_de_escrever_espera(self, session):
        await _conversa(session, minutos_de_silencio=3)
        assert await anotacao.buscar_frias(session, AGORA) == []

    @pytest.mark.asyncio
    async def test_so_a_primeira_mensagem_nao_entra(self, session):
        await _conversa(session, mensagens=1)
        assert await anotacao.buscar_frias(session, AGORA) == []

    @pytest.mark.asyncio
    async def test_cadastrada_terapeuta_e_arquivada_ficam_de_fora(self, session):
        await _conversa(session, numero_whatsapp="5531900000001", paciente_hamilton_id=7)
        await _conversa(session, numero_whatsapp="5531900000002", eh_terapeuta=True)
        await _conversa(session, numero_whatsapp="5531900000003", arquivada_em=AGORA)
        assert await anotacao.buscar_frias(session, AGORA) == []

    @pytest.mark.asyncio
    async def test_conversa_em_modo_humano_tambem_e_anotada(self, session):
        c = await _conversa(session, modo="humano", estado="escalado")
        assert [x.id for x in await anotacao.buscar_frias(session, AGORA)] == [c.id]

    @pytest.mark.asyncio
    async def test_parada_ha_dias_nao_e_relida(self, session):
        await _conversa(session, minutos_de_silencio=60 * 24 * 5)
        assert await anotacao.buscar_frias(session, AGORA) == []

    @pytest.mark.asyncio
    async def test_teto_por_rodada(self, session):
        for i in range(anotacao.POR_RODADA + 3):
            await _conversa(session, numero_whatsapp=f"55319000001{i:02d}")
        assert len(await anotacao.buscar_frias(session, AGORA)) == anotacao.POR_RODADA


class TestNormalizar:
    def test_ficha_pela_metade_vale(self):
        assert anotacao.normalizar('{"preferencia_terapeuta": "psicanálise"}') == {
            "preferencia_terapeuta": "psicanálise"
        }

    def test_campo_inventado_e_descartado(self):
        assert anotacao.normalizar('{"cpf": "123", "nome_completo": "Ana Lima"}') == {
            "nome_completo": "Ana Lima"
        }

    def test_nascimento_sem_dia_e_descartado(self):
        assert anotacao.normalizar('{"data_nascimento": "2011-03"}') == {}

    def test_lixo_nao_estoura(self):
        assert anotacao.normalizar("não achei nada") == {}
        assert anotacao.normalizar('["a"]') == {}
        assert anotacao.normalizar(None) == {}


class TestRodada:
    @pytest.mark.asyncio
    async def test_anota_sem_cadastrar_e_sem_mexer_na_ordem_da_lista(self, session):
        c = await _conversa(session)
        antes = c.atualizada_em
        resposta = '{"nome_completo": "Ana Lima", "preferencia_terapeuta": "psicanálise"}'
        with patch.object(llm_client, "get_llm_client", return_value=_llm(resposta)), patch.object(
            cadastro, "cadastrar_paciente", new=AsyncMock()
        ) as cadastrar:
            resultado = await anotacao.rodar(session, AGORA)
        assert resultado == {"relidas": 1, "com_dados": 1}
        assert c.dados_coletados["nome_completo"] == "Ana Lima"
        assert c.dados_coletados["preferencia_terapeuta"] == "psicanálise"
        assert c.paciente_hamilton_id is None
        assert c.atualizada_em == antes
        cadastrar.assert_not_called()

    @pytest.mark.asyncio
    async def test_nao_rele_sem_mensagem_nova_e_rele_quando_ha(self, session):
        c = await _conversa(session)
        cliente = _llm("{}")
        with patch.object(llm_client, "get_llm_client", return_value=cliente):
            await anotacao.rodar(session, AGORA)
            await anotacao.rodar(session, AGORA + timedelta(minutes=30))
            assert cliente.gerar_resposta.call_count == 1
            session.add(
                Mensagem(
                    conversa_id=c.id,
                    direcao="recebida",
                    origem="paciente",
                    tipo="texto",
                    texto="meu nome é Ana Lima",
                    criada_em=AGORA + timedelta(minutes=40),
                )
            )
            await session.commit()
            await anotacao.rodar(session, AGORA + timedelta(minutes=60))
            assert cliente.gerar_resposta.call_count == 2

    @pytest.mark.asyncio
    async def test_releitura_nao_apaga_o_que_ja_estava(self, session):
        c = await _conversa(session, dados_coletados={"nome_completo": "Ana Lima"})
        with patch.object(
            llm_client, "get_llm_client", return_value=_llm('{"horarios_disponiveis": "terça à noite"}')
        ):
            await anotacao.rodar(session, AGORA)
        assert c.dados_coletados["nome_completo"] == "Ana Lima"
        assert c.dados_coletados["horarios_disponiveis"] == "terça à noite"

    @pytest.mark.asyncio
    async def test_modelo_fora_nao_marca_e_tenta_de_novo(self, session):
        c = await _conversa(session)
        fora = AsyncMock()
        fora.gerar_resposta.side_effect = llm_client.LLMError("fora")
        with patch.object(llm_client, "get_llm_client", return_value=fora):
            assert await anotacao.rodar(session, AGORA) == {"relidas": 1, "com_dados": 0}
        assert anotacao.CHAVE_ANOTADO not in (c.dados_coletados or {})
        assert [x.id for x in await anotacao.buscar_frias(session, AGORA)] == [c.id]


class TestTempoDaRodada:
    @pytest.mark.asyncio
    async def test_para_quando_o_tempo_acaba_e_deixa_o_resto_para_depois(self, session):
        for i in range(4):
            await _conversa(session, numero_whatsapp=f"55319000002{i:02d}")
        with patch.object(llm_client, "get_llm_client", return_value=_llm("{}")), patch.object(
            anotacao, "SEGUNDOS_POR_RODADA", -1
        ):
            assert await anotacao.rodar(session, AGORA) == {"relidas": 0, "com_dados": 0}
        assert len(await anotacao.buscar_frias(session, AGORA)) == 4
