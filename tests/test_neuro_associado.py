"""Equipe da neuro e paciente associado da Allos no encaminhamento (Thainá, 18/12/2026)."""

from app.services import captacao, encaminhamento, hamilton_client

VARS = ["Maria", "Amanda Souza", "terça, 18/11, às 19h"]


class TestNeuro:
    def test_proposta_sem_a_palavra_terapia(self):
        livre = encaminhamento.texto_da_proposta(VARS, saudacao=False, neuro=True)
        assert livre == ("Seu encontro inicial com Amanda Souza foi marcado para terça, "
                         "18/11, às 19h.\n\nFunciona para você?")
        template = encaminhamento.texto_da_proposta(VARS, neuro=True)
        assert template.startswith("Olá, Maria! Seu encontro inicial com Amanda Souza")
        for texto in (livre, template):
            assert "terapia" not in texto.lower() and "terapeuta" not in texto.lower()

    def test_duas_opcoes_e_aproximado(self):
        texto = encaminhamento.texto_da_proposta(
            VARS, opcao=2, saudacao=False, neuro=True, aproximado=True)
        assert texto.startswith("Opção 2 de 2: seu encontro inicial com")
        assert encaminhamento.AVISO_APROXIMADO in texto

    def test_confirmacao_sem_sessao_nem_mensalidade(self):
        texto = encaminhamento.texto_paciente_confirmado(
            "Amanda Souza", "terça, 18/11, às 19h", neuro=True)
        assert "encontro inicial" in texto
        assert "sessão" not in texto and "mensalidade" not in texto

    def test_fora_da_neuro_nada_muda(self):
        assert "sua terapia" in encaminhamento.texto_da_proposta(VARS, saudacao=False)


class TestAssociado:
    CAPTACOES = [{"pk_captacao": 16, "nome": "Associado da ALLOS"},
                 {"pk_captacao": 1, "nome": "@associacaoallos"}]

    def test_reconhece_so_a_captacao_de_associado(self):
        assert captacao.e_associado(self.CAPTACOES[0])
        assert not captacao.e_associado(self.CAPTACOES[1])

    def test_lista_do_roteiro_marca_que_nao_paga(self):
        linhas = captacao.linhas_para_prompt(self.CAPTACOES)
        assert "Associado da ALLOS [ASSOCIADO DA ALLOS: NÃO PAGA]" in linhas

    def test_cadastro_vai_com_valor_zero(self):
        payload = hamilton_client.mapear_dados(
            {"nome_completo": "Ana", "is_parceria": True, "associado_allos": True,
             "captacao_id": 16})
        assert payload["vlr_sessao"] == "0.00"
        assert payload["tipo_pagamento"] == "parceria"

    async def _validar(self, captacao_id):
        from unittest.mock import AsyncMock, patch

        from app.routers import webhook

        with patch.object(captacao, "listar", AsyncMock(return_value=self.CAPTACOES)):
            return await webhook._validar_captacao({"captacao_id": captacao_id})

    def test_escolher_associado_tira_a_cobranca(self):
        import asyncio

        argumentos = asyncio.run(self._validar(16))
        assert argumentos["is_parceria"] is True and argumentos["associado_allos"] is True
        argumentos = asyncio.run(self._validar(1))
        assert argumentos["is_parceria"] is False and "associado_allos" not in argumentos
