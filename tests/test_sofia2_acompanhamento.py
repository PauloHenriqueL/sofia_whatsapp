"""Sofia-2: confirmação da primeira sessão e contatos de acompanhamento (dados fictícios)."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services import config_negocio, escalation, whatsapp_client
from app.sofia2 import acompanhamento as ac
from app.sofia2 import confirmacao as conf
from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos

MARCACAO = {
    "terapeuta_id": 7,
    "primeiro_nome": "Ana",
    "dia_semana": 2,
    "hora_inicio": "15:00",
    "dat_primeira_sessao": "2026-12-16",
}
SESSAO = datetime(2026, 12, 16, 15, tzinfo=FUSO)
CONTATOS = [
    {
        "terapeuta_id": 7,
        "terapeuta": {"nome": "Ana Teste", "whatsapp": "+5531900000101"},
        "supervisor": {"nome": "Bruno Teste", "whatsapp": "+5531900000102"},
        "coordenacao": [{"nome": "Carla Teste", "whatsapp": "+5531900000103"}],
    }
]


def _estado(**campos) -> EstadoConversa:
    return EstadoConversa(
        conversa_id=1,
        fluxo="terapia",
        etapa="sessenta",
        nome="Maria Teste",
        para_quem="si",
        campos_fluxo=dict(campos),
        notas=[],
        pendencias=[],
    )


def _ctx(estado) -> Contexto:
    return Contexto(session=None, conversa=None, estado=estado, hamilton=None)


@pytest.fixture(autouse=True)
def _link_google(monkeypatch):
    original = config_negocio.valor
    monkeypatch.setattr(
        config_negocio,
        "valor",
        lambda chave: "https://g.example/avaliar"
        if chave == "link_google"
        else original(chave),
    )


class TestConfirmacaoRelogio:
    def test_sessao_vem_da_marcacao_ou_da_data_nova(self):
        assert conf.sessao_em({"marcacao": MARCACAO}) == SESSAO
        nova = SESSAO + timedelta(days=2)
        assert conf.sessao_em({"marcacao": MARCACAO, "_sessao_em": nova.isoformat()}) == nova

    def test_um_de_cada_vez_com_os_prazos(self):
        campos = {"marcacao": MARCACAO}
        assert conf.proximo_envio(campos) == SESSAO + timedelta(hours=2)
        enviada = SESSAO + timedelta(hours=2)
        campos["_confirmacoes"] = [{"quem": "terapeuta", "em": enviada.isoformat()}]
        assert conf.proximo_envio(campos) == enviada + timedelta(hours=24)
        campos["_confirmacoes"].append({"quem": "supervisor", "em": enviada.isoformat()})
        assert conf.proximo_envio(campos) == enviada + timedelta(days=3)
        campos["_confirmacoes"].append({"quem": "coordenacao", "em": enviada.isoformat()})
        assert conf.proximo_envio(campos) is None

    def test_remarcada_recomeca_pelo_terapeuta(self):
        estado = _estado(marcacao=MARCACAO, _confirmacoes=[{"quem": "terapeuta", "em": "x"}])
        nova = SESSAO + timedelta(days=7)
        conf.mudar_sessao(estado, nova)
        assert conf.proximo_envio(estado.campos_fluxo) == nova + timedelta(hours=2)
        assert estado.campos_fluxo["_pendencia_id"] is None

    def test_data_e_hora_como_no_modelo(self):
        assert conf.data_e_hora(SESSAO) == "quarta, dia 16, às 15h"
        assert conf.data_e_hora(SESSAO.replace(minute=30)) == "quarta, dia 16, às 15h30"


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
    await engine.dispose()


class HamiltonFalso:
    def __init__(self, realizada=False, contatos=CONTATOS):
        self.realizada, self.contatos = realizada, contatos
        self.abertas, self.fechadas = [], []

    async def _ler_sofia2(self, rota, params=None):
        if rota == "terapeutas/contatos/":
            return self.contatos
        return {"primeira_sessao_realizada": self.realizada, "terapeuta_atual": "Ana"}

    async def _request(self, metodo, rota, json=None):
        if rota.endswith("/fechar/"):
            ja = rota in self.fechadas
            self.fechadas.append(rota)
            return SimpleNamespace(status_code=200, json=lambda: {"ja_estava_fechada": ja})
        self.abertas.append(json)
        return SimpleNamespace(status_code=201, json=lambda: {"pendencia_id": 55})


async def _paciente(db, hamilton=None, **campos):
    conversa = Conversa(numero_whatsapp="5531900000001")
    db.add(conversa)
    await db.flush()
    estado = await est.obter_ou_criar(db, conversa.id)
    estado.fluxo, estado.etapa, estado.nome, estado.para_quem = "terapia", "marcado", "Maria Teste", "si"
    estado.campos_fluxo = {"marcacao": MARCACAO, "paciente_hamilton_id": 9, **campos}
    await db.commit()
    return Contexto(session=db, conversa=conversa, estado=estado, hamilton=hamilton or HamiltonFalso())


async def _equipe(db, ctx_paciente):
    """O contexto de quem recebeu a pergunta, com a pendência no estado."""
    conversa_id = ctx_paciente.estado.campos_fluxo["_confirmacoes"][-1]["conversa_id"]
    estado = await est.obter_ou_criar(db, conversa_id)
    ctx = Contexto(session=db, conversa=None, estado=estado, hamilton=ctx_paciente.hamilton)
    return ctx, estado.pendencias[0]


async def _confirmar(ctx, pendencia, **argumentos):
    ctx.estado.pendencias = [pendencia]
    ferramenta = conf.FERRAMENTAS_EQUIPE["confirmar_sessao"]
    return await ferramenta.executar(ctx, {"pendencia": pendencia["id"], **argumentos})


class TestConfirmacaoComBanco:
    @pytest.fixture(autouse=True)
    def _whatsapp(self, monkeypatch):
        self.template = AsyncMock(return_value={"messages": [{"id": "wamid.x"}]})
        monkeypatch.setattr(whatsapp_client, "enviar_template", self.template)

    async def test_antes_das_2_horas_nada_sai(self, db):
        ctx = await _paciente(db)
        assert await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=1)) is None
        self.template.assert_not_called()

    async def test_terapeuta_recebe_o_modelo_e_a_pendencia_no_formato_unico(self, db):
        ctx = await _paciente(db)
        assert await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2)) == []
        numero, modelo, parametros = self.template.call_args.args
        assert (numero, modelo) == ("5531900000101", conf.MODELO)
        assert parametros == ["Ana", "Maria", "você", "quarta, dia 16, às 15h"]
        assert ctx.hamilton.abertas[0]["chave"] == f"confirmacao:9:{SESSAO.isoformat()}"
        _, pendencia = await _equipe(db, ctx)
        assert pendencia == {
            "id": 55, "tipo": conf.PENDENCIA, "quem": "terapeuta", "paciente": "Maria",
            "paciente_id": 9, "conversa_id": ctx.estado.conversa_id, "sessao": SESSAO.isoformat(),
        }

    async def test_sem_supervisor_pula_na_hora_para_a_coordenacao(self, db):
        contatos = [{**CONTATOS[0], "supervisor": None}]
        ctx = await _paciente(db, HamiltonFalso(contatos=contatos))
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=26))
        quem = [e["quem"] for e in ctx.estado.campos_fluxo["_confirmacoes"]]
        assert quem == ["terapeuta", "supervisor", "coordenacao"]
        assert self.template.call_args.args[0] == "5531900000103"

    async def test_terapeuta_fora_da_lista_vai_direto_a_coordenacao(self, db):
        contatos = [{**CONTATOS[0], "terapeuta_id": 99}]
        ctx = await _paciente(db, HamiltonFalso(contatos=contatos))
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        assert self.template.call_args.args[0] == "5531900000103"

    async def test_sessao_registrada_no_hamilton_vale_como_aconteceu(self, db):
        ctx = await _paciente(db, HamiltonFalso(realizada=True))
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        campos = ctx.estado.campos_fluxo
        assert (campos["sessao_confirmada"], campos["confirmada_por"]) == ("aconteceu", "hamilton")
        assert campos["_pos_sessao_pendente"] is True
        self.template.assert_not_called()

    async def test_aconteceu_fecha_no_hamilton_e_no_estado(self, db):
        ctx = await _paciente(db)
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        ctx_equipe, pendencia = await _equipe(db, ctx)
        efeito = await conf.responder(ctx_equipe, pendencia, "Aconteceu")
        assert efeito.falas[0][0] == textos()["pos_sessao.aconteceu"].bolhas[0]
        assert ctx_equipe.estado.pendencias == []
        assert ctx.hamilton.fechadas == ["/api/v1/sofia2/pendencias/55/fechar/"]

    async def test_ja_fechada_nao_dispara_nada(self, db):
        ctx = await _paciente(db)
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        ctx_equipe, pendencia = await _equipe(db, ctx)
        await conf.responder(ctx_equipe, pendencia, "Aconteceu")
        est.registrar_campos(ctx.estado, _pos_sessao_pendente=False)
        efeito = await conf.responder(ctx_equipe, pendencia, "Aconteceu")
        assert efeito.falas == [] and not ctx.estado.campos_fluxo["_pos_sessao_pendente"]

    async def test_nao_resolvida_chama_a_coordenadora_uma_vez(self, db, monkeypatch):
        alerta = AsyncMock(return_value=True)
        monkeypatch.setattr(escalation, "alertar_equipe", alerta)
        ctx = await _paciente(db)
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        ctx_equipe, pendencia = await _equipe(db, ctx)
        await _confirmar(ctx_equipe, pendencia, resultado="nao_resolvida", resumo="faltou")
        agora = SESSAO + timedelta(days=1, hours=-3)
        assert await conf.confirmar_primeira_sessao(ctx, None, agora) == []
        assert await conf.confirmar_primeira_sessao(ctx, None, agora) is None
        alerta.assert_called_once()
        assert "quarta, dia 16, às 15h" in alerta.call_args.args[2]

    async def test_coordenacao_que_responde_nao_se_chama(self, db):
        ctx = await _paciente(db)
        await conf.confirmar_primeira_sessao(ctx, None, SESSAO + timedelta(hours=2))
        ctx_equipe, pendencia = await _equipe(db, ctx)
        pendencia = {**pendencia, "quem": "coordenacao"}
        await _confirmar(ctx_equipe, pendencia, resultado="nao_resolvida", resumo="faltou")
        assert not ctx.estado.campos_fluxo["_alertar_nao_resolvida"]


class TestPosSessao:
    def test_outro_adulto_nao_recebe_o_contato(self):
        estado = _estado()
        estado.para_quem, estado.idade = "outra", 30
        ac.abrir_contato_pos_sessao(estado)
        assert "_pos_sessao_pendente" not in estado.campos_fluxo

    def test_outra_pessoa_sem_idade_nao_recebe(self):
        estado = _estado()
        estado.para_quem, estado.idade = "outra", None
        ac.abrir_contato_pos_sessao(estado)
        assert "_pos_sessao_pendente" not in estado.campos_fluxo

    def test_menor_recebe_pelo_responsavel(self):
        estado = _estado()
        estado.para_quem, estado.idade = "outra", 14
        ac.abrir_contato_pos_sessao(estado)
        assert estado.campos_fluxo["_pos_sessao_pendente"] is True

    async def test_tudo_certo_e_continuar_pede_avaliacao(self):
        estado = _estado(_passo_acompanhamento="problema", marcacao=MARCACAO)
        estado.etapa = ac.POS_SESSAO
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Tudo certo"})
        assert "com Ana" in efeito.falas[0][0]
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Quero continuar"})
        assert "https://g.example/avaliar" in efeito.falas[0][0]
        assert efeito.nova_etapa == ("terapia", ac.ETAPA_PACIENTE)
        assert estado.campos_fluxo["pedido_google_enviado"] is True

    async def test_quem_relatou_problema_nao_recebe_o_pedido(self):
        estado = _estado(_passo_acompanhamento="problema")
        estado.etapa = ac.POS_SESSAO
        await ac.como_botao(_ctx(estado), {"botao": "Teve, sim"})
        await ac.registrar_problema(
            _ctx(estado), {"descricao": "demora", "atrapalha": False}
        )
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Quero continuar"})
        assert (
            efeito.falas[0][0] == textos()["pos_sessao.fechamento_problema"].bolhas[0]
        )
        assert not estado.campos_fluxo.get("pedido_google_enviado")


class TestSessentaDias:
    def test_60_dias_da_descoberta(self):
        estado = _estado(data_descoberta="2026-10-01")
        assert ac.dia_dos_60(estado, date(2026, 11, 1)) == (date(2026, 11, 30), False)
        assert ac.dia_dos_60(estado, date(2026, 11, 30)) == (date(2026, 11, 30), False)

    def test_quem_espera_conta_da_primeira_sessao(self):
        estado = _estado(data_descoberta="2026-10-01", fila={"faixa": 200})
        assert ac.dia_dos_60(estado, date(2026, 11, 30)) == (None, True)
        est.registrar_campos(estado, fila=None, _sessao_aconteceu_em="2026-12-10")
        assert ac.dia_dos_60(estado, date(2026, 12, 11))[0] == date(2027, 2, 8)

    def test_quem_saiu_da_fila_sem_comecar_conta_do_fim_da_espera(self):
        estado = _estado(data_descoberta="2026-10-01", fila={"faixa": 200})
        ac.dia_dos_60(estado, date(2026, 11, 30))
        est.registrar_campos(estado, fila=None)
        assert ac.dia_dos_60(estado, date(2026, 12, 5)) == (date(2027, 2, 3), True)

    @pytest.mark.parametrize(
        "notas, esperado",
        [
            (
                {
                    "nota_geral_antes": 4,
                    "nota_geral_depois": 7,
                    "nota_problema_antes": 8,
                    "nota_problema_depois": 3,
                },
                True,
            ),
            (
                {"nota_geral_antes": 4, "nota_geral_depois": 4},
                False,
            ),  # manter não é melhorar
            (
                {"nota_geral_antes": 4, "nota_geral_depois": 6},
                True,
            ),  # só o par completo conta
            ({}, False),
            (
                {
                    "nota_geral_antes": 4,
                    "nota_geral_depois": 6,
                    "mais_importante": "outra",
                    "nova_nota_antes": 9,
                    "nova_nota_agora": 9,
                },
                False,
            ),
        ],
    )
    def test_melhorou(self, notas, esperado):
        assert ac.melhorou(notas) is esperado

    async def test_grupo_a_que_melhorou_sem_pedido_recebe_avaliacao(self):
        estado = _estado(
            situacao_hamilton="A",
            formulacao="ansiedade no trabalho",
            _passo_acompanhamento="nota_geral",
            nota_geral_antes=3,
            nota_problema_antes=8,
        )
        efeito = await ac.registrar_nota(_ctx(estado), {"nota": 7})
        assert "enviar_formulacao_antiga" in efeito.nota_ao_modelo
        efeito = await ac.enviar_formulacao_antiga(
            _ctx(estado), {"texto": "Você contava que..."}
        )
        assert efeito.falas[1][0] == textos()["sessenta.nota_problema"].bolhas[0]
        await ac.registrar_nota(_ctx(estado), {"nota": 4})
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Foi aquilo"})
        assert "https://g.example/avaliar" in efeito.falas[0][0]
        assert estado.campos_fluxo["pedido_final"] == "avaliacao"
        assert efeito.nova_etapa == ("terapia", ac.ETAPA_PACIENTE)

    async def test_grupo_c_que_nao_comecou_recebe_oferta_sem_frase_depois_de_duas(self):
        estado = _estado(
            situacao_hamilton="C",
            _passo_acompanhamento="nota_geral",
            _frase_do_trabalho=2,
        )
        efeito = await ac.registrar_nota(_ctx(estado), {"nota": 5})
        assert efeito.falas[0][0] == textos()["sessenta.comecou"].bolhas[0]
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Não comecei"})
        assert (
            efeito.falas[0][0]
            == textos()["sessenta.fechamento_comecar_sem_frase"].bolhas[0]
        )
        assert efeito.nova_etapa == ac.QUEM_VOLTA_A_ESCREVER

    async def test_grupo_c_que_comecou_responde_a_indicacao(self):
        estado = _estado(
            situacao_hamilton="C",
            _passo_acompanhamento="situacao_C",
            indicacoes_fora=[{"nome_curto": "Clínica X"}],
        )
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Comecei"})
        assert [b for _, b in efeito.falas[0][1]] == ["Clínica X", ac.OUTRO_LUGAR]
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Clínica X"})
        assert (
            efeito.falas[0][0]
            == textos()["sessenta.fechamento_agradecimento"].bolhas[0]
        )

    async def test_grupo_b_motivo_com_fechamento_do_modelo(self):
        estado = _estado(situacao_hamilton="B", _passo_acompanhamento="situacao_B")
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Não continuei"})
        assert efeito.falas[0][0] == textos()["sessenta.motivo_saida"].bolhas[0]
        efeito = await ac.registrar_motivo_saida(
            _ctx(estado),
            {"palavras": "o horário", "categoria": "horario", "ja_fechou": True},
        )
        assert efeito.falas == [] and efeito.nova_etapa == ac.QUEM_VOLTA_A_ESCREVER

    async def test_prefiro_nao_encerra(self):
        estado = _estado(situacao_hamilton="A", _passo_acompanhamento="nota_geral")
        efeito = await ac.como_botao(_ctx(estado), {"botao": "Prefiro não"})
        assert efeito.falas[0][0] == textos()["sessenta.prefiro_nao"].bolhas[0]
        assert estado.campos_fluxo["resposta_contato"] == "sem_interesse"

    async def test_palavras_no_lugar_da_nota_seguem_sem_nota(self):
        estado = _estado(situacao_hamilton="A", _passo_acompanhamento="nota_geral")
        efeito = await ac.registrar_nota(_ctx(estado), {"nota": 11})
        assert "pular_pergunta" in efeito.nota_ao_modelo
        efeito = await ac.pular_pergunta(_ctx(estado), {})
        assert "nota_geral_depois" not in estado.campos_fluxo
        assert efeito.falas[0][0] == textos()["sessenta.fechamento_troca"].bolhas[0]

    async def test_outro_assunto_fecha_o_contato(self):
        estado = _estado(situacao_hamilton="A", _passo_acompanhamento="nota_geral")
        efeito = await ac.outro_assunto(_ctx(estado), {})
        assert efeito.falas == [] and efeito.nova_etapa == (
            "terapia",
            ac.ETAPA_PACIENTE,
        )

