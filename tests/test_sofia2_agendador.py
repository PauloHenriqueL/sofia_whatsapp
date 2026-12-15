"""Sofia-2: agendador (lembrete da etapa, retomada combinada, o que venceu)."""

from datetime import UTC, date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.sofia2 import estado as est
from app.sofia2.agendador import (
    lembrete_bloqueado,
    momento_da_retomada,
    momento_do_lembrete,
    vencidos,
)
from app.sofia2.etapas import Etapa
from app.sofia2.relogio import FUSO

FLUXOS = {"f": {"pergunta": Etapa(), "info": Etapa(pergunta_pendente=False)}}


def sp(dia, hora, minuto=0, mes=12, ano=2026):
    return datetime(ano, mes, dia, hora, minuto, tzinfo=FUSO)


class TestMomentoDoLembrete:
    @pytest.mark.parametrize(
        "ultima, esperado",
        [
            (sp(1, 10), sp(2, 9)),  # 23 h depois, dentro de 6h-22h
            (sp(1, 20, 59), sp(2, 19, 59)),  # 19h59
            (sp(1, 22, 59), sp(2, 21, 59)),  # 21h59: ainda vale
            (sp(1, 23), sp(2, 18)),  # 22h00 em ponto: às 18h do mesmo dia
            (sp(1, 23, 30), sp(2, 18)),
            (sp(2, 0, 30), sp(2, 18)),  # 23h30
            (sp(2, 3), sp(2, 18)),  # 02h do dia seguinte -> 18h do dia anterior ao calculado
            (sp(2, 6, 59), sp(2, 18)),  # 05h59: ainda de madrugada
            (sp(2, 7), sp(3, 6)),  # 06h00 em ponto: vale
            (sp(31, 23), sp(1, 18, mes=1, ano=2027)),  # virada de ano
        ],
    )
    def test_23_horas_ou_18h(self, ultima, esperado):
        assert momento_do_lembrete(ultima) == esperado

    def test_sempre_depois_da_mensagem_e_dentro_da_janela_de_24h(self):
        ultima = sp(1, 0)
        for minutos in range(0, 24 * 60, 7):
            u = ultima + timedelta(minutes=minutos)
            assert u < momento_do_lembrete(u) < u + timedelta(hours=24)

    def test_aceita_data_em_utc(self):
        assert momento_do_lembrete(datetime(2026, 12, 1, 13, tzinfo=UTC)) == sp(2, 9)


class TestRetomadaCombinada:
    # 2026-12-01 é terça-feira.
    def test_amanha(self):
        assert momento_da_retomada(sp(1, 14, 30), "amanha") == sp(2, 14, 30)

    def test_semana_que_vem_e_o_mesmo_dia_da_semana(self):
        assert momento_da_retomada(sp(1, 14), "semana") == sp(8, 14)

    def test_mes_que_vem_e_dia_10(self):
        assert momento_da_retomada(sp(5, 14, mes=1, ano=2027), "mes") == sp(10, 14, mes=2, ano=2027)

    def test_mes_que_vem_com_dia_10_ja_passado(self):
        assert momento_da_retomada(sp(25, 11, mes=4, ano=2027), "mes") == sp(10, 11, mes=5, ano=2027)

    def test_mes_que_vem_na_virada_do_ano(self):
        assert momento_da_retomada(sp(15, 10), "mes") == sp(11, 10, mes=1, ano=2027)  # 10/01 é domingo

    def test_dia_10_em_fim_de_semana_escolhido_pela_sofia_vai_para_segunda(self):
        assert momento_da_retomada(sp(15, 10, mes=3, ano=2027), "mes") == sp(12, 10, mes=4, ano=2027)

    def test_amanha_de_sexta_vira_segunda(self):
        assert momento_da_retomada(sp(4, 14), "amanha") == sp(7, 14)  # 04/12 é sexta

    def test_semana_que_vem_em_dia_util_continua_no_dia_da_semana(self):
        assert momento_da_retomada(sp(1, 14), "semana").weekday() == 1  # terça
        assert momento_da_retomada(sp(2, 14), "semana").weekday() == 2

    def test_dia_escrito_pela_pessoa_vale_mesmo_em_fim_de_semana(self):
        assert momento_da_retomada(sp(1, 14), "dia", date(2026, 12, 12)) == sp(12, 14)  # sábado

    @pytest.mark.parametrize("hora", [(8, 59), (21, 0), (23, 30), (0, 10), (3, 0)])
    def test_fora_das_9h_as_21h_sai_as_18h(self, hora):
        assert momento_da_retomada(sp(1, *hora), "amanha").time().hour == 18

    @pytest.mark.parametrize("hora", [(9, 0), (20, 59)])
    def test_dentro_da_janela_mantem_o_horario(self, hora):
        assert momento_da_retomada(sp(1, *hora), "amanha").time() == sp(2, *hora).time()

    def test_horario_fora_da_janela_no_dia_que_a_pessoa_escreveu(self):
        assert momento_da_retomada(sp(1, 22), "dia", date(2026, 12, 12)) == sp(12, 18)


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
    await engine.dispose()


async def _conversa(db, n, etapa="pergunta", ultima=None, **campos):
    db.add(Conversa(numero_whatsapp=f"55319000000{n:02d}"))
    await db.flush()
    conversa_id = (await db.execute(Conversa.__table__.select().where(
        Conversa.numero_whatsapp == f"55319000000{n:02d}"))).first().id
    e = await est.obter_ou_criar(db, conversa_id)
    e.fluxo, e.etapa = "f", etapa
    e.ultima_mensagem_em = (ultima or sp(1, 10)).astimezone(UTC)
    for k, v in campos.items():
        setattr(e, k, v.astimezone(UTC) if isinstance(v, datetime) else v)
    await db.commit()
    return conversa_id


class TestLembreteBloqueado:
    async def _estado(self, db, **campos):
        c = await _conversa(db, 1, **campos)
        return await est.obter_ou_criar(db, c)

    async def test_livre(self, db):
        assert not lembrete_bloqueado(await self._estado(db), FLUXOS["f"]["pergunta"])

    @pytest.mark.parametrize(
        "campo",
        ["na_coordenadora_desde", "retomada_em", "nao_vai_seguir_em", "lembrete_etapa_em"],
    )
    async def test_cada_marca_bloqueia(self, db, campo):
        e = await self._estado(db, **{campo: sp(1, 11)})
        assert lembrete_bloqueado(e, FLUXOS["f"]["pergunta"])

    async def test_etapa_sem_pergunta_pendente_ou_desconhecida(self, db):
        e = await self._estado(db)
        assert lembrete_bloqueado(e, FLUXOS["f"]["info"])
        assert lembrete_bloqueado(e, None)


class TestVencidos:
    async def test_lembrete_vence_23h_depois(self, db):
        c = await _conversa(db, 1, ultima=sp(1, 10))
        assert await vencidos(db, sp(2, 8, 59), FLUXOS) == []
        v = await vencidos(db, sp(2, 9), FLUXOS)
        assert [(x.conversa_id, x.tipo, x.em) for x in v] == [(c, "lembrete", sp(2, 9))]

    async def test_mensagem_da_noite_vence_as_18h(self, db):
        c = await _conversa(db, 1, ultima=sp(1, 23))
        assert await vencidos(db, sp(2, 17, 59), FLUXOS) == []
        assert [x.conversa_id for x in await vencidos(db, sp(2, 18), FLUXOS)] == [c]

    async def test_mensagem_de_madrugada_vence_as_18h_do_mesmo_dia(self, db):
        c = await _conversa(db, 1, ultima=sp(2, 3))
        assert await vencidos(db, sp(2, 17, 59), FLUXOS) == []
        assert [x.conversa_id for x in await vencidos(db, sp(2, 18), FLUXOS)] == [c]

    async def test_depois_da_janela_de_24h_nao_vem(self, db):
        await _conversa(db, 1, ultima=sp(1, 10))
        assert await vencidos(db, sp(2, 10), FLUXOS) == []

    async def test_conversa_de_3_dias_atras_nao_vem_como_lembrete(self, db):
        await _conversa(db, 1, ultima=sp(1, 10))
        assert await vencidos(db, sp(4, 10), FLUXOS) == []

    @pytest.mark.parametrize(
        "campos",
        [
            {"na_coordenadora_desde": sp(1, 11)},
            {"retomada_em": sp(5, 9)},
            {"nao_vai_seguir_em": sp(1, 11)},
            {"lembrete_etapa_em": sp(2, 9)},
            {"etapa": "info"},
            {"etapa": "desconhecida"},
        ],
    )
    async def test_regras_de_quando_o_lembrete_nao_sai(self, db, campos):
        await _conversa(db, 1, **campos)
        assert await vencidos(db, sp(2, 12), FLUXOS) == []

    async def test_retomada_vence_no_horario_marcado(self, db):
        c = await _conversa(db, 1, retomada_em=sp(3, 14))
        assert await vencidos(db, sp(3, 13, 59), FLUXOS) == []
        v = await vencidos(db, sp(3, 14), FLUXOS)
        assert [(x.conversa_id, x.tipo, x.em) for x in v] == [(c, "retomada", sp(3, 14))]

    async def test_retomada_segue_valendo_com_nao_vou_seguir_mas_nao_na_coordenadora(self, db):
        a = await _conversa(db, 1, retomada_em=sp(3, 14), nao_vai_seguir_em=sp(1, 11))
        await _conversa(db, 2, retomada_em=sp(3, 14), na_coordenadora_desde=sp(1, 11))
        assert [x.conversa_id for x in await vencidos(db, sp(3, 15), FLUXOS)] == [a]

    async def test_retomada_vencida_de_dias_atras_ainda_sai(self, db):
        c = await _conversa(db, 1, retomada_em=sp(3, 14))
        assert [x.conversa_id for x in await vencidos(db, sp(10, 9), FLUXOS)] == [c]

    async def test_ordena_do_mais_antigo_ao_mais_novo(self, db):
        a = await _conversa(db, 1, retomada_em=sp(3, 10))
        b = await _conversa(db, 2, retomada_em=sp(3, 9))
        c = await _conversa(db, 3, ultima=sp(2, 10, 30))  # lembrete às 9h30
        assert [x.conversa_id for x in await vencidos(db, sp(3, 10, 15), FLUXOS)] == [b, c, a]
