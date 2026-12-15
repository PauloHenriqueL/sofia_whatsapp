"""Sofia-2: um turno completo (etapa, modelo, ferramentas, falas) e o gancho no webhook."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Escalada
from app.routers import webhook
from app.services import config_negocio, escalation
from app.services.hamilton_client import HamiltonError
from app.services.llm_client import LLMError, LLMResposta, ToolCall
from app.sofia2 import estado as est
from app.sofia2 import horario, turno
from app.sofia2.efeito import Contexto
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos
from tests.test_sofia2_chamada import PERFIL

HOJE = datetime(2026, 12, 15, 10, tzinfo=FUSO)
NUMERO = "5531900000001"


class LLMFalso:
    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.chamadas = []

    async def gerar_resposta(self, historico, tools=None, system_prompt=None, **_):
        self.chamadas.append(
            {
                "historico": historico,
                "tools": [t["function"]["name"] for t in tools or []],
                "system": system_prompt,
            }
        )
        resposta = self.respostas.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


class HamiltonFalso:
    async def perfis_terapeutas(self):
        return [PERFIL]

    async def horarios_livres(self):
        return [
            {"terapeuta_id": 1, "horarios": [{"dia_semana": 2, "hora_inicio": "15:00"}]}
        ]


class HamiltonFora:
    async def perfis_terapeutas(self):
        raise HamiltonError("fora")


def ferramenta(nome_da_ferramenta, **argumentos):
    return LLMResposta(
        tool_calls=[ToolCall(id="1", name=nome_da_ferramenta, arguments=argumentos)]
    )


@pytest_asyncio.fixture
async def ctx(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        conversa = Conversa(numero_whatsapp=NUMERO)
        s.add(conversa)
        await s.commit()
        estado = await est.obter_ou_criar(s, conversa.id)
        with patch.object(escalation, "alertar_thaina", AsyncMock(return_value=True)):
            yield Contexto(s, conversa, estado, HamiltonFalso())
    await engine.dispose()


async def _escaladas(ctx):
    return (await ctx.session.execute(select(Escalada))).scalars().all()


@pytest.mark.asyncio
class TestCaminho:
    async def test_identificacao_descoberta_horario_e_escolha(self, ctx):
        llm = LLMFalso(
            ferramenta(
                "registrar_identificacao", servico="terapia", para_quem="si", nome="Ana"
            )
        )
        falas = await turno.responder(ctx, llm)
        assert "registrar_identificacao" in llm.chamadas[0]["tools"]
        assert (ctx.estado.fluxo, ctx.estado.etapa) == ("terapia", "descoberta")
        assert falas[0][0] == textos()["descoberta.nota_geral"].bolhas[0]

        llm = LLMFalso(
            ferramenta("registrar_descoberta", motivo="ansiedade"),
            LLMResposta(texto="E o que te trouxe?"),
        )
        assert await turno.responder(ctx, llm) == [("E o que te trouxe?", None)]
        assert "registrar_descoberta" in llm.chamadas[0]["tools"]
        assert llm.chamadas[1]["tools"] == []
        assert ctx.estado.campos_fluxo["motivo"] == "ansiedade"

        llm = LLMFalso(ferramenta("enviar_ponte", texto="Faz sentido começar."))
        falas = await turno.responder(ctx, llm)
        assert falas[0] == ("Faz sentido começar.", None)
        assert ctx.estado.etapa == "horario"

        llm = LLMFalso(
            ferramenta(
                "registrar_disponibilidade",
                disponibilidade=[{"dia_semana": 2, "periodos": ["tarde"]}],
            )
        )
        with patch.object(horario, "agora", return_value=HOJE):
            falas = await turno.responder(ctx, llm)
        assert "Quarta, 15h, a partir de 16/12" in "".join(t for t, _ in falas)
        assert falas[-1][1] == [("hor_0", "Quarta, 15h")]

        llm = LLMFalso(ferramenta("como_botao", botao="Quarta, 15h"))
        falas = await turno.responder(ctx, llm)
        assert falas == [
            (
                "Anotado: Quarta, 15h. Este é um teste: a reserva no Hamilton ainda não está ligada.",
                None,
            )
        ]
        assert ctx.estado.etapa == "marcado"
        assert ctx.estado.campos_fluxo["horario_escolhido"]["hora_inicio"] == "15:00"

    async def test_hamilton_fora_na_busca_chama_a_coordenadora(self, ctx):
        ctx.estado.fluxo, ctx.estado.etapa, ctx.hamilton = (
            "terapia",
            "horario",
            HamiltonFora(),
        )
        llm = LLMFalso(ferramenta("registrar_disponibilidade", disponibilidade=[]))
        assert await turno.responder(ctx, llm) == [(escalation.aviso_passei(), None)]
        assert [e.motivo for e in await _escaladas(ctx)] == ["outro"]


@pytest.mark.asyncio
class TestCoordenadora:
    async def test_chamar_coordenadora_com_motivo_de_fora_vira_outro(self, ctx):
        llm = LLMFalso(
            ferramenta("chamar_coordenadora", motivo="preco_alto", resumo="acha caro")
        )
        assert await turno.responder(ctx, llm) == [(escalation.aviso_passei(), None)]
        (escalada,) = await _escaladas(ctx)
        assert (escalada.motivo, escalada.contexto) == (
            "outro",
            "preco_alto: acha caro",
        )
        assert ctx.estado.na_coordenadora_desde is not None
        escalation.alertar_thaina.assert_awaited_once()
        assert await turno.responder(ctx, LLMFalso()) == []

    async def test_crise_manda_o_texto_fixo_e_passa_a_conversa(self, ctx):
        llm = LLMFalso(ferramenta("acionar_crise", trecho="não aguento mais"))
        falas = await turno.responder(ctx, llm)
        assert [t for t, _ in falas] == list(textos()["crise.pessoa"].bolhas)
        (escalada,) = await _escaladas(ctx)
        assert (escalada.motivo, escalada.contexto) == ("crise", "não aguento mais")
        assert ctx.estado.na_coordenadora_desde is not None

    async def test_falha_do_modelo_vai_para_a_equipe(self, ctx):
        falas = await turno.responder(ctx, LLMFalso(LLMError("fora")))
        assert falas == [(escalation.escalada_fallback(), None)]
        assert [e.motivo for e in await _escaladas(ctx)] == ["falha_ia"]


@pytest.mark.asyncio
class TestGancho:
    @pytest.fixture(autouse=True)
    def _lista(self):
        config_negocio._cache["numeros_sofia2"] = "(31) 90000-0001"
        yield
        config_negocio._cache["numeros_sofia2"] = ""

    async def test_so_o_numero_da_lista_passa_pela_sofia2(self, ctx):
        with (
            patch.object(
                webhook, "processar_turno_bot", AsyncMock(return_value=None)
            ) as antiga,
            patch.object(
                turno, "responder", AsyncMock(return_value=[("Oi", None)])
            ) as nova,
            patch.object(webhook, "_enviar_em_bolhas", AsyncMock()) as enviar,
            patch.object(webhook.llm_client, "get_llm_client"),
            patch.object(webhook.hamilton_client, "get_hamilton_client"),
        ):
            await webhook._responder_turno(ctx.session, ctx.conversa, "5531988887777")
            nova.assert_not_awaited()
            antiga.assert_awaited_once()

            await webhook._responder_turno(ctx.session, ctx.conversa, NUMERO)
            nova.assert_awaited_once()
            antiga.assert_awaited_once()
            enviar.assert_awaited_once_with(
                ctx.session, ctx.conversa, NUMERO, "Oi", botoes=None
            )
