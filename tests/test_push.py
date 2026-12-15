"""Notificação no celular (Web Push): inscrição, interruptor, envio e privacidade.

Nenhum teste fala com a rede: o `webpush` é sempre mockado.
"""

import asyncio
import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import pytest_asyncio
import requests
from httpx import ASGITransport
from pywebpush import WebPushException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import InscricaoPush
from app.routers import webhook as webhook_module
from app.services import push, usuarios

SUB = {"endpoint": "https://push.exemplo/abc", "keys": {"p256dh": "chave-p", "auth": "chave-a"}}


@pytest_asyncio.fixture
async def ambiente(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        await usuarios.migrar_usuario_do_env(s)

    async def _get_db_override():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db_override
    monkeypatch.setattr(settings, "push_notificacoes_ativas", True)
    monkeypatch.setattr(settings, "push_vapid_publica", "publica-falsa")
    monkeypatch.setattr(settings, "push_vapid_privada", "privada-falsa")
    monkeypatch.setattr(settings, "push_vapid_contato", "mailto:equipe@exemplo.org")
    transport = ASGITransport(app=app)
    with patch("app.services.push.async_session", maker), patch(
        "app.routers.webhook.async_session", maker
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, maker
    app.dependency_overrides.clear()
    await engine.dispose()


async def _login(client):
    resp = await client.post(
        "/login", data={"usuario": settings.painel_user, "senha": settings.painel_password}
    )
    assert resp.status_code == 303


async def _inscricoes(maker):
    async with maker() as s:
        return (await s.execute(select(InscricaoPush))).scalars().all()


def _mensagem(msg_id="wamid.push1", numero="5531988887777", texto="texto secreto do paciente"):
    return {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "from": numero,
                                    "id": msg_id,
                                    "type": "text",
                                    "text": {"body": texto},
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }


async def _receber(payload):
    """Ingere a mensagem sem rodar o turno da Sofia e espera o push terminar."""
    with patch("app.routers.webhook.serializacao.agendar", MagicMock()):
        await webhook_module.processar_payload(payload)
    await asyncio.gather(*push._tarefas)


class TestRotas:
    @pytest.mark.asyncio
    async def test_exigem_login(self, ambiente):
        client, _ = ambiente
        assert (await client.get("/painel/notificacoes/chave")).status_code == 401
        assert (await client.post("/painel/notificacoes/inscricao", json=SUB)).status_code == 401

    @pytest.mark.asyncio
    async def test_devolve_a_chave_publica(self, ambiente):
        client, _ = ambiente
        await _login(client)
        resp = await client.get("/painel/notificacoes/chave")
        assert resp.json() == {"chave": "publica-falsa"}

    @pytest.mark.asyncio
    async def test_chave_some_com_o_interruptor_desligado(self, ambiente, monkeypatch):
        client, _ = ambiente
        await _login(client)
        monkeypatch.setattr(settings, "push_notificacoes_ativas", False)
        assert (await client.get("/painel/notificacoes/chave")).status_code == 404

    @pytest.mark.asyncio
    async def test_salva_a_inscricao(self, ambiente):
        client, maker = ambiente
        await _login(client)
        assert (await client.post("/painel/notificacoes/inscricao", json=SUB)).status_code == 204
        (inscricao,) = await _inscricoes(maker)
        assert (inscricao.endpoint, inscricao.p256dh, inscricao.auth) == (
            SUB["endpoint"],
            "chave-p",
            "chave-a",
        )

    @pytest.mark.asyncio
    async def test_so_aceita_endpoint_https(self, ambiente):
        client, maker = ambiente
        await _login(client)
        resp = await client.post(
            "/painel/notificacoes/inscricao", json={**SUB, "endpoint": "http://push.exemplo/abc"}
        )
        assert resp.status_code == 422
        assert await _inscricoes(maker) == []

    @pytest.mark.asyncio
    async def test_sem_contato_vapid_fica_desligado(self, ambiente, monkeypatch):
        client, _ = ambiente
        await _login(client)
        monkeypatch.setattr(settings, "push_vapid_contato", "")
        assert not push.ativo()
        assert (await client.get("/painel/notificacoes/chave")).status_code == 404

    @pytest.mark.asyncio
    async def test_mesmo_endpoint_nao_duplica(self, ambiente):
        client, maker = ambiente
        await _login(client)
        for _ in range(2):
            await client.post("/painel/notificacoes/inscricao", json=SUB)
        assert len(await _inscricoes(maker)) == 1


class TestEnvio:
    @pytest.mark.asyncio
    async def test_desligado_nao_envia_nada(self, ambiente, monkeypatch):
        client, maker = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        monkeypatch.setattr(settings, "push_notificacoes_ativas", False)
        with patch("app.services.push.webpush") as mock_webpush:
            await _receber(_mensagem())
        mock_webpush.assert_not_called()

    @pytest.mark.asyncio
    async def test_mensagem_recebida_notifica_cada_inscricao_uma_vez(self, ambiente):
        client, maker = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        await client.post(
            "/painel/notificacoes/inscricao",
            json={**SUB, "endpoint": "https://push.exemplo/outro"},
        )
        with patch("app.services.push.webpush") as mock_webpush:
            await _receber(_mensagem())
        assert mock_webpush.call_count == 2
        assert {c.kwargs["subscription_info"]["endpoint"] for c in mock_webpush.call_args_list} == {
            SUB["endpoint"],
            "https://push.exemplo/outro",
        }

    @pytest.mark.asyncio
    async def test_mensagem_repetida_nao_notifica_de_novo(self, ambiente):
        client, _ = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        with patch("app.services.push.webpush") as mock_webpush:
            await _receber(_mensagem())
            await _receber(_mensagem())
        assert mock_webpush.call_count == 1

    @pytest.mark.asyncio
    async def test_inscricao_expirada_e_apagada(self, ambiente):
        client, maker = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        resposta = MagicMock(status_code=410)
        with patch(
            "app.services.push.webpush", side_effect=WebPushException("gone", response=resposta)
        ):
            await _receber(_mensagem())
        assert await _inscricoes(maker) == []

    @pytest.mark.asyncio
    async def test_aparelho_fora_do_ar_nao_interrompe_os_outros(self, ambiente):
        client, maker = ambiente
        await _login(client)
        for endpoint in ("https://push.exemplo/expirado", SUB["endpoint"], "https://push.exemplo/ok"):
            await client.post("/painel/notificacoes/inscricao", json={**SUB, "endpoint": endpoint})

        def falha_no_segundo(**kwargs):
            endpoint = kwargs["subscription_info"]["endpoint"]
            if endpoint == SUB["endpoint"]:
                raise requests.ConnectionError("fora do ar")
            if endpoint.endswith("expirado"):
                raise WebPushException("gone", response=MagicMock(status_code=410))

        with patch("app.services.push.webpush", side_effect=falha_no_segundo) as mock_webpush:
            await _receber(_mensagem())
        assert mock_webpush.call_count == 3
        assert all(c.kwargs["timeout"] == 10 for c in mock_webpush.call_args_list)
        restantes = {i.endpoint for i in await _inscricoes(maker)}
        assert restantes == {SUB["endpoint"], "https://push.exemplo/ok"}

    @pytest.mark.asyncio
    async def test_falha_passageira_mantem_a_inscricao(self, ambiente):
        client, maker = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        resposta = MagicMock(status_code=500)
        with patch(
            "app.services.push.webpush", side_effect=WebPushException("erro", response=resposta)
        ):
            await _receber(_mensagem())
        assert len(await _inscricoes(maker)) == 1

    @pytest.mark.asyncio
    async def test_conteudo_nao_leva_texto_nome_nem_telefone(self, ambiente):
        client, _ = ambiente
        await _login(client)
        await client.post("/painel/notificacoes/inscricao", json=SUB)
        with patch("app.services.push.webpush") as mock_webpush:
            await _receber(_mensagem(numero="5531988887777", texto="texto secreto do paciente"))
        enviado = mock_webpush.call_args.kwargs["data"]
        for sigilo in ("texto secreto", "5531988887777", "988887777"):
            assert sigilo not in enviado
        dados = json.loads(enviado)
        assert dados["titulo"] == "Sofia"
        assert dados["corpo"] == "Nova mensagem"
        assert dados["url"].startswith("/painel/conversas/")
