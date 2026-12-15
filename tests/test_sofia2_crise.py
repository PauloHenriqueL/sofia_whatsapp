"""Sofia-2: crise (detecção, mensagem à pessoa, chamado a qualquer hora)."""

from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Conversa
from app.sofia2 import coordenadora as coord
from app.sofia2 import estado as est
from app.sofia2 import relogio
from app.routers.webhook import _contem_sinal_de_crise as detectar
from app.sofia2.crise import acionar_crise
from app.sofia2.textos import carregar_textos

MADRUGADA = datetime(2026, 12, 15, 3, 0, tzinfo=relogio.FUSO)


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


class TestDetectar:
    @pytest.mark.parametrize(
        "texto", ["Quero MORRER", "penso em suicídio", "ja pensei em suicidio", "vou me cortar"]
    )
    def test_sinais_de_hoje(self, texto):
        assert detectar(texto)

    @pytest.mark.parametrize("texto", ["quero marcar terapia", "", None])
    def test_sem_sinal(self, texto):
        assert not detectar(texto)

    def test_usa_a_lista_de_hoje(self):
        from app.routers.webhook import SINAIS_CRISE

        assert all(detectar(sinal) for sinal in SINAIS_CRISE)


class TestAcionarCrise:
    async def test_pessoa_recebe_a_mensagem_fixa(self, db, estado):
        s = await acionar_crise(db, estado, "quero morrer")
        assert s.pessoa == carregar_textos()["crise.pessoa"].renderizar()
        assert len(s.pessoa) == 1
        assert all(n in s.pessoa[0] for n in ("188", "192", "190"))

    async def test_chamado_com_o_motivo_crise_e_o_trecho(self, db, estado):
        s = await acionar_crise(db, estado, "não aguento mais")
        assert s.quem == "Maria Souza"
        assert s.motivo == (
            'escreveu algo que indica risco imediato e já recebeu o CVV, o SAMU e o 190: '
            '"não aguento mais"'
        )

    async def test_sai_a_qualquer_hora(self, db, estado, monkeypatch):
        monkeypatch.setattr(relogio, "agora", lambda: MADRUGADA)
        s = await acionar_crise(db, estado, "quero morrer")
        assert s.enviar_em == MADRUGADA

    async def test_trecho_em_uma_linha(self, db, estado):
        s = await acionar_crise(db, estado, "não\naguento\n\n  mais\tmesmo")
        assert s.motivo.endswith('"não aguento mais mesmo"')
        assert "\n" not in s.motivo

    async def test_conversa_passa_para_a_coordenadora(self, db, estado):
        s = await acionar_crise(db, estado, "quero morrer")
        assert s.passou_a_conversa
        assert not coord.pode_falar(estado)

    async def test_no_modo_equipe_a_crise_tambem_passa(self, db, estado):
        estado.modo = "equipe"
        await acionar_crise(db, estado, "quero morrer")
        assert not coord.pode_falar(estado)

    async def test_sem_trecho_o_modelo_ainda_aciona(self, db, estado):
        s = await acionar_crise(db, estado)
        assert s.motivo.endswith('"sem trecho"')
