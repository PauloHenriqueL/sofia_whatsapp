"""Sofia-2: reconhecimento pelo Hamilton e decisão do modo (cliente do Hamilton mockado)."""

import json

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services import hamilton_client
from app.sofia2 import estado as est
from app.sofia2.modelos import EventoFunil
from app.sofia2.reconhecimento import precisa_reconhecer, reconhecer

TELEFONE = "5531988553344"


class HamiltonFalso:
    def __init__(self, pacientes=(), terapeuta=None, erro=False):
        self.pacientes, self.terapeuta, self.erro = list(pacientes), terapeuta, erro
        self.telefones_buscados = []

    async def terapeuta_por_telefone(self, telefone):
        if self.erro:
            raise hamilton_client.HamiltonError("fora do ar")
        return self.terapeuta

    async def buscar_paciente_por_telefone(self, telefone):
        self.telefones_buscados.append(telefone)
        return self.pacientes


def paciente(pk, nome, status="ATIVO"):
    return {
        "pk_paciente": pk,
        "nome": nome,
        "status_atendimento": status,
        "dat_nascimento": "1990-05-17",
        "endereco": "Rua das Flores, 10",
        "email": "ana@exemplo.test",
        "contato_apoio": "31911112222",
    }


@pytest.fixture
def hamilton(monkeypatch):
    def usar(**kwargs):
        falso = HamiltonFalso(**kwargs)
        monkeypatch.setattr(hamilton_client, "get_hamilton_client", lambda: falso)
        return falso

    return usar


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add(Conversa(numero_whatsapp=TELEFONE))
        await s.commit()
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def estado(db):
    return await est.obter_ou_criar(db, 1)


async def _eventos(db):
    return (await db.execute(select(EventoFunil))).scalars().all()


async def test_numero_desconhecido_segue_como_venda(db, estado, hamilton):
    hamilton()
    r = await reconhecer(db, estado, TELEFONE)
    assert (r.modo, r.bolhas, r.opcoes) == ("venda", (), ())
    assert estado.modo == "venda" and estado.fichas == []
    assert not precisa_reconhecer(estado)


async def test_uma_ficha_em_atendimento_vira_paciente_com_cumprimento_pelo_nome(
    db, estado, hamilton
):
    hamilton(pacientes=[paciente(7, "ANA Souza Lima")])
    r = await reconhecer(db, estado, TELEFONE)
    assert r.modo == "paciente"
    assert r.bolhas == ("Oi, Ana! Aqui é a Sofia, da Allos.",)
    assert estado.modo == "paciente" and estado.nome == "Ana"
    assert estado.fichas == [{"id": 7, "dono": "paciente", "nome": "Ana", "em_atendimento": True}]


async def test_ficha_sem_nome_cumprimenta_so_com_oi(db, estado, hamilton):
    hamilton(pacientes=[paciente(7, "")])
    r = await reconhecer(db, estado, TELEFONE)
    assert r.bolhas == ("Oi! Aqui é a Sofia, da Allos.",)
    assert estado.nome is None


async def test_ex_paciente_e_reconhecido_mas_segue_como_venda(db, estado, hamilton):
    hamilton(pacientes=[paciente(7, "Ana", "FINALIZADO")])
    r = await reconhecer(db, estado, TELEFONE)
    assert r.modo == "venda" and r.bolhas == ("Oi, Ana! Aqui é a Sofia, da Allos.",)
    assert estado.fichas[0]["em_atendimento"] is False


async def test_varias_fichas_perguntam_sobre_o_atendimento(db, estado, hamilton):
    hamilton(pacientes=[paciente(7, "Ana Souza"), paciente(8, "Davi Souza")])
    r = await reconhecer(db, estado, TELEFONE)
    assert r.modo == "paciente"
    assert "mais de uma pessoa" in r.bolhas[0]
    assert r.opcoes == (("Ana", 7), ("Davi", 8), ("Outro assunto", None))
    assert not r.como_lista
    assert estado.nome is None


async def test_mais_de_duas_fichas_viram_lista(db, estado, hamilton):
    hamilton(pacientes=[paciente(i, f"Pessoa{i}") for i in (1, 2, 3)])
    r = await reconhecer(db, estado, TELEFONE)
    assert len(r.opcoes) == 4 and r.como_lista


async def test_mesma_ficha_achada_pelas_duas_formas_do_numero_conta_uma_vez(db, estado, hamilton):
    falso = hamilton(pacientes=[paciente(7, "Ana")])
    r = await reconhecer(db, estado, TELEFONE)
    assert len(falso.telefones_buscados) == 2
    assert len(estado.fichas) == 1 and r.opcoes == ()


async def test_numero_de_terapeuta_vira_equipe_sem_consultar_pacientes(db, estado, hamilton):
    falso = hamilton(
        terapeuta={"terapeuta": True, "terapeuta_id": 3, "nome": "Bia Rocha"},
        pacientes=[paciente(7, "Ana")],
    )
    r = await reconhecer(db, estado, TELEFONE)
    assert (r.modo, r.bolhas) == ("equipe", ())
    assert estado.modo == "equipe" and estado.fichas == []
    assert falso.telefones_buscados == []


async def test_hamilton_com_erro_segue_como_venda_e_tenta_de_novo(db, estado, hamilton):
    hamilton(erro=True)
    r = await reconhecer(db, estado, TELEFONE)
    assert r.modo == "venda" and estado.modo == "venda"
    assert precisa_reconhecer(estado)
    assert [e.dados["resultado"] for e in await _eventos(db)] == ["hamilton_fora"]

    hamilton(pacientes=[paciente(7, "Ana")])
    r = await reconhecer(db, estado, TELEFONE)
    assert r.modo == "paciente" and not precisa_reconhecer(estado)


async def test_evento_do_funil_leva_a_origem_e_o_resultado(db, estado, hamilton):
    hamilton(pacientes=[paciente(7, "Ana")])
    await reconhecer(db, estado, TELEFONE)
    (evento,) = await _eventos(db)
    assert (evento.origem, evento.conversa_id, evento.dados) == (
        "reconhecimento",
        1,
        {"resultado": "paciente", "fichas": 1},
    )


async def test_nada_sensivel_fica_no_estado_nem_no_evento(db, estado, hamilton):
    hamilton(pacientes=[paciente(7, "Ana Souza Lima")])
    await reconhecer(db, estado, TELEFONE)
    gravado = json.dumps(
        [
            estado.fichas,
            estado.campos_fluxo,
            estado.nome,
            estado.notas,
            [e.dados for e in await _eventos(db)],
        ]
    )
    for segredo in ("1990", "Rua das Flores", "exemplo.test", "31911112222", "Souza", "Lima"):
        assert segredo not in gravado
