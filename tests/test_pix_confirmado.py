"""Pix conferido pela coordenação: aviso ao terapeuta (22/12/2026)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.models import Conversa, Escalada, Mensagem
from app.routers import webhook
from app.services import hamilton_client, hoje, pix_confirmado, sem_pagamento, whatsapp_client
from tests.test_painel import _login, ambiente  # noqa: F401

AGORA = datetime.now(timezone.utc)
TERAPEUTA = {"id": 7, "nome": "Fernanda Teste", "telefone": "+5531988887777"}


def _envio():
    """Cada envio devolve um código próprio, como a Meta (a coluna é única)."""
    numeros = count(1)
    return AsyncMock(side_effect=lambda *a, **k: {"messages": [{"id": f"w-envio-{id(numeros)}-{next(numeros)}"}]})


@pytest_asyncio.fixture
async def cena(ambiente):  # noqa: F811
    client, maker = ambiente
    await _login(client)
    hamilton = AsyncMock()
    hamilton.status_primeira_consulta.return_value = {500: {"terapeuta": TERAPEUTA}}
    texto, template = _envio(), _envio()
    with patch.object(hamilton_client, "get_hamilton_client", return_value=hamilton), \
            patch.object(whatsapp_client, "enviar_texto", texto), \
            patch.object(whatsapp_client, "enviar_template", template):
        async with maker() as s:
            yield client, s, hamilton, texto, template


async def _paciente(s, motivos=("anexo_recebido",), **dados):
    c = Conversa(
        numero_whatsapp="5531911112222", paciente_hamilton_id=500, modo="humano",
        dados_coletados={"nome_completo": "Maria Clara Souza", **dados},
        cobranca_iniciada_em=AGORA - timedelta(hours=2),
        cobranca_encerrada_em=AGORA - timedelta(hours=1), cobranca_status="comprovante")
    s.add(c)
    await s.flush()
    s.add_all([Escalada(conversa_id=c.id, motivo=m) for m in motivos])
    s.add(Mensagem(conversa_id=c.id, direcao="recebida", origem="paciente", tipo="image"))
    await s.commit()
    return c


async def _terapeuta(s, horas=1):
    t = Conversa(numero_whatsapp="5531988887777", eh_terapeuta=True)
    s.add(t)
    await s.flush()
    s.add(Mensagem(conversa_id=t.id, direcao="recebida", origem="paciente", texto="oi",
                   criada_em=AGORA - timedelta(hours=horas)))
    await s.commit()
    return t


async def _clicar(client, c, valor="200,00"):
    r = await client.post(f"/painel/conversas/{c.id}/confirmar-pix", data={"valor": valor})
    assert r.status_code == 303
    return r.headers["location"].split("pix=")[1]


@pytest.mark.parametrize("texto,valor", [
    ("200", "200"), ("200,00", "200"), ("R$ 1.200,50", "1200.50"), ("200.00", "200"),
    ("1.200", "1200"), ("", None), ("0", None), ("-5", None), ("abc", None), ("2,000", None),
    ("nan", None), ("999999", None),
])
def test_ler_valor(texto, valor):
    assert pix_confirmado.ler_valor(texto) == (Decimal(valor) if valor else None)


@pytest.mark.asyncio
async def test_janela_aberta_avisa_e_fecha_a_cobranca(cena):
    client, s, _, texto, template = cena
    c = await _paciente(s)
    await _terapeuta(s)
    assert await _clicar(client, c, "1200,5") == "avisado"
    numero, fala = texto.await_args.args
    assert numero == "5531988887777"
    for parte in ("Fernanda", "Maria Clara Souza", "R$ 1.200,50", "registre", "Hamilton"):
        assert parte in fala
    texto.assert_awaited_once()  # nada vai ao paciente
    template.assert_not_awaited()
    await s.refresh(c)
    assert c.cobranca_status == "pix_confirmado" and c.cobranca_resolvida_em
    assert await hoje._escaladas_abertas(s) == [] and await hoje._sem_resposta(s) == []
    pagina = await client.get(f"/painel/conversas/{c.id}/?pix=avisado")
    assert "R$ 1.200,50" in pagina.text and "A Sofia avisou o terapeuta" in pagina.text


@pytest.mark.asyncio
async def test_clique_repetido_nao_avisa_de_novo(cena):
    client, s, _, texto, _ = cena
    c = await _paciente(s)
    await _terapeuta(s)
    await _clicar(client, c)
    assert await _clicar(client, c, "200") == "repetido"
    texto.assert_awaited_once()


@pytest.mark.asyncio
async def test_janela_fechada_convida_uma_vez_e_entrega_na_resposta(cena):
    client, s, _, texto, template = cena
    c = await _paciente(s)
    t = await _terapeuta(s, horas=30)
    assert await _clicar(client, c, "200") == "convite"
    assert await _clicar(client, c, "250") == "na_fila"
    template.assert_awaited_once()
    texto.assert_not_awaited()
    await s.refresh(t)
    await webhook._responder_a_terapeuta(
        s, t, {"type": "button", "id": "w9", "button": {"text": "Pode falar"}})
    falas = [a.args[1] for a in texto.await_args_list]
    assert len(falas) == 2 and "200,00" in falas[0] and "250,00" in falas[1]
    assert not await pix_confirmado.entregar_pendentes(s, t)


@pytest.mark.asyncio
async def test_vale_o_terapeuta_atual_do_hamilton(cena):
    client, s, hamilton, texto, _ = cena
    antigo = {"id": 1, "nome": "Antigo", "telefone": "+5531900000000"}
    c = await _paciente(s, **{sem_pagamento.CHAVE_TERAPEUTA: antigo})
    await _terapeuta(s)
    await _clicar(client, c)
    assert texto.await_args.args[0] == "5531988887777"


@pytest.mark.asyncio
async def test_sem_terapeuta_confirma_e_pede_aviso_a_mao(cena):
    client, s, hamilton, texto, template = cena
    hamilton.status_primeira_consulta.return_value = {}
    c = await _paciente(s)
    assert await _clicar(client, c) == "sem_terapeuta"
    texto.assert_not_awaited()
    template.assert_not_awaited()
    assert "avise à mão" in (await client.get(f"/painel/conversas/{c.id}/")).text


@pytest.mark.asyncio
async def test_falha_no_envio_nao_confirma(cena):
    client, s, _, texto, _ = cena
    texto.side_effect = whatsapp_client.WhatsAppError("fora")
    c = await _paciente(s)
    await _terapeuta(s)
    assert await _clicar(client, c) == "erro"
    await s.refresh(c)
    assert c.cobranca_resolvida_em is None and not pix_confirmado.historico(c)


@pytest.mark.asyncio
async def test_outra_escalada_continua_na_fila(cena):
    client, s, *_ = cena
    c = await _paciente(s, motivos=("anexo_recebido", "crise"))
    await _terapeuta(s)
    await _clicar(client, c)
    abertas = (await s.execute(select(Escalada.motivo).where(Escalada.resolvida_em.is_(None)))).scalars().all()
    assert abertas == ["crise"]


@pytest.mark.asyncio
async def test_parceria_nao_tem_o_card(cena):
    client, s, *_ = cena
    c = await _paciente(s, is_parceria=True)
    assert "Pagamento no Pix" not in (await client.get(f"/painel/conversas/{c.id}/")).text
    r = await client.post(f"/painel/conversas/{c.id}/confirmar-pix", data={"valor": "200"})
    assert r.status_code == 400
