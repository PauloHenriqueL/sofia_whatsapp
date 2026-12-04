"""Mensalidade menor que a Sofia pode oferecer sozinha (tool `oferecer_desconto`).

O ponto destes testes é que o VALOR nunca vem do modelo. Desconto é dinheiro
recorrente: um número inventado não custa R$ 20, custa R$ 20 por mês pelo tempo
que a pessoa ficar. O modelo pede autorização; quem calcula é o código.
"""

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.routers.webhook import _autorizar_desconto, _executar_tool
from app.services import config_negocio, escalation, llm_client, tools


@pytest_asyncio.fixture
async def sessao():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.fixture(autouse=True)
def _config_isolada():
    orig = dict(config_negocio._cache)
    config_negocio._cache["preco_terapia_mensal"] = 250
    config_negocio._cache["preco_terapia_minimo"] = 200
    config_negocio._cache["preco_terapia_primeira_oferta"] = 0
    yield
    config_negocio._cache.clear()
    config_negocio._cache.update(orig)


async def _conversa(sessao) -> Conversa:
    c = Conversa(numero_whatsapp="5531999990000")
    sessao.add(c)
    await sessao.commit()
    return c


class TestValorVemDoCodigo:
    @pytest.mark.asyncio
    async def test_oferece_o_piso_do_painel(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "está desempregada")
        assert r["autorizado"] is True
        assert r["valor_mensal"] == 200
        assert r["valor_cheio"] == 250

    @pytest.mark.asyncio
    async def test_piso_do_painel_manda(self, sessao):
        config_negocio._cache["preco_terapia_minimo"] = 180
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "sem renda")
        assert r["valor_mensal"] == 180

    @pytest.mark.asyncio
    async def test_piso_zero_desliga(self, sessao):
        # Desligado, a objeção de preço vai pra coordenadora, e a Sofia não pode
        # "arredondar" nada por conta própria.
        config_negocio._cache["preco_terapia_minimo"] = 0
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "sem renda")
        assert r["autorizado"] is False
        assert "valor_mensal" not in r
        assert conversa.desconto_oferecido_em is None

    @pytest.mark.asyncio
    async def test_piso_igual_ou_acima_do_preco_nao_e_oferta(self, sessao):
        config_negocio._cache["preco_terapia_minimo"] = 250
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "sem renda")
        assert r["autorizado"] is False


class TestQuandoElaDisseQuantoConsegue:
    """Em produção, R$ 225 foi oferecido a quem tinha dito que conseguia R$ 100."""

    @pytest.mark.asyncio
    async def test_abaixo_do_piso_nao_oferece_e_manda_pra_coordenadora(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "desempregada", 100)
        assert r["autorizado"] is False
        assert r["abaixo_do_piso"] is True
        assert "valor_mensal" not in r
        # Quem garante a passagem é o código: fica marcada, e a resposta seguinte
        # passa a conversa mesmo que o modelo não chame a ferramenta.
        assert r["status"] == "faltam_dados"
        assert escalation.escalada_pendente(conversa)["motivo"] == "gratuidade"
        assert "100" in escalation.escalada_pendente(conversa)["contexto"]
        # Nada foi oferecido: se a coordenadora aprovar outro valor, não há
        # "desconto já dado" no caminho.
        assert conversa.desconto_oferecido_em is None
        assert conversa.desconto_valor is None

    @pytest.mark.asyncio
    async def test_no_piso_ou_acima_oferece_o_piso(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "apertada", 220)
        assert r["autorizado"] is True
        assert r["valor_mensal"] == 200  # o piso, nunca o número que ela disse

    @pytest.mark.asyncio
    async def test_valor_ilegivel_e_ignorado(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "apertada", "uns cem")
        assert r["autorizado"] is True
        assert r["valor_mensal"] == 200


class TestRegistroParaAuditoria:
    @pytest.mark.asyncio
    async def test_grava_valor_motivo_e_momento(self, sessao):
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "desempregada desde março")
        assert conversa.desconto_valor == 200
        assert conversa.desconto_motivo == "desempregada desde março"
        assert conversa.desconto_oferecido_em is not None

    @pytest.mark.asyncio
    async def test_guarda_o_valor_oferecido_mesmo_se_o_piso_mudar(self, sessao):
        # O piso pode mudar no painel depois; o histórico tem que continuar
        # dizendo quanto foi realmente oferecido àquela pessoa.
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "x")
        config_negocio._cache["preco_terapia_minimo"] = 150
        assert conversa.desconto_valor == 200

    @pytest.mark.asyncio
    async def test_motivo_vazio_vira_nulo(self, sessao):
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "   ")
        assert conversa.desconto_motivo is None


class TestUmDescontoPorConversa:
    @pytest.mark.asyncio
    async def test_segunda_chamada_nao_baixa_de_novo(self, sessao):
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "primeiro pedido")
        r = await _autorizar_desconto(sessao, conversa, "insistindo")
        assert r["ja_oferecido_antes"] is True
        assert r["valor_mensal"] == 200
        assert "não baixe mais" in r["instrucao"].lower()

    @pytest.mark.asyncio
    async def test_nao_sobrescreve_o_registro_original(self, sessao):
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "motivo original")
        primeiro = conversa.desconto_oferecido_em
        await _autorizar_desconto(sessao, conversa, "outro motivo")
        assert conversa.desconto_motivo == "motivo original"
        assert conversa.desconto_oferecido_em == primeiro


class TestIntegracaoComODispatcher:
    @pytest.mark.asyncio
    async def test_tool_chega_pelo_executar_tool(self, sessao):
        conversa = await _conversa(sessao)
        tc = llm_client.ToolCall(
            id="1", name=tools.OFERECER_DESCONTO, arguments={"motivo": "apertada"}
        )
        r = await _executar_tool(sessao, conversa, tc)
        assert r["autorizado"] is True
        assert r["valor_mensal"] == 200

    def test_tool_esta_exposta_ao_modelo(self):
        nomes = [t["function"]["name"] for t in tools.TOOLS]
        assert tools.OFERECER_DESCONTO in nomes

    def test_schema_nao_deixa_o_modelo_escolher_valor(self):
        # Se o schema tivesse um campo de valor, o modelo preencheria — e aí o
        # desconto passaria a ser opinião do LLM sobre dinheiro recorrente.
        tool = next(t for t in tools.TOOLS if t["function"]["name"] == tools.OFERECER_DESCONTO)
        props = tool["function"]["parameters"]["properties"]
        # O único número que ele pode mandar é o que a PESSOA disse conseguir pagar,
        # e ele só serve para decidir se o caso vai pra coordenadora.
        assert set(props) == {"motivo", "valor_que_ela_consegue"}


class TestDoisDegraus:
    """Thainá, 04/12/2026: a primeira oferta nunca é o piso. R$ 220, depois R$ 200."""

    @pytest.fixture(autouse=True)
    def _degrau(self):
        config_negocio._cache["preco_terapia_primeira_oferta"] = 220

    @pytest.mark.asyncio
    async def test_primeira_oferta_e_220_e_nao_anuncia_o_menor(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "estudante")
        assert r["valor_mensal"] == 220
        assert "200" not in r["instrucao"]
        assert conversa.desconto_valor == 220

    @pytest.mark.asyncio
    async def test_segunda_vez_baixa_ao_piso_e_para(self, sessao):
        conversa = await _conversa(sessao)
        await _autorizar_desconto(sessao, conversa, "estudante")
        r = await _autorizar_desconto(sessao, conversa, "ainda não cabe")
        assert r["valor_mensal"] == 200
        assert conversa.desconto_valor == 200
        assert "menor valor" in r["instrucao"]
        r = await _autorizar_desconto(sessao, conversa, "insistindo")
        assert r["ja_oferecido_antes"] is True
        assert r["valor_mensal"] == 200
        assert conversa.desconto_valor == 200

    @pytest.mark.asyncio
    async def test_mesmo_quem_disse_que_paga_200_ouve_220_primeiro(self, sessao):
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "apertada", 200)
        assert r["valor_mensal"] == 220

    @pytest.mark.asyncio
    async def test_degrau_fora_da_faixa_oferece_o_piso(self, sessao):
        config_negocio._cache["preco_terapia_primeira_oferta"] = 260
        conversa = await _conversa(sessao)
        r = await _autorizar_desconto(sessao, conversa, "x")
        assert r["valor_mensal"] == 200
