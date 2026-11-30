"""Testes dos textos da Sofia (config_prompt): o arquivo é a única fonte."""

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.services import config_prompt, llm_client


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


class TestContratoComoTextoPadrao:
    """O contrato não é prompt: é o documento que o paciente assina (Demanda E).

    Estes testes vigiam o arquivo, que é a única fonte do texto. Se alguém apagar
    um marcador dele, todo contrato futuro sai sem aquele dado — e o Hamilton, que renderiza,
    recusa. Falhar aqui é muito mais barato.
    """

    MARCADORES = ("{{PAC_NOME}}", "{{PAC_ENDERECO}}", "{{FIN_MENSAL}}", "{{VIG_DATA}}")

    def test_o_contrato_e_declarado_como_documento(self):
        campo = config_prompt.PROMPTS["prompt_contrato"]
        assert campo.destino == "documento"
        assert campo.vai_pro_bot is False  # nunca entra no system prompt

    def test_tem_os_quatro_marcadores(self):
        texto = config_prompt.padrao("prompt_contrato")
        for marcador in self.MARCADORES:
            assert marcador in texto, f"marcador sumiu do contrato padrão: {marcador}"

    def test_nao_tem_marcador_que_ninguem_preenche(self):
        import re

        texto = config_prompt.padrao("prompt_contrato")
        assert set(re.findall(r"\{\{[^}]*\}\}", texto)) == set(self.MARCADORES)

    def test_nao_tem_cabecalho_de_documentacao(self):
        """Tudo que estiver no arquivo vai pro contrato — inclusive um `>` de nota."""
        texto = config_prompt.padrao("prompt_contrato")
        assert not texto.lstrip().startswith(("#", ">"))
        assert "Uso pela Sofia" not in texto

    def test_reflete_as_decisoes_da_demanda(self):
        texto = config_prompt.padrao("prompt_contrato")
        # A entrada é mensalidade cheia — o sistema não cobra pro rata.
        assert "pro rata" not in texto.lower()
        assert "mensalidade integral" in texto
        # Terapeuta e supervisor não são qualificados (LGPD + independe do match)...
        assert "CRP" not in texto
        # ...mas o modelo de supervisão continua declarado (consentimento informado).
        assert "supervisão clínica continuada" in texto


class TestConfigPrompt:
    def test_texto_e_sempre_o_arquivo(self):
        t = config_prompt.texto("prompt_sistema")
        assert "Sofia" in t
        assert t == config_prompt.padrao("prompt_sistema")
        # E é ele que o modelo recebe (os tokens {{...}} são trocados depois).
        assert t[:20] in llm_client.carregar_system_prompt()

    @pytest.mark.asyncio
    async def test_texto_salvo_no_banco_nao_vale_mais_e_e_avisado(self, session, caplog):
        """A tela `/painel/prompts` saiu. O que ficou salvo por ela não pode
        valer em silêncio nem sumir em silêncio: é ignorado e vai pro log."""
        from app.models import Configuracao

        session.add(Configuracao(chave="prompt_contrato", valor="CONTRATO ANTIGO DO PAINEL"))
        session.add(Configuracao(chave="preco_terapia", valor="250"))  # não é texto: fora
        await session.commit()

        with caplog.at_level("WARNING"):
            orfaos = await config_prompt.avisar_textos_orfaos(session)

        assert orfaos == ["prompt_contrato"]
        assert config_prompt.texto("prompt_contrato") == config_prompt.padrao("prompt_contrato")
        assert "prompt_contrato" in caplog.text
        assert "CONTRATO ANTIGO" not in caplog.text  # o conteúdo não vai pro log

    @pytest.mark.asyncio
    async def test_sem_texto_salvo_nao_avisa(self, session, caplog):
        with caplog.at_level("WARNING"):
            assert await config_prompt.avisar_textos_orfaos(session) == []
        assert caplog.text == ""
