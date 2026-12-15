"""Sofia-2, aviso e decisão (testes.md T4.2 e T4.4): a escolha escrita do aviso fica registrada
como o toque, e as duas retomadas da decisão (40 minutos e 23 horas)."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.sofia2 import agendador, aviso_decisao
from app.sofia2.efeito import Contexto
from app.sofia2.identificacao_descoberta import OUTRA, SI
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos

HOJE = datetime(2026, 12, 15, 10, tzinfo=FUSO)


def _estado(etapa="aviso", para_quem=SI, **campos) -> EstadoConversa:
    return EstadoConversa(
        fluxo="terapia",
        etapa=etapa,
        para_quem=para_quem,
        nome="Ana",
        notas=[],
        pendencias=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )


def _ctx(**kwargs) -> Contexto:
    return Contexto(
        session=None, conversa=None, estado=_estado(**kwargs), hamilton=None
    )


async def _escolher(ctx, botao, escrito=None):
    return await aviso_decisao.FERRAMENTAS_AVISO["como_botao"].executar(
        ctx, {"botao": botao, "escrito": escrito}
    )


class TestAviso:
    async def test_escolha_escrita_fica_registrada_como_o_toque(self, monkeypatch):
        monkeypatch.setattr(aviso_decisao, "agora", lambda: HOJE)
        ctx = _ctx()
        efeito = await _escolher(ctx, aviso_decisao.PODE_PERGUNTAR, "pode perguntar")
        assert ctx.estado.campos_fluxo["_escolha_aviso"] == {
            "botao": aviso_decisao.PODE_PERGUNTAR,
            "em": HOJE.isoformat(),
            "versao": aviso_decisao._versao_do_aviso(),
            "escrito": "pode perguntar",
        }
        assert efeito.nova_etapa == "descoberta"
        assert efeito.falas == [
            (textos()["descoberta.nota_geral"].bolhas[0], aviso_decisao.LISTA_DE_NOTAS)
        ]

    async def test_para_outra_pessoa_nao_pede_a_nota(self):
        efeito = await _escolher(
            _ctx(para_quem=OUTRA), aviso_decisao.PODE_PERGUNTAR, "pode"
        )
        assert efeito.falas == []
        assert efeito.nova_etapa == "descoberta"

    async def test_so_pelo_horario_vai_a_apresentacao_sem_descoberta(self):
        ctx = _ctx()
        efeito = await _escolher(ctx, aviso_decisao.SO_PELO_HORARIO, "só o horário")
        assert efeito.nova_etapa == "apresentacao"
        assert efeito.falas[-1][1] == [
            (aviso_decisao.VER_OPCOES, aviso_decisao.VER_OPCOES)
        ]
        assert (
            ctx.estado.campos_fluxo["_escolha_aviso"]["botao"]
            == aviso_decisao.SO_PELO_HORARIO
        )

    async def test_segundo_nao_entendi_passa_ao_modelo(self):
        ctx = _ctx()
        primeiro = await _escolher(ctx, aviso_decisao.NAO_ENTENDI)
        assert primeiro.falas and primeiro.nota_ao_modelo is None
        segundo = await _escolher(ctx, aviso_decisao.NAO_ENTENDI)
        assert segundo.falas == [] and segundo.nota_ao_modelo
        assert "_escolha_aviso" not in ctx.estado.campos_fluxo

    async def test_botao_fora_do_aviso_nao_registra(self):
        ctx = _ctx()
        efeito = await _escolher(ctx, "Clínica Allos")
        assert efeito.nota_ao_modelo and efeito.nova_etapa is None
        assert "_escolha_aviso" not in ctx.estado.campos_fluxo


class TestRetomadasDaDecisao:
    ULTIMA = HOJE

    async def _retomar(self, estado, agora, ultima=None):
        ate = (ultima or self.ULTIMA) + agendador.JANELA_WHATSAPP
        return await agendador._retomar_decisao(
            SimpleNamespace(estado=estado), ate, agora
        )

    async def test_primeira_em_40_minutos(self):
        estado = _estado(etapa="decisao")
        assert await self._retomar(estado, self.ULTIMA + timedelta(minutes=39)) is None
        falas = await self._retomar(estado, self.ULTIMA + agendador.RETOMADA_1)
        assert falas == [agendador._fala("decisao.retomada_1", estado)]
        assert estado.campos_fluxo["_retomadas_decisao"] == 1
        assert await self._retomar(estado, self.ULTIMA + timedelta(hours=2)) is None

    async def test_segunda_na_regra_das_23_horas_e_so_duas(self):
        estado = _estado(etapa="decisao", _retomadas_decisao=1)
        momento = agendador.momento_do_lembrete(self.ULTIMA)
        assert await self._retomar(estado, momento - timedelta(minutes=1)) is None
        falas = await self._retomar(estado, momento)
        assert len(falas) == 1
        assert estado.campos_fluxo["_retomadas_decisao"] == 2
        assert estado.campos_fluxo["_frase_do_trabalho"] == 1  # a versão com a frase
        assert await self._retomar(estado, momento + timedelta(minutes=30)) is None

    async def test_mensagem_da_noite_tem_a_segunda_as_18h(self):
        ultima = datetime(2026, 12, 15, 23, 30, tzinfo=FUSO)
        estado = _estado(etapa="decisao", _retomadas_decisao=1)
        as_18h = datetime(2026, 12, 16, 18, tzinfo=FUSO)
        assert (
            await self._retomar(estado, as_18h - timedelta(minutes=1), ultima) is None
        )
        assert await self._retomar(estado, as_18h, ultima)

    async def test_as_que_faltam_contam_da_nova_mensagem(self):
        estado = _estado(etapa="decisao", _retomadas_decisao=1)
        nova = self.ULTIMA + timedelta(hours=3)
        assert await self._retomar(estado, nova + timedelta(minutes=41), nova) is None
        assert await self._retomar(estado, agendador.momento_do_lembrete(nova), nova)

    @pytest.mark.parametrize(
        "mudanca",
        [
            {"etapa": "objecoes"},
            {"retomada_em": HOJE + timedelta(days=7)},
            {"nao_vai_seguir_em": HOJE},
        ],
    )
    async def test_nao_sai(self, mudanca):
        estado = _estado(etapa="decisao")
        for campo, valor in mudanca.items():
            setattr(estado, campo, valor)
        assert await self._retomar(estado, self.ULTIMA + timedelta(hours=1)) is None

    async def test_com_a_janela_fechada_nao_sai(self):
        estado = _estado(etapa="decisao")
        depois_da_janela = (
            self.ULTIMA + agendador.JANELA_WHATSAPP + timedelta(minutes=1)
        )
        assert await self._retomar(estado, depois_da_janela) is None
