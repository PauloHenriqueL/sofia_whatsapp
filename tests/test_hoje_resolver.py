"""Botão "Marcar como resolvido" na fila "Precisa de você agora" (tela Hoje).

Para cada tipo que ganhou o botão, o que importa garantir:

1. **O item sai da fila** depois de marcado.
2. **Não volta sozinho.** Só volta quando nasce algo novo (a pessoa escreve de
   novo, outra chamada de volta vence) — aí é outra pendência.
3. **Grava no campo que já existia** para aquele tipo, para as outras telas
   (Acompanhamento, conversa) concordarem com a Hoje.

`cadastro_falhou` não tem o botão: resolver sem cadastrar deixaria a conversa
sem `paciente_hamilton_id`, e a cobrança automática deixaria de achar a pessoa.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import Conversa, Escalada, Mensagem, MensagemProgramada
from app.services import cadastro_abandonado, config_negocio, hamilton_client, hoje, usuarios


@pytest.fixture(autouse=True)
def _isola_cache_de_config():
    snap = dict(config_negocio._cache)
    yield
    config_negocio._cache.clear()
    config_negocio._cache.update(snap)


@pytest_asyncio.fixture
async def ambiente():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        await usuarios.migrar_usuario_do_env(s)

    async def _get_db_override():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db_override
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, maker
    app.dependency_overrides.clear()
    await engine.dispose()


async def _login(client):
    resp = await client.post(
        "/login", data={"usuario": settings.painel_user, "senha": settings.painel_password}
    )
    assert resp.status_code == 303


def _hamilton_vazio():
    falso = AsyncMock()
    falso.status_primeira_consulta = AsyncMock(return_value={})
    falso.fila_encaminhamentos = AsyncMock(return_value={"ativo": False, "itens": []})
    return falso


async def _conversa(maker, numero, **campos) -> int:
    campos.setdefault("estado", "novo")
    campos.setdefault("modo", "bot")
    campos.setdefault("dados_coletados", {"nome_completo": "Ana Lima"})
    async with maker() as s:
        c = Conversa(numero_whatsapp=numero, **campos)
        s.add(c)
        await s.commit()
        return c.id


async def _fala(maker, cid, origem="paciente", quando=None):
    async with maker() as s:
        s.add(
            Mensagem(
                conversa_id=cid,
                direcao="recebida" if origem == "paciente" else "enviada",
                origem=origem,
                texto="...",
                **({"criada_em": quando} if quando else {}),
            )
        )
        await s.commit()


async def _fila(maker):
    async with maker() as s:
        return await hoje.listar_pendencias(s)


async def _marcar(client, cid, tipo):
    return await client.post(f"/painel/conversas/{cid}/pendencia-resolvida", data={"tipo": tipo})


async def _carregar(maker, cid) -> Conversa:
    async with maker() as s:
        return await s.get(Conversa, cid)


class TestEscalada:
    @pytest.mark.asyncio
    async def test_sai_da_fila_e_fecha_todas_as_abertas(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000101", modo="humano", estado="escalado")
        async with maker() as s:
            s.add(Escalada(conversa_id=cid, motivo="gratuidade"))
            s.add(Escalada(conversa_id=cid, motivo="pedido_humano"))
            await s.commit()
        await _fala(maker, cid)
        assert [i["tipo"] for i in await _fila(maker)] == ["escalada"]

        resp = await _marcar(client, cid, "escalada")

        assert resp.status_code == 303
        assert resp.headers["location"] == "/painel/?feito=pendencia_resolvida"
        # Não troca a escalada por "Esperando resposta" da mesma pessoa.
        assert await _fila(maker) == []
        async with maker() as s:
            abertas = (
                await s.execute(
                    select(Escalada).where(
                        Escalada.conversa_id == cid, Escalada.resolvida_em.is_(None)
                    )
                )
            ).scalars().all()
        assert abertas == []

    @pytest.mark.asyncio
    async def test_nao_devolve_ao_bot(self, ambiente):
        """Quem atende é outra decisão, com botão próprio na conversa."""
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000102", modo="humano", estado="escalado")
        async with maker() as s:
            s.add(Escalada(conversa_id=cid, motivo="crise"))
            await s.commit()
        await _marcar(client, cid, "escalada")
        assert (await _carregar(maker, cid)).modo == "humano"

    @pytest.mark.asyncio
    async def test_volta_como_sem_resposta_se_a_pessoa_escrever_de_novo(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000103", modo="humano", estado="escalado")
        async with maker() as s:
            s.add(Escalada(conversa_id=cid, motivo="preco"))
            await s.commit()
        await _fala(maker, cid)
        await _marcar(client, cid, "escalada")
        assert await _fila(maker) == []

        await _fala(maker, cid)
        assert [(i["conversa_id"], i["tipo"]) for i in await _fila(maker)] == [
            (cid, "sem_resposta")
        ]


class TestAlertaDePesquisa:
    @pytest.mark.asyncio
    async def test_grava_alerta_resolvido_em_e_sai_da_fila(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(
            maker,
            "5531900000111",
            alerta_pesquisa_em=datetime.now(timezone.utc),
            alerta_pesquisa_motivos="nota baixa",
        )
        assert [i["tipo"] for i in await _fila(maker)] == ["alerta_pesquisa"]

        await _marcar(client, cid, "alerta_pesquisa")

        assert (await _carregar(maker, cid)).alerta_resolvido_em is not None
        assert await _fila(maker) == []


class TestCobrancaTravada:
    @pytest.mark.asyncio
    async def test_grava_cobranca_resolvida_em_como_o_acompanhamento(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(
            maker,
            "5531900000121",
            cobranca_status="sem_janela",
            cobranca_iniciada_em=datetime.now(timezone.utc),
        )
        assert [i["tipo"] for i in await _fila(maker)] == ["cobranca_travada"]

        await _marcar(client, cid, "cobranca_travada")

        assert (await _carregar(maker, cid)).cobranca_resolvida_em is not None
        assert await _fila(maker) == []


class TestCadastroAConfirmar:
    async def _ficha_pronta(self, maker, numero):
        agora = datetime.now(timezone.utc).isoformat()
        return await _conversa(
            maker,
            numero,
            dados_coletados={
                "nome_completo": "Ana Lima",
                "data_nascimento": "1990-01-01",
                cadastro_abandonado.CHAVE_TENTATIVA: agora,
                cadastro_abandonado.CHAVE_PRONTO: agora,
            },
        )

    @pytest.mark.asyncio
    async def test_descarta_a_ficha_e_guarda_os_dados(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await self._ficha_pronta(maker, "5531900000131")
        assert [i["tipo"] for i in await _fila(maker)] == ["cadastro_a_confirmar"]

        await _marcar(client, cid, "cadastro_a_confirmar")

        dados = (await _carregar(maker, cid)).dados_coletados
        assert cadastro_abandonado.CHAVE_PRONTO not in dados
        assert dados["nome_completo"] == "Ana Lima"
        assert dados[hoje.CHAVE_FICHA_DESCARTADA]
        assert await _fila(maker) == []

    @pytest.mark.asyncio
    async def test_o_cron_nao_monta_a_ficha_de_novo(self, ambiente):
        """A marca de tentativa fica: é ela que segura o `buscar_abandonadas`."""
        client, maker = ambiente
        await _login(client)
        cid = await self._ficha_pronta(maker, "5531900000132")
        await _fala(maker, cid, quando=datetime.now(timezone.utc) - timedelta(days=3))

        await _marcar(client, cid, "cadastro_a_confirmar")

        dados = (await _carregar(maker, cid)).dados_coletados
        assert dados[cadastro_abandonado.CHAVE_TENTATIVA]
        async with maker() as s:
            assert await cadastro_abandonado.buscar_abandonadas(s, datetime.now(timezone.utc)) == []


class TestSemResposta:
    @pytest.mark.asyncio
    async def test_sai_da_fila_e_volta_quando_a_pessoa_escreve(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000141", modo="humano")
        await _fala(maker, cid, "thaina")
        await _fala(maker, cid)
        assert [i["tipo"] for i in await _fila(maker)] == ["sem_resposta"]

        await _marcar(client, cid, "sem_resposta")
        assert await _fila(maker) == []
        # Continua com a equipe: marcar resolvido não devolve ao bot.
        assert (await _carregar(maker, cid)).modo == "humano"

        await _fala(maker, cid)
        assert [i["tipo"] for i in await _fila(maker)] == ["sem_resposta"]

    @pytest.mark.asyncio
    async def test_nao_joga_a_conversa_pro_topo_da_lista(self, ambiente):
        """`atualizada_em` ordena a lista de conversas: marcar resolvido não é
        atividade da conversa (UPDATE explícito)."""
        client, maker = ambiente
        await _login(client)
        # Data antiga: `now()` do SQLite tem resolução de segundo, e sem isto o
        # teste passaria mesmo com o ORM regravando o campo.
        antiga = datetime(2026, 1, 1, tzinfo=timezone.utc)
        cid = await _conversa(maker, "5531900000142", modo="humano", atualizada_em=antiga)
        await _fala(maker, cid)
        antes = (await _carregar(maker, cid)).atualizada_em

        await _marcar(client, cid, "sem_resposta")

        assert (await _carregar(maker, cid)).atualizada_em == antes


class TestRetomadaSemResposta:
    async def _chamou_e_nada(self, maker, cid, dias=2):
        quando = datetime.now(timezone.utc) - timedelta(days=dias)
        async with maker() as s:
            s.add(
                MensagemProgramada(
                    conversa_id=cid,
                    texto="Oi, Ana!",
                    enviar_em=quando,
                    enviada_em=quando,
                    criada_por="sofia",
                )
            )
            await s.commit()

    @pytest.mark.asyncio
    async def test_sai_da_fila_sem_cancelar_a_mensagem(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000151")
        await self._chamou_e_nada(maker, cid)
        assert [i["tipo"] for i in await _fila(maker)] == ["retomada_sem_resposta"]

        await _marcar(client, cid, "retomada_sem_resposta")

        assert await _fila(maker) == []
        # A que saiu continua "Enviada" na conversa, não "Cancelada".
        async with maker() as s:
            p = (await s.execute(select(MensagemProgramada))).scalar_one()
        assert p.cancelada_em is None

    @pytest.mark.asyncio
    async def test_novo_combinado_vencido_volta_a_aparecer(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000152")
        await self._chamou_e_nada(maker, cid, dias=3)
        await _marcar(client, cid, "retomada_sem_resposta")

        await self._chamou_e_nada(maker, cid, dias=2)
        assert [i["tipo"] for i in await _fila(maker)] == ["retomada_sem_resposta"]


class TestCadastroFalhouNaoTemBotao:
    @pytest.mark.asyncio
    async def test_item_sem_confirmacao_e_rota_recusa(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000161", estado="cadastro_pendente")
        [item] = await _fila(maker)
        assert item["tipo"] == "cadastro_falhou"
        assert "confirmacao" not in item

        resp = await _marcar(client, cid, "cadastro_falhou")

        assert resp.status_code == 400
        assert (await _carregar(maker, cid)).estado == "cadastro_pendente"
        assert [i["tipo"] for i in await _fila(maker)] == ["cadastro_falhou"]

    @pytest.mark.asyncio
    async def test_tipo_desconhecido_e_recusado(self, ambiente):
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(maker, "5531900000162")
        assert (await _marcar(client, cid, "qualquer_coisa")).status_code == 400

    @pytest.mark.asyncio
    async def test_conversa_inexistente_da_404(self, ambiente):
        client, _ = ambiente
        await _login(client)
        assert (await _marcar(client, 99999, "escalada")).status_code == 404


class TestPagina:
    @pytest.mark.asyncio
    async def test_botao_aparece_com_confirmacao_escapada(self, ambiente):
        """O texto do confirm vai no atributo (autoescapado), nunca no JS."""
        client, maker = ambiente
        await _login(client)
        cid = await _conversa(
            maker,
            "5531900000171",
            modo="humano",
            dados_coletados={"nome_completo": 'Ana D\'Ávila "<b>"'},
        )
        async with maker() as s:
            s.add(Escalada(conversa_id=cid, motivo="gratuidade"))
            await s.commit()
        falhou = await _conversa(maker, "5531900000172", estado="cadastro_pendente")

        with patch.object(hamilton_client, "get_hamilton_client", return_value=_hamilton_vazio()):
            resp = await client.get("/painel/")

        assert resp.status_code == 200
        assert f'action="/painel/conversas/{cid}/pendencia-resolvida"' in resp.text
        assert 'name="tipo" value="escalada"' in resp.text
        assert "Marcar como resolvido" in resp.text
        assert "<b>" not in resp.text.split("data-confirmar=")[1].split(">")[0]
        # Cadastro que falhou: só "Abrir".
        assert f"/painel/conversas/{falhou}/pendencia-resolvida" not in resp.text

    @pytest.mark.asyncio
    async def test_aviso_depois_de_marcar(self, ambiente):
        client, _ = ambiente
        await _login(client)
        with patch.object(hamilton_client, "get_hamilton_client", return_value=_hamilton_vazio()):
            resp = await client.get("/painel/?feito=pendencia_resolvida")
        assert "Marcado como resolvido" in resp.text
