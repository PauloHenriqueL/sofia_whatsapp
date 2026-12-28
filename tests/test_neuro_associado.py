"""Equipe da neuro e paciente associado da Allos no encaminhamento (Thainá, 18/12/2026)."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa, Escalada
from app.services import (
    cadastro, captacao, cobranca, config_negocio, encaminhamento, hamilton_client, pesquisa,
)
from tests import test_encaminhamento as base
from tests.test_encaminhamento import _debounce_rapido, hamilton, meta, sofia  # noqa: F401

VARS = ["Maria", "Amanda Souza", "terça, 18/11, às 19h"]


class TestNeuro:
    def test_proposta_sem_a_palavra_terapia(self):
        livre = encaminhamento.texto_da_proposta(VARS, saudacao=False, neuro=True)
        assert livre == ("Sua conversa inicial sobre a avaliação neuropsicológica, com a "
                         "psicóloga Amanda Souza, ficou reservada para terça, 18/11, às 19h. "
                         "Ela é online e gratuita.\n\nFunciona para você?")
        template = encaminhamento.texto_da_proposta(VARS, neuro=True)
        assert template.startswith("Olá, Maria! Sua conversa inicial sobre")
        for texto in (livre, template):
            assert "terapia" not in texto.lower() and "terapeuta" not in texto.lower()

    def test_duas_opcoes_e_aproximado(self):
        texto = encaminhamento.texto_da_proposta(
            VARS, opcao=2, saudacao=False, neuro=True, aproximado=True)
        assert texto.startswith("Opção 2 de 2: sua conversa inicial sobre")
        assert encaminhamento.AVISO_APROXIMADO in texto

    def test_confirmacao_sem_sessao_nem_mensalidade(self):
        texto = encaminhamento.texto_paciente_confirmado(
            "Amanda Souza", "terça, 18/11, às 19h", neuro=True)
        assert "conversa inicial" in texto and "online e gratuita" in texto
        assert "sessão" not in texto and "mensalidade" not in texto

    def test_fora_da_neuro_nada_muda(self):
        assert "sua terapia" in encaminhamento.texto_da_proposta(VARS, saudacao=False)


class TestAssociado:
    CAPTACOES = [{"pk_captacao": 16, "nome": "Associado da ALLOS"},
                 {"pk_captacao": 1, "nome": "@associacaoallos"}]

    def test_reconhece_so_a_captacao_de_associado(self):
        assert captacao.e_associado(self.CAPTACOES[0])
        assert not captacao.e_associado(self.CAPTACOES[1])

    def test_lista_do_roteiro_marca_que_nao_paga(self):
        linhas = captacao.linhas_para_prompt(self.CAPTACOES)
        assert "Associado da ALLOS [ASSOCIADO DA ALLOS: NÃO PAGA]" in linhas

    def test_cadastro_vai_com_valor_zero(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana", "is_parceria": True, "associado_allos": True,
             "captacao_id": 16})
        assert payload["vlr_sessao"] == "0.00"
        assert payload["tipo_pagamento"] == "parceria"

    async def _validar(self, captacao_id):
        from unittest.mock import AsyncMock, patch

        from app.routers import webhook

        with patch.object(captacao, "listar", AsyncMock(return_value=self.CAPTACOES)):
            return await webhook._validar_captacao({"captacao_id": captacao_id})

    def test_escolher_associado_tira_a_cobranca(self):
        import asyncio

        argumentos = asyncio.run(self._validar(16))
        assert argumentos["is_parceria"] is True and argumentos["associado_allos"] is True
        argumentos = asyncio.run(self._validar(1))
        assert argumentos["is_parceria"] is False and "associado_allos" not in argumentos


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
    await engine.dispose()


class TestNeuroSemCobrancaNemPesquisa:
    """Thainá, 28/12/2026: a conversa inicial da neuro não gera mensalidade."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marca, escalada, texto, cobra", [
        (True, False, "", False),          # aceite da equipe da neuro
        (None, True, "", False),           # marcada à mão, fora do painel
        (False, True, "", True),           # veio pela neuro e começou terapia
        (None, False, "sou neurodivergente, quero terapia", True),
    ])
    async def test_quem_recebe(self, session, marca, escalada, texto, cobra):
        dados = {"motivo_busca": texto, "cadastro_novo": True}
        if marca is not None:
            dados[pesquisa.CHAVE_ATENDIMENTO_NEURO] = marca
        c = Conversa(numero_whatsapp="5531999998888", paciente_hamilton_id=500,
                     dados_coletados=dados)
        session.add(c)
        await session.flush()
        if escalada:
            session.add(Escalada(conversa_id=c.id, motivo="neuro_reuniao"))
        await session.commit()
        cliente = AsyncMock()
        cliente.status_primeira_consulta.return_value = {
            500: {"primeira_consulta_realizada": True}}
        with patch.dict(config_negocio._cache, {"cobranca_ativa": True}), \
                patch.object(hamilton_client, "get_hamilton_client", return_value=cliente), \
                patch.object(cadastro, "foi_cadastro_novo", return_value=True), \
                patch.object(cobranca, "iniciar", AsyncMock(return_value=True)) as iniciar:
            assert await cobranca._elegivel(session, c) is cobra
            await cobranca.rodar_cobrancas(
                session, datetime(2027, 1, 5, 15, tzinfo=timezone.utc))
            assert iniciar.await_count == int(cobra)
            assert await pesquisa._pacientes_da_sofia(session) == ([500] if cobra else [])


class TestAceiteDaNeuro:
    @pytest.mark.asyncio
    async def test_fluxo_inteiro_sem_sessao_nem_mensalidade(
            self, sofia, hamilton, meta, monkeypatch):
        mensagens = {
            "paciente": {**base.MENSAGENS["paciente"], "neuro": True,
                         "template": "proposta_conversa_neuro"},
            "terapeuta": {**base.MENSAGENS["terapeuta"],
                          "template": "encaminhamento_conversa_neuro",
                          "variaveis": base.MENSAGENS["terapeuta"]["variaveis"][:5]},
        }
        monkeypatch.setattr(base, "MENSAGENS", mensagens)
        await base._toque(sofia, base.PACIENTE, "Pode ser", "prop_sim:42", "wamid.n1")
        await base._toque(sofia, base.TACIA, "Aceito", "enc_aceito:42", "wamid.n2")
        [aceite] = [t for t in base._textos_para(meta, base.TACIA)]
        confirmado = base._textos_para(meta, base.PACIENTE)[-1]
        assert "conversa inicial com Maria Clara Souza" in aceite
        assert "online e gratuita" in confirmado
        for texto in (aceite, confirmado):
            assert not any(p in texto.lower() for p in ("sessão", "mensalidade", "terapia"))
        async with sofia.banco() as s:
            c = (await s.execute(select(Conversa).where(
                Conversa.numero_whatsapp == base.PACIENTE))).scalar_one()
        assert c.dados_coletados[pesquisa.CHAVE_ATENDIMENTO_NEURO] is True
