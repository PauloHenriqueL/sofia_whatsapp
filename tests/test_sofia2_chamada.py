from datetime import date, datetime
from unittest.mock import patch

import pytest

from app.sofia2 import horario
from app.sofia2.chamada import ferramentas, montar_system
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import FUSO
from app.sofia2.textos import carregar_fatos, carregar_prompts


def _estado(**campos) -> EstadoConversa:
    return EstadoConversa(
        fluxo="terapia",
        etapa="horario",
        nome="Ana",
        notas=[],
        pendencias=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )


def _nomes(lista):
    return [f["function"]["name"] for f in lista]


class TestMontagem:
    def test_ordem_das_partes_e_sem_valores(self):
        prompts = carregar_prompts("https://exemplo.test")
        texto = montar_system(
            prompts,
            carregar_fatos(),
            _estado(clinica="clinica_escola"),
            "terapia/pagamento-dados-horario",
        )
        voz, voz_fluxo, etapa = (
            prompts[k]
            for k in (
                "nucleo/voz",
                "terapia/voz-da-terapia",
                "terapia/pagamento-dados-horario",
            )
        )
        assert texto.index(voz) < texto.index(voz_fluxo) < texto.index(etapa)
        assert (
            texto.index(etapa)
            < texto.index("## Fatos da Allos")
            < texto.index("## Estado da conversa")
        )
        assert "- nome: Ana" in texto
        assert "Argumentos" not in texto
        assert "{{link_detalhes}}" not in texto

    def test_argumentos_so_quando_vem(self):
        prompts = carregar_prompts("x")
        texto = montar_system(
            prompts, "fatos", _estado(), "terapia/objecoes", argumentos="- vinculo"
        )
        assert "## Argumentos disponíveis\n\n- vinculo" in texto

    def test_ferramentas_gerais_sempre_e_da_venda_so_na_venda(self):
        gerais = ["acionar_crise", "chamar_coordenadora", "registrar_pedido_dados"]
        assert _nomes(ferramentas([], venda=False)) == gerais
        assert _nomes(ferramentas([horario.FERRAMENTA], venda=True)) == [
            *gerais,
            "programar_retomada",
            "mudar_caminho",
            "registrar_disponibilidade",
        ]


PERFIL = {
    "terapeuta_id": 1,
    "homem_mulher": "F",
    "abordagem": "TCC",
    "atende_presencial": False,
    "atende_clinica_allos": False,
    "nao_atende": [],
    "prioridade": True,
    "poucos_horarios": False,
    "novato": False,
    "pacientes_max": 8,
    "casos_atuais": 2,
}


class ClienteFalso:
    def __init__(self, horarios):
        self._horarios = horarios

    async def perfis_terapeutas(self):
        return [PERFIL]

    async def horarios_livres(self):
        return [{"terapeuta_id": 1, "horarios": self._horarios}]


# Terça, 15/12/2026
HOJE = datetime(2026, 12, 15, 10, tzinfo=FUSO)


@pytest.mark.asyncio
class TestRegistrarDisponibilidade:
    async def test_lista_com_datas_e_botoes(self):
        estado = _estado()
        cliente = ClienteFalso(
            [
                {"dia_semana": 2, "hora_inicio": "15:00"},
                {"dia_semana": 3, "hora_inicio": "19:30"},
            ]
        )
        with patch.object(horario, "agora", return_value=HOJE):
            busca = await horario.registrar_disponibilidade(
                cliente,
                estado,
                [
                    {"dia_semana": 2, "periodos": ["tarde"]},
                    {"dia_semana": 3, "periodos": ["noite"]},
                ],
            )
        assert busca.botoes == ("Quarta, 15h", "Quinta, 19h30")
        assert (
            "1. Quarta, 15h, a partir de 16/12\n2. Quinta, 19h30, a partir de 17/12\n"
            in busca.bolhas[0]
        )
        assert "Sábado" not in busca.bolhas[0]
        assert estado.campos_fluxo["_rodadas_horario"] == 1
        assert not busca.chamar_coordenadora

    async def test_comeca_mais_adiante_empurra_a_primeira_data(self):
        estado = _estado(comeca_a_partir_de="2027-01-10")
        with patch.object(horario, "agora", return_value=HOJE):
            busca = await horario.registrar_disponibilidade(
                ClienteFalso([{"dia_semana": 2, "hora_inicio": "15:00"}]),
                estado,
                [{"dia_semana": 2, "periodos": ["tarde"]}],
            )
        assert busca.opcoes[0]["primeira_data"] == date(2027, 1, 13)

    async def test_busca_vazia_conta_e_a_terceira_chama_a_coordenadora(self):
        estado = _estado()
        cliente = ClienteFalso([{"dia_semana": 2, "hora_inicio": "15:00"}])
        manha_de_segunda = [{"dia_semana": 0, "periodos": ["manha"]}]
        with patch.object(horario, "agora", return_value=HOJE):
            primeira = await horario.registrar_disponibilidade(
                cliente, estado, manha_de_segunda
            )
            await horario.registrar_disponibilidade(cliente, estado, manha_de_segunda)
            terceira = await horario.registrar_disponibilidade(
                cliente, estado, manha_de_segunda
            )
        assert primeira.bolhas == () and not primeira.chamar_coordenadora
        assert terceira.chamar_coordenadora

    async def test_quarta_busca_depois_de_tres_listas_vai_a_coordenadora(self):
        estado = _estado(_rodadas_horario=3)
        busca = await horario.registrar_disponibilidade(ClienteFalso([]), estado, [])
        assert busca.chamar_coordenadora
