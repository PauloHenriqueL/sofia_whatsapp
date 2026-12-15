"""Política de privacidade (LGPD): página pública, sem login e sem o PWA do painel."""

import httpx
import pytest
from httpx import ASGITransport

from app.main import app


@pytest.mark.asyncio
async def test_abre_sem_login_e_sem_oferecer_instalar_o_painel():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/privacidade")
    assert resp.status_code == 200
    assert "O que a Sofia faz com o que você conta" in resp.text
    assert "CPF fica escondido na conversa guardada" in resp.text
    assert "manifest" not in resp.text
    assert "serviceWorker" not in resp.text
