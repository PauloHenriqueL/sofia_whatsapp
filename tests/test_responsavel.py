"""Menor de idade: nome completo do responsável no cadastro (Thainá, 04/12/2026)."""

from datetime import date

from app.models import Conversa
from app.services import cadastro, hamilton_client, tools

HOJE = date(2026, 12, 4)


def _conversa(**dados) -> Conversa:
    return Conversa(numero_whatsapp="5531999990000", dados_coletados=dados)


def test_idade():
    assert cadastro.idade("2009-08-24", HOJE) == 17
    assert cadastro.idade("2008-12-04", HOJE) == 18
    assert cadastro.idade("2008-12-05", HOJE) == 17
    assert cadastro.idade("ontem", HOJE) is None


def test_menor_sem_responsavel_segura_uma_vez():
    conversa = _conversa(nome_completo="Ana", data_nascimento="2009-08-24")
    falta = cadastro.falta_responsavel(conversa, HOJE)
    assert falta["status"] == "falta_responsavel"
    # Segunda tentativa sem o nome: cadastra de todo jeito.
    assert cadastro.falta_responsavel(conversa, HOJE) is None


def test_menor_com_responsavel_e_maior_seguem():
    assert cadastro.falta_responsavel(
        _conversa(data_nascimento="2009-08-24", nome_responsavel="Maria Souza"), HOJE) is None
    assert cadastro.falta_responsavel(_conversa(data_nascimento="1990-01-01"), HOJE) is None
    assert cadastro.falta_responsavel(_conversa(), HOJE) is None


def test_responsavel_vai_na_observacao_do_hamilton():
    payload = hamilton_client.mapear_dados(
        {"nome_completo": "Ana", "nome_responsavel": "Maria Souza"})
    assert "Responsável: Maria Souza" in payload["observacao"]


def test_campo_exposto_ao_modelo():
    tool = next(t for t in tools.TOOLS if t["function"]["name"] == tools.CADASTRAR_PACIENTE)
    assert "nome_responsavel" in tool["function"]["parameters"]["properties"]
