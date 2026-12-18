"""Pedido de férias dos terapeutas pela Sofia (services/ferias.py, 30/11/2026).

O que estes testes seguram:

1. **Terapeuta não vira lead.** O texto dele vai para o roteiro de terapeuta,
   com uma ferramenta só (`registrar_pedido_ferias`). Nenhuma ferramenta de
   paciente (cadastro, desconto, escalada) aparece para o modelo.
2. **O pedido é gravado só pela ferramenta**, com as datas conferidas em código,
   e a equipe é avisada. Corrigir as datas atualiza o pedido, não duplica. As
   datas são as que o terapeuta escreveu: "duas semanas a partir do dia 10" não
   grava (Thainá, 30/11).
3. **Outro assunto vai para a coordenação** (Thainá, 30/11): escala como a
   conversa de paciente, também quando a fala promete e a ferramenta não vem, e
   quando a IA está fora. **Modo humano cala a Sofia** com terapeuta.
4. **O parecer é do painel** (Hoje ou a conversa, que também diz quem deu) e
   aparece na tela de encaminhamento, junto da carga do terapeuta que o Hamilton
   manda.
"""

import hashlib
import hmac
import json
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import config
from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import Conversa, Escalada, PedidoFerias
from app.services import (
    config_negocio,
    contato,
    encaminhamento,
    ferias,
    hamilton_client,
    lembretes_terapeutas,
    llm_client,
    serializacao,
    tools,
    usuarios,
)

TACIA = "5531988553344"  # terapeuta que o Hamilton reconhece (id 7)
RENATO = "5531977771111"  # marcado à mão; o Hamilton não conhece o número

HOJE = ferias.hoje()
INICIO = HOJE + timedelta(days=30)
FIM = HOJE + timedelta(days=44)
# O que o terapeuta escreve: a Sofia só grava os dias que ele disse.
PERIODO = f"de {INICIO:%d/%m} a {FIM:%d/%m}"


class HamiltonFalso:
    def __call__(self, request: httpx.Request) -> httpx.Response:
        caminho = request.url.path
        if caminho == "/authentication/token/":
            return httpx.Response(200, json={"access": "jwt"})
        if caminho == "/api/v1/terapeutas/por-telefone/":
            if request.url.params.get("telefone") == TACIA:
                return httpx.Response(
                    200, json={"terapeuta": True, "terapeuta_id": 7, "nome": "Tácia Hellen"}
                )
            return httpx.Response(404, json={"terapeuta": False})
        return httpx.Response(200, json={"ativo": False, "envios": []})


class ModeloDeTerapeuta:
    """Roteirizado: devolve as respostas na ordem e guarda o que recebeu."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.chamadas: list[dict] = []

    async def gerar_resposta(self, historico, tools=None, system_prompt=None, **kwargs):
        self.chamadas.append(
            {"historico": historico, "tools": tools, "system_prompt": system_prompt}
        )
        return self.respostas.pop(0)


def _pedido_tool(**args) -> llm_client.LLMResposta:
    padrao = {
        "data_inicio": INICIO.isoformat(),
        "data_fim": FIM.isoformat(),
        "conversou_supervisor": False,
        "conversou_pacientes": False,
    }
    return llm_client.LLMResposta(
        texto="",
        tool_calls=[
            llm_client.ToolCall(
                id="call_1", name=tools.REGISTRAR_PEDIDO_FERIAS, arguments={**padrao, **args}
            )
        ],
    )


def _fala(texto: str) -> llm_client.LLMResposta:
    return llm_client.LLMResposta(texto=texto)


@pytest.fixture(autouse=True)
def _config_de_teste():
    orig = dict(config_negocio._cache)
    config_negocio._cache["debounce_segundos"] = 0.05
    config_negocio._cache["simular_digitacao"] = False
    yield
    config_negocio._cache.clear()
    config_negocio._cache.update(orig)


@pytest.fixture
def hamilton(monkeypatch):
    cliente = hamilton_client.HamiltonClient(
        base_url="http://hamilton",
        username="sofia-bot",
        password="x",
        client=httpx.AsyncClient(transport=httpx.MockTransport(HamiltonFalso())),
    )
    monkeypatch.setattr(hamilton_client, "get_hamilton_client", lambda: cliente)
    lembretes_terapeutas._cache.clear()
    lembretes_terapeutas._respondidos.clear()


@pytest.fixture
def meta(monkeypatch):
    enviados: list[dict] = []

    async def _enviar(payload, descricao, sigiloso=False):
        enviados.append(payload)
        return {"messages": [{"id": f"wamid.saida.{len(enviados)}"}]}

    monkeypatch.setattr("app.services.whatsapp_client._enviar", _enviar)
    monkeypatch.setattr(config.settings, "whatsapp_dry_run", False)
    monkeypatch.setattr(config.settings, "whatsapp_app_secret", "segredo-do-app")
    return enviados


@pytest_asyncio.fixture
async def sofia():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _db():
        async with maker() as s:
            yield s

    async with maker() as s:
        await usuarios.migrar_usuario_do_env(s)

    app.dependency_overrides[get_db] = _db
    with patch("app.routers.webhook.async_session", maker):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://sofia"
        ) as c:
            c.banco = maker
            yield c
    app.dependency_overrides.pop(get_db, None)
    serializacao.limpar()
    await engine.dispose()


async def _nova(cliente, numero, **campos) -> int:
    async with cliente.banco() as s:
        conversa = Conversa(numero_whatsapp=numero, **campos)
        s.add(conversa)
        await s.commit()
        return conversa.id


async def _pedidos(cliente) -> list[PedidoFerias]:
    async with cliente.banco() as s:
        return list((await s.execute(select(PedidoFerias).order_by(PedidoFerias.id))).scalars())


async def _webhook(cliente, mensagem: dict):
    corpo = json.dumps(
        {"entry": [{"changes": [{"value": {"messages": [mensagem]}}]}]}
    ).encode()
    assinatura = "sha256=" + hmac.new(b"segredo-do-app", corpo, hashlib.sha256).hexdigest()
    resp = await cliente.post(
        "/webhook/whatsapp",
        content=corpo,
        headers={"X-Hub-Signature-256": assinatura, "Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    await serializacao.aguardar_pendentes()


async def _texto_de(cliente, numero, texto, wamid):
    await _webhook(cliente, {"from": numero, "id": wamid, "type": "text", "text": {"body": texto}})


def _textos(enviados):
    return [p["text"]["body"] for p in enviados if p.get("type") == "text"]


def _alertas(enviados):
    return [p for p in enviados if p.get("type") == "template"]


async def _escaladas(cliente) -> list[Escalada]:
    async with cliente.banco() as s:
        return list((await s.execute(select(Escalada).order_by(Escalada.id))).scalars())


async def _conversa(cliente, numero) -> Conversa:
    async with cliente.banco() as s:
        return (
            await s.execute(select(Conversa).where(Conversa.numero_whatsapp == numero))
        ).scalar_one()


def _parametros(alerta) -> list[str]:
    return [p["text"] for p in alerta["template"]["components"][0]["parameters"]]


async def _login(cliente):
    resp = await cliente.post(
        "/login", data={"usuario": settings.painel_user, "senha": settings.painel_password}
    )
    assert resp.status_code == 303


class TestConversa:
    @pytest.mark.asyncio
    async def test_texto_de_terapeuta_vai_para_o_roteiro_de_terapeuta(self, sofia, hamilton, meta):
        modelo = ModeloDeTerapeuta(_fala("Claro. De quando a quando seriam as férias?"))
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "oi, queria pedir férias", "wamid.t1")

        [chamada] = modelo.chamadas
        assert chamada["tools"] == tools.TOOLS_TERAPEUTA
        assert "Tácia Hellen, terapeuta da nossa equipe" in chamada["system_prompt"]
        assert "{{" not in chamada["system_prompt"]
        # Nenhuma ferramenta de paciente chega ao modelo.
        nomes = {t["function"]["name"] for t in chamada["tools"]}
        assert nomes == {tools.REGISTRAR_PEDIDO_FERIAS, tools.PASSAR_PARA_COORDENACAO}
        assert _textos(meta) == ["Claro. De quando a quando seriam as férias?"]

    @pytest.mark.asyncio
    async def test_registra_pede_parecer_e_avisa_a_equipe(self, sofia, hamilton, meta):
        modelo = ModeloDeTerapeuta(
            _pedido_tool(observacao="cobertura combinada com a Ana"),
            _fala("Registrei. A coordenação clínica confere e te dá o parecer por aqui."),
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, f"{PERIODO}, e não conversei com ninguém ainda", "wamid.t1")

        [pedido] = await _pedidos(sofia)
        assert (pedido.data_inicio, pedido.data_fim) == (INICIO, FIM)
        assert pedido.terapeuta_id == 7 and pedido.terapeuta_nome == "Tácia Hellen"
        assert pedido.conversou_supervisor is False and pedido.conversou_pacientes is False
        assert pedido.observacao == "cobertura combinada com a Ana"
        assert pedido.status == ferias.PENDENTE
        # O resultado da ferramenta volta ao modelo, com o mesmo roteiro.
        resultado = json.loads(modelo.chamadas[1]["historico"][-1]["content"])
        assert resultado["status"] == "registrado"
        assert modelo.chamadas[1]["system_prompt"] == modelo.chamadas[0]["system_prompt"]
        # Alerta para a equipe com o período e as duas respostas.
        [alerta] = _alertas(meta)
        parametros = _parametros(alerta)
        assert parametros[0] == "Tácia Hellen"
        assert ferias.periodo(pedido) in parametros[1]
        assert "supervisor: não" in parametros[1]
        textos = _textos(meta)
        assert any(t.startswith("Registrei.") for t in textos)
        # Pedido novo: as recomendações saem logo depois (Thainá, 03/12/2026).
        assert "converse com seu supervisor" in " ".join(textos)
        assert "atenção especial na sua ausência" in " ".join(textos)

    @pytest.mark.asyncio
    async def test_corrigir_as_datas_atualiza_o_mesmo_pedido(self, sofia, hamilton, meta):
        modelo = ModeloDeTerapeuta(
            _pedido_tool(),
            _fala("Registrei."),
            _pedido_tool(data_fim=(FIM + timedelta(days=3)).isoformat()),
            _fala("Atualizei as datas."),
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, PERIODO, "wamid.t1")
            await _texto_de(
                sofia, TACIA, f"ops, fico até {FIM + timedelta(days=3):%d/%m}", "wamid.t2"
            )

        [pedido] = await _pedidos(sofia)
        assert pedido.data_fim == FIM + timedelta(days=3)
        assert json.loads(modelo.chamadas[3]["historico"][-1]["content"])["status"] == "atualizado"
        # Período novo, aviso novo: a equipe vê a mudança.
        assert len(_alertas(meta)) == 2

    @pytest.mark.asyncio
    async def test_periodo_que_ja_passou_nao_grava(self, sofia, hamilton, meta):
        ontem = HOJE - timedelta(days=1)
        modelo = ModeloDeTerapeuta(
            _pedido_tool(data_inicio=(ontem - timedelta(days=5)).isoformat(), data_fim=ontem.isoformat()),
            _fala("Esse período já passou. Pode me mandar as datas de novo?"),
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(
                sofia, TACIA, f"de {ontem - timedelta(days=5):%d/%m} a {ontem:%d/%m}", "wamid.t1"
            )

        assert await _pedidos(sofia) == []
        resultado = json.loads(modelo.chamadas[1]["historico"][-1]["content"])
        assert resultado["status"] == "invalido" and "passou" in resultado["motivo"]
        assert _alertas(meta) == []

    @pytest.mark.asyncio
    async def test_marcado_a_mao_registra_sem_id_do_hamilton(self, sofia, hamilton, meta):
        await _nova(sofia, RENATO, eh_terapeuta=True, contato_conferido_por=contato.MANUAL)
        modelo = ModeloDeTerapeuta(_pedido_tool(conversou_supervisor=True), _fala("Registrei."))
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, RENATO, PERIODO, "wamid.r1")

        [pedido] = await _pedidos(sofia)
        assert pedido.terapeuta_id is None
        assert "um terapeuta da equipe" in modelo.chamadas[0]["system_prompt"]

    @pytest.mark.asyncio
    async def test_modo_humano_a_sofia_fica_calada(self, sofia, hamilton, meta):
        await _nova(
            sofia, TACIA, modo="humano", eh_terapeuta=True, contato_conferido_por=contato.HAMILTON
        )
        modelo = ModeloDeTerapeuta()
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "e as minhas férias?", "wamid.t1")
        assert modelo.chamadas == []
        assert meta == []

    @pytest.mark.asyncio
    async def test_audio_de_terapeuta_recebe_a_resposta_fixa(self, sofia, hamilton, meta):
        config_negocio._cache["transcrever_audio"] = False
        modelo = ModeloDeTerapeuta()
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _webhook(
                sofia, {"from": TACIA, "id": "wamid.a1", "type": "audio", "audio": {"id": "m1"}}
            )
        assert modelo.chamadas == []
        assert _textos(meta) == [lembretes_terapeutas.RESPOSTA_TERAPEUTA]

    @pytest.mark.asyncio
    async def test_ia_fora_passa_para_a_coordenacao(self, sofia, hamilton, meta):
        class Fora:
            async def gerar_resposta(self, *a, **k):
                raise llm_client.LLMError("fora")

        with patch.object(llm_client, "get_llm_client", return_value=Fora()):
            await _texto_de(sofia, TACIA, "quero pedir férias", "wamid.t1")
        assert _textos(meta) == [ferias.RESPOSTA_FALHA]
        [escalada] = await _escaladas(sofia)
        assert escalada.motivo == ferias.MOTIVO_FALHA_IA
        assert (await _conversa(sofia, TACIA)).modo == "humano"
        [alerta] = _alertas(meta)
        assert _parametros(alerta)[0] == "Tácia Hellen"

    @pytest.mark.asyncio
    async def test_datas_vagas_nao_gravam(self, sofia, hamilton, meta):
        # "duas semanas a partir do dia 10": o modelo fez a conta, e o dia do
        # fim não saiu da boca do terapeuta.
        inicio = (HOJE.replace(day=1) + timedelta(days=40)).replace(day=10)
        modelo = ModeloDeTerapeuta(
            _pedido_tool(
                data_inicio=inicio.isoformat(), data_fim=(inicio + timedelta(days=13)).isoformat()
            ),
            _fala("Em que dia as férias terminam?"),
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "duas semanas a partir do dia 10", "wamid.t1")

        assert await _pedidos(sofia) == []
        resultado = json.loads(modelo.chamadas[1]["historico"][-1]["content"])
        assert resultado == {"status": "invalido", "motivo": ferias.DATAS_NAO_ESCRITAS}
        assert _alertas(meta) == []

    @pytest.mark.asyncio
    async def test_outro_assunto_passa_para_a_coordenacao(self, sofia, hamilton, meta):
        passar = llm_client.LLMResposta(
            texto="",
            tool_calls=[
                llm_client.ToolCall(
                    id="call_1",
                    name=tools.PASSAR_PARA_COORDENACAO,
                    arguments={"assunto": "quer mudar o horário fixo de um paciente"},
                )
            ],
        )
        modelo = ModeloDeTerapeuta(
            passar, _fala("Passei para a nossa coordenação clínica. Ela te responde por aqui.")
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "preciso mudar o horário de um paciente", "wamid.t1")
            # Passou: a coordenação assumiu e a Sofia não responde mais aqui.
            await _texto_de(sofia, TACIA, "é para quinta", "wamid.t2")

        assert len(modelo.chamadas) == 2
        [escalada] = await _escaladas(sofia)
        assert escalada.motivo == ferias.MOTIVO_OUTRO_ASSUNTO
        assert "mudar o horário fixo de um paciente" in escalada.contexto
        assert (await _conversa(sofia, TACIA)).modo == "humano"
        # O alerta leva o nome e o rótulo, não o assunto (pode citar paciente).
        [alerta] = _alertas(meta)
        assert _parametros(alerta) == ["Tácia Hellen", tools.MOTIVO_LABELS["terapeuta_assunto"]]
        assert _textos(meta) == ["Passei para a nossa coordenação clínica. Ela te responde por aqui."]
        assert await _pedidos(sofia) == []

    @pytest.mark.asyncio
    async def test_prometeu_passar_sem_a_ferramenta_escala_do_mesmo_jeito(self, sofia, hamilton, meta):
        modelo = ModeloDeTerapeuta(
            _fala("Vou passar isso para a nossa coordenação clínica, ela te responde por aqui.")
        )
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "tenho uma dúvida sobre o repasse", "wamid.t1")

        [escalada] = await _escaladas(sofia)
        assert escalada.motivo == ferias.MOTIVO_OUTRO_ASSUNTO
        assert len(_alertas(meta)) == 1


class TestValidacao:
    def test_so_valem_os_dias_que_ele_escreveu(self):
        args = {
            "data_inicio": "2027-01-05",
            "data_fim": "2027-01-20",
            "conversou_supervisor": True,
            "conversou_pacientes": False,
        }
        dia = date(2026, 11, 30)
        assert ferias.validar(args, dia, escritos={5, 20})[1] is None
        # "volto dia 21": férias até o dia 20.
        assert ferias.validar(args, dia, escritos={5, 21})[1] is None
        assert ferias.validar(args, dia, escritos={5})[1] == ferias.DATAS_NAO_ESCRITAS
        assert ferias.validar(args, dia, escritos={20})[1] == ferias.DATAS_NAO_ESCRITAS

    def test_dias_escritos_so_do_terapeuta_e_sem_o_ano(self):
        historico = [
            {"role": "user", "content": "de 05/01/2027 a 20/01/2027"},
            {"role": "assistant", "content": "Registrei para o dia 30."},
        ]
        assert ferias.dias_escritos(historico) == {5, 1, 20}

    def test_o_que_conta_como_prometer_passar(self):
        assert ferias._prometeu_passar("Passei para a nossa coordenação clínica.")
        assert ferias._prometeu_passar("Certo. Vou passar para a coordenação, tá?")
        # O fim normal do pedido de férias não é promessa de passar a conversa.
        assert not ferias._prometeu_passar(
            "Registrei. A nossa coordenação clínica vai conferir as respostas e dar um parecer."
        )
        assert not ferias._prometeu_passar("Vou passar seu pedido de férias para a coordenação.")

    def test_fim_antes_do_inicio(self):
        campos, erro = ferias.validar(
            {
                "data_inicio": "2027-01-20",
                "data_fim": "2027-01-10",
                "conversou_supervisor": True,
                "conversou_pacientes": False,
            },
            dia=date(2026, 11, 30),
        )
        assert campos is None and "antes" in erro

    def test_sem_as_respostas_de_sim_ou_nao(self):
        campos, erro = ferias.validar(
            {"data_inicio": "2027-01-10", "data_fim": "2027-01-20", "conversou_supervisor": "sim"},
            dia=date(2026, 11, 30),
        )
        assert campos is None and "supervisor" in erro

    def test_ferias_que_ja_comecaram_valem(self):
        campos, erro = ferias.validar(
            {
                "data_inicio": "2026-11-25",
                "data_fim": "2026-12-05",
                "conversou_supervisor": True,
                "conversou_pacientes": True,
            },
            dia=date(2026, 11, 30),
        )
        assert erro is None and campos["data_fim"] == date(2026, 12, 5)

    def test_prompt_mostra_os_pedidos_que_ainda_valem(self):
        vigente = PedidoFerias(
            data_inicio=date(2027, 1, 5), data_fim=date(2027, 1, 19), status=ferias.APROVADO
        )
        velho = PedidoFerias(
            data_inicio=date(2026, 7, 1), data_fim=date(2026, 7, 15), status=ferias.APROVADO
        )
        texto = ferias.montar_prompt("Tácia", [vigente, velho], dia=date(2026, 11, 30))
        assert "05/01/2027 a 19/01/2027: aprovadas" in texto
        assert "2026 a 15/07" not in texto
        assert "segunda, 30/11/2026" in texto


class TestPainel:
    async def _pedido(self, sofia, **campos) -> int:
        async with sofia.banco() as s:
            existente = (
                await s.execute(select(Conversa.id).where(Conversa.numero_whatsapp == TACIA))
            ).scalar()
        cid = existente or await _nova(sofia, TACIA, eh_terapeuta=True)
        padrao = dict(
            conversa_id=cid,
            terapeuta_id=7,
            terapeuta_nome="Tácia Hellen",
            data_inicio=INICIO,
            data_fim=FIM,
            conversou_supervisor=False,
            conversou_pacientes=True,
            status=ferias.PENDENTE,
        )
        async with sofia.banco() as s:
            pedido = PedidoFerias(**{**padrao, **campos})
            s.add(pedido)
            await s.commit()
            return pedido.id

    @pytest.mark.asyncio
    async def test_hoje_mostra_o_pedido_e_o_parecer_grava(self, sofia, hamilton, meta):
        pid = await self._pedido(sofia)
        await _login(sofia)
        vazio = AsyncMock()
        vazio.status_primeira_consulta = AsyncMock(return_value={})
        vazio.fila_encaminhamentos = AsyncMock(return_value={"ativo": False, "itens": []})
        with patch.object(hamilton_client, "get_hamilton_client", return_value=vazio):
            resp = await sofia.get("/painel/")
            assert "Férias e recessos para dar parecer" in resp.text
            assert "Tácia Hellen" in resp.text
            assert "Não conversou com o supervisor" in resp.text
            assert "Já avisou os pacientes" in resp.text

            resp = await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "aprovar"})
            assert resp.status_code == 303
            # Ela não escreve há mais de 24h: sai o convite padrão (18/12/2026).
            destino = "/painel/?feito=ferias_aprovadas&ferias=convite"
            assert resp.headers["location"] == destino
            resp = await sofia.get(destino)
            assert "Férias e recessos para dar parecer" not in resp.text
            assert "manda o aviso assim que ele responder" in resp.text

        [pedido] = await _pedidos(sofia)
        assert pedido.status == ferias.APROVADO
        assert pedido.decidido_por == settings.painel_user
        assert len(_alertas(meta)) == 1 and _textos(meta) == []

    @pytest.mark.asyncio
    async def test_conversa_deixa_dar_o_parecer_e_mostra_quem_deu(self, sofia, hamilton, meta):
        """O pedido aprovado sumia da Hoje e a conversa não dizia nada: parecia que
        ele nunca tinha chegado (Thainá, 15/12/2026)."""
        pid = await self._pedido(sofia)
        [pedido] = await _pedidos(sofia)
        tela = f"/painel/conversas/{pedido.conversa_id}/"
        await _login(sofia)

        resp = await sofia.get(tela + "?de=terapeutas")
        assert f"{INICIO:%d/%m/%Y} a {FIM:%d/%m/%Y}" in resp.text
        assert "Não conversou com o supervisor" in resp.text
        assert f'action="/painel/ferias/{pid}/parecer"' in resp.text
        assert 'value="aprovar"' in resp.text and 'value="recusar"' in resp.text

        resp = await sofia.post(
            f"/painel/ferias/{pid}/parecer",
            data={"decisao": "aprovar", "origem": "conversa", "de": "terapeutas"},
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == tela + "?de=terapeutas&ferias=convite"

        resp = await sofia.get(tela)
        assert ">Aprovado</span>" in resp.text
        assert f"por {settings.painel_user} em " in resp.text
        assert "/parecer" not in resp.text  # decidido: os botões saem

    @pytest.mark.asyncio
    async def test_conversa_mostra_recusado_e_esconde_ferias_que_ja_acabaram(
        self, sofia, hamilton, meta
    ):
        await self._pedido(sofia, status=ferias.RECUSADO, decidido_por="amanda")
        passado = dict(data_inicio=HOJE - timedelta(days=20), data_fim=HOJE - timedelta(days=10))
        await self._pedido(sofia, status=ferias.APROVADO, **passado)
        [pedido, _] = await _pedidos(sofia)
        await _login(sofia)
        resp = await sofia.get(f"/painel/conversas/{pedido.conversa_id}/")
        assert ">Recusado</span>" in resp.text and "por amanda" in resp.text
        assert ">Aprovado</span>" not in resp.text
        # Pendente não some por data: continua na fila da Hoje, então aparece aqui também.
        await self._pedido(sofia, **passado)
        resp = await sofia.get(f"/painel/conversas/{pedido.conversa_id}/")
        assert 'value="aprovar"' in resp.text

    @pytest.mark.asyncio
    async def test_conversa_sem_pedido_nao_mostra_o_quadro(self, sofia, hamilton, meta):
        cid = await _nova(sofia, RENATO)
        await self._pedido(sofia)  # de outra conversa
        await _login(sofia)
        resp = await sofia.get(f"/painel/conversas/{cid}/")
        assert resp.status_code == 200
        assert "Férias e recessos" not in resp.text

    @pytest.mark.asyncio
    async def test_parecer_invalido_ou_inexistente(self, sofia, hamilton, meta):
        pid = await self._pedido(sofia)
        await _login(sofia)
        resp = await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "talvez"})
        assert resp.status_code == 400
        resp = await sofia.post("/painel/ferias/999/parecer", data={"decisao": "aprovar"})
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_encaminhamento_ve_ferias_pendentes_e_aprovadas_nao_recusadas(self, sofia):
        await self._pedido(sofia)
        await self._pedido(
            sofia,
            data_inicio=INICIO + timedelta(days=60),
            data_fim=FIM + timedelta(days=60),
            status=ferias.RECUSADO,
        )
        await self._pedido(
            sofia,
            terapeuta_id=8,
            data_inicio=HOJE - timedelta(days=20),
            data_fim=HOJE - timedelta(days=10),
            status=ferias.APROVADO,
        )
        async with sofia.banco() as s:
            mapa = await ferias.por_terapeuta(s, [7, 8, None])
        assert list(mapa) == [7]
        [item] = mapa[7]
        assert item["texto"] == f"Férias {INICIO:%d/%m/%Y} a {FIM:%d/%m/%Y} (esperando parecer)"
        assert item["em_curso"] is False


class TestCandidatos:
    def _candidato(self, **extra):
        return {
            "terapeuta": {"id": 7, "nome": "Tácia Teste"},
            "horas_livres": 6.0,
            "slots": [],
            **extra,
        }

    def test_carga_e_ferias_no_cartao(self):
        ferias_de = {7: [{"texto": "Férias 05/01/2027 a 19/01/2027 (aprovadas)", "em_curso": False}]}
        [c] = encaminhamento.preparar_candidatos(
            [self._candidato(pacientes_ativos=7, pacientes_max=10)], ferias=ferias_de
        )
        assert c["carga"] == "7 de 10 pacientes"
        assert c["ferias"] == ferias_de[7]

    def test_sem_maximo_e_sem_contagem(self):
        [sem_max] = encaminhamento.preparar_candidatos(
            [self._candidato(pacientes_ativos=1, pacientes_max=None)]
        )
        assert sem_max["carga"] == "1 paciente (sem máximo cadastrado)"
        # Hamilton antigo, que ainda não manda a contagem: a tela segue igual.
        [antigo] = encaminhamento.preparar_candidatos([self._candidato()])
        assert antigo["carga"] is None and antigo["ferias"] == []



class TestRecesso:
    """Thainá, 03/12/2026: recesso segue o mesmo caminho das férias."""

    @pytest.mark.asyncio
    async def test_recesso_registra_com_o_tipo_e_o_rotulo(self, sofia, hamilton, meta):
        modelo = ModeloDeTerapeuta(_pedido_tool(tipo="recesso"), _fala("Registrei o recesso."))
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, f"recesso {PERIODO}", "wamid.t1")
        [pedido] = await _pedidos(sofia)
        assert pedido.tipo == "recesso"
        [alerta] = _alertas(meta)
        assert "pediu recesso" in _parametros(alerta)[1]
        async with sofia.banco() as s:
            mapa = await ferias.por_terapeuta(s, [7])
        assert mapa[7][0]["texto"].startswith("Recesso ")

    def test_sem_tipo_vale_ferias(self):
        campos, _ = ferias.validar(
            {"data_inicio": "2027-01-05", "data_fim": "2027-01-20",
             "conversou_supervisor": True, "conversou_pacientes": True},
            dia=date(2026, 11, 30))
        assert campos["tipo"] == "ferias"


class TestAvisoDaAprovacao:
    """Thainá, 18/12/2026: aprovar no painel não avisava o terapeuta."""

    async def _pedido(self, sofia, janela: bool, **campos) -> int:
        from app.models import Mensagem

        cid = await _nova(sofia, TACIA, eh_terapeuta=True)
        async with sofia.banco() as s:
            if janela:
                s.add(Mensagem(conversa_id=cid, direcao="recebida", origem="paciente", texto="Quero pedir férias"))
            pedido = PedidoFerias(
                conversa_id=cid, terapeuta_id=7, terapeuta_nome="Tácia Hellen",
                data_inicio=INICIO, data_fim=FIM, conversou_supervisor=True,
                conversou_pacientes=True, status=ferias.PENDENTE, **campos)
            s.add(pedido)
            await s.commit()
            return pedido.id

    @pytest.mark.asyncio
    async def test_janela_aberta_avisa_na_hora_e_uma_vez(self, sofia, hamilton, meta):
        pid = await self._pedido(sofia, janela=True)
        await _login(sofia)
        resp = await sofia.post(f"/painel/ferias/{pid}/parecer",
                                data={"decisao": "aprovar", "origem": "conversa"})
        assert resp.headers["location"].endswith("?ferias=avisado")
        [texto] = _textos(meta)
        assert texto.startswith("Oi, Tácia! Suas férias de ")
        assert "foram aprovadas" in texto
        await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "aprovar"})
        assert len(_textos(meta)) == 1  # segundo clique não avisa de novo

    @pytest.mark.asyncio
    async def test_recesso_e_recusa(self, sofia, hamilton, meta):
        pid = await self._pedido(sofia, janela=True, tipo="recesso")
        await _login(sofia)
        resp = await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "recusar"})
        assert resp.headers["location"].endswith("&ferias=avisado_recusa")
        recusa = _textos(meta)[0]
        assert recusa == (f"Oi, Tácia. Seu pedido de recesso de {INICIO:%d/%m/%Y} a "
                          f"{FIM:%d/%m/%Y} não foi aprovado. A coordenação vai conversar "
                          "com você por aqui sobre isso.")
        resp = await sofia.get(resp.headers["location"])
        assert "A Sofia avisou o terapeuta" in resp.text
        await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "aprovar"})
        assert "Seu recesso de " in _textos(meta)[1]
        assert "foi aprovado pela coordenação" in _textos(meta)[1]

    @pytest.mark.asyncio
    async def test_janela_fechada_convida_e_entrega_quando_ele_responde(self, sofia, hamilton, meta):
        pid = await self._pedido(sofia, janela=False)
        await _login(sofia)
        await sofia.post(f"/painel/ferias/{pid}/parecer", data={"decisao": "aprovar"})
        assert len(_alertas(meta)) == 1 and _textos(meta) == []
        modelo = ModeloDeTerapeuta(_fala("não deveria falar"))
        with patch.object(llm_client, "get_llm_client", return_value=modelo):
            await _texto_de(sofia, TACIA, "Oi", "wamid.oi")
            await _texto_de(sofia, TACIA, "Obrigada!", "wamid.obg")
        textos = _textos(meta)
        assert "foram aprovadas" in textos[0]
        assert sum("foram aprovadas" in t for t in textos) == 1
