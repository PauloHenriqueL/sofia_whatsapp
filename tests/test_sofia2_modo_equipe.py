"""Sofia-2: modo equipe (respostas às pendências, primeira sessão, férias, coordenadora)."""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem, PedidoFerias
from app.services import escalation
from app.sofia2 import estado as est
from app.sofia2 import modo_equipe as me
from app.sofia2 import relogio
from app.sofia2.efeito import Contexto
from app.sofia2.modelos import EventoFunil
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos

HOJE = datetime(2026, 12, 15, 10, tzinfo=FUSO)
NOITE = datetime(2026, 12, 15, 23, 30, tzinfo=FUSO)
NOVO = {
    "id": 11,
    "tipo": me.PACIENTE_NOVO,
    "quem": "terapeuta",
    "paciente": "Ana",
    "paciente_id": 7,
    "conversa_id": 50,
}
CONFIRMA = {
    "id": 12,
    "tipo": me.CONFIRMACAO,
    "quem": "terapeuta",
    "paciente": "Bia",
    "paciente_id": 8,
    "conversa_id": 51,
    "sessao": "2026-12-14T15:00:00-03:00",
}
MENSAL = {
    "id": 13,
    "tipo": me.MENSALIDADE,
    "quem": "supervisor",
    "paciente": "Caio",
    "paciente_id": 9,
    "conversa_id": 52,
    "cobranca": "pay_teste",
}


class HamiltonFalso:
    """Responde às rotas de pendências; `ja_fechada` simula quem fechou antes."""

    def __init__(self, status=200, ja_fechada=False):
        self.status, self.ja_fechada, self.pedidos = status, ja_fechada, []

    async def terapeuta_por_telefone(self, telefone):
        return {"terapeuta": True, "terapeuta_id": 5, "nome": "Rita Teste"}

    async def _request(self, metodo, rota, json=None):
        self.pedidos.append((metodo, rota, json))
        corpo = {"ja_estava_fechada": self.ja_fechada, "pendencia_id": 99}
        return httpx.Response(self.status, json=corpo)


@pytest_asyncio.fixture
async def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: HOJE)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        conversa = Conversa(numero_whatsapp="5531900000009")
        s.add(conversa)
        await s.commit()
        estado = await est.obter_ou_criar(s, conversa.id)
        estado.modo = "equipe"
        estado.pendencias = [NOVO, CONFIRMA, MENSAL]
        with (
            patch.object(escalation, "alertar_equipe", AsyncMock(return_value=True)),
            patch.object(me.confirmacao, "fechar_pendencias", AsyncMock()),
            patch.object(me.confirmacao, "responder", AsyncMock(return_value=me.Efeito())),
        ):
            yield Contexto(s, conversa, estado, HamiltonFalso())
    await engine.dispose()


def _rotas(ctx):
    return [rota for _, rota, _ in ctx.hamilton.pedidos]


def _ids(ctx):
    return [p["id"] for p in ctx.estado.pendencias]


def _bolhas(nome):
    return [(b, None) for b in textos()[nome].bolhas]


async def _eventos(ctx):
    return (
        (
            await ctx.session.execute(
                select(EventoFunil).where(EventoFunil.origem == me.ORIGEM)
            )
        )
        .scalars()
        .all()
    )


def test_ferramentas_com_os_nomes_dos_contratos():
    assert set(me.FERRAMENTAS) == {
        "como_botao",
        "registrar_primeira_sessao",
        "resolver_pendencia",
        "registrar_pedido_ferias",
        "chamar_coordenadora",
    }


@pytest.mark.asyncio
async def test_vou_chamar_fecha_e_guarda_o_paciente_para_a_data(ctx):
    efeito = await me.como_botao(ctx, {"pendencia": 11, "botao": me.VOU_CHAMAR})
    assert efeito.falas == [
        (textos()["equipe.vou_chamar"].renderizar({"paciente": "Ana"})[0], None)
    ]
    assert _rotas(ctx) == ["/api/v1/sofia2/pendencias/11/fechar/"]
    assert 11 not in _ids(ctx)
    assert ctx.estado.campos_fluxo[me.SEM_DATA] == [
        {"paciente_id": 7, "paciente": "Ana"}
    ]
    assert (await _eventos(ctx))[0].dados["acao"] == "vou_chamar"


@pytest.mark.asyncio
async def test_data_da_primeira_sessao_depois_do_vou_chamar(ctx):
    await me.como_botao(ctx, {"pendencia": 11, "botao": me.VOU_CHAMAR})
    efeito = await me.registrar_primeira_sessao(
        ctx, {"paciente_id": 7, "data_hora": "2026-12-18T15:00"}
    )
    metodo, rota, corpo = ctx.hamilton.pedidos[-1]
    assert rota == "/api/v1/sofia2/pacientes/7/primeira-sessao/"
    assert corpo == {"dat_primeira_sessao": "2026-12-18T15:00:00-03:00"}
    assert ctx.estado.campos_fluxo[me.SEM_DATA] == []
    assert "sexta-feira, 18/12, às 15h" in efeito.nota_ao_modelo


@pytest.mark.asyncio
async def test_data_com_a_pendencia_aberta_tambem_fecha_a_pendencia(ctx):
    await me.registrar_primeira_sessao(
        ctx, {"paciente_id": 7, "data_hora": "2026-12-18T15:30"}
    )
    assert _rotas(ctx) == [
        "/api/v1/sofia2/pacientes/7/primeira-sessao/",
        "/api/v1/sofia2/pendencias/11/fechar/",
    ]
    assert 11 not in _ids(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "argumentos",
    [
        {
            "paciente_id": 99,
            "data_hora": "2026-12-18T15:00",
        },  # paciente de outra pessoa
        {"paciente_id": 7, "data_hora": "2026-12-10T15:00"},  # no passado
        {"paciente_id": 7, "data_hora": "dia 18"},  # ilegível
    ],
)
async def test_data_recusada_nao_chega_ao_hamilton(ctx, argumentos):
    efeito = await me.registrar_primeira_sessao(ctx, argumentos)
    assert efeito.nota_ao_modelo.startswith("Nada registrado")
    assert ctx.hamilton.pedidos == []


@pytest.mark.asyncio
async def test_nao_posso_atender_libera_e_so_avisa_a_coordenadora(ctx):
    efeito = await me.como_botao(ctx, {"pendencia": 11, "botao": me.NAO_POSSO})
    assert efeito.falas == _bolhas("equipe.nao_posso_atender")
    assert _rotas(ctx) == ["/api/v1/sofia2/pendencias/11/liberar/"]
    escalation.alertar_equipe.assert_awaited_once_with(
        ctx.session,
        "Ana",
        "precisa de outro terapeuta, porque o escolhido não pode atender",
    )
    assert ctx.estado.na_coordenadora_desde is None
    assert ctx.conversa.modo != "humano"



@pytest.mark.asyncio
async def test_pendencia_que_nao_e_de_quem_escreve(ctx):
    efeito = await me.como_botao(ctx, {"pendencia": 999, "botao": me.VOU_CHAMAR})
    assert efeito is me._NAO_ACHEI


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pendencia", "botao", "texto"),
    [
        (11, me.VOU_VER, "equipe.vou_ver"),
        (13, me.CIENTE, "mensalidade.to_ciente"),
    ],
)
async def test_toques_que_so_respondem(ctx, pendencia, botao, texto):
    efeito = await me.como_botao(ctx, {"pendencia": pendencia, "botao": botao})
    assert efeito.falas == _bolhas(texto)
    assert ctx.hamilton.pedidos == []
    assert pendencia in _ids(ctx)








@pytest.mark.asyncio
async def test_ja_foi_pago_abre_pendencia_da_coordenadora(ctx):
    efeito = await me.como_botao(ctx, {"pendencia": 13, "botao": me.JA_PAGO})
    assert efeito.falas == _bolhas("mensalidade.ja_foi_pago")
    _, rota, corpo = ctx.hamilton.pedidos[0]
    assert rota == "/api/v1/sofia2/pendencias/"
    assert corpo["chave"] == "mensalidade_ja_foi_pago:pay_teste"
    assert corpo["dat_prazo"] == (HOJE + me.PRAZO_JA_FOI_PAGO).isoformat()
    assert corpo["quem"] == "coordenacao"
    assert corpo["paciente"] == 9
    assert 13 in _ids(ctx)  # a mensalidade só fecha quando o pagamento cai


@pytest.mark.asyncio
async def test_ja_foi_pago_da_coordenadora(ctx):
    ctx.estado.pendencias = [{**MENSAL, "quem": "coordenacao"}]
    efeito = await me.como_botao(ctx, {"pendencia": 13, "botao": me.JA_PAGO})
    assert efeito.falas == _bolhas("mensalidade.ja_foi_pago_coordenadora")


@pytest.mark.asyncio
async def test_resolver_sem_fechar_so_registra(ctx):
    await me.resolver_pendencia(
        ctx, {"pendencia": 13, "resumo": "ele paga na sexta", "fecha": False}
    )
    assert ctx.hamilton.pedidos == []
    assert (
        next(p for p in ctx.estado.pendencias if p["id"] == 13)["combinado"]
        == "ele paga na sexta"
    )


@pytest.mark.asyncio
async def test_resolver_fechando(ctx):
    await me.resolver_pendencia(
        ctx, {"pendencia": 13, "resumo": "atendimento\n encerrado", "fecha": True}
    )
    assert ctx.hamilton.pedidos == [
        (
            "POST",
            "/api/v1/sofia2/pendencias/13/fechar/",
            {"resolucao": "atendimento encerrado"},
        )
    ]
    assert 13 not in _ids(ctx)


@pytest.mark.asyncio
async def test_hamilton_fora_avisa_e_nao_tira_a_pendencia(ctx):
    ctx.hamilton.status = 500
    efeito = await me.como_botao(ctx, {"pendencia": 11, "botao": me.VOU_CHAMAR})
    assert "nada foi registrado" in efeito.nota_ao_modelo
    assert 11 in _ids(ctx)
    escalation.alertar_equipe.assert_awaited_once()


@pytest.mark.asyncio
async def test_risco_avisa_na_hora_mesmo_de_noite(ctx, monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: NOITE)
    await me.chamar_coordenadora(
        ctx, {"motivo": "risco", "resumo": "paciente fictício em risco"}
    )
    escalation.alertar_equipe.assert_awaited_once_with(
        ctx.session,
        "Rita",
        "avisou que um paciente está em risco: paciente fictício em risco",
    )
    assert ctx.estado.na_coordenadora_desde is None


@pytest.mark.asyncio
async def test_pedido_de_ferias_como_hoje(ctx):
    ctx.session.add(
        Mensagem(
            conversa_id=ctx.conversa.id,
            direcao="recebida",
            origem="paciente",
            texto="de 5 a 20 de janeiro",
        )
    )
    await ctx.session.flush()
    argumentos = {
        "data_inicio": "2027-01-05",
        "data_fim": "2027-01-20",
        "conversou_supervisor": True,
        "conversou_pacientes": False,
    }
    efeito = await me.registrar_pedido_ferias(ctx, argumentos)
    assert efeito.nota_ao_modelo.startswith("Pedido registrado")
    pedido = (await ctx.session.execute(select(PedidoFerias))).scalar_one()
    assert pedido.terapeuta_id == 5


@pytest.mark.asyncio
async def test_pedido_de_ferias_com_datas_nao_escritas(ctx):
    efeito = await me.registrar_pedido_ferias(
        ctx,
        {
            "data_inicio": "2027-01-05",
            "data_fim": "2027-01-20",
            "conversou_supervisor": True,
            "conversou_pacientes": True,
        },
    )
    assert efeito.nota_ao_modelo.startswith("Pedido não registrado")


@pytest.mark.asyncio
async def test_contexto_do_modelo(ctx):
    texto = await me.contexto(ctx)
    assert "Quem escreve: Rita Teste." in texto
    assert "Hoje: terça-feira, 15/12/2026." in texto
    assert (
        "pendência 12: confirmação da primeira sessão de Bia, marcada para segunda-feira"
        in texto
    )
    assert "Nenhum pedido em aberto." in texto


@pytest.mark.asyncio
async def test_toque_pelo_webhook_e_resposta_escrita_seguem_o_mesmo_caminho(ctx):
    efeito = await me.tocar(ctx, me.payload(11, me.VOU_CHAMAR))
    assert efeito.falas == [(textos()["equipe.vou_chamar"].renderizar({"paciente": "Ana"})[0], None)]
    me.confirmacao.fechar_pendencias.assert_awaited_once_with(ctx.session, 11)
    assert await me.tocar(ctx, "prop_1") is None


@pytest.mark.asyncio
async def test_confirmacao_vai_para_a_frente_a(ctx):
    await me.como_botao(ctx, {"pendencia": 12, "botao": "Aconteceu"})
    me.confirmacao.responder.assert_awaited_once_with(ctx, CONFIRMA, "Aconteceu")
    assert ctx.hamilton.pedidos == []


@pytest.mark.asyncio
async def test_botao_de_outra_pendencia_nao_registra(ctx):
    efeito = await me.como_botao(ctx, {"pendencia": 11, "botao": "Aconteceu"})
    assert efeito.nota_ao_modelo.startswith("Nada registrado")
    me.confirmacao.responder.assert_not_awaited()


@pytest.mark.asyncio
async def test_fechada_antes_por_outra_pessoa(ctx):
    ctx.hamilton.ja_fechada = True
    efeito = await me.como_botao(ctx, {"pendencia": 11, "botao": me.VOU_CHAMAR})
    assert efeito is me._JA_RESOLVIDA
    assert (await _eventos(ctx))[0].dados["ja_estava_fechada"] is True
    me.confirmacao.fechar_pendencias.assert_awaited_once_with(ctx.session, 11)
    assert me.SEM_DATA not in ctx.estado.campos_fluxo


@pytest.mark.asyncio
async def test_aviso_de_noite_espera_o_relogio(ctx, monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: NOITE)
    await me.chamar_coordenadora(ctx, {"motivo": "outro", "resumo": "dúvida de agenda"})
    escalation.alertar_equipe.assert_not_awaited()
    assert await me.enviar_alertas_adiados(ctx, None, NOITE) is None
    manha = datetime(2026, 12, 16, 9, tzinfo=FUSO)
    assert await me.enviar_alertas_adiados(ctx, None, manha) == []
    escalation.alertar_equipe.assert_awaited_once_with(
        ctx.session, "Rita", "precisa de você: dúvida de agenda"
    )
    assert ctx.estado.campos_fluxo[me.ADIADOS] == []
