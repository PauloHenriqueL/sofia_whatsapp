"""Clínica Allos: a segunda opção de atendimento (só psicólogos formados).

O que estes testes vigiam é o dinheiro: a escolha vem do modelo, mas o valor vem
do painel, e a pessoa tem que ser cadastrada e cobrada com o mesmo número.
"""

import pytest

from app.models import Conversa
from app.routers import webhook
from app.services import cobranca, config_negocio, hamilton_client, llm_client, tools


@pytest.fixture(autouse=True)
def _precos():
    snap = dict(config_negocio._cache)
    config_negocio._cache["preco_terapia_mensal"] = 250
    config_negocio._cache["preco_clinica_allos"] = 500
    yield
    config_negocio._cache.clear()
    config_negocio._cache.update(snap)


def _conversa(**dados) -> Conversa:
    return Conversa(numero_whatsapp="5531999990000", dados_coletados=dados)


class TestPainel:
    def test_o_valor_e_editavel_no_painel_e_nasce_em_500(self):
        campo = config_negocio.CAMPOS["preco_clinica_allos"]
        assert campo.tipo == "int"
        assert campo.grupo == "valores"
        assert campo.padrao == 500

    def test_o_prompt_recebe_o_valor(self):
        config_negocio._cache["preco_clinica_allos"] = 1500
        assert llm_client._valores_prompt()["{{PRECO_CLINICA_ALLOS}}"] == "1.500"

    def test_a_base_de_conhecimento_nao_deixa_token_cru(self):
        prompt = llm_client.carregar_system_prompt()
        assert "{{PRECO_CLINICA_ALLOS}}" not in prompt
        assert "Clínica Allos é R$ 500" in prompt


class TestFerramenta:
    def test_o_campo_existe_e_nao_e_obrigatorio(self):
        cadastro = next(
            t["function"] for t in tools.TOOLS if t["function"]["name"] == tools.CADASTRAR_PACIENTE
        )
        assert cadastro["parameters"]["properties"]["clinica_allos"]["type"] == "boolean"
        assert "clinica_allos" not in cadastro["parameters"]["required"]


class TestValidacaoDaEscolha:
    def test_escolha_explicita_passa(self):
        assert webhook._validar_modalidade({"clinica_allos": True})["clinica_allos"] is True

    def test_sem_escolha_a_chave_nem_fica(self):
        assert "clinica_allos" not in webhook._validar_modalidade({"clinica_allos": False})
        assert "clinica_allos" not in webhook._validar_modalidade({"nome_completo": "Ana"})

    def test_parceria_nao_tem_clinica_allos(self):
        saida = webhook._validar_modalidade({"clinica_allos": True, "is_parceria": True})
        assert "clinica_allos" not in saida

    def test_sem_preco_configurado_a_escolha_e_descartada(self):
        config_negocio._cache["preco_clinica_allos"] = 0
        assert "clinica_allos" not in webhook._validar_modalidade({"clinica_allos": True})


class TestCadastroNoHamilton:
    def test_vai_com_o_valor_da_clinica_allos(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana Lima", "telefone_contato": "31999990000", "clinica_allos": True}
        )
        assert payload["vlr_sessao"] == "500.00"
        assert "CLÍNICA ALLOS" in payload["observacao"]
        assert "R$ 500 (Clínica Allos)" in payload["observacao"]

    def test_vence_o_preco_da_origem(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana", "clinica_allos": True, "vlr_sessao_origem": "200.00"}
        )
        assert payload["vlr_sessao"] == "500.00"

    def test_parceria_continua_zerando(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana", "clinica_allos": True, "is_parceria": True}
        )
        assert payload["vlr_sessao"] == "0.00"

    def test_sem_a_escolha_nada_muda(self):
        payload = hamilton_client.mapear_dados({"nome_completo": "Ana"})
        assert payload["vlr_sessao"] == "250.00"
        assert "CLÍNICA ALLOS" not in (payload.get("observacao") or "")


class TestValorCombinadoNaFicha:
    """04/12/2026: a Sofia combinou R$ 200 e o aviso ao terapeuta disse R$ 250,
    porque a ficha nascia com o preço de tabela."""

    def test_valor_combinado_vai_para_a_ficha(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana", hamilton_client.CHAVE_VALOR_COMBINADO: 200})
        assert payload["vlr_sessao"] == "200.00"
        assert "R$ 200,00 (valor combinado)" in payload["observacao"]

    def test_mesma_ordem_da_cobranca(self):
        chave = hamilton_client.CHAVE_VALOR_COMBINADO
        assert hamilton_client.mapear_dados(
            {"nome_completo": "Ana", chave: 200, "vlr_sessao_origem": "180.00"})["vlr_sessao"] == "200.00"
        assert hamilton_client.mapear_dados(
            {"nome_completo": "Ana", chave: 200, "clinica_allos": True})["vlr_sessao"] == "500.00"
        assert hamilton_client.mapear_dados(
            {"nome_completo": "Ana", chave: 200, "is_parceria": True})["vlr_sessao"] == "0.00"

    def test_quem_volta_tem_a_ficha_atualizada(self):
        payload = hamilton_client.mapear_dados_update(
            {hamilton_client.CHAVE_VALOR_COMBINADO: 200}, {})
        assert payload["vlr_sessao"] == "200.00"
        assert "vlr_sessao" not in hamilton_client.mapear_dados_update({"email": "a@b.c"}, {})

    @pytest.mark.asyncio
    async def test_cadastro_leva_o_desconto_da_conversa(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from app.services import cadastro

        conversa = _conversa(nome_completo="Ana Lima", telefone_contato="31999990000")
        conversa.desconto_valor = 200
        cliente = AsyncMock()
        cliente.buscar_paciente_por_telefone.return_value = []
        cliente.criar_paciente.return_value = {"pk_paciente": 9}
        db = MagicMock()
        db.flush = AsyncMock()
        with patch.object(hamilton_client, "get_hamilton_client", return_value=cliente):
            await cadastro.cadastrar_paciente(db, conversa)
        enviado = cliente.criar_paciente.await_args.args[0]
        assert hamilton_client.mapear_dados(enviado)["vlr_sessao"] == "200.00"
        assert hamilton_client.CHAVE_VALOR_COMBINADO not in conversa.dados_coletados


class TestCobranca:
    def test_cobra_o_valor_da_clinica_allos(self):
        assert cobranca.valor_mensal(_conversa(clinica_allos=True)) == 500

    def test_nao_tem_valor_social_na_clinica_allos(self):
        conversa = _conversa(clinica_allos=True)
        conversa.desconto_valor = 200
        assert cobranca.valor_mensal(conversa) == 500

    def test_padrao_e_desconto_seguem_como_antes(self):
        assert cobranca.valor_mensal(_conversa()) == 250
        conversa = _conversa()
        conversa.desconto_valor = 200
        assert cobranca.valor_mensal(conversa) == 200

    def test_origem_com_preco_proprio_e_cobrada_pelo_preco_dela(self):
        """Antes a pessoa era cadastrada com R$ 200 (Rede Cidadã) e cobrada R$ 250."""
        assert cobranca.valor_mensal(_conversa(vlr_sessao_origem="200.00")) == 200

    def test_valor_de_origem_ilegivel_cai_no_padrao(self):
        assert cobranca.valor_mensal(_conversa(vlr_sessao_origem="abc")) == 250
