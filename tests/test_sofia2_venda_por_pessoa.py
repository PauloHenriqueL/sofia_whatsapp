"""Sofia-2, o que vale por pessoa e o recomeço da venda (testes.md T4.6, T4.7 e T4.17)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem
from app.services import escalation
from app.services.hamilton_client import HamiltonError
from app.services.llm_client import LLMResposta
from app.sofia2 import aviso_decisao, identificacao_descoberta, objecoes, turno
from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto
from app.sofia2.identificacao_descoberta import CAMPOS_DA_PESSOA, SI, recomecar_venda
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos

DIA = datetime(2026, 12, 15, 10, tzinfo=FUSO)
FORA = {"botao": "Opções fora da Allos"}


def _estado(**campos) -> EstadoConversa:
    return EstadoConversa(
        fluxo="terapia",
        etapa="decisao",
        para_quem=SI,
        nome="Ana",
        modo="venda",
        notas=[],
        pendencias=[],
        fichas=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )


def _ctx(**campos) -> Contexto:
    return Contexto(
        session=None, conversa=None, estado=_estado(**campos), hamilton=None
    )


@pytest.fixture
def no_dia(monkeypatch):
    """O relógio do valor visto, que dá para adiantar com `no_dia(dias)`."""

    def mover(dias=0):
        monkeypatch.setattr(
            identificacao_descoberta, "agora", lambda: DIA + timedelta(days=dias)
        )

    mover()
    return mover


@pytest.fixture
def painel_mudado(monkeypatch):
    """Troca, no painel, o valor da Clínica Allos nos textos de preço."""

    def mudar():
        mudados = {
            n: replace(t, bolhas=tuple(b.replace("R$ 500", "R$ 600") for b in t.bolhas))
            for n, t in textos().items()
        }
        monkeypatch.setattr(identificacao_descoberta, "textos", lambda: mudados)

    return mudar


@pytest_asyncio.fixture
async def banco(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        conversa = Conversa(numero_whatsapp="5531900000002")
        s.add(conversa)
        await s.commit()
        yield s, conversa
    await engine.dispose()


async def _recebida(session, conversa, criada_em: datetime) -> None:
    session.add(
        Mensagem(
            conversa_id=conversa.id,
            direcao="recebida",
            origem="paciente",
            tipo="texto",
            texto="oi",
            criada_em=criada_em.astimezone(UTC),  # o SQLite guarda sem fuso
        )
    )
    await session.flush()


@pytest.mark.asyncio
class TestT46FraseDoTrabalho:
    @pytest.mark.parametrize("ouvidas", [0, 1])
    async def test_com_zero_ou_uma_sai_com_a_frase_e_soma_um(self, ouvidas):
        ctx = _ctx(_frase_do_trabalho=ouvidas)
        efeito = await aviso_decisao.como_botao_decisao(ctx, FORA)
        assert efeito.falas[0][0] == textos()["fora.motivo"].bolhas[0]
        assert ctx.estado.campos_fluxo["_frase_do_trabalho"] == ouvidas + 1

    async def test_a_decisao_leva_as_objecoes(self):
        ctx = _ctx()
        efeito = await aviso_decisao.como_botao_decisao(ctx, FORA)
        assert efeito.nova_etapa == "objecoes"
        assert ctx.estado.campos_fluxo["_ouviu_fora"] is True

    async def test_a_conta_atravessa_as_vendas(self):
        ctx = _ctx(_frase_do_trabalho=1)
        await aviso_decisao.como_botao_decisao(ctx, FORA)
        recomecar_venda(ctx.estado)
        ctx.estado.etapa = "decisao"
        efeito = await aviso_decisao.como_botao_decisao(ctx, FORA)
        assert efeito.falas[0][0] == textos()["fora.motivo_sem_frase"].bolhas[0]
        assert ctx.estado.campos_fluxo["_frase_do_trabalho"] == 2

    async def test_toque_logo_depois_do_lembrete_sai_sem_a_frase(self, banco):
        session, conversa = banco
        estado = await est.obter_ou_criar(session, conversa.id)
        estado.fluxo, estado.etapa, estado.para_quem = "terapia", "objecoes", SI
        await _recebida(session, conversa, DIA - timedelta(hours=23))
        est.registrar_campos(
            estado, _frase_do_trabalho=1, _frase_acabou_de_sair=DIA.isoformat()
        )
        await _recebida(session, conversa, DIA + timedelta(minutes=5))  # o toque
        efeito = await objecoes.como_botao(
            Contexto(session, conversa, estado, None), FORA
        )
        assert efeito.falas[0][0] == textos()["fora.motivo_sem_frase"].bolhas[0]
        assert estado.campos_fluxo["_frase_do_trabalho"] == 1
        assert estado.campos_fluxo["_frase_acabou_de_sair"] is None

    async def test_outra_mensagem_no_meio_invalida_a_marca(self, banco):
        session, conversa = banco
        estado = await est.obter_ou_criar(session, conversa.id)
        estado.fluxo, estado.etapa, estado.para_quem = "terapia", "objecoes", SI
        est.registrar_campos(
            estado, _frase_do_trabalho=1, _frase_acabou_de_sair=DIA.isoformat()
        )
        await _recebida(session, conversa, DIA + timedelta(minutes=1))
        await _recebida(session, conversa, DIA + timedelta(minutes=5))  # o toque
        efeito = await objecoes.como_botao(
            Contexto(session, conversa, estado, None), FORA
        )
        assert efeito.falas[0][0] == textos()["fora.motivo"].bolhas[0]
        assert estado.campos_fluxo["_frase_do_trabalho"] == 2


@pytest.mark.asyncio
class TestT47ValorVisto:
    async def test_painel_mudado_entre_o_primeiro_e_o_segundo_texto(
        self, no_dia, painel_mudado
    ):
        ctx = _ctx()
        await identificacao_descoberta.enviar_mensagem_preco(ctx, {})
        painel_mudado()
        no_dia(30)
        efeito = await aviso_decisao.ver_opcoes(ctx, {})
        assert "R$ 500" in efeito.falas[0][0]
        assert "R$ 600" not in efeito.falas[0][0]

    async def test_me_relembra_repete_os_mesmos_valores(self, no_dia, painel_mudado):
        ctx = _ctx()
        primeira = (await aviso_decisao.ver_opcoes(ctx, {})).falas[0]
        painel_mudado()
        no_dia(59)
        relembra = await objecoes.como_botao(ctx, {"botao": "Me relembra"})
        assert relembra.falas == [primeira]

    async def test_no_dia_61_vale_o_painel_com_a_decisao_de_novo(
        self, no_dia, painel_mudado
    ):
        ctx = _ctx()
        await aviso_decisao.ver_opcoes(ctx, {})
        painel_mudado()
        no_dia(61)
        efeito = await objecoes.enviar_valores(ctx, {})
        texto, botoes = efeito.falas[0]
        assert "R$ 600" in texto
        assert [b for b, _ in botoes] == list(textos()["decisao.escolha"].botoes)
        assert (
            ctx.estado.campos_fluxo["_valores_vistos"]["em"]
            == (DIA + timedelta(days=61)).isoformat()
        )

    async def test_a_faixa_sai_da_copia_com_o_valor(self, no_dia):
        estado = _estado()
        texto = identificacao_descoberta.texto_de_preco(
            estado, "preco.valores_faixa", {"faixa": 200, "sessão da faixa": "50"}
        )
        assert "R$ 200" in texto and "R$ 50" in texto and "{{" not in texto


class HamiltonVinculo:
    def __init__(self, vinculo=None, erro=False):
        self.vinculo, self.erro = vinculo, erro

    async def _ler_sofia2(self, rota, params=None):
        if self.erro:
            raise HamiltonError("fora")
        return self.vinculo


def _paciente(hamilton) -> Contexto:
    estado = _estado(paciente_hamilton_id=7)
    estado.etapa, estado.modo = "paciente", "paciente"
    return Contexto(session=None, conversa=None, estado=estado, hamilton=hamilton)


def _quebra(tipo, terapeuta=None):
    return {
        "terapeuta_atual": terapeuta,
        "houve_quebra": True,
        "ultima_quebra": {"tipo": tipo, "momento": "", "em": "2026-12-01"},
    }


@pytest.mark.asyncio
class TestT417RecomecoDaVenda:
    async def test_devolucao_encerra(self):
        ctx = _ctx(venda_encerrada_por="devolucao")
        ctx.estado.etapa = "horario"
        assert await turno._venda_encerrada(ctx) == "devolucao"

    async def test_fim_do_vinculo_encerra(self):
        ctx = _paciente(HamiltonVinculo(_quebra("Desistência")))
        assert await turno._venda_encerrada(ctx) == "fim_do_vinculo"

    async def test_reencaminhamento_nao_encerra(self):
        ctx = _paciente(HamiltonVinculo(_quebra(turno.QUEBRA_REENCAMINHAMENTO)))
        assert await turno._venda_encerrada(ctx) is None

    async def test_com_terapeuta_atual_nao_encerra(self):
        ctx = _paciente(HamiltonVinculo(_quebra("Desistência", terapeuta="Bia")))
        assert await turno._venda_encerrada(ctx) is None

    async def test_hamilton_fora_nao_encerra(self):
        assert (
            await turno._venda_encerrada(_paciente(HamiltonVinculo(erro=True))) is None
        )

    def test_nenhum_campo_da_venda_anterior_sobra(self):
        da_pessoa = {
            "motivo": "ansiedade",
            "formulacao": "medo de falar em público",
            "_frase_do_trabalho": 2,
            "_valores_vistos": {"em": DIA.isoformat()},
            "_escolha_aviso": {"botao": "Pode perguntar"},
            "aviso_60_dias": True,
            "paciente_hamilton_id": 7,
            "nome_completo": "Ana Teste",
        }
        da_venda = {
            "objecoes": ["preco"],
            "argumentos_usados": ["sem_lucro"],
            "_pitch_feito": True,
            "_ouviu_fora": True,
            "_frase_acabou_de_sair": DIA.isoformat(),
            "clinica": "clinica_escola",
            "faixa": 200,
            "fila": {"faixa": 200, "desde": DIA.isoformat()},
            "_retomadas_decisao": 1,
            "_pendencia_pagou_em": DIA.isoformat(),
            "_reconferir_pagamento_em": DIA.isoformat(),
            "menor_de_idade": True,
            "marcacao": {"primeiro_nome": "Bia"},
            "pagamento": "confirmado",
            "venda_encerrada_por": "devolucao",
        }
        estado = _estado(**da_pessoa, **da_venda)
        estado.modo, estado.nao_vai_seguir_em, estado.retomada_em = "paciente", DIA, DIA
        recomecar_venda(estado)
        assert estado.campos_fluxo == da_pessoa
        assert set(estado.campos_fluxo) <= CAMPOS_DA_PESSOA
        assert (estado.modo, estado.nao_vai_seguir_em, estado.retomada_em) == (
            "venda",
            None,
            None,
        )

    async def test_a_mensagem_seguinte_volta_a_identificacao(self, banco):
        session, conversa = banco
        estado = await est.obter_ou_criar(session, conversa.id)
        estado.fluxo, estado.etapa, estado.para_quem = "terapia", "horario", SI
        est.registrar_campos(
            estado,
            _reconhecido=True,
            motivo="ansiedade",
            _pitch_feito=True,
            argumentos_usados=["sem_lucro"],
            venda_encerrada_por="devolucao",
        )

        class LLM:
            system = None

            async def gerar_resposta(
                self, historico, tools=None, system_prompt=None, **_
            ):
                LLM.system = system_prompt
                return LLMResposta(texto="Oi, Ana! Ainda é isso que te traz?")

        with patch.object(escalation, "alertar_thaina", AsyncMock(return_value=True)):
            await turno.responder(Contexto(session, conversa, estado, None), LLM())
        assert (estado.fluxo, estado.etapa) == (None, None)
        assert "_pitch_feito" not in estado.campos_fluxo
        assert "argumentos_usados" not in estado.campos_fluxo
        assert "venda_encerrada_por" not in estado.campos_fluxo
        assert estado.campos_fluxo["motivo"] == "ansiedade"
