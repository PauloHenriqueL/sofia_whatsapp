"""Aviso ao terapeuta quando o paciente não paga a 1ª mensalidade (03/12/2026).

O que estes testes seguram:
1. Só aparece quem a cobrança não fechou há 3 dias, sem pagamento nem
   "Resolvido" (Pix com comprovante, parceria e já avisado ficam de fora).
2. O template vai sem o nome do paciente; o nome sai no "Ver", só para o
   terapeuta guardado no vínculo.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services import config_negocio, conversation, sem_pagamento, whatsapp_client

AGORA = datetime.now(timezone.utc)
TERAPEUTA = {"id": 7, "nome": "Fernanda Teste", "telefone": "+5531988887777"}


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _paciente(session, numero="5531911112222", dias=4, status="sem_resposta", **dados):
    conversa = Conversa(
        numero_whatsapp=numero,
        paciente_hamilton_id=500,
        dados_coletados={"nome_completo": "Maria Clara Souza",
                         sem_pagamento.CHAVE_TERAPEUTA: TERAPEUTA, **dados},
        cobranca_iniciada_em=AGORA - timedelta(days=dias + 2),
        cobranca_encerrada_em=AGORA - timedelta(days=dias),
        cobranca_status=status,
    )
    session.add(conversa)
    await session.commit()
    return conversa


class TestQuemAparece:
    @pytest.mark.asyncio
    async def test_cobranca_encerrada_ha_3_dias_sem_pagamento(self, session):
        await _paciente(session)
        [item] = await sem_pagamento.pendentes(session, AGORA)
        assert item["nome"] == "Maria Clara Souza"
        assert item["terapeuta"] == "Fernanda Teste"

    @pytest.mark.asyncio
    async def test_quem_nao_aparece(self, session):
        await _paciente(session, "5531900000001", dias=1)  # cedo demais
        await _paciente(session, "5531900000002", status="comprovante")  # Pix a conferir
        await _paciente(session, "5531900000003", is_parceria=True)
        await _paciente(session, "5531900000004", **{sem_pagamento.CHAVE_AVISADO: "x"})
        assert await sem_pagamento.pendentes(session, AGORA) == []


class TestAviso:
    @pytest.mark.asyncio
    async def test_template_sem_o_nome_e_botao_ver(self, session, monkeypatch):
        monkeypatch.setitem(config_negocio._cache, "template_pagamento_pendente", "pag_pendente")
        conversa = await _paciente(session)
        envio = AsyncMock(return_value={"messages": [{"id": "w1"}]})
        with patch.object(whatsapp_client, "enviar_template", envio):
            assert await sem_pagamento.avisar_terapeuta(session, conversa) == "avisado"
        envio.assert_awaited_once_with(
            "+5531988887777", "pag_pendente", ["Fernanda"], botoes=[f"pagpend:{conversa.id}"])
        assert (conversa.dados_coletados or {}).get(sem_pagamento.CHAVE_AVISADO)
        assert await sem_pagamento.pendentes(session, AGORA) == []

    @pytest.mark.asyncio
    async def test_sem_terapeuta_registrado(self, session):
        conversa = await _paciente(session, **{sem_pagamento.CHAVE_TERAPEUTA: None})
        assert await sem_pagamento.avisar_terapeuta(session, conversa) == "sem_terapeuta"

    @pytest.mark.asyncio
    async def test_ver_mostra_o_nome_e_a_orientacao_so_ao_terapeuta(self, session):
        paciente = await _paciente(session)
        terapeuta = Conversa(numero_whatsapp="5531988887777", eh_terapeuta=True)
        estranho = Conversa(numero_whatsapp="5531977776666", eh_terapeuta=True)
        session.add_all([terapeuta, estranho])
        await session.commit()
        envio = AsyncMock()
        with patch.object(conversation, "enviar_texto_e_registrar", envio):
            await sem_pagamento.responder_botao(session, terapeuta, paciente.id)
            texto = envio.await_args.args[2]
            assert "Maria Clara Souza" in texto
            assert "registre a desistência no Hamilton" in texto
            await sem_pagamento.responder_botao(session, estranho, paciente.id)
            assert envio.await_args.args[2] == sem_pagamento.TEXTO_NAO_ACHEI

    def test_codigo_do_botao(self):
        assert sem_pagamento.codigo_do_botao("pagpend:12") == 12
        assert sem_pagamento.codigo_do_botao("agenda_hoje:2026-12-03") is None


class TestTerapeutaPeloHamilton:
    @pytest.mark.asyncio
    async def test_sem_terapeuta_guardado_pergunta_ao_hamilton(self, session):
        from app.services import hamilton_client

        await _paciente(session, **{sem_pagamento.CHAVE_TERAPEUTA: None})
        cliente = AsyncMock()
        cliente.status_primeira_consulta.return_value = {500: {"terapeuta": TERAPEUTA}}
        with patch.object(hamilton_client, "get_hamilton_client", return_value=cliente):
            [item] = await sem_pagamento.pendentes(session, AGORA)
        assert item["terapeuta"] == "Fernanda Teste"


class TestEsperaSemQuemDesistiu:
    """Eduardo, 03/12/2026: desistência registrada no Hamilton e ele seguia na
    espera pela 1ª sessão."""

    def test_saida_registrada_depois_do_cadastro(self):
        from app.services import acompanhamento

        assert acompanhamento.saiu_antes_de_comecar(
            {"created_at": "2026-11-24", "saida_registrada_em": "2026-12-03T10:00:00"})
        assert acompanhamento.saiu_antes_de_comecar({"ativo": False})
        assert not acompanhamento.saiu_antes_de_comecar({"created_at": "2026-11-24"})
        assert not acompanhamento.saiu_antes_de_comecar(
            {"created_at": "2026-11-24", "saida_registrada_em": "2025-01-10T10:00:00"})

    @pytest.mark.asyncio
    async def test_arquivada_ou_desistente_sai_da_espera(self, session):
        from app.services import acompanhamento

        session.add_all([
            Conversa(numero_whatsapp="5531900000010", paciente_hamilton_id=1),
            Conversa(numero_whatsapp="5531900000011", paciente_hamilton_id=2),
            Conversa(numero_whatsapp="5531900000012", paciente_hamilton_id=3, arquivada_em=AGORA),
        ])
        await session.commit()
        cliente = AsyncMock()
        cliente.status_primeira_consulta.return_value = {
            1: {"nome": "Espera", "created_at": "2026-11-24", "primeira_consulta_realizada": False},
            2: {"nome": "Desistiu", "created_at": "2026-11-24", "primeira_consulta_realizada": False,
                "saida_registrada_em": "2026-12-03T10:00:00"},
            3: {"nome": "Arquivada", "created_at": "2026-11-24", "primeira_consulta_realizada": False},
        }
        dados = await acompanhamento.montar_acompanhamento(session, hamilton=cliente)
        assert [e["nome"] for e in dados["espera"]] == ["Espera"]
