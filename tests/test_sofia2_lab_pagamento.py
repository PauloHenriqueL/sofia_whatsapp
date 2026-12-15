"""Sofia-2, entrada no pagamento (testes.md T4.10 e T4.11): a mensagem do pagamento depois da
escolha, a linha da reserva só nas faixas, e quem só pode começar a mais de duas semanas."""

from datetime import datetime, timedelta

import pytest

from app.sofia2 import pagamento_dados
from app.sofia2.efeito import Contexto
from app.sofia2.escolha import CLINICA_ALLOS, CLINICA_ESCOLA
from app.sofia2.identificacao_descoberta import SI
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos
from app.sofia2.relogio import FUSO

HOJE = datetime(2026, 12, 15, 10, tzinfo=FUSO)


@pytest.fixture(autouse=True)
def relogio(monkeypatch):
    monkeypatch.setattr(pagamento_dados, "agora", lambda: HOJE)


def _ctx(**campos) -> Contexto:
    estado = EstadoConversa(
        fluxo="terapia",
        etapa="decisao",
        para_quem=SI,
        nome="Ana",
        notas=[],
        pendencias=[],
        campos_apagados=[],
        campos_fluxo=campos,
    )
    return Contexto(session=None, conversa=None, estado=estado, hamilton=None)


def _reserva(ate: datetime) -> dict:
    return {"ate": ate.isoformat()}


async def test_mensagem_do_pagamento_com_o_valor_e_as_formas():
    ctx = _ctx(clinica=CLINICA_ESCOLA)
    efeito = await pagamento_dados.entrar_no_pagamento(ctx)
    assert efeito.nova_etapa == "pagamento"
    assert efeito.falas[0] == (
        textos()["pagamento.valor"].renderizar({"valor": 250})[0],
        None,
    )
    assert [t for _, t in efeito.falas[1][1]] == list(pagamento_dados.FORMAS)
    campos = ctx.estado.campos_fluxo
    assert (campos["valor"], campos["pagamento"], campos["forma_pagamento"]) == (
        250,
        "aguardando",
        None,
    )


async def test_clinica_allos_tem_o_valor_dela():
    efeito = await pagamento_dados.entrar_no_pagamento(_ctx(clinica=CLINICA_ALLOS))
    assert "R$ 500" in efeito.falas[0][0]


async def test_linha_da_reserva_so_nas_faixas():
    reserva = _reserva(datetime(2026, 12, 16, 21, tzinfo=FUSO))
    na_faixa = await pagamento_dados.entrar_no_pagamento(
        _ctx(clinica=CLINICA_ESCOLA, faixa=200, reserva=reserva)
    )
    assert "R$ 200" in na_faixa.falas[0][0]
    assert "reservada pra você até amanhã, às 21h" in na_faixa.falas[0][0]
    sem_faixa = await pagamento_dados.entrar_no_pagamento(_ctx(clinica=CLINICA_ESCOLA))
    assert "reservada" not in sem_faixa.falas[0][0]


async def test_reserva_que_vence_hoje_diz_hoje():
    reserva = _reserva(datetime(2026, 12, 15, 21, tzinfo=FUSO))
    efeito = await pagamento_dados.entrar_no_pagamento(
        _ctx(clinica=CLINICA_ESCOLA, faixa=150, reserva=reserva)
    )
    assert "até hoje, às 21h" in efeito.falas[0][0]


async def test_comeca_a_mais_de_duas_semanas_nao_cobra_agora():
    data = (HOJE.date() + timedelta(days=15)).isoformat()
    ctx = _ctx(clinica=CLINICA_ESCOLA, comeca_a_partir_de=data)
    efeito = await pagamento_dados.entrar_no_pagamento(ctx)
    assert efeito.falas == []
    assert efeito.nova_etapa == "objecoes"
    assert (
        data in efeito.nota_ao_modelo and "programar_retomada" in efeito.nota_ao_modelo
    )
    assert "valor" not in ctx.estado.campos_fluxo
    # Na escolha seguinte (o dia combinado, ou antes), segue para o pagamento.
    seguinte = await pagamento_dados.entrar_no_pagamento(ctx)
    assert seguinte.nova_etapa == "pagamento"


async def test_comeca_em_ate_duas_semanas_paga_como_todo_mundo():
    data = (HOJE.date() + timedelta(days=14)).isoformat()
    efeito = await pagamento_dados.entrar_no_pagamento(
        _ctx(clinica=CLINICA_ESCOLA, comeca_a_partir_de=data)
    )
    assert efeito.nova_etapa == "pagamento"
    assert efeito.falas
