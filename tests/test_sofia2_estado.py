"""Sofia-2: estado da conversa, eventos do funil e avisos já tratados."""

import asyncio

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.sofia2 import estado as est
from app.sofia2.modelos import AvisoTratado, EstadoConversa, EventoFunil


@pytest_asyncio.fixture
async def maker(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as s:
        s.add(Conversa(numero_whatsapp="5531900000001"))
        await s.commit()
        yield s


async def _contar(db, modelo):
    return (await db.execute(select(func.count()).select_from(modelo))).scalar_one()


class TestEstado:
    async def test_um_registro_por_conversa(self, db):
        a = await est.obter_ou_criar(db, 1)
        b = await est.obter_ou_criar(db, 1)
        assert a.id == b.id
        assert await _contar(db, EstadoConversa) == 1
        assert (a.modo, a.notas, a.campos_fluxo, a.aviso_na_coordenadora) == (
            "venda", [], {}, False,
        )

    async def test_campos_do_fluxo_persistem(self, maker, db):
        e = await est.obter_ou_criar(db, 1)
        est.registrar_campos(e, motivo="ansiedade")
        est.registrar_campos(e, clinica="allos")
        await db.commit()
        async with maker() as outra:
            lido = await est.obter_ou_criar(outra, 1)
        assert lido.campos_fluxo == {"motivo": "ansiedade", "clinica": "allos"}

    async def test_mudar_etapa_grava_evento_e_zera_lembrete(self, db):
        e = await est.obter_ou_criar(db, 1)
        await est.mudar_etapa(db, e, "terapia", "identificacao", "chegada")
        e.lembrete_etapa_em = func.now()
        await est.mudar_etapa(db, e, "terapia", "descoberta", "ferramenta", {"clinica": "allos"})
        assert (e.fluxo, e.etapa, e.lembrete_etapa_em) == ("terapia", "descoberta", None)
        eventos = (await db.execute(select(EventoFunil).order_by(EventoFunil.id))).scalars().all()
        assert [(v.origem, v.etapa, v.dados) for v in eventos] == [
            ("chegada", "identificacao", {"de": None}),
            ("ferramenta", "descoberta", {"clinica": "allos", "de": "identificacao"}),
        ]
        assert all(v.conversa_id == 1 and v.em is not None for v in eventos)


class TestResumo:
    async def test_so_o_que_tem_valor(self, db):
        e = await est.obter_ou_criar(db, 1)
        assert est.resumo(e) == ""
        e.nome, e.idade, e.para_quem = "Ana", 34, "si"
        e.fluxo, e.etapa = "terapia", "descoberta"
        est.anotar(e, "quer começar logo")
        e.pendencias = [{"tipo": "paciente_novo"}]
        est.registrar_campos(e, motivo="ansiedade")
        assert est.resumo(e).splitlines() == [
            "- nome: Ana",
            "- idade: 34",
            "- para_quem: si",
            "- fluxo: terapia",
            "- etapa: descoberta",
            '- notas: ["quer começar logo"]',
            '- pendencias: ["paciente_novo"]',
            "- motivo: ansiedade",
        ]

    async def test_nao_leva_dados_de_controle(self, db):
        e = await est.obter_ou_criar(db, 1)
        e.fichas = [{"ficha": 9, "de_quem": "Rita"}]
        e.na_coordenadora_desde = func.now()
        e.nao_vai_seguir_em = func.now()
        assert est.resumo(e) == ""

    async def test_pedido_de_apagar_tira_do_resumo(self, db):
        e = await est.obter_ou_criar(db, 1)
        e.nome = "Ana"
        est.registrar_campos(e, motivo="ansiedade", clinica="allos")
        est.apagar_do_resumo(e, "motivo", "nome")
        assert est.resumo(e) == "- clinica: allos"


class TestSemCpf:
    @pytest.mark.parametrize("cpf", ["123.456.789-09", "12345678909", "123.456.78909"])
    def test_mascara_as_formas_de_cpf(self, cpf):
        assert est.sem_cpf(f"meu cpf é {cpf}, ok") == "meu cpf é [CPF], ok"

    @pytest.mark.parametrize("cpf", ["123 456 789 09", "123.456.789-09"])
    def test_mascara_cpf_com_espacos_ou_pontos(self, cpf):
        assert est.sem_cpf(f"cpf {cpf}.") == "cpf [CPF]."

    def test_nao_mexe_em_outros_numeros(self):
        assert est.sem_cpf("31 98855-3344 e 5531988553344") == "31 98855-3344 e 5531988553344"

    async def test_estado_e_evento_nao_guardam_cpf(self, db):
        e = await est.obter_ou_criar(db, 1)
        est.anotar(e, "disse 123.456.789-09")
        est.registrar_campos(e, dados={"doc": ["12345678909"]})
        ev = await est.registrar_evento(db, 1, "codigo", "terapia", "dados", {"x": "12345678909"})
        assert "[CPF]" in e.notas[0]
        assert e.campos_fluxo == {"dados": {"doc": ["[CPF]"]}}
        assert ev.dados == {"x": "[CPF]"}


class TestAvisosTratados:
    async def test_primeiro_passa_o_repetido_nao(self, db):
        assert await est.ja_tratado(db, "whatsapp", "wamid.1") is False
        assert await est.ja_tratado(db, "whatsapp", "wamid.1") is True
        assert await _contar(db, AvisoTratado) == 1

    async def test_origem_separa_o_mesmo_identificador(self, db):
        assert await est.ja_tratado(db, "whatsapp", "x") is False
        assert await est.ja_tratado(db, "asaas", "x") is False

    async def test_sessao_que_desfaz_libera_o_aviso(self, maker, db):
        await est.ja_tratado(db, "asaas", "evt_1")
        await db.rollback()
        assert await est.ja_tratado(db, "asaas", "evt_1") is False

    async def test_corrida_so_um_ganha(self, maker):
        async def tentar():
            async with maker() as s:
                repetido = await est.ja_tratado(s, "whatsapp", "wamid.corrida")
                await s.commit()
                return repetido

        resultados = await asyncio.gather(*(tentar() for _ in range(8)))
        assert sorted(resultados) == [False] + [True] * 7
