"""Sofia-2: chamada da coordenadora e quem fica com a conversa."""

import inspect
from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.services.escalation import alertar_equipe
from app.sofia2 import coordenadora as coord
from app.sofia2 import estado as est
from app.sofia2 import relogio
from app.sofia2.modelos import EventoFunil
from app.sofia2.textos import carregar_textos

NOITE = datetime(2026, 12, 15, 23, 30, tzinfo=relogio.FUSO)
DIA = datetime(2026, 12, 15, 10, 0, tzinfo=relogio.FUSO)


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/t.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add(Conversa(numero_whatsapp="5531900000001"))
        await s.commit()
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def estado(db):
    e = await est.obter_ou_criar(db, 1)
    e.nome = "Maria Souza"
    return e


def texto(nome):
    return carregar_textos()[nome].renderizar()


class TestMotivos:
    async def test_motivo_desconhecido_e_erro(self, db, estado):
        with pytest.raises(ValueError, match="desconhecido"):
            await coord.chamar_coordenadora(db, estado, "preco")
        assert estado.na_coordenadora_desde is None

    async def test_motivo_com_variavel_pede_o_trecho(self, db, estado):
        with pytest.raises(ValueError, match="trecho"):
            await coord.chamar_coordenadora(db, estado, "outro", "  ")

    async def test_frase_do_motivo_com_o_nome(self, db, estado):
        s = await coord.chamar_coordenadora(db, estado, "outro", "o terapeuta não chamou")
        assert (s.quem, s.motivo) == ("Maria Souza", "precisa de você: o terapeuta não chamou")
        s = await coord.chamar_coordenadora(db, estado, "pedido_humano")
        assert s.motivo == "pediu para falar com uma pessoa"

    async def test_sem_nome_usa_o_telefone(self, db, estado):
        estado.nome = None
        s = await coord.chamar_coordenadora(db, estado, "anexo_recebido")
        assert s.quem == "5531900000001"

    async def test_formato_do_alerta_de_hoje(self):
        assert list(inspect.signature(alertar_equipe).parameters)[1:] == ["nome", "rotulo"]

    async def test_devolucao_manda_o_texto_a_pessoa(self, db, estado):
        s = await coord.chamar_coordenadora(db, estado, "devolucao")
        assert s.pessoa == texto("paciente.devolucao")

    async def test_variavel_em_uma_linha_e_cortada(self, db, estado):
        longo = "linha um\n\n\tlinha   dois " + "x" * 1000
        s = await coord.chamar_coordenadora(db, estado, "outro", longo)
        assert "\n" not in s.motivo and "\t" not in s.motivo and "  " not in s.motivo
        assert len(s.motivo) <= len("precisa de você: ") + coord.TAMANHO_MAXIMO_TRECHO


class TestQuemFicaComAConversa:
    @pytest.mark.parametrize("motivo", ["pedido_humano", "anexo_recebido", "horario_tres_buscas"])
    async def test_motivo_que_passa_marca_a_conversa(self, db, estado, motivo, monkeypatch):
        monkeypatch.setattr(relogio, "agora", lambda: DIA)
        s = await coord.chamar_coordenadora(db, estado, motivo)
        assert s.passou_a_conversa
        assert estado.na_coordenadora_desde == DIA
        assert not coord.pode_falar(estado)

    @pytest.mark.parametrize("motivo", ["pagamento_nao_aparece", "troca_de_terapeuta", "pagou_e_nao_terminou"])
    async def test_motivo_que_so_avisa_deixa_a_sofia_falar(self, db, estado, motivo):
        s = await coord.chamar_coordenadora(db, estado, motivo)
        assert not s.passou_a_conversa
        assert coord.pode_falar(estado)

    async def test_modo_equipe_nenhum_chamado_passa(self, db, estado):
        estado.modo = "equipe"
        s = await coord.chamar_coordenadora(db, estado, "outro", "algo")
        assert not s.passou_a_conversa and coord.pode_falar(estado)

    async def test_segundo_chamado_nao_muda_a_data_nem_o_aviso(self, db, estado, monkeypatch):
        monkeypatch.setattr(relogio, "agora", lambda: DIA)
        await coord.chamar_coordenadora(db, estado, "pedido_humano")
        coord.aviso_ao_escrever(estado)
        monkeypatch.setattr(relogio, "agora", lambda: NOITE)
        await coord.chamar_coordenadora(db, estado, "anexo_recebido")
        assert estado.na_coordenadora_desde == DIA
        assert coord.aviso_ao_escrever(estado) == ()

    async def test_so_o_chamado_que_passa_a_conversa_nao_envia_o_aviso_na_hora(self, db, estado):
        s = await coord.chamar_coordenadora(db, estado, "pedido_humano")
        assert s.pessoa == ()


class TestAvisoNaCoordenadora:
    async def test_aviso_uma_vez_so(self, db, estado):
        await coord.chamar_coordenadora(db, estado, "pedido_humano")
        assert coord.aviso_ao_escrever(estado) == texto("conversa.na_coordenadora")
        assert estado.aviso_na_coordenadora
        assert coord.aviso_ao_escrever(estado) == ()

    async def test_sem_a_conversa_na_coordenadora_nao_avisa(self, estado):
        assert coord.aviso_ao_escrever(estado) == ()
        assert not estado.aviso_na_coordenadora

    async def test_nova_passagem_avisa_de_novo(self, db, estado):
        await coord.chamar_coordenadora(db, estado, "pedido_humano")
        coord.aviso_ao_escrever(estado)
        await coord.devolver_a_sofia(db, estado)
        await coord.chamar_coordenadora(db, estado, "pedido_humano")
        assert coord.aviso_ao_escrever(estado) == texto("conversa.na_coordenadora")


class TestDevolucao:
    async def test_devolver_limpa_a_marca_e_manda_o_texto(self, db, estado):
        await coord.chamar_coordenadora(db, estado, "pedido_humano")
        coord.aviso_ao_escrever(estado)
        assert await coord.devolver_a_sofia(db, estado) == texto("conversa.sofia_de_volta")
        assert estado.na_coordenadora_desde is None
        assert not estado.aviso_na_coordenadora
        assert coord.pode_falar(estado)

    async def test_devolver_conversa_que_nao_esta_com_ela_nao_manda_nada(self, db, estado):
        assert await coord.devolver_a_sofia(db, estado) == ()
        assert (await db.execute(select(EventoFunil))).first() is None


class TestHorarioEEvento:
    async def test_fora_do_horario_espera_as_9h_menos_a_crise(self, db, estado, monkeypatch):
        monkeypatch.setattr(relogio, "agora", lambda: NOITE)
        s = await coord.chamar_coordenadora(db, estado, "pedido_humano")
        assert s.enviar_em == datetime(2026, 12, 16, 9, tzinfo=relogio.FUSO)

    async def test_evento_do_funil_sem_o_trecho(self, db, estado):
        await coord.chamar_coordenadora(db, estado, "outro", "dado sensível")
        evento = (await db.execute(select(EventoFunil))).scalar_one()
        assert evento.dados == {"motivo": "outro", "passou_a_conversa": True}
