"""Sofia-2: mensalidades (Pix do mês, V + 7 aos três) e registro da devolução."""

from datetime import datetime
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services import config_negocio, whatsapp_client
from app.services.hamilton_client import HamiltonError
from app.sofia2 import estado as est
from app.sofia2 import mensalidades, modo_equipe
from app.sofia2.modelos import EstadoConversa, EventoFunil
from app.sofia2.relogio import FUSO

NUMERO = "5531900000001"
HOJE = datetime(2026, 12, 15, 9, 30, tzinfo=FUSO)
CONTATOS = [
    {
        "terapeuta_id": 7,
        "terapeuta": {"nome": "Bruno Lima", "whatsapp": "31911110000"},
        "supervisor": {"nome": "Carla Dias", "whatsapp": "31922220000"},
        "coordenacao": [{"nome": "Dora Reis", "whatsapp": "31933330000"}],
    }
]
EQUIPE = {"5531911110000", "5531922220000", "5531933330000"}


def cobranca(**mudanca):
    return {
        "cobranca": "pay_1",
        "forma": "pix_mes",
        "vencimento": "2026-12-15",
        "link": "https://www.asaas.com/i/123456",
        "conversa": "1",
        "paciente_id": 50,
        "paciente": "Maria Souza",
        "terapeuta_id": 7,
        **mudanca,
    }


class HamiltonFalso:
    def __init__(self, cobrancas, fora=False):
        self.cobrancas, self.fora, self.chamadas = cobrancas, fora, []

    async def _request(self, metodo, rota, **kwargs):
        self.chamadas.append(rota)
        if self.fora:
            return httpx.Response(502)
        if rota.endswith("pix-automatico/"):
            return httpx.Response(200, json={"criadas": 0})
        return httpx.Response(200, json=self.cobrancas)

    async def _ler_sofia2(self, rota, params=None):
        return CONTATOS


@pytest_asyncio.fixture
async def sessoes(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    fabrica = async_sessionmaker(engine, expire_on_commit=False)
    async with fabrica() as db:
        db.add(Conversa(numero_whatsapp=NUMERO))
        await db.flush()
        (await est.obter_ou_criar(db, 1)).nome = "Ana Paula"
        await db.commit()
    monkeypatch.setattr(mensalidades, "async_session", fabrica)
    monkeypatch.setitem(config_negocio._cache, "numeros_sofia2", NUMERO)
    yield fabrica
    await engine.dispose()


@pytest.fixture
def template(monkeypatch):
    enviar = AsyncMock(return_value={"messages": [{"id": "wamid.1"}]})
    monkeypatch.setattr(whatsapp_client, "enviar_template", enviar)
    return enviar


@pytest.fixture
def pendencias(monkeypatch):
    abrir = AsyncMock(return_value={"pendencia_id": 99})
    monkeypatch.setattr(modo_equipe, "abrir_pendencia", abrir, raising=False)
    return abrir


class TestPixDoMes:
    async def test_no_dia_do_vencimento_sai_uma_vez(
        self, sessoes, template, pendencias
    ):
        hamilton = HamiltonFalso([cobranca()])
        await mensalidades.rodar_do_dia(hamilton, HOJE)
        await mensalidades.rodar_do_dia(hamilton, HOJE.replace(day=16))
        template.assert_awaited_once()
        assert template.await_args.args == (NUMERO, "pix_do_mes", ["Ana", "dezembro"])
        assert template.await_args.kwargs["link"] == "123456"
        pendencias.assert_not_awaited()

    async def test_antes_das_9h_nada(self, sessoes, template, pendencias):
        hamilton = HamiltonFalso([cobranca()])
        await mensalidades.rodar_do_dia(hamilton, HOJE.replace(hour=8))
        assert hamilton.chamadas == []

    @pytest.mark.parametrize(
        "mudanca",
        [{"vencimento": "2026-12-12"}, {"forma": "cartao"}, {"conversa": None}],
    )
    async def test_nao_sai(self, sessoes, template, pendencias, mudanca):
        await mensalidades.rodar_do_dia(HamiltonFalso([cobranca(**mudanca)]), HOJE)
        template.assert_not_awaited()

    async def test_numero_fora_da_lista_nada(
        self, sessoes, template, pendencias, monkeypatch
    ):
        monkeypatch.setitem(config_negocio._cache, "numeros_sofia2", "5531999999999")
        await mensalidades.rodar_do_dia(HamiltonFalso([cobranca()]), HOJE)
        template.assert_not_awaited()

    async def test_hamilton_fora_tenta_na_volta_seguinte(
        self, sessoes, template, pendencias
    ):
        await mensalidades.rodar_do_dia(HamiltonFalso([cobranca()], fora=True), HOJE)
        await mensalidades.rodar_do_dia(
            HamiltonFalso([cobranca()]), HOJE.replace(minute=31)
        )
        template.assert_awaited_once()


class TestEmAberto:
    async def test_v_mais_7_aos_tres_com_pendencia_no_estado(
        self, sessoes, template, pendencias
    ):
        await mensalidades.rodar_do_dia(
            HamiltonFalso([cobranca(forma="cartao", vencimento="2026-12-08")]), HOJE
        )
        destinos = {c.args[0]: c for c in template.await_args_list}
        assert set(destinos) == EQUIPE
        assert destinos["5531911110000"].args[2] == [
            "Bruno",
            "Maria Souza",
            "08/12",
            "Maria",
            "você",
        ]
        assert destinos["5531933330000"].args[2][-1] == "Bruno"
        assert destinos["5531911110000"].kwargs["botoes"] == [
            "pend:99:Tô ciente",
            "pend:99:Já foi pago",
        ]
        corpo = pendencias.await_args.args[1]
        assert (
            corpo["chave"] == "mensalidade_em_aberto:pay_1" and corpo["terapeuta"] == 7
        )
        async with sessoes() as db:
            estados = (await db.execute(select(EstadoConversa))).scalars().all()
        itens = [p for e in estados for p in e.pendencias]
        assert sorted(p["quem"] for p in itens) == [
            "coordenacao",
            "supervisor",
            "terapeuta",
        ]
        assert itens[0] | {"quem": "x"} == {
            "id": 99,
            "tipo": "mensalidade_em_aberto",
            "quem": "x",
            "paciente": "Maria",
            "paciente_id": 50,
            "conversa_id": 1,
            "cobranca": "pay_1",
        }

    async def test_v_mais_6_ainda_nao(self, sessoes, template, pendencias):
        await mensalidades.rodar_do_dia(
            HamiltonFalso([cobranca(vencimento="2026-12-09")]), HOJE
        )
        template.assert_not_awaited()

    async def test_nao_repete_no_dia_seguinte(self, sessoes, template, pendencias):
        hamilton = HamiltonFalso([cobranca(vencimento="2026-12-08")])
        await mensalidades.rodar_do_dia(hamilton, HOJE)
        await mensalidades.rodar_do_dia(hamilton, HOJE.replace(day=16))
        assert template.await_count == 3

    async def test_pendencia_que_falhou_tenta_de_novo(
        self, sessoes, template, pendencias
    ):
        pendencias.side_effect = [HamiltonError("fora"), {"pendencia_id": 99}]
        hamilton = HamiltonFalso([cobranca(vencimento="2026-12-08")])
        await mensalidades.rodar_do_dia(hamilton, HOJE)
        template.assert_not_awaited()
        await mensalidades.rodar_do_dia(hamilton, HOJE.replace(day=16))
        assert template.await_count == 3

    async def test_sem_terapeuta_so_a_coordenacao(self, sessoes, template, pendencias):
        await mensalidades.rodar_do_dia(
            HamiltonFalso([cobranca(vencimento="2026-12-01", terapeuta_id=None)]), HOJE
        )
        assert [c.args[0] for c in template.await_args_list] == ["5531933330000"]
        corpo = pendencias.await_args.args[1]
        assert corpo["quem"] == "coordenacao" and "terapeuta" not in corpo


class TestDevolucao:
    async def test_registra_so_a_categoria_e_encerra_a_venda(self, sessoes):
        async with sessoes() as db:
            estado = await est.obter_ou_criar(db, 1)
            await mensalidades.registrar_devolucao(db, estado, "valor")
            evento = (await db.execute(select(EventoFunil))).scalar_one()
        assert evento.origem == "devolucao" and evento.dados == {"categoria": "valor"}
        assert estado.campos_fluxo["venda_encerrada_por"] == "devolucao"

    async def test_categoria_desconhecida(self, sessoes):
        async with sessoes() as db:
            with pytest.raises(ValueError):
                await mensalidades.registrar_devolucao(
                    db, await est.obter_ou_criar(db, 1), "x"
                )
