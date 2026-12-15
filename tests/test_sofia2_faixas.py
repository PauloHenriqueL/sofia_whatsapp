"""Sofia-2: etapa 8 da terapia (faixas de R$ 200, R$ 150 e até R$ 100)."""

from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.sofia2 import estado as est
from app.sofia2 import faixas, relogio
from app.sofia2.efeito import Contexto
from app.sofia2.modelos import EstadoConversa

AGORA = datetime(2026, 12, 15, 14, 0, tzinfo=relogio.FUSO)
FIM_RESERVA = datetime(2026, 12, 16, 21, 0, tzinfo=relogio.FUSO).isoformat()


def perfil(tid, **tags):
    base = {
        "terapeuta_id": tid,
        "atende_clinica_allos": False,
        "novato": False,
        "prioridade": True,
        "poucos_horarios": False,
        "pacientes_max": 10,
        "casos_atuais": 9,
    }
    return base | tags


def livres(tid):
    return {
        "terapeuta_id": tid,
        "horarios": [{"dia_semana": 0, "hora_inicio": "10:00"}],
    }


class HamiltonFalso:
    def __init__(self, perfis, horarios):
        self.perfis, self.horarios = perfis, horarios

    async def perfis_terapeutas(self):
        return self.perfis

    async def horarios_livres(self):
        return self.horarios


COM_UM_CASO = HamiltonFalso([perfil(1)], [livres(1)])


@pytest.fixture(autouse=True)
def relogio_fixo(monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: AGORA)


def ctx(estado=None, hamilton=COM_UM_CASO, session=None):
    return Contexto(
        session,
        None,
        estado or EstadoConversa(campos_fluxo={}, conversa_id=1),
        hamilton,
    )


def textos_das(efeito):
    return [t for t, _ in efeito.falas]


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add_all(Conversa(numero_whatsapp=f"553190000000{i}") for i in range(1, 6))
        await s.commit()
        yield s
    await engine.dispose()


class TestConferencia:
    async def test_toque_na_faixa_diz_verificando_e_agenda_5_minutos(self):
        c = ctx()
        efeito = await faixas.como_botao(c, {"botao": "R$ 150 por mês"})
        assert textos_das(efeito) == [
            "Me dá uns minutinhos pra eu ver se tem vaga nesse valor."
        ]
        assert c.estado.campos_fluxo["faixa"] == 150
        assert (
            c.estado.campos_fluxo["_verificar_faixa_em"] == "2026-12-15T14:05:00-03:00"
        )

    async def test_com_vaga_reserva_ate_21h_de_amanha_e_vai_ao_pagamento(self):
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 200, "_verificar_faixa_em": "x"}))
        efeito = await faixas.conferir_vaga(c, fila=0, reservas_abertas=0)
        assert textos_das(efeito)[0].startswith(
            "Tem vaga, sim! Na clínica-escola, fica R$ 200"
        )
        assert efeito.nova_etapa == "pagamento"
        campos = c.estado.campos_fluxo
        assert campos["reserva"] == {"faixa": 200, "ate": FIM_RESERVA}
        assert (campos["_verificar_faixa_em"], campos["fila"], campos["clinica"]) == (
            None,
            None,
            "clinica_escola",
        )

    @pytest.mark.parametrize(("fila", "reservas"), [(1, 0), (0, 1)])
    async def test_fila_ou_reserva_aberta_tira_a_vaga(self, fila, reservas):
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 200}))
        efeito = await faixas.conferir_vaga(c, fila=fila, reservas_abertas=reservas)
        assert textos_das(efeito)[0].startswith("Agora não tem vaga nesse valor.")
        assert [t for t, _ in efeito.falas[0][1]] == [
            "Fico na fila",
            "R$ 250, sem fila",
            "Opções fora da Allos",
        ]
        assert c.estado.campos_fluxo["fila"] == {
            "faixa": 200,
            "desde": AGORA.isoformat(),
        }
        assert efeito.nova_etapa is None

    async def test_r150_exige_novato(self):
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 150}))
        efeito = await faixas.conferir_vaga(c, fila=0, reservas_abertas=0)
        assert efeito.nova_etapa is None

    async def test_quem_ja_esta_na_fila_mantem_o_desde(self):
        fila = {"faixa": 200, "desde": "2026-12-01T10:00:00-03:00"}
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 200, "fila": fila}))
        await faixas.conferir_vaga(c, fila=3, reservas_abertas=0)
        assert c.estado.campos_fluxo["fila"] == fila


class TestContagem:
    async def _estado(self, db, conversa_id, **campos):
        e = await est.obter_ou_criar(db, conversa_id)
        est.registrar_campos(e, **campos)
        await db.flush()
        return e

    async def test_conta_fila_e_reservas_abertas_da_faixa(self, db):
        await self._estado(db, 1, fila={"faixa": 200, "desde": "a"})
        await self._estado(db, 2, fila={"faixa": 150, "desde": "a"})
        await self._estado(db, 3, reserva={"faixa": 200, "ate": FIM_RESERVA})
        await self._estado(
            db, 4, reserva={"faixa": 200, "ate": "2026-12-15T13:00:00-03:00"}
        )
        await self._estado(db, 5, fila=None, faixa=200)
        assert await faixas.contar_fila_e_reservas(db, 200, AGORA) == (1, 1)
        assert await faixas.contar_fila_e_reservas(
            db, 200, AGORA, exceto_conversa=1
        ) == (0, 1)
        assert await faixas.contar_fila_e_reservas(db, 150, AGORA) == (1, 0)

    async def test_responder_verificacao_usa_a_contagem(self, db):
        await self._estado(db, 1, reserva={"faixa": 200, "ate": FIM_RESERVA})
        e = await self._estado(db, 2, faixa=200)
        efeito = await faixas.responder_verificacao(ctx(e, session=db))
        assert e.campos_fluxo["fila"]["faixa"] == 200
        assert efeito.nova_etapa is None


class TestVagaAberta:
    def test_dispara_so_onde_os_casos_cobrem_a_fila(self):
        perfis = [perfil(1, casos_atuais=8), perfil(2, novato=True, casos_atuais=9)]
        horarios = [livres(1), livres(2)]
        assert faixas.faixas_com_vaga_aberta(
            perfis, horarios, {200: 4, 150: 1}, {}
        ) == [150]
        assert faixas.faixas_com_vaga_aberta(perfis, horarios, {200: 3}, {200: 0}) == [
            200
        ]
        assert faixas.faixas_com_vaga_aberta(
            perfis, horarios, {200: 2, 150: 1}, {150: 1}
        ) == [200]
        assert faixas.faixas_com_vaga_aberta(perfis, horarios, {200: 0}, {}) == []

    def test_oferta_tira_da_fila_e_reserva(self):
        e = EstadoConversa(
            nome="Ana", campos_fluxo={"fila": {"faixa": 150, "desde": "a"}}
        )
        efeito = faixas.oferecer_vaga_aberta(e, AGORA)
        assert textos_das(efeito)[0].startswith(
            "Oi, Ana! Aqui é a Sofia, da Allos. Abriram vagas de R$ 150"
        )
        assert [t for t, _ in efeito.falas[0][1]] == [
            "Quero começar",
            "Agora não dá",
            "Não preciso mais",
        ]
        assert e.campos_fluxo == {
            "faixa": 150,
            "fila": None,
            "reserva": {"faixa": 150, "ate": FIM_RESERVA},
        }

    async def test_quero_comecar_com_reserva_vai_ao_pagamento(self):
        c = ctx(
            EstadoConversa(
                campos_fluxo={
                    "faixa": 150,
                    "reserva": {"faixa": 150, "ate": FIM_RESERVA},
                }
            )
        )
        efeito = await faixas.como_botao(c, {"botao": "Quero começar"})
        assert (efeito.nova_etapa, efeito.falas) == ("pagamento", [])

    async def test_quero_comecar_com_reserva_vencida_confere_de_novo(self):
        vencida = {"faixa": 150, "ate": "2026-12-14T21:00:00-03:00"}
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 150, "reserva": vencida}))
        efeito = await faixas.como_botao(c, {"botao": "Quero começar"})
        assert textos_das(efeito) == [
            "Me dá uns minutinhos pra eu ver se tem vaga nesse valor."
        ]
        assert c.estado.campos_fluxo["_verificar_faixa_em"]

    @pytest.mark.parametrize(
        ("botao", "inicio"),
        [
            ("Agora não dá", "Tudo bem. Quando puder"),
            ("Não preciso mais", "Tudo bem. Se precisar"),
        ],
    )
    async def test_recusa_sai_da_fila_e_da_reserva(self, botao, inicio):
        c = ctx(
            EstadoConversa(campos_fluxo={"reserva": {"faixa": 150, "ate": FIM_RESERVA}})
        )
        efeito = await faixas.como_botao(c, {"botao": botao})
        assert textos_das(efeito)[0].startswith(inicio)
        assert (c.estado.campos_fluxo["fila"], c.estado.campos_fluxo["reserva"]) == (
            None,
            None,
        )


class TestBotoesDaFila:
    async def test_fico_na_fila(self):
        efeito = await faixas.como_botao(ctx(), {"botao": "Fico na fila"})
        assert textos_das(efeito) == [
            "Combinado. Quando a vaga abrir, eu te chamo aqui."
        ]

    async def test_r250_sai_da_fila_e_vai_ao_pagamento(self):
        c = ctx(
            EstadoConversa(
                campos_fluxo={"faixa": 200, "fila": {"faixa": 200, "desde": "a"}}
            )
        )
        efeito = await faixas.como_botao(c, {"botao": "R$ 250, sem fila"})
        assert efeito.nova_etapa == "pagamento"
        assert c.estado.campos_fluxo == {
            "faixa": None,
            "fila": None,
            "clinica": "clinica_escola",
        }

    async def test_opcoes_fora_mantem_a_fila(self):
        fila = {"faixa": 200, "desde": "a"}
        c = ctx(EstadoConversa(campos_fluxo={"faixa": 200, "fila": fila}))
        efeito = await faixas.como_botao(c, {"botao": "Opções fora da Allos"})
        assert len(efeito.falas) == 2
        assert c.estado.campos_fluxo["fila"] == fila


class TestAte100:
    async def test_sem_idade_vao_os_dois_nacionais_sem_bolha_3(self):
        c = ctx()
        efeito = await faixas.como_botao(c, {"botao": "Até R$ 100 por mês"})
        bolha_1, bolha_2 = textos_das(efeito)
        assert bolha_1.startswith("Separei dois lugares gratuitos. Aqui na Allos")
        assert "*APOIAR*" in bolha_2 and "*Clínica Social da ABPBE*" in bolha_2
        assert c.estado.campos_fluxo["faixa"] == 100
        assert c.estado.campos_fluxo["indicacoes_fora"] == [
            "APOIAR",
            "Clínica Social da ABPBE",
        ]

    def test_com_aviso_60_dias_vai_a_bolha_3(self):
        e = EstadoConversa(idade=30, campos_fluxo={"aviso_60_dias": True})
        assert textos_das(faixas.indicacoes_ate_100(e))[2].startswith(
            "Pra conferir se essas indicações"
        )

    def test_entre_14_e_17_so_o_apoiar(self):
        e = EstadoConversa(idade=15, campos_fluxo={})
        bolha_1, bolha_2 = textos_das(faixas.indicacoes_ate_100(e))
        assert bolha_1.startswith("Separei um lugar gratuito.")
        assert "APOIAR" in bolha_2 and "ABPBE" not in bolha_2

    def test_menos_de_14_chama_a_coordenadora(self):
        e = EstadoConversa(idade=12, campos_fluxo={})
        efeito = faixas.indicacoes_ate_100(e)
        assert efeito.falas == []
        assert efeito.chamar_coordenadora[0] == "outro"
        assert efeito.nota_ao_modelo

    def test_nao_repete_indicacoes_ja_registradas(self):
        e = EstadoConversa(idade=30, campos_fluxo={"indicacoes_fora": ["APOIAR"]})
        faixas.indicacoes_ate_100(e)
        assert e.campos_fluxo["indicacoes_fora"] == [
            "APOIAR",
            "Clínica Social da ABPBE",
        ]


def test_schema_lista_os_botoes_da_etapa():
    enum = faixas.FERRAMENTAS["como_botao"].schema["function"]["parameters"][
        "properties"
    ]["botao"]["enum"]
    assert "R$ 250, sem fila" in enum and "Quero começar" in enum
