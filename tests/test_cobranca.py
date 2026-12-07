"""Testes da cobrança da mensalidade (Demanda D).

A conversa em si é conduzida por LLM e não dá pra testar. O que dá — e é o que
está aqui — são as **regras em volta**: quem pode ser cobrado, quem nunca pode,
o que acontece quando a mensagem não sai, e a assinatura sem pro-rata.

O caso mais importante do arquivo é `test_nao_cobra_quem_faltou_a_primeira_sessao`:
o gatilho da pesquisa (signal na CRIAÇÃO da consulta) e o da cobrança
(`is_realizado=True`) divergem no mesmo registro, e confundir os dois cobraria
quem não foi atendido.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Mensagem
from app.services import (
    cobranca,
    config_negocio,
    hamilton_client,
    links,
    pagamentos,
    stripe_client,
    whatsapp_client,
)

AGORA = datetime(2026, 8, 8, 12, 0, 0, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.fixture(autouse=True)
def _cobranca_ligada():
    """A cobrança nasce desligada; nos testes ela precisa estar ligada."""
    original = config_negocio.valor("cobranca_ativa")
    config_negocio._cache["cobranca_ativa"] = True
    yield
    config_negocio._cache["cobranca_ativa"] = original


async def _conversa(session, **kwargs):
    dados = {
        "numero_whatsapp": "5531999998888",
        "paciente_hamilton_id": 500,
        "dados_coletados": {"nome_completo": "Maria Silva"},
    }
    dados.update(kwargs)
    conversa = Conversa(**dados)
    session.add(conversa)
    await session.flush()
    return conversa


def _hamilton(realizada=True, pid=500):
    cliente = AsyncMock()
    cliente.status_primeira_consulta.return_value = {
        pid: {
            "pk_paciente": pid,
            "nome": "Maria Silva",
            "created_at": "2026-07-20",
            "primeira_consulta_realizada": realizada,
            "dat_primeira_consulta": "2026-08-01" if realizada else None,
        }
    }
    return cliente


class TestQuemPodeSerCobrado:
    @pytest.mark.asyncio
    async def test_cobra_quem_teve_a_primeira_sessao_realizada(self, session):
        await _conversa(session)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton(realizada=True)
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 1
        mock_iniciar.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_nao_cobra_quem_faltou_a_primeira_sessao(self, session):
        """O gatilho é `is_realizado`, não "a consulta foi lançada".

        O signal que cria a pesquisa dispara na CRIAÇÃO da consulta e ignora
        `is_realizado` — quem faltou recebe a pesquisa perguntando "como foi sua
        primeira sessão". Cobrar com o mesmo sinal cobraria quem não foi atendido.
        """
        await _conversa(session)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton(realizada=False)
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nunca_cobra_paciente_de_parceria(self, session):
        """Prefeitura/convênio paga por fora; a pessoa não deve nada."""
        await _conversa(session, dados_coletados={"nome_completo": "Maria", "is_parceria": True})
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nao_cobra_duas_vezes(self, session):
        await _conversa(session, cobranca_iniciada_em=AGORA - timedelta(days=3))
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_nao_cobra_quem_esta_em_pesquisa(self, session):
        """Quem está em pesquisa é cobrado por `pesquisa.finalizar`, não pelo cron."""
        await _conversa(session, pesquisa_avaliacao_id=10)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_desligada_no_painel_nao_aborda_ninguem(self, session):
        config_negocio._cache["cobranca_ativa"] = False
        await _conversa(session)
        await session.commit()
        with patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cobra_mesmo_com_a_conversa_escalada(self, session):
        """Decisão do Paulo: sessão realizada ⇒ a conversa TEM que acontecer."""
        await _conversa(session, modo="humano", estado="escalado")
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)):
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 1

    @pytest.mark.asyncio
    async def test_hamilton_fora_do_ar_nao_cobra_ninguem(self, session):
        """Sem confirmação de que a sessão aconteceu, ninguém é cobrado."""
        await _conversa(session)
        await session.commit()
        cliente = AsyncMock()
        cliente.status_primeira_consulta.side_effect = hamilton_client.HamiltonError("fora")
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=cliente
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["enviadas"] == 0
        mock_iniciar.assert_not_awaited()


class TestValorCobrado:
    def test_usa_o_preco_de_tabela(self):
        conversa = Conversa(numero_whatsapp="5531", dados_coletados={})
        config_negocio._cache["preco_terapia_mensal"] = 200
        assert cobranca.valor_mensal(conversa) == 200

    def test_desconto_autorizado_tem_precedencia(self):
        """A Sofia não pode prometer um valor na conversa e cobrar outro."""
        conversa = Conversa(numero_whatsapp="5531", dados_coletados={}, desconto_valor=150)
        config_negocio._cache["preco_terapia_mensal"] = 200
        assert cobranca.valor_mensal(conversa) == 150


def _janela(aberta: bool):
    return patch.object(cobranca, "_janela_aberta", AsyncMock(return_value=aberta))


class TestEnvioQueFalha:
    """Com a janela de 24h aberta: a cobrança sai como fala da Sofia."""

    @pytest.mark.asyncio
    async def test_envio_que_falha_vai_pra_fila_da_thaina(self, session):
        """Falha de envio não some: marca `sem_janela` e aparece no painel.

        Retentar no próximo tick seria retentar pra sempre.
        """
        conversa = await _conversa(session)
        await session.commit()
        with _janela(True), patch.object(
            cobranca, "_criar_link", AsyncMock(return_value="https://x")
        ), patch.object(
            cobranca, "_turno", AsyncMock(return_value="Oi, sobre a mensalidade...")
        ), patch.object(
            cobranca, "_enviar", AsyncMock(return_value=False)
        ):
            ok = await cobranca.iniciar(session, conversa, AGORA)
        assert ok is False
        assert conversa.cobranca_status == "sem_janela"
        # Encerrada junto: não fica "em curso" esperando uma resposta que não vem.
        assert conversa.cobranca_encerrada_em is not None
        assert cobranca.em_cobranca(conversa) is False

    @pytest.mark.asyncio
    async def test_envio_ok_liga_o_modo_cobranca(self, session):
        conversa = await _conversa(session)
        await session.commit()
        with _janela(True), patch.object(
            cobranca, "_criar_link", AsyncMock(return_value="https://x")
        ), patch.object(
            cobranca, "_turno", AsyncMock(return_value="Oi, sobre a mensalidade...")
        ), patch.object(
            cobranca, "_enviar", AsyncMock(return_value=True)
        ):
            ok = await cobranca.iniciar(session, conversa, AGORA)
        assert ok is True
        assert conversa.cobranca_status == "enviada"
        assert cobranca.em_cobranca(conversa) is True

    @pytest.mark.asyncio
    async def test_sem_link_ainda_cobra_mas_registra_o_erro(self, session):
        """Stripe fora do ar não cancela a cobrança: sobra o Pix."""
        conversa = await _conversa(session)
        await session.commit()
        with _janela(True), patch.object(
            cobranca, "_criar_link", AsyncMock(return_value=None)
        ), patch.object(
            cobranca, "_turno", AsyncMock(return_value="Oi, a chave Pix é...")
        ), patch.object(cobranca, "_enviar", AsyncMock(return_value=True)):
            await cobranca.iniciar(session, conversa, AGORA)
        assert conversa.cobranca_status == "erro_link"
        assert cobranca.em_cobranca(conversa) is True


async def _recebida(session, conversa, texto="Oi"):
    """Mensagem do paciente agora: abre a janela de 24h."""
    session.add(
        Mensagem(conversa_id=conversa.id, direcao="recebida", origem="paciente", texto=texto)
    )
    await session.flush()


def _template_ok():
    return patch.object(
        whatsapp_client,
        "enviar_template",
        AsyncMock(return_value={"messages": [{"id": "wamid.convite"}]}),
    )


class TestConviteForaDaJanela:
    """Thainá, 30/11/2026: a primeira sessão acontece dias depois da última
    mensagem do paciente, e fora da janela de 24h texto livre não chega. A Sofia
    manda o convite aprovado e cobra quando a pessoa responder."""

    @pytest.mark.asyncio
    async def test_janela_fechada_manda_o_convite_e_nao_fala_de_dinheiro(self, session, monkeypatch):
        conversa = await _conversa(session)
        await session.commit()
        monkeypatch.setitem(config_negocio._cache, "template_inicio_contato", "inicio_contato_allos")
        with _template_ok() as envio, patch.object(
            cobranca, "_criar_link", AsyncMock()
        ) as link, patch.object(cobranca, "_turno", AsyncMock()) as turno:
            ok = await cobranca.iniciar(session, conversa, AGORA)

        assert ok is True
        envio.assert_awaited_once_with("5531999998888", "inicio_contato_allos", ["Maria"])
        link.assert_not_awaited()
        turno.assert_not_awaited()
        assert conversa.cobranca_status == cobranca.CONVITE
        assert cobranca.convite_pendente(conversa) is True
        # Ainda não está em cobrança: o relógio do lembrete não começa no convite.
        assert cobranca.em_cobranca(conversa) is False
        assert conversa.cobranca_iniciada_em is None
        assert cobranca.STATUS_LABELS[cobranca.CONVITE]

    @pytest.mark.asyncio
    async def test_sem_template_vai_pra_fila_da_thaina(self, session, monkeypatch):
        conversa = await _conversa(session)
        await session.commit()
        monkeypatch.setitem(config_negocio._cache, "template_inicio_contato", "")
        ok = await cobranca.iniciar(session, conversa, AGORA)
        assert ok is False
        assert conversa.cobranca_status == "sem_janela"
        assert cobranca.em_cobranca(conversa) is False

    @pytest.mark.asyncio
    async def test_quem_ja_recebeu_o_convite_nao_recebe_outro(self, session):
        await _conversa(session, cobranca_status=cobranca.CONVITE)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        mock_iniciar.assert_not_awaited()
        assert resumo["enviadas"] == resumo["convites"] == 0

    @pytest.mark.asyncio
    async def test_resposta_ao_convite_comeca_a_cobranca_vendo_o_que_ela_disse(self, session):
        conversa = await _conversa(session, cobranca_status=cobranca.CONVITE)
        await _recebida(session, conversa, "Oi, pode falar")
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(
            cobranca, "_criar_link", AsyncMock(return_value="https://x")
        ), patch.object(
            cobranca, "_turno", AsyncMock(return_value="Oi, Maria! Sobre a mensalidade...")
        ) as turno, patch.object(cobranca, "_enviar", AsyncMock(return_value=True)):
            ok = await cobranca.comecar_pela_resposta(session, conversa)

        assert ok is True
        assert conversa.cobranca_status == "enviada"
        assert cobranca.em_cobranca(conversa) is True
        assert cobranca.convite_pendente(conversa) is False
        historico = turno.await_args.kwargs["historico"]
        assert any(m.get("content") == "Oi, pode falar" for m in historico)

    @pytest.mark.asyncio
    async def test_resposta_de_quem_ja_foi_resolvido_nao_cobra(self, session):
        """A coordenação marcou como resolvido depois do convite: nada de cobrar."""
        conversa = await _conversa(
            session, cobranca_status=cobranca.CONVITE, cobranca_resolvida_em=AGORA
        )
        await _recebida(session, conversa)
        await session.commit()
        with patch.object(cobranca, "iniciar", AsyncMock()) as mock_iniciar:
            ok = await cobranca.comecar_pela_resposta(session, conversa)
        assert ok is False
        mock_iniciar.assert_not_awaited()
        assert cobranca.convite_pendente(conversa) is False

    @pytest.mark.asyncio
    async def test_erro_ao_comecar_nao_deixa_a_pessoa_sem_resposta(self, session):
        conversa = await _conversa(session, cobranca_status=cobranca.CONVITE)
        await _recebida(session, conversa)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(side_effect=RuntimeError("x"))):
            ok = await cobranca.comecar_pela_resposta(session, conversa)
        # O turno segue o caminho normal; o convite continua valendo.
        assert ok is False
        assert cobranca.convite_pendente(conversa) is True

    @pytest.mark.asyncio
    async def test_de_madrugada_nao_aborda_ninguem(self, session):
        await _conversa(session)
        await session.commit()
        madrugada = datetime(2026, 8, 8, 5, 0, tzinfo=timezone.utc)  # 2h em Brasília
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            await cobranca.rodar_cobrancas(session, madrugada)
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_uma_cobranca_com_o_modelo_por_rodada(self, session):
        """Janela aberta chama a OpenAI e o Stripe: uma por rodada, o resto na
        seguinte. A rodada divide os 30s do cron com os lembretes."""
        a = await _conversa(session)
        b = await _conversa(session, numero_whatsapp="5531977776666", paciente_hamilton_id=501)
        await _recebida(session, a)
        await _recebida(session, b)
        await session.commit()
        cliente = _hamilton()
        cliente.status_primeira_consulta.return_value = {
            500: {"primeira_consulta_realizada": True},
            501: {"primeira_consulta_realizada": True},
        }
        with patch.object(hamilton_client, "get_hamilton_client", return_value=cliente), patch.object(
            cobranca, "iniciar", AsyncMock(return_value=True)
        ) as mock_iniciar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert mock_iniciar.await_count == 1
        assert resumo["enviadas"] == 1

    @pytest.mark.asyncio
    async def test_prazo_estourado_nao_aborda_mais_ninguem(self, session):
        await _conversa(session)
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            await cobranca.rodar_cobrancas(session, AGORA, prazo=0.0)
        mock_iniciar.assert_not_awaited()


def _com_convite(enviado, lembrete=None, **campos):
    dados = {"nome_completo": "Maria Silva", cobranca.CHAVE_CONVITE: enviado.isoformat()}
    if lembrete is not None:
        dados[cobranca.CHAVE_CONVITE_LEMBRETE] = lembrete.isoformat()
    return {"cobranca_status": cobranca.CONVITE, "dados_coletados": dados, **campos}


class TestConviteSemResposta:
    """Thainá, 07/12/2026: o convite sem resposta não tinha prazo. A pessoa ficava
    em "Pronto pra cobrança" para sempre, sem lembrete e sem chegar ao card "Sem
    pagamento". Agora: um lembrete (o mesmo convite) e, um dia depois dele sem
    resposta, encerra como `convite_sem_resposta`."""

    @pytest.fixture(autouse=True)
    def _config(self, monkeypatch):
        monkeypatch.setitem(config_negocio._cache, "template_inicio_contato", "inicio_contato_allos")
        monkeypatch.setitem(config_negocio._cache, "cobranca_lembrete_horas", 20)

    @pytest.mark.asyncio
    async def test_antes_da_hora_do_lembrete_nada_acontece(self, session):
        conversa = await _conversa(session, **_com_convite(AGORA - timedelta(hours=5)))
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        envio.assert_not_awaited()
        assert resumo["lembretes_convite"] == resumo["convites_encerrados"] == 0
        assert cobranca.convite_pendente(conversa) is True

    @pytest.mark.asyncio
    async def test_lembra_uma_vez_com_o_mesmo_convite(self, session):
        conversa = await _conversa(session, **_com_convite(AGORA - timedelta(hours=21)))
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
            assert resumo["lembretes_convite"] == 1
            resumo = await cobranca.rodar_cobrancas(session, AGORA + timedelta(hours=1))
        assert resumo["lembretes_convite"] == 0
        envio.assert_awaited_once_with("5531999998888", "inicio_contato_allos", ["Maria"])
        # Continua sendo convite: se ela responder agora, a cobrança começa.
        assert cobranca.convite_pendente(conversa) is True
        assert cobranca.em_cobranca(conversa) is False
        assert (conversa.dados_coletados or {}).get(cobranca.CHAVE_CONVITE_LEMBRETE)

    @pytest.mark.asyncio
    async def test_de_madrugada_o_lembrete_espera_a_manha(self, session):
        madrugada = datetime(2026, 8, 8, 5, 0, tzinfo=timezone.utc)  # 2h em Brasília
        await _conversa(session, **_com_convite(madrugada - timedelta(hours=30)))
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, madrugada)
        envio.assert_not_awaited()
        assert resumo["convites_encerrados"] == 0

    @pytest.mark.asyncio
    async def test_encerra_um_dia_depois_do_lembrete_sem_mexer_na_lista(self, session):
        enviado = AGORA - timedelta(hours=45)
        conversa = await _conversa(
            session, **_com_convite(enviado, lembrete=AGORA - timedelta(hours=25))
        )
        await session.commit()
        await session.refresh(conversa)
        atualizada_antes = conversa.atualizada_em
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        envio.assert_not_awaited()
        assert resumo["convites_encerrados"] == 1
        assert conversa.cobranca_status == cobranca.CONVITE_SEM_RESPOSTA
        assert cobranca.STATUS_LABELS[cobranca.CONVITE_SEM_RESPOSTA]
        assert cobranca._aware(conversa.cobranca_iniciada_em) == enviado
        assert cobranca._aware(conversa.cobranca_encerrada_em) == AGORA
        assert cobranca.convite_pendente(conversa) is False
        assert cobranca.em_cobranca(conversa) is False
        # Encerrar não é atividade da pessoa: a conversa não sobe na lista.
        assert conversa.atualizada_em == atualizada_antes

    @pytest.mark.asyncio
    async def test_encerrado_nao_recebe_convite_novo(self, session):
        await _conversa(
            session,
            **_com_convite(AGORA - timedelta(hours=45), lembrete=AGORA - timedelta(hours=25)),
        )
        await session.commit()
        with patch.object(
            hamilton_client, "get_hamilton_client", return_value=_hamilton()
        ), patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as mock_iniciar:
            await cobranca.rodar_cobrancas(session, AGORA)
            await cobranca.rodar_cobrancas(session, AGORA + timedelta(hours=1))
        mock_iniciar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_convite_antigo_recebe_o_lembrete_antes_de_encerrar(self, session):
        """O convite que saiu antes desta regra (dias atrás, sem lembrete) não é
        encerrado de cara: primeiro o lembrete, depois um dia para responder."""
        conversa = await _conversa(session, **_com_convite(AGORA - timedelta(days=3)))
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
            assert resumo["lembretes_convite"] == 1
            assert resumo["convites_encerrados"] == 0
            assert cobranca.convite_pendente(conversa) is True
            resumo = await cobranca.rodar_cobrancas(session, AGORA + timedelta(hours=25))
        assert resumo["convites_encerrados"] == 1
        assert envio.await_count == 1
        assert conversa.cobranca_status == cobranca.CONVITE_SEM_RESPOSTA

    @pytest.mark.asyncio
    async def test_resolvido_nao_recebe_lembrete_e_encerra_no_prazo(self, session):
        conversa = await _conversa(
            session,
            **_com_convite(AGORA - timedelta(hours=45), cobranca_resolvida_em=AGORA),
        )
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        envio.assert_not_awaited()
        assert resumo["convites_encerrados"] == 1
        assert cobranca.convite_pendente(conversa) is False

    @pytest.mark.asyncio
    async def test_lembrete_que_nao_sai_nao_trava_o_prazo(self, session, monkeypatch):
        monkeypatch.setitem(config_negocio._cache, "template_inicio_contato", "")
        conversa = await _conversa(session, **_com_convite(AGORA - timedelta(hours=21)))
        await session.commit()
        resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["lembretes_convite"] == 0
        # Tentou uma vez; não tenta a cada rodada, e o prazo conta da tentativa.
        assert (conversa.dados_coletados or {}).get(cobranca.CHAVE_CONVITE_LEMBRETE)
        resumo = await cobranca.rodar_cobrancas(session, AGORA + timedelta(hours=25))
        assert resumo["convites_encerrados"] == 1

    @pytest.mark.asyncio
    async def test_encerrado_entra_no_card_sem_pagamento(self, session):
        from app.services import sem_pagamento

        terapeuta = {"id": 7, "nome": "Fernanda Teste", "telefone": "+5531988887777"}
        campos = _com_convite(AGORA - timedelta(hours=45), lembrete=AGORA - timedelta(hours=25))
        campos["dados_coletados"][sem_pagamento.CHAVE_TERAPEUTA] = terapeuta
        await _conversa(session, **campos)
        await session.commit()
        await cobranca.rodar_cobrancas(session, AGORA)

        assert await sem_pagamento.pendentes(session, AGORA + timedelta(days=1)) == []
        [item] = await sem_pagamento.pendentes(session, AGORA + timedelta(days=4))
        assert item["terapeuta"] == "Fernanda Teste"
        assert item["nao_cobrado"] is True

    @pytest.mark.asyncio
    async def test_desligada_no_painel_nao_lembra_nem_encerra(self, session):
        config_negocio._cache["cobranca_ativa"] = False
        conversa = await _conversa(session, **_com_convite(AGORA - timedelta(days=3)))
        await session.commit()
        with _template_ok() as envio:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        envio.assert_not_awaited()
        assert resumo["lembretes_convite"] == resumo["convites_encerrados"] == 0
        assert cobranca.convite_pendente(conversa) is True


class TestRespostaAoConviteNoWebhook:
    """O turno da resposta ao convite (`webhook._responder_turno`)."""

    @pytest.mark.asyncio
    async def test_crise_nunca_vira_cobranca(self, session):
        from app.routers import webhook

        conversa = await _conversa(session, cobranca_status=cobranca.CONVITE)
        await _recebida(session, conversa)
        await session.commit()
        with patch.object(cobranca, "comecar_pela_resposta", AsyncMock()) as comecar, patch.object(
            webhook, "processar_turno_bot", AsyncMock(return_value=None)
        ) as turno_normal:
            await webhook._responder_turno(session, conversa, conversa.numero_whatsapp, crise=True)
        comecar.assert_not_awaited()
        turno_normal.assert_awaited_once()
        assert conversa.cobranca_status == "escalada"
        assert cobranca.ja_abordada(conversa) and not cobranca.em_cobranca(conversa)

    @pytest.mark.asyncio
    async def test_cobranca_comecou_o_turno_normal_nao_roda(self, session):
        from app.routers import webhook

        conversa = await _conversa(session, cobranca_status=cobranca.CONVITE)
        await session.commit()
        with patch.object(
            cobranca, "comecar_pela_resposta", AsyncMock(return_value=True)
        ), patch.object(webhook, "processar_turno_bot", AsyncMock()) as turno_normal:
            await webhook._responder_turno(session, conversa, conversa.numero_whatsapp)
        turno_normal.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_modo_humano_sem_cobranca_volta_ao_aviso(self, session):
        """Passou pelo portão só por causa do convite: se não cobrou, a conversa
        é da equipe e a Sofia não conversa."""
        from app.routers import webhook

        conversa = await _conversa(session, cobranca_status=cobranca.CONVITE, modo="humano")
        await session.commit()
        with patch.object(
            cobranca, "comecar_pela_resposta", AsyncMock(return_value=False)
        ), patch.object(webhook, "processar_turno_bot", AsyncMock()) as turno_normal, patch.object(
            webhook, "_avisar_escalada_uma_vez", AsyncMock()
        ) as aviso:
            await webhook._responder_turno(session, conversa, conversa.numero_whatsapp)
        turno_normal.assert_not_awaited()
        aviso.assert_awaited_once()


class TestLembreteEPrazo:
    @pytest.mark.asyncio
    async def test_manda_um_lembrete_so(self, session):
        config_negocio._cache["cobranca_lembrete_horas"] = 20
        await _conversa(session, cobranca_iniciada_em=AGORA - timedelta(hours=21))
        await session.commit()
        with patch.object(cobranca, "_enviar", AsyncMock(return_value=True)) as mock_enviar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
            assert resumo["lembretes"] == 1
            # Segunda rodada: já lembrou, não lembra de novo.
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["lembretes"] == 0
        assert mock_enviar.await_count == 1

    @pytest.mark.asyncio
    async def test_encerra_por_prazo_sem_mandar_nada(self, session):
        conversa = await _conversa(
            session, cobranca_iniciada_em=AGORA - timedelta(hours=cobranca.HORAS_ENCERRAMENTO + 1)
        )
        await session.commit()
        with patch.object(cobranca, "_enviar", AsyncMock(return_value=True)) as mock_enviar:
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["encerradas"] == 1
        assert conversa.cobranca_status == "sem_resposta"
        assert cobranca.em_cobranca(conversa) is False
        mock_enviar.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_lembrete_que_nao_sai_vai_pra_fila(self, session):
        config_negocio._cache["cobranca_lembrete_horas"] = 20
        conversa = await _conversa(session, cobranca_iniciada_em=AGORA - timedelta(hours=21))
        await session.commit()
        with patch.object(cobranca, "_enviar", AsyncMock(return_value=False)):
            resumo = await cobranca.rodar_cobrancas(session, AGORA)
        assert resumo["lembretes"] == 0
        assert conversa.cobranca_status == "sem_janela"
        assert cobranca.em_cobranca(conversa) is False


class TestFormaDePagamento:
    @pytest.mark.asyncio
    async def test_registra_a_forma_sem_encerrar_o_modo(self, session):
        """Encerrar aqui jogaria a dúvida seguinte no prompt de acolhimento."""
        conversa = await _conversa(session, cobranca_iniciada_em=AGORA)
        await session.commit()
        tc = SimpleNamespace(id="1", name="registrar_forma_pagamento", arguments={"forma": "pix"})
        resultado = await cobranca._registrar_forma(session, conversa, tc)
        assert resultado["forma"] == "pix"
        assert conversa.cobranca_status == "pix"
        assert cobranca.em_cobranca(conversa) is True

    @pytest.mark.asyncio
    async def test_forma_invalida_e_descartada(self, session):
        conversa = await _conversa(session, cobranca_iniciada_em=AGORA)
        await session.commit()
        tc = SimpleNamespace(
            id="1", name="registrar_forma_pagamento", arguments={"forma": "boleto"}
        )
        resultado = await cobranca._registrar_forma(session, conversa, tc)
        assert resultado["status"] == "invalida"
        assert conversa.cobranca_status is None


class TestPrompt:
    def test_sem_chave_pix_manda_nao_oferecer(self, session=None):
        config_negocio._cache["chave_pix"] = ""
        conversa = Conversa(numero_whatsapp="5531", dados_coletados={"nome_completo": "Maria"})
        prompt = cobranca.montar_prompt(conversa, "https://link")
        assert "NÃO oferecido" in prompt
        config_negocio._cache["chave_pix"] = "50.990.346/0001-52"

    def test_sem_link_proibe_inventar(self):
        conversa = Conversa(numero_whatsapp="5531", dados_coletados={"nome_completo": "Maria"})
        prompt = cobranca.montar_prompt(conversa, None)
        assert "NÃO invente um link" in prompt

    def test_injeta_valor_pix_e_link(self):
        config_negocio._cache["preco_terapia_mensal"] = 200
        config_negocio._cache["chave_pix"] = "50.990.346/0001-52"
        conversa = Conversa(
            numero_whatsapp="5531", dados_coletados={"nome_completo": "Maria Silva"}
        )
        prompt = cobranca.montar_prompt(conversa, "https://buy.stripe.com/abc")
        assert "R$ 200" in prompt
        assert "50.990.346/0001-52" in prompt
        assert "https://buy.stripe.com/abc" in prompt
        assert "Maria" in prompt


class TestAssinaturaSemProRata:
    """A cobrança automática usa a MESMA função do painel (unificado em 08/08)."""

    @pytest.mark.asyncio
    async def test_valor_cheio_hoje_e_todo_mes(self):
        capturado = {}

        async def _fake(payload):
            capturado.update(payload)
            return {"url": "https://buy.stripe.com/abc", "id": "plink_1"}

        with patch.object(stripe_client, "criar_payment_link", _fake), patch.object(
            stripe_client, "obter_preco", AsyncMock(side_effect=stripe_client.StripeError("x"))
        ):
            resultado = await pagamentos.criar_assinatura_mensalidade(
                nome="Maria", valor_mensal=200
            )
        sub = capturado["subscription_data"]
        # Nenhum dos três: anchor e pro-rata produziriam valor de entrada diferente
        # por paciente; trial_end faria o checkout dizer "avaliação gratuita".
        assert "billing_cycle_anchor" not in sub
        assert "proration_behavior" not in sub
        assert "trial_end" not in sub
        assert len(capturado["line_items"]) == 1
        assert resultado["valor_entrada"] == "R$ 200,00"

    @pytest.mark.asyncio
    async def test_email_e_opcional(self):
        """Payment Link não tem `customer_email`; o checkout pede se não vier."""
        capturado = {}

        async def _fake(payload):
            capturado.update(payload)
            return {"url": "https://buy.stripe.com/abc", "id": "plink_1"}

        with patch.object(stripe_client, "criar_payment_link", _fake), patch.object(
            stripe_client, "obter_preco", AsyncMock(side_effect=stripe_client.StripeError("x"))
        ):
            await pagamentos.criar_assinatura_mensalidade(nome="Maria", valor_mensal=200)
        assert "customer_email" not in capturado

    @pytest.mark.asyncio
    async def test_email_invalido_ainda_e_rejeitado(self):
        with pytest.raises(pagamentos.ErroValidacao):
            await pagamentos.criar_assinatura_mensalidade(
                nome="Maria", valor_mensal=200, email="não-é-email"
            )


class TestVinculoStripe:
    @pytest.mark.asyncio
    async def test_nao_sobrescreve_referencia_existente(self, session):
        """Um paciente com neuro amarrado não pode perder a referência."""
        conversa = await _conversa(session, stripe_ref="sub_neuro_existente")
        await session.commit()
        with patch.object(stripe_client, "configurado", return_value=True), patch.object(
            pagamentos,
            "criar_assinatura_mensalidade",
            AsyncMock(return_value={"link": "https://x", "ref": "cs_novo"}),
        ):
            link = await cobranca._criar_link(session, conversa)
        # A Sofia manda o link CURTO pro paciente, não a URL do Stripe: cobrança
        # chegando por WhatsApp de um domínio desconhecido é formato de golpe.
        assert link.startswith(links.base_publica() + "/")
        assert await links.resolver(session, link.rsplit("/", 1)[-1]) == "https://x"
        assert conversa.stripe_ref == "sub_neuro_existente"

    @pytest.mark.asyncio
    async def test_amarra_quando_nao_havia_referencia(self, session):
        conversa = await _conversa(session)
        await session.commit()
        with patch.object(stripe_client, "configurado", return_value=True), patch.object(
            pagamentos,
            "criar_assinatura_mensalidade",
            AsyncMock(return_value={"link": "https://x", "ref": "cs_novo"}),
        ):
            await cobranca._criar_link(session, conversa)
        assert conversa.stripe_ref == "cs_novo"

    @pytest.mark.asyncio
    async def test_stripe_desligado_nao_quebra(self, session):
        conversa = await _conversa(session)
        await session.commit()
        with patch.object(stripe_client, "configurado", return_value=False):
            assert await cobranca._criar_link(session, conversa) is None


class TestModeloForaDoArNaCobranca:
    """Até 11/11/2026 o `responder` só dava `return` quando o LLM falhava.

    A pessoa perguntava algo sobre o pagamento e ficava sem resposta nenhuma.
    """

    @pytest.mark.asyncio
    async def test_avisa_em_vez_de_ficar_muda(self, session):
        from app.services import llm_client, pesquisa

        conversa = await _conversa(session, cobranca_iniciada_em=cobranca._agora())
        await session.commit()
        with patch.object(cobranca, "_link_atual", AsyncMock(return_value=None)), patch.object(
            cobranca.contrato, "estado", AsyncMock(return_value=None)
        ), patch.object(
            cobranca, "_turno", AsyncMock(side_effect=llm_client.LLMError("fora"))
        ), patch.object(
            cobranca, "_enviar", AsyncMock(return_value=True)
        ) as mock_enviar:
            await cobranca.responder(session, conversa, conversa.numero_whatsapp)

        mock_enviar.assert_awaited_once()
        assert mock_enviar.await_args.args[2] == pesquisa.RESPOSTA_INSTABILIDADE
        assert cobranca.em_cobranca(conversa)  # a cobrança continua em curso
