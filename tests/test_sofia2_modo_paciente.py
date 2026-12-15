"""Sofia-2: modo paciente da terapia (troca, segunda via, forma de pagar, conferência, valor)."""

from datetime import datetime

import httpx
import pytest

from app.services.hamilton_client import HamiltonError
from app.sofia2 import modo_paciente, relogio
from app.sofia2.efeito import Contexto
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import carregar_prompts, textos

AGORA = datetime(2026, 12, 15, 14, 0, tzinfo=relogio.FUSO)
MENSALIDADE = "/api/v1/cobranca/pacientes/7/mensalidade/"
FORMA = "/api/v1/cobranca/pacientes/7/forma/"
TROCA = "/api/v1/sofia2/pacientes/7/troca/"
LINK = "https://asaas.exemplo/i/abc"


def mensalidade(vencimento="2026-12-14", pago=False, **mais):
    return {
        "mensalidade": 31,
        "forma": "pix_mes",
        "clinica": "escola",
        "faixa": "200",
        "valor": "200.00",
        "dia_vencimento": 14,
        "cobranca": vencimento and {"link": LINK, "vencimento": vencimento, "pago": pago},
    } | mais


class HamiltonFalso:
    def __init__(self, respostas):
        self.respostas = respostas
        self.pedidos = []

    async def _request(self, metodo, rota, json=None):
        self.pedidos.append((metodo, rota, json))
        resposta = self.respostas[metodo, rota]
        if isinstance(resposta, Exception):
            raise resposta
        status, corpo = resposta
        return httpx.Response(status, json=corpo)


@pytest.fixture(autouse=True)
def relogio_fixo(monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: AGORA)


def ctx(respostas, **estado):
    base = {
        "conversa_id": 1,
        "fluxo": "terapia",
        "etapa": "paciente",
        "modo": "paciente",
        "para_quem": "si",
        "fichas": [],
        "campos_fluxo": {"paciente_hamilton_id": 7},
    }
    return Contexto(
        None, None, EstadoConversa(**(base | estado)), HamiltonFalso(respostas)
    )


def textos_das(efeito):
    return [t for t, _ in efeito.falas]


@pytest.mark.asyncio
class TestSegundaVia:
    async def test_manda_o_link_com_o_mes_do_vencimento(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade())})
        efeito = await modo_paciente.enviar_segunda_via(c, {})
        (esperado,) = textos()["paciente.segunda_via"].renderizar(
            {"mês": "dezembro", "link": LINK}
        )
        assert textos_das(efeito) == [esperado]

    async def test_sem_cobranca_em_aberto_o_modelo_diz_que_esta_pago(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade(vencimento=None))})
        efeito = await modo_paciente.enviar_segunda_via(c, {})
        assert efeito.falas == [] and "tudo pago" in efeito.nota_ao_modelo


@pytest.mark.asyncio
class TestValor:
    async def test_valor_e_dia_dela(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade())})
        efeito = await modo_paciente.enviar_valores(c, {})
        assert textos_das(efeito) == [
            "A sua mensalidade é de R$ 200 e vence todo dia 14."
        ]

    async def test_terapia_de_outra_pessoa(self):
        c = ctx(
            {("GET", MENSALIDADE): (200, mensalidade(valor="37.50"))},
            para_quem="outra",
            campos_fluxo={"paciente_hamilton_id": 7, "paciente": "a sua filha"},
        )
        efeito = await modo_paciente.enviar_valores(c, {})
        assert textos_das(efeito) == [
            "A mensalidade da sua filha é de R$ 37,50 e vence todo dia 14."
        ]


@pytest.mark.asyncio
class TestConferencia:
    async def test_em_dia_o_modelo_confirma(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade(pago=True))})
        efeito = await modo_paciente.conferir_pagamento(c, {})
        assert efeito.falas == [] and "em dia" in efeito.nota_ao_modelo
        assert "_reconferir_mensalidade_em" not in c.estado.campos_fluxo

    async def test_nao_caiu_sai_sem_a_ultima_frase_e_reconfere_em_15_min(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade())})
        efeito = await modo_paciente.conferir_pagamento(c, {})
        (fala,) = textos_das(efeito)
        assert textos()["comprovante.em_conferencia"].bolhas[0].startswith(fala)
        assert fala.endswith("fala com você.")
        assert (
            c.estado.campos_fluxo["_reconferir_mensalidade_em"]
            == "2026-12-15T14:15:00-03:00"
        )

    async def test_reconferencia_sem_pagamento_avisa_a_coordenadora(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade())})
        efeito = await modo_paciente.reconferir_mensalidade(c)
        assert efeito.chamar_coordenadora[0] == "pagamento_nao_aparece"
        assert c.estado.campos_fluxo["_reconferir_mensalidade_em"] is None

    async def test_reconferencia_com_hamilton_fora_so_avisa(self):
        c = ctx({("GET", MENSALIDADE): HamiltonError("fora")})
        efeito = await modo_paciente.reconferir_mensalidade(c)
        assert efeito.chamar_coordenadora[0] == "pagamento_nao_aparece"

    async def test_reconferencia_com_pagamento_nao_manda_nada(self):
        c = ctx({("GET", MENSALIDADE): (200, mensalidade(vencimento=None))})
        efeito = await modo_paciente.reconferir_mensalidade(c)
        assert efeito.falas == [] and efeito.chamar_coordenadora is None


@pytest.mark.asyncio
class TestFormaDePagar:
    async def test_pergunta_sozinha_e_o_link_da_forma_escolhida(self):
        c = ctx({("POST", FORMA): (200, {"link": LINK, "pix_copia_e_cola": None})})
        efeito = await modo_paciente.trocar_forma_pagamento(c, {})
        assert efeito.nova_etapa == "forma_pagamento"
        ((texto, botoes),) = efeito.falas
        assert texto == textos()["pagamento.forma"].bolhas[0]
        assert [b for b, _ in botoes] == ["Pix Automático", "Pix todo mês", "Cartão"]
        assert "oferecer_escolha" in modo_paciente.FERRAMENTAS_FORMA

        efeito = await modo_paciente.FERRAMENTAS_FORMA["como_botao"].executar(
            c, {"botao": "Cartão"}
        )
        assert c.hamilton.pedidos == [("POST", FORMA, {"forma": "cartao"})]
        assert textos_das(efeito) == list(
            textos()["pagamento.link_cartao"].renderizar({"link": LINK})
        )
        assert efeito.nova_etapa == "paciente"
        assert c.estado.campos_fluxo["forma_pagamento"] == "cartao"
        assert c.estado.campos_fluxo["_botoes_pendentes"] is None

    async def test_desistir_volta_ao_modo_paciente(self):
        c = ctx({}, etapa="forma_pagamento")
        efeito = await modo_paciente.FERRAMENTAS_FORMA["desistir"].executar(c, {})
        assert efeito.nova_etapa == "paciente" and c.hamilton.pedidos == []

    async def test_sem_link_a_coordenacao_manda_depois(self):
        c = ctx({("POST", FORMA): (200, {"link": None, "pix_copia_e_cola": None})})
        efeito = await modo_paciente.FERRAMENTAS_FORMA["como_botao"].executar(c, {"botao": "Cartão"})
        assert efeito.falas == [] and "coordenação" in efeito.nota_ao_modelo
        assert efeito.nova_etapa == "paciente"
        assert "forma_pagamento" not in c.estado.campos_fluxo

    async def test_hamilton_recusa_chama_a_coordenadora(self):
        c = ctx({("POST", FORMA): (400, {"forma": ["inválida"]})})
        efeito = await modo_paciente.FERRAMENTAS_FORMA["como_botao"].executar(
            c, {"botao": "Pix todo mês"}
        )
        assert efeito.chamar_coordenadora[0] == "outro"
        assert "forma_pagamento" not in c.estado.campos_fluxo


TROCOU = {"terapeuta_anterior": 4, "primeira_sessao_realizada": True}
OPCAO = {
    "dia_semana": 2,
    "hora_inicio": "15:00",
    "terapeuta_id": 9,
    "primeira_data": "2026-12-16",
    "homem_mulher": "F",
}
MARCACAO = {
    "paciente_id": 7,
    "terapeuta_id": 9,
    "primeiro_nome": "Bia",
    "dia_semana": 2,
    "hora_inicio": "15:00",
    "dat_primeira_sessao": "2026-12-16",
}


def ctx_da_troca(depois_da_primeira):
    return ctx(
        {("POST", "/api/v1/sofia2/pacientes/7/marcacao/"): (200, MARCACAO)},
        etapa="troca_horario",
        campos_fluxo={
            "paciente_hamilton_id": 7,
            "_mensalidade": 31,
            "_opcoes_horario": [OPCAO],
            "_troca_depois_da_primeira_sessao": depois_da_primeira,
            "_etapa_antes_da_troca": "paciente" if depois_da_primeira else "marcado",
        },
    )


@pytest.mark.asyncio
class TestTroca:
    async def test_volta_ao_horario_sem_encerrar_nada_nem_mandar_o_que_ela_disse(self):
        c = ctx(
            {("GET", MENSALIDADE): (200, mensalidade()), ("POST", TROCA): (200, TROCOU)},
            campos_fluxo={"paciente_hamilton_id": 7, "_rodadas_horario": 3},
        )
        efeito = await modo_paciente.iniciar_troca(c, {"quer_diferente": " alguém mais direto "})
        assert c.hamilton.pedidos == [("GET", MENSALIDADE, None), ("POST", TROCA, {})]
        assert textos_das(efeito) == [textos()["horario.disponibilidade"].bolhas[0]]
        assert efeito.nova_etapa == "troca_horario" and efeito.chamar_coordenadora is None
        campos = c.estado.campos_fluxo
        assert campos["o_que_quer_diferente"] == "alguém mais direto"
        assert (campos["clinica"], campos["faixa"], campos["_mensalidade"]) == ("clinica_escola", 200, 31)
        assert (campos["_terapeuta_anterior"], campos["_rodadas_horario"]) == (4, 0)
        assert campos["_etapa_antes_da_troca"] == "paciente"

    async def test_sem_clinica_na_mensalidade_fica_a_da_venda(self):
        c = ctx(
            {
                ("GET", MENSALIDADE): (200, mensalidade(clinica=None, faixa=None)),
                ("POST", TROCA): (200, TROCOU),
            },
            campos_fluxo={"paciente_hamilton_id": 7, "clinica": "clinica_allos"},
        )
        await modo_paciente.iniciar_troca(c, {})
        assert c.estado.campos_fluxo["clinica"] == "clinica_allos"
        assert "faixa" not in c.estado.campos_fluxo

    async def test_ficha_do_reconhecimento(self):
        c = ctx(
            {("GET", MENSALIDADE): (200, mensalidade()), ("POST", TROCA): (200, TROCOU)},
            para_quem=None,
            campos_fluxo={},
            fichas=[{"id": 2, "em_atendimento": False}, {"id": 7, "em_atendimento": True}],
        )
        efeito = await modo_paciente.iniciar_troca(c, {})
        assert c.estado.campos_fluxo["paciente_hamilton_id"] == 7
        assert textos_das(efeito) == [textos()["horario.disponibilidade"].bolhas[0]]

    async def test_duas_fichas_em_atendimento_chama_a_coordenadora_sem_mexer_no_hamilton(self):
        c = ctx(
            {},
            campos_fluxo={},
            fichas=[{"id": 2, "em_atendimento": True}, {"id": 7, "em_atendimento": True}],
        )
        efeito = await modo_paciente.iniciar_troca(c, {})
        assert efeito.chamar_coordenadora[0] == "outro" and c.hamilton.pedidos == []

    async def test_hamilton_fora_na_leitura_nao_pede_a_troca(self):
        c = ctx({("GET", MENSALIDADE): HamiltonError("fora")})
        efeito = await modo_paciente.iniciar_troca(c, {})
        assert efeito.chamar_coordenadora == (
            "outro",
            "pediu para trocar de terapeuta, e o Hamilton não respondeu como esperado",
        )
        assert [p[0] for p in c.hamilton.pedidos] == ["GET"]

    async def test_marcado_depois_da_primeira_sessao_volta_ao_modo_paciente_e_avisa(self):
        c = ctx_da_troca(depois_da_primeira=True)
        efeito = await modo_paciente.FERRAMENTAS_TROCA["como_botao"].executar(c, {"botao": "Quarta, 15h"})
        assert efeito.nova_etapa == "paciente"
        assert efeito.chamar_coordenadora[0] == "troca_de_terapeuta"
        assert "registrar_disponibilidade" in modo_paciente.FERRAMENTAS_TROCA

    async def test_marcado_antes_da_primeira_sessao_fica_em_marcado(self):
        c = ctx_da_troca(depois_da_primeira=False)
        efeito = await modo_paciente.FERRAMENTAS_TROCA["como_botao"].executar(c, {"botao": "Quarta, 15h"})
        assert efeito.nova_etapa == "marcado"
        assert efeito.chamar_coordenadora[0] == "troca_de_terapeuta"

    async def test_desistir_limpa_o_pedido_e_volta_para_onde_estava(self):
        c = ctx_da_troca(depois_da_primeira=False)
        c.hamilton.respostas[("DELETE", TROCA)] = (200, {})
        efeito = await modo_paciente.FERRAMENTAS_TROCA["desistir"].executar(c, {})
        assert efeito.nova_etapa == "marcado" and efeito.chamar_coordenadora is None
        assert c.hamilton.pedidos == [("DELETE", TROCA, None)]

    async def test_desistir_com_hamilton_fora_avisa_e_volta_mesmo_assim(self):
        c = ctx_da_troca(depois_da_primeira=True)
        c.hamilton.respostas[("DELETE", TROCA)] = HamiltonError("fora")
        efeito = await modo_paciente.FERRAMENTAS_TROCA["desistir"].executar(c, {})
        assert efeito.nova_etapa == "paciente"
        assert efeito.chamar_coordenadora[0] == "outro"


def test_ferramentas_e_prompts_do_contrato():
    assert set(modo_paciente.FERRAMENTAS) == {
        "iniciar_troca",
        "enviar_segunda_via",
        "trocar_forma_pagamento",
        "conferir_pagamento",
        "enviar_valores",
    }
    for nome, ferramenta in modo_paciente.FERRAMENTAS.items():
        assert ferramenta.schema["function"]["name"] == nome
    prompts = carregar_prompts("https://exemplo")
    assert all(prompt in prompts for prompt, _ in modo_paciente.ETAPAS.values())
