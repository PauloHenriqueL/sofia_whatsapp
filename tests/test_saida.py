"""Sanitização da fala do bot (P0): o modelo não pode vazar dado interno.

Casos reais de beta fechado (dados fictícios) que motivaram isto:
- o JSON do `cadastrar_paciente` foi enviado pro WhatsApp como fala;
- '...organizo os dados de quem quer começar.@endsection\\nto=final code omitted'.

O risco oposto (cortar fala legítima) é pior, então há bateria de falso positivo.
"""

import logging

import pytest

from app.services import saida


@pytest.fixture(autouse=True)
def _isola_contador():
    """O contador de bloqueios é global (1 instância). Isola entre testes."""
    saida.zerar_bloqueios()
    yield
    saida.zerar_bloqueios()


JSON_CADASTRO = (
    '{"nome_completo":"Amanda Soares Alves","data_nascimento":"2002-05-10",'
    '"endereco":"Praça Cairo, 44, Belo Horizonte","horarios_disponiveis":"quinta às 8h",'
    '"como_conheceu":"Instagram"}'
)


class TestBloqueiaEstruturaDeDados:
    def test_json_puro_nao_sai_nada(self):
        assert saida.limpar(JSON_CADASTRO) == ""

    def test_json_seguido_de_fala_deixa_so_a_fala(self):
        texto = f"{JSON_CADASTRO}\nTe explico sim. A terapia aqui é por chamada de vídeo."
        assert saida.limpar(texto) == "Te explico sim. A terapia aqui é por chamada de vídeo."

    def test_fala_seguida_de_json_deixa_so_a_fala(self):
        texto = f"Já anotei tudo.\n{JSON_CADASTRO}"
        assert saida.limpar(texto) == "Já anotei tudo."

    def test_json_de_escalada(self):
        assert saida.limpar('{"motivo":"crise","contexto":"paciente relatou risco"}') == ""

    def test_lista_json(self):
        assert saida.limpar('["a", "b"]') == ""

    def test_json_multilinha_indentado(self):
        texto = '  {"nome_completo": "X"}  \nOi, tudo bem?'
        assert saida.limpar(texto) == "Oi, tudo bem?"

    def test_json_grudado_na_mesma_linha_da_fala(self):
        # Achado na sondagem: só olhar linha inteira deixava isto passar.
        assert saida.limpar('Anotei. {"nome_completo":"X"}') == "Anotei."


class TestRemoveTokensInternos:
    def test_endsection_e_code_omitted(self):
        texto = "...e organizo os dados de quem quer começar.@endsection\nto=final code  omitted"
        assert saida.limpar(texto) == "...e organizo os dados de quem quer começar."

    def test_cabecalho_de_tool_call_vazado(self):
        # Vazou de verdade no laboratório (persona chega-com-a-dor, 07/08/2026): o modelo
        # degenerou e escreveu o cabeçalho do canal de tool call no texto, seguido de spam.
        texto = (
            "Dá pra entrar sim. Pra te colocar na fila, eu só preciso te pedir alguns dados"
            " e você pode mandar tudo de uma vez, como for mais fácil pra você.】【：】【“】【"
            "assistant to=functions.escalar_para_thaina კომენტary  大发彩票官网  天天爱彩票网站?"
        )
        limpo = saida.limpar(texto)
        assert limpo == (
            "Dá pra entrar sim. Pra te colocar na fila, eu só preciso te pedir alguns dados"
            " e você pode mandar tudo de uma vez, como for mais fácil pra você."
        )

    def test_tool_call_vazado_sem_colchete_cjk(self):
        # Mesma rodada, persona cetica: a segunda linha do vazamento não começava com
        # colchete, então o `to=functions` precisa cortar sozinho.
        texto = "RTLUassistant to=functions.escalar_para_thaina commentary  天天彩票怎么? Wait no need."
        assert saida.limpar(texto) == ""

    def test_nao_come_email_com_to_igual(self):
        # O `to=` genérico comeria isto. `functions` é literal justamente por causa disso.
        texto = "Manda pra gente em contato@allos.org.br, com to=email@x no assunto."
        assert saida.limpar(texto) == texto

    def test_cerca_de_codigo(self):
        assert saida.limpar("```\nOi\n```") == "Oi"

    def test_token_de_chat_template(self):
        assert saida.limpar("Oi, tudo bem?<|im_end|>") == "Oi, tudo bem?"

    def test_prefixo_que_nos_injetamos_no_historico(self):
        assert saida.limpar("[Thainá, coordenadora clínica]: Oi, é a Thainá.") == "Oi, é a Thainá."

    def test_aviso_de_sistema(self):
        assert saida.limpar("[Aviso do sistema: retomada]: Oi, é a Sofia.") == "Oi, é a Sofia."


class TestNaoQuebraFalaLegitima:
    """Falso positivo é pior que falso negativo: nada aqui pode ser tocado."""

    def test_fala_normal_passa_intacta(self):
        t = "Oi! Aqui é a Sofia, da Allos.\n\nA gente é uma ONG de Belo Horizonte."
        assert saida.limpar(t) == t

    def test_chave_no_meio_da_frase_nao_e_json(self):
        t = "Ele me disse {isso} ontem, e eu achei estranho."
        assert saida.limpar(t) == t

    def test_lista_de_dados_em_portugues_passa(self):
        t = "Me passa esses dados:\n\n• Nome completo\n• Data de nascimento\n• Endereço"
        assert saida.limpar(t) == t

    def test_palavra_motivo_em_frase_passa(self):
        t = "Qual o motivo: você quer começar agora ou depois?"
        assert saida.limpar(t) == t

    def test_valor_com_chaves_de_moeda_passa(self):
        t = "A mensalidade é R$ 200 e cobre as sessões semanais."
        assert saida.limpar(t) == t

    def test_email_com_to_nao_e_token_interno(self):
        # Achado na sondagem: `\bto=\S*` comia isto.
        t = "Mande um e-mail to=suporte@allos.org.br"
        assert saida.limpar(t) == t

    def test_separador_de_bolhas_preservado(self):
        t = "Primeira bolha.\n\nSegunda bolha."
        assert saida.limpar(t) == t

    def test_texto_vazio_e_none(self):
        assert saida.limpar("") == ""
        assert saida.limpar(None) == ""


class TestObservabilidade:
    def test_loga_warning_sem_o_conteudo(self, caplog):
        with caplog.at_level(logging.WARNING):
            saida.limpar(f"{JSON_CADASTRO}\nOi.")
        registros = " ".join(r.getMessage() for r in caplog.records)
        assert "sanitizada" in registros
        # LGPD: nem o nome da paciente nem o endereço podem aparecer no log.
        assert "Amanda" not in registros
        assert "Cairo" not in registros

    def test_loga_erro_quando_nada_sobra(self, caplog):
        with caplog.at_level(logging.ERROR):
            saida.limpar(JSON_CADASTRO)
        assert any("vazia" in r.message for r in caplog.records)

    def test_contador_sobe_so_quando_bloqueia(self):
        assert saida.bloqueios() == 0
        saida.limpar("Oi, tudo bem?")  # fala legítima não conta
        assert saida.bloqueios() == 0
        saida.limpar(JSON_CADASTRO)
        saida.limpar("Fim.@endsection")
        assert saida.bloqueios() == 2

    def test_espaco_em_branco_nao_conta_como_bloqueio(self):
        # Colapsar espaço não é sanitizar. Contava, e o número vai pro painel como
        # sinal de que o modelo regrediu: das 27 conversas do laboratório em
        # 07/08/2026, 27 "bloqueios" eram só isto — nenhum vazamento de verdade.
        assert saida.bloqueios() == 0
        assert saida.limpar("Oi, tudo bem?   \n\n\n\nMe conta.") == "Oi, tudo bem?\n\nMe conta."
        assert saida.bloqueios() == 0

    def test_amostras_desligadas_por_padrao(self):
        # Em produção o texto removido pode ter nome, endereço, o que a pessoa
        # contou. Só o laboratório liga, e lá os pacientes são fictícios.
        saida.limpar("Fim.@endsection")
        assert saida.amostras() == []


class TestFalaRepetida:
    """17/11/2026, produção: a resposta a "Busco terapia" chegou duas vezes."""

    PARAGRAFO = (
        "Entendi. A terapia é online, por chamada de vídeo, com sessões semanais de 50 "
        "minutos. A primeira sessão é gratuita e, se você decidir continuar, a mensalidade "
        "é R$ 250. Quer que eu te explique melhor como funciona?"
    )
    QUEBRADO = (
        "Entendi. A terapia é online, por chamada de vídeo, com sessões semanais de 50 "
        "minutos. A primeira sessão é gratuita e, se você decidir continuar, a mensalidade "
        "é R$ 250.\n\nQuer que eu te explique melhor como funciona?"
    )

    def test_caso_real_fica_so_a_versao_em_bolhas(self):
        dobrado = self.PARAGRAFO + "\n" + self.QUEBRADO
        assert saida.limpar(dobrado) == self.QUEBRADO
        assert saida.bloqueios() == 1

    def test_bolha_repetida_sai(self):
        texto = "Anotei seu nome.\n\nQual é a sua data de nascimento?\n\nQual é a sua data de nascimento?"
        assert saida.limpar(texto) == "Anotei seu nome.\n\nQual é a sua data de nascimento?"

    def test_fala_normal_nao_muda_nem_conta(self):
        assert saida.limpar(self.QUEBRADO) == self.QUEBRADO
        assert saida.bloqueios() == 0

    def test_repeticao_curta_e_legitima(self):
        texto = "Certo!\n\nAnotei aqui.\n\nCerto!"
        assert saida.limpar(texto) == texto
        assert saida.bloqueios() == 0


class TestRaciocinioNaFala:
    """18/11/2026, produção (conversa 91): o paciente recebeu a anotação interna
    do modelo sobre ele, em terceira pessoa, antes da fala de verdade."""

    VAZOU = (
        "Como a pessoa aceitou, solicitar os três dados numa mensagem só e perguntar "
        "origem, já que não contou como conheceu. Manter curto pela urgência, sem presumir crise.\n"
        "Me manda, por favor, seu nome completo, data de nascimento e os horários em que "
        "consegue fazer terapia durante a semana. E como você chegou até a Allos?"
    )

    def test_caso_real_sai_so_a_fala(self):
        assert saida.limpar(self.VAZOU) == (
            "Me manda, por favor, seu nome completo, data de nascimento e os horários em que "
            "consegue fazer terapia durante a semana. E como você chegou até a Allos?"
        )
        assert saida.bloqueios() == 1

    def test_plano_em_infinitivos_sem_terceira_pessoa(self):
        texto = "Acolher e depois perguntar os horários.\nQue bom que você escreveu. Quais horários você tem livres?"
        assert saida.limpar(texto) == "Que bom que você escreveu. Quais horários você tem livres?"

    @pytest.mark.parametrize("fala", [
        "Oi! Aqui é a Sofia, da Allos.\nComo posso te ajudar?",
        "Pra começar, preciso de alguns dados.\nMe manda seu nome completo?",
        "Entendi. A pessoa que vai te atender é psicóloga.\nQuer seguir?",
        "Anotei tudo.\n\nA Thainá vai ver qual terapeuta tem horário que combina.",
        "A primeira sessão é gratuita.\nDepois dela a gente acerta a mensalidade.",
        # Uma linha só nunca sai: sem fala depois, cortar deixaria a pessoa sem nada.
        "Como a pessoa aceitou, pedir os dados.",
    ])
    def test_fala_legitima_fica(self, fala):
        assert saida.limpar(fala) == fala
        assert saida.bloqueios() == 0


class TestNomeDaEquipe:
    """27/11/2026: a Sofia não diz o nome de ninguém da equipe ao paciente.

    O roteiro já pede o título, mas o modelo ainda encontra o nome (a própria
    coordenadora se apresenta no painel, o paciente escreve "quero falar com a
    Thainá"), então a troca é garantida em código."""

    @pytest.mark.parametrize(
        "antes, depois",
        [
            ("Vou chamar a Thainá pra continuar daqui contigo.",
             "Vou chamar a coordenadora pra continuar daqui contigo."),
            ("Vou chamar a Thainá, nossa coordenadora clínica, pra continuar daqui.",
             "Vou chamar a coordenadora clínica pra continuar daqui."),
            ("A Thainá, coordenadora clínica da Allos, vai ver qual terapeuta tem horário.",
             "A coordenadora clínica vai ver qual terapeuta tem horário."),
            ("Anotei tudo.\n\nThainá te chama em até 24 horas.",
             "Anotei tudo.\n\nA coordenadora te chama em até 24 horas."),
            ("Vou passar isso pra Thainá.", "Vou passar isso pra coordenadora."),
            ("Quem confere é a Thainá (coordenadora clínica).",
             "Quem confere é a coordenadora clínica."),
            ("Isso é com Thainá.", "Isso é com a coordenadora."),
            ("Sem acento: a Thaina te responde.", "Sem acento: a coordenadora te responde."),
        ],
    )
    def test_troca_o_nome_pelo_titulo(self, antes, depois):
        assert saida.sem_nome_da_equipe(antes) == depois

    def test_fala_sem_o_nome_nao_muda(self):
        texto = "A nossa coordenadora clínica te chama em até 24 horas."
        assert saida.sem_nome_da_equipe(texto) == texto

    def test_paciente_chamada_thaina_fica_com_o_nome(self):
        texto = "Oi, Thainá! Como posso te ajudar?"
        assert saida.sem_nome_da_equipe(texto, "Thainá Souza") == texto
        assert saida.sem_nome_da_equipe(texto, "Maria Thaina Lima") == texto

    def test_amanda_nao_e_trocada(self):
        """Nome comum de paciente: trocar seria pior que o defeito."""
        texto = "Oi, Amanda! Como posso te ajudar?"
        assert saida.sem_nome_da_equipe(texto, "Amanda Reis") == texto
        assert saida.sem_nome_da_equipe(texto) == texto

    def test_prefixo_novo_do_historico_nao_vaza(self):
        assert saida.limpar("[Coordenadora clínica]: Oi, tudo bem?") == "Oi, tudo bem?"


def test_roteiros_nao_citam_ninguem_da_equipe_pelo_nome():
    """O que o modelo lê não pode ensinar o nome que ele não deve dizer."""
    from pathlib import Path

    pasta = Path(__file__).resolve().parent.parent / "prompt"
    # rglob, e não iterdir: os roteiros novos moram em subpastas (prompt/catalogo).
    for arquivo in pasta.rglob("*"):
        if not arquivo.is_file():
            continue
        if arquivo.name == "contrato-terapeutico-allos.md":
            continue  # documento assinado, não vai pro modelo
        texto = arquivo.read_text(encoding="utf-8")
        # A única menção permitida é o exemplo de como responder a quem diz o nome.
        texto = texto.replace('("quero falar com a Thainá")', "")
        assert "Thainá" not in texto, arquivo.name
        assert "Amanda" not in texto, arquivo.name
