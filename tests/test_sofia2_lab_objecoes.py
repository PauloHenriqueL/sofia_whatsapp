"""Sofia-2, objeções (testes.md T4.5 e T4.6): banco de argumentos, "E" do começo, pitch do
valor e a frase do trabalho."""

import pytest

from app.sofia2 import objecoes
from app.sofia2.efeito import Contexto
from app.sofia2.identificacao_descoberta import OUTRA, SI
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

LINKS = {
    "link_tabela_honorarios": "https://tabela.exemplo",
    "link_crp": "https://crp.exemplo",
}


class Sessao:
    """Só o que `estado.registrar_evento` usa."""

    def __init__(self):
        self.eventos = []

    def add(self, evento):
        self.eventos.append(evento)

    async def flush(self):
        pass


def _ctx(para_quem=SI, **campos) -> Contexto:
    estado = EstadoConversa(
        fluxo="terapia",
        etapa="objecoes",
        para_quem=para_quem,
        nome="Ana",
        notas=[],
        pendencias=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )
    return Contexto(session=Sessao(), conversa=None, estado=estado, hamilton=None)


@pytest.fixture
def sem_links(monkeypatch):
    monkeypatch.setattr(objecoes.config_negocio, "valores", lambda: {})


@pytest.fixture
def com_links(monkeypatch):
    monkeypatch.setattr(objecoes.config_negocio, "valores", lambda: LINKS)


def _ids(estado) -> set[str]:
    return {a.id for a in objecoes._disponiveis(estado)}


async def _usar(ctx, ident, **extra):
    return await objecoes.FERRAMENTAS_OBJECOES["usar_argumento"].executar(
        ctx, {"id": ident, **extra}
    )


class TestArgumentosDisponiveis:
    def test_so_os_nao_usados_e_que_valem_para_a_pessoa(self, sem_links):
        ctx = _ctx(argumentos_usados=["sem_lucro"])
        ids = _ids(ctx.estado)
        assert "sem_lucro" not in ids
        assert objecoes.NUNCA_AO_MODELO.isdisjoint(ids)
        assert "escolha_pelo_que_contou" not in ids  # sem descoberta
        assert "tabela_honorarios" not in ids  # sem o link no painel
        texto = objecoes.argumentos_disponiveis(ctx.estado)
        assert "`sem_lucro`" not in texto
        assert "`acompanhamento`" in texto

    def test_com_descoberta_e_link_entram(self, com_links):
        ids = _ids(_ctx(motivo="ansiedade").estado)
        assert {"escolha_pelo_que_contou", "tabela_honorarios"} <= ids

    def test_caminho_do_valor_tira_o_que_leva_a_clinica_allos(self, com_links):
        ids = _ids(_ctx(_caminho_do_valor=True).estado)
        assert objecoes.LEVAM_A_CLINICA_ALLOS.isdisjoint(ids)

    def test_pitch_feito_vai_escrito_ao_modelo(self, sem_links):
        texto = objecoes.argumentos_disponiveis(_ctx(_pitch_feito=True).estado)
        assert texto.endswith("O pitch do valor já aconteceu nesta conversa.")


class TestUsarArgumento:
    async def test_argumento_usado_nao_sai_de_novo(self, sem_links):
        ctx = _ctx()
        primeiro = await _usar(ctx, "sem_lucro")
        assert len(primeiro.falas) == 1
        segundo = await _usar(ctx, "sem_lucro")
        assert segundo.falas == []
        assert segundo.nota_ao_modelo
        assert ctx.estado.campos_fluxo["argumentos_usados"] == ["sem_lucro"]

    async def test_e_do_comeco_sai_quando_o_argumento_vem_sozinho(self, sem_links):
        efeito = await _usar(_ctx(aviso_60_dias=True), "acompanhamento")
        assert efeito.falas[0][0].startswith("A gente acompanha de perto")

    async def test_e_do_comeco_fica_logo_depois_de_outro_argumento(self, sem_links):
        ctx = _ctx(aviso_60_dias=True)
        await _usar(ctx, "sem_lucro")
        efeito = await _usar(ctx, "acompanhamento")
        assert efeito.falas[0][0].startswith("E a gente acompanha de perto")

    async def test_sem_o_aviso_dos_60_dias_sai_a_versao_sem_o_contato(self, sem_links):
        efeito = await _usar(_ctx(), "acompanhamento")
        assert "dois meses" not in efeito.falas[0][0]

    async def test_argumento_grava_o_evento_com_a_ultima_objecao(self, sem_links):
        ctx = _ctx(objecoes=["preco"])
        await _usar(ctx, "sem_lucro")
        assert ctx.session.eventos[-1].dados == {
            "argumento": "sem_lucro",
            "objecao": "preco",
        }


class TestPitchDoValor:
    async def _pitch(self, ctx, trecho="a insônia"):
        return await objecoes.FERRAMENTAS_OBJECOES["pitch_do_valor"].executar(
            ctx, {"trecho": trecho}
        )

    async def test_quatro_bolhas_com_o_fechamento(self, com_links):
        ctx = _ctx(motivo="insônia")
        efeito = await self._pitch(ctx)
        assert len(efeito.falas) == 4
        assert "a insônia já tá te custando" in efeito.falas[0][0]
        assert [titulo for _, titulo in efeito.falas[-1][1]] == [
            "Clínica-escola",
            "Quero outras opções",
        ]
        assert ctx.estado.campos_fluxo["argumentos_usados"] == [
            "custo_de_nao_fazer",
            "quem_paga_valoriza",
            "tabela_honorarios",
        ]
        assert ctx.estado.campos_fluxo["_pitch_feito"] is True

    async def test_tres_bolhas_quando_a_tabela_ja_saiu_solta(self, com_links):
        efeito = await self._pitch(
            _ctx(motivo="insônia", argumentos_usados=["tabela_honorarios"])
        )
        assert len(efeito.falas) == 3

    async def test_no_maximo_tres_argumentos(self, com_links):
        ctx = _ctx(motivo="insônia")
        await self._pitch(ctx)
        assert len(ctx.estado.campos_fluxo["argumentos_usados"]) <= 3

    async def test_uma_vez_por_conversa(self, com_links):
        ctx = _ctx(motivo="insônia")
        await self._pitch(ctx)
        usados = list(ctx.estado.campos_fluxo["argumentos_usados"])
        segundo = await self._pitch(ctx)
        assert segundo.nova_etapa == "faixas"
        assert segundo.falas[0][0] == textos()["faixas.pergunta"].bolhas[0]
        assert ctx.estado.campos_fluxo["argumentos_usados"] == usados

    async def test_sem_descoberta_fala_do_que_a_trouxe(self, sem_links):
        efeito = await self._pitch(_ctx(), trecho="o divórcio")
        assert "o que te trouxe até aqui" in efeito.falas[0][0]

    async def test_para_outra_pessoa_a_frase_nao_e_sobre_quem_escreve(self, sem_links):
        efeito = await self._pitch(
            _ctx(para_quem=OUTRA, motivo="isolamento"), trecho="o isolamento dela"
        )
        assert "já tá custando hoje" in efeito.falas[0][0]
        assert "te custando" not in efeito.falas[0][0]


class TestFraseDoTrabalho:
    async def _fechar(self, ctx):
        return await objecoes.FERRAMENTAS_OBJECOES["fechar_pitch"].executar(ctx, {})

    @pytest.mark.parametrize("ouvidas", [0, 1])
    async def test_com_zero_ou_uma_sai_com_a_frase_e_soma_um(self, sem_links, ouvidas):
        ctx = _ctx(_frase_do_trabalho=ouvidas)
        efeito = await self._fechar(ctx)
        assert efeito.falas[0][0] == textos()["valor.fechamento_com_frase"].bolhas[0]
        assert ctx.estado.campos_fluxo["_frase_do_trabalho"] == ouvidas + 1

    async def test_com_duas_sai_sem_a_frase(self, sem_links):
        ctx = _ctx(_frase_do_trabalho=2)
        efeito = await self._fechar(ctx)
        assert efeito.falas[0][0] == textos()["valor.fechamento"].bolhas[0]
        assert ctx.estado.campos_fluxo["_frase_do_trabalho"] == 2

    async def test_quem_passou_por_opcoes_fora_nao_ouve_de_novo(self, sem_links):
        efeito = await self._fechar(_ctx(_ouviu_fora=True))
        assert efeito.falas[0][0] == textos()["valor.fechamento"].bolhas[0]

    async def test_opcoes_fora_com_duas_vezes_sai_sem_a_frase(self, sem_links):
        ctx = _ctx(_frase_do_trabalho=2)
        efeito = await objecoes.FERRAMENTAS_OBJECOES["como_botao"].executar(
            ctx, {"botao": objecoes.FORA}
        )
        assert efeito.falas[0][0] == textos()["fora.motivo_sem_frase"].bolhas[0]

    async def test_fechar_de_novo_nao_repete_o_fechamento(self, sem_links):
        ctx = _ctx()
        await self._fechar(ctx)
        efeito = await self._fechar(ctx)
        assert efeito.falas == []
        assert efeito.nota_ao_modelo
