"""A Sofia reconhece pelo telefone quem já tem ficha no Hamilton."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services import cadastro, hamilton_client, llm_client, metricas, reconhecimento


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _conversa(session, **kwargs):
    dados = {"numero_whatsapp": "553180530059", "estado": "novo", "modo": "bot"}
    dados.update(kwargs)
    c = Conversa(**dados)
    session.add(c)
    await session.flush()
    return c


def _hamilton(por_telefone):
    cliente = AsyncMock()
    cliente.buscar_paciente_por_telefone.side_effect = lambda tel: por_telefone.get(tel, [])
    return patch.object(hamilton_client, "get_hamilton_client", return_value=cliente), cliente


ANA = {"pk_paciente": 12, "nome": "ana lima souza", "status_atendimento": "ATIVO", "dat_nascimento": "1990-02-01"}


@pytest.mark.asyncio
async def test_busca_com_e_sem_o_nono_digito_e_guarda_so_o_necessario(session):
    c = await _conversa(session)
    ctx, cliente = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    chamados = {ch.args[0] for ch in cliente.buscar_paciente_por_telefone.call_args_list}
    assert chamados == {"3180530059", "31980530059"}
    fichas = reconhecimento.pendente(c)
    assert fichas == [{"id": 12, "nome": "ana lima souza", "status": "ATIVO"}]
    nota = reconhecimento.nota_de_confirmacao(fichas)
    assert "Ana, em atendimento" in nota
    assert "1990" not in nota and "lima" not in nota.lower()


@pytest.mark.asyncio
async def test_pergunta_ao_hamilton_uma_vez_por_conversa(session):
    c = await _conversa(session)
    ctx, cliente = _hamilton({})
    with ctx:
        await reconhecimento.conferir(session, c)
        await reconhecimento.conferir(session, c)
    assert cliente.buscar_paciente_por_telefone.call_count == 2  # as duas formas, uma rodada
    assert reconhecimento.pendente(c) == []


@pytest.mark.asyncio
async def test_hamilton_fora_nao_grava_e_tenta_de_novo(session):
    c = await _conversa(session)
    fora = AsyncMock()
    fora.buscar_paciente_por_telefone.side_effect = hamilton_client.HamiltonError("fora")
    with patch.object(hamilton_client, "get_hamilton_client", return_value=fora):
        await reconhecimento.conferir(session, c)
    assert reconhecimento.CHAVE not in (c.dados_coletados or {})


@pytest.mark.asyncio
async def test_confirmar_liga_a_ficha_sem_cobrar_nem_reabrir_pesquisa(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    resultado = await reconhecimento.confirmar(session, c, {"paciente_id": 12})
    assert resultado["status"] == "paciente_confirmado"
    assert c.paciente_hamilton_id == 12 and c.estado == "cadastrado"
    assert c.dados_coletados["nome_completo"] == "ana lima souza"
    # Em atendimento: fora da cobrança de entrada, sem pesquisa de linha de base
    # e sem pedido de encaminhamento (os dois dependem de `cadastrado_em`).
    assert c.cobranca_resolvida_em is not None
    assert c.cadastrado_em is None
    assert c.dados_coletados[cadastro.CHAVE_CADASTRO_NOVO] is False
    assert reconhecimento.pendente(c) == []
    assert "ja_paciente" in reconhecimento.nota_de_paciente(c)


@pytest.mark.asyncio
async def test_quem_aguarda_inicio_tambem_fica_fora_da_cobranca_automatica(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [{**ANA, "status_atendimento": "AGUARDANDO_INICIO"}]})
    with ctx:
        await reconhecimento.conferir(session, c)
    await reconhecimento.confirmar(session, c, {"paciente_id": 12})
    # A ficha pode ser de parceria ou ter outro valor, e a Sofia não sabe.
    assert c.cobranca_resolvida_em is not None


@pytest.mark.asyncio
async def test_id_fora_da_lista_e_recusado(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    assert (await reconhecimento.confirmar(session, c, {"paciente_id": 999}))["status"] == "paciente_id_invalido"
    assert c.paciente_hamilton_id is None
    assert reconhecimento.pendente(c) != []


@pytest.mark.asyncio
async def test_nao_e_ninguem_segue_como_pessoa_nova(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    await reconhecimento.confirmar(session, c, {"nao_e_nenhum": True})
    assert c.paciente_hamilton_id is None
    assert reconhecimento.pendente(c) == []
    assert reconhecimento.nota_de_paciente(c) is None


@pytest.mark.asyncio
async def test_paciente_reconhecido_nao_conta_como_pessoa_nova(session):
    await _conversa(session, numero_whatsapp="5531900000001")
    await _conversa(session, numero_whatsapp="5531900000002", dados_coletados={})
    c = await _conversa(session, numero_whatsapp="5531900000003")
    ctx, _ = _hamilton({"31900000003": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    await reconhecimento.confirmar(session, c, {"paciente_id": 12})
    await session.commit()
    f = await metricas.funil(session)
    assert (f["leads"], f["cadastrados"]) == (2, 0)


def _modelo(texto):
    cliente = AsyncMock()
    cliente.gerar_resposta.return_value = SimpleNamespace(texto=texto, tool_calls=[])
    return patch.object(llm_client, "get_llm_client", return_value=cliente), cliente


async def _com_pergunta_feita(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    await reconhecimento.marcar_perguntado(session, c)
    return c


HISTORICO = [
    {"role": "assistant", "content": "Você é a Ana, que está em atendimento?"},
    {"role": "user", "content": "sou sim"},
]


@pytest.mark.asyncio
async def test_antes_da_pergunta_o_codigo_nao_le_resposta(session):
    c = await _conversa(session)
    ctx, _ = _hamilton({"31980530059": [ANA]})
    with ctx:
        await reconhecimento.conferir(session, c)
    ctx, cliente = _modelo('{"resposta": "sim", "paciente_id": 12}')
    with ctx:
        assert await reconhecimento.ler_resposta(session, c, HISTORICO) is None
    cliente.gerar_resposta.assert_not_called()
    assert c.paciente_hamilton_id is None


@pytest.mark.asyncio
async def test_sim_liga_a_ficha_sem_depender_de_ferramenta(session):
    c = await _com_pergunta_feita(session)
    ctx, _ = _modelo('{"resposta": "sim", "paciente_id": 12}')
    with ctx:
        await reconhecimento.ler_resposta(session, c, HISTORICO)
    assert c.paciente_hamilton_id == 12
    assert reconhecimento.nota_de_paciente(c)


@pytest.mark.asyncio
async def test_nao_segue_como_pessoa_nova_e_avisa_o_modelo(session):
    c = await _com_pergunta_feita(session)
    ctx, _ = _modelo('{"resposta": "nao"}')
    with ctx:
        nota = await reconhecimento.ler_resposta(session, c, HISTORICO)
    assert "atendimento normal" in nota
    assert c.paciente_hamilton_id is None and reconhecimento.pendente(c) == []


@pytest.mark.asyncio
async def test_sem_resposta_pergunta_mais_uma_vez_e_desiste(session):
    c = await _com_pergunta_feita(session)
    ctx, _ = _modelo('{"resposta": "indefinido"}')
    with ctx:
        await reconhecimento.ler_resposta(session, c, HISTORICO)
        assert reconhecimento.pendente(c) != []
        await reconhecimento.ler_resposta(session, c, HISTORICO)
    assert reconhecimento.pendente(c) == []
    assert c.paciente_hamilton_id is None


@pytest.mark.asyncio
async def test_id_inventado_pela_leitura_nao_liga_ninguem(session):
    c = await _com_pergunta_feita(session)
    ctx, _ = _modelo('{"resposta": "sim", "paciente_id": 999}')
    with ctx:
        await reconhecimento.ler_resposta(session, c, HISTORICO)
    assert c.paciente_hamilton_id is None
