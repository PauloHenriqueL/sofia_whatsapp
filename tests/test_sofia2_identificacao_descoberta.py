from datetime import datetime

import pytest

from app.sofia2.efeito import Contexto
from app.sofia2.identificacao_descoberta import (
    FERRAMENTAS_DESCOBERTA,
    FERRAMENTAS_IDENTIFICACAO,
    LISTA_DE_NOTAS,
)
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos


def _ctx(para_quem=None, **campos) -> Contexto:
    estado = EstadoConversa(
        fluxo="terapia",
        etapa="descoberta",
        para_quem=para_quem,
        notas=[],
        pendencias=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )
    return Contexto(session=None, conversa=None, estado=estado, hamilton=None)


async def _id(ctx, **argumentos):
    return await FERRAMENTAS_IDENTIFICACAO["registrar_identificacao"].executar(
        ctx, argumentos
    )


async def _desc(ctx, nome, **argumentos):
    return await FERRAMENTAS_DESCOBERTA[nome].executar(ctx, argumentos)


def test_schemas_com_os_nomes_das_ferramentas():
    for ferramentas in (FERRAMENTAS_IDENTIFICACAO, FERRAMENTAS_DESCOBERTA):
        for nome, ferramenta in ferramentas.items():
            assert ferramenta.schema["function"]["name"] == nome
    assert "mudar_caminho" not in FERRAMENTAS_DESCOBERTA


class TestIdentificacao:
    async def test_terapia_para_si_vai_a_descoberta_com_a_nota_geral(self):
        ctx = _ctx()
        efeito = await _id(ctx, servico="terapia", para_quem="si", nome="Ana")
        assert efeito.nova_etapa == ("terapia", "descoberta")
        assert efeito.falas == [
            (textos()["descoberta.nota_geral"].bolhas[0], LISTA_DE_NOTAS)
        ]
        assert (ctx.estado.nome, ctx.estado.para_quem) == ("Ana", "si")

    async def test_terapia_para_outra_pessoa_grava_paciente_e_idade(self):
        ctx = _ctx()
        efeito = await _id(
            ctx,
            servico="terapia",
            para_quem="outra",
            nome="Ana",
            paciente="a sua filha",
            idade=15,
        )
        assert efeito.nova_etapa == ("terapia", "descoberta")
        assert efeito.falas == []
        assert ctx.estado.idade == 15
        assert ctx.estado.campos_fluxo["paciente"] == "a sua filha"

    async def test_para_outra_pessoa_sem_idade_nao_segue(self):
        efeito = await _id(_ctx(), servico="terapia", para_quem="outra", nome="Ana")
        assert efeito.nova_etapa is None
        assert "paciente, idade" in efeito.nota_ao_modelo

    async def test_crianca_menor_de_11_chama_a_coordenadora_uma_vez(self):
        argumentos = dict(
            servico="terapia",
            para_quem="outra",
            nome="Ana",
            paciente="o seu filho",
            idade=8,
        )
        ctx = _ctx()
        efeito = await _id(ctx, **argumentos)
        assert efeito.chamar_coordenadora == ("menor_11", "8")
        assert efeito.nova_etapa is None
        ctx.estado.na_coordenadora_desde = datetime(2026, 12, 15)
        assert (await _id(ctx, **argumentos)).chamar_coordenadora is None

    async def test_menor_procurando_para_si_para_a_venda(self):
        ctx = _ctx()
        efeito = await _id(
            ctx, servico="terapia", para_quem="si", nome="Bia", menor_de_idade=True
        )
        assert efeito.nova_etapa is None
        assert "responsável" in efeito.nota_ao_modelo
        assert ctx.estado.nao_vai_seguir_em is not None
        assert ctx.estado.campos_fluxo["menor_de_idade"] is True

    async def test_quem_volta_sem_mudanca_vai_ao_horario(self):
        efeito = await _id(
            _ctx(motivo="ansiedade no trabalho"),
            servico="terapia",
            para_quem="si",
            nome="Ana",
            mudou=False,
        )
        assert efeito.nova_etapa == "horario"
        assert efeito.falas == [(textos()["horario.disponibilidade"].bolhas[0], None)]

    async def test_quem_volta_sem_descoberta_recomeca_pelo_aviso(self):
        efeito = await _id(
            _ctx(), servico="terapia", para_quem="si", nome="Ana", mudou=False
        )
        assert efeito.nova_etapa == ("terapia", "descoberta")

    @pytest.mark.parametrize("servico", ["neuro", "parceiro"])
    async def test_outros_servicos_vao_para_a_coordenadora(self, servico):
        efeito = await _id(_ctx(), servico=servico, nome="Ana")
        assert efeito.chamar_coordenadora[0] == "outro"
        assert efeito.nova_etapa is None

    async def test_opcoes_e_preco_sao_falas_fixas(self):
        opcoes = await FERRAMENTAS_IDENTIFICACAO["enviar_opcoes"].executar(_ctx(), {})
        texto, botoes = opcoes.falas[0]
        assert texto == textos()["identificacao.opcoes"].bolhas[0]
        assert [titulo for _, titulo in botoes] == [
            "Terapia",
            "Avaliação neuro",
            "Outro assunto",
        ]
        preco = await FERRAMENTAS_IDENTIFICACAO["enviar_mensagem_preco"].executar(
            _ctx(), {}
        )
        assert preco.falas == [
            (textos()["preco.antes_da_apresentacao"].bolhas[0], None)
        ]
        assert preco.nova_etapa is None


class TestDescoberta:
    async def test_registra_campos_e_soma_criterios(self):
        ctx = _ctx("outra", obrigatorio={"presencial": True})
        await _desc(
            ctx,
            "registrar_descoberta",
            motivo="mudou de cidade, CPF 123.456.789-00",
            obrigatorio={"homem_mulher": "F"},
            preferencias={"abordagem": "TCC"},
            comeca_a_partir_de="2027-01-10",
            paciente="a filha, 15 anos, sabe e topa",
            sinais=["pressa"],
            terapia_anterior=None,
        )
        campos = ctx.estado.campos_fluxo
        assert campos["obrigatorio"] == {"presencial": True, "homem_mulher": "F"}
        assert campos["preferencias"] == {"abordagem": "TCC"}
        assert campos["comeca_a_partir_de"] == "2027-01-10"
        assert campos["sobre_o_paciente"] == "a filha, 15 anos, sabe e topa"
        assert "123.456" not in campos["motivo"]
        assert "terapia_anterior" not in campos

    async def test_data_invalida_nao_registra(self):
        ctx = _ctx("si")
        efeito = await _desc(
            ctx,
            "registrar_descoberta",
            motivo="x",
            comeca_a_partir_de="depois das férias",
        )
        assert "AAAA-MM-DD" in efeito.nota_ao_modelo
        assert ctx.estado.campos_fluxo == {}

    @pytest.mark.parametrize("qual", ["geral", "problema"])
    async def test_nota_valida(self, qual):
        ctx = _ctx("si")
        efeito = await _desc(ctx, "registrar_nota", nota=7, qual=qual)
        assert efeito.nota_ao_modelo is None
        assert ctx.estado.campos_fluxo[f"nota_{qual}_antes"] == 7

    @pytest.mark.parametrize(
        ("nota", "qual"),
        [(0, "geral"), (11, "problema"), ("7", "geral"), (5, "outra"), (True, "geral")],
    )
    async def test_nota_invalida_avisa_o_modelo(self, nota, qual):
        ctx = _ctx("si")
        efeito = await _desc(ctx, "registrar_nota", nota=nota, qual=qual)
        assert efeito.nota_ao_modelo
        assert ctx.estado.campos_fluxo == {}

    async def test_confirmar_formulacao_com_botoes(self):
        ctx = _ctx("si")
        efeito = await _desc(ctx, "confirmar_formulacao", texto="Você quer X. É isso?")
        assert efeito.falas == [
            (
                "Você quer X. É isso?",
                [("É isso", "É isso"), ("Não é bem isso", "Não é bem isso")],
            )
        ]
        await _desc(ctx, "confirmar_formulacao", texto="Outra")
        assert ctx.estado.campos_fluxo["_formulacao_proposta"] == "Outra"
        assert ctx.estado.campos_fluxo["_formulacoes_enviadas"] == 2

    async def test_formulacao_para_si_pede_a_nota_do_problema(self):
        ctx = _ctx("si")
        efeito = await _desc(
            ctx, "registrar_formulacao", texto="t", status="confirmada_primeira"
        )
        assert efeito.falas == [
            (textos()["descoberta.nota_problema"].bolhas[0], LISTA_DE_NOTAS)
        ]
        assert ctx.estado.campos_fluxo["formulacao_status"] == "confirmada_primeira"

    async def test_formulacao_para_outra_pessoa_devolve_ao_modelo(self):
        efeito = await _desc(
            _ctx("outra"),
            "registrar_formulacao",
            texto="t",
            status="palavras_da_pessoa",
        )
        assert efeito.falas == []
        assert "enviar_ponte" in efeito.nota_ao_modelo

    async def test_ponte_para_si_marca_aviso_e_pede_disponibilidade(self):
        ctx = _ctx("si")
        efeito = await _desc(ctx, "enviar_ponte", texto="Vou procurar alguém.")
        assert efeito.nova_etapa == "horario"
        assert efeito.falas == [
            ("Vou procurar alguém.", None),
            (textos()["horario.disponibilidade"].bolhas[0], None),
        ]
        assert ctx.estado.campos_fluxo["aviso_60_dias"] is True

    async def test_ponte_para_outra_pessoa_usa_o_paciente(self):
        ctx = _ctx("outra", paciente="a sua filha")
        efeito = await _desc(ctx, "enviar_ponte", texto="Vou procurar.")
        assert "horário de a sua filha" in efeito.falas[1][0]
        assert "aviso_60_dias" not in ctx.estado.campos_fluxo
