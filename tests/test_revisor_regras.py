"""O que o revisor recebe e o que ele não pode mais escrever.

Nas conversas de produção de 15 a 29/11/2026 e no laboratório, a Sofia disse
"não consigo registrar sua preferência por aqui" a quem só tinha dito o que
procurava. A frase não vinha do roteiro: vinha do revisor, que tratava "anotei"
como mentira (a anotação só vai para o sistema no cadastro) e a trocava pela
negativa que o próprio texto dele sugeria.
"""

from types import SimpleNamespace

import pytest

from app.services import revisao


def _conversa(**campos):
    base = {"id": 1, "dados_coletados": {}, "eh_terapeuta": False, "paciente_hamilton_id": None}
    return SimpleNamespace(**{**base, **campos})


def _historico(ultima_da_pessoa: str) -> list[dict]:
    return [
        {"role": "assistant", "content": "Seria sua primeira vez fazendo terapia?"},
        {"role": "user", "content": ultima_da_pessoa},
    ]


class TestOTextoDoRevisor:
    def test_nao_sugere_mais_a_negativa(self):
        """A frase só pode aparecer como coisa PROIBIDA, nunca como exemplo de correção."""
        assert '(ex.: "Não consigo registrar isso por aqui")' not in revisao.PROMPT
        assert 'nunca escreva "não consigo registrar"' in revisao.PROMPT

    def test_anotar_antes_do_cadastro_e_verdade(self):
        assert "Anotar um dado ou uma preferência antes do cadastro NÃO é violação" in revisao.PROMPT

    def test_conhece_as_cinco_regras(self):
        for regra in revisao.PROBLEMAS:
            assert regra in revisao.PROMPT
        assert set(revisao.PROBLEMAS) == {
            "ACAO_INEXISTENTE", "NEGATIVA_FALSA", "NOME_ERRADO", "REPETICAO", "LONGA",
        }

    def test_promessa_de_data_vira_pergunta_e_nao_negativa(self):
        assert "troque a promessa pela pergunta que permite cumprir" in revisao.PROMPT

    def test_nao_tira_a_pergunta_final(self):
        assert "nunca tira a pergunta com que a fala terminava" in revisao.PROMPT


class TestOPedido:
    def test_diz_se_o_cadastro_ja_foi_feito(self):
        antes = revisao.montar_pedido(_conversa(), _historico("sim"), "Anotei.", None)
        depois = revisao.montar_pedido(
            _conversa(paciente_hamilton_id=9), _historico("sim"), "Anotei.", None
        )
        assert "CADASTRO: ainda não feito" in antes
        assert "CADASTRO: já feito" in depois

    def test_reprovacao_por_tamanho_e_aceita(self):
        resp = '{"aprovada": false, "problemas": ["LONGA"], "reescrita": "É online. Quer marcar?"}'
        assert revisao.interpretar(resp, "x" * 600) == ("É online. Quer marcar?", ["LONGA"])

    def test_negativa_falsa_e_aceita(self):
        resp = (
            '{"aprovada": false, "problemas": ["NEGATIVA_FALSA"], '
            '"reescrita": "Anotei, e a coordenadora leva isso em conta."}'
        )
        final, problemas = revisao.interpretar(resp, "Não consigo registrar isso por aqui.")
        assert problemas == ["NEGATIVA_FALSA"]
        assert final.startswith("Anotei")


class TestLimiteDeTamanho:
    """Quem escreveu pouco não recebe um folheto."""

    def test_resposta_de_uma_palavra_tem_limite_curto(self):
        assert revisao.limite_de_tamanho(_historico("sim"), "x" * 500, None) == 380
        assert revisao.limite_de_tamanho(_historico("primeira vez"), "x", None) == 380

    def test_quem_pediu_a_explicacao_recebe_a_explicacao(self):
        hist = _historico("me explica como funciona")
        assert revisao.limite_de_tamanho(hist, "x" * 500, None) == 700

    def test_mensagem_longa_da_pessoa_tem_limite_normal(self):
        hist = _historico("eu estou procurando terapia pra minha filha de quinze anos")
        assert revisao.limite_de_tamanho(hist, "x", None) == 700

    @pytest.mark.parametrize(
        "fala",
        [
            "Me manda, por favor:\n• seu nome completo\n• sua data de nascimento",
            "Deixa eu confirmar: Ana, 12/03/1994. Tá tudo certo?\n[[CONFIRMAR_DADOS]]",
            "Se você estiver em perigo: CVV, 188.",
        ],
    )
    def test_lista_resumo_e_emergencia_nao_sao_medidos(self, fala):
        assert revisao.limite_de_tamanho(_historico("sim"), fala, None) is None

    def test_fala_depois_de_uma_acao_nao_e_medida(self):
        acoes = [(SimpleNamespace(name="cadastrar_paciente"), {"status": "cadastrado"})]
        assert revisao.limite_de_tamanho(_historico("sim"), "x" * 900, acoes) is None

    def test_o_pedido_diz_quando_estourou(self):
        longo = revisao.montar_pedido(_conversa(), _historico("sim"), "x" * 500, None)
        curto = revisao.montar_pedido(_conversa(), _historico("sim"), "x" * 100, None)
        assert "limite deste turno: 380 (ACIMA DO LIMITE)" in longo
        assert "(dentro do limite)" in curto
