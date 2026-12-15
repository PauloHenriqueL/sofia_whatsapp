import pytest

from app.services import saida
from app.sofia2.garantias import Saida, preparar, tem_valor_em_reais

EQUIPE = ["Thainá Souza", "Victor", "Amanda Lima"]


@pytest.fixture(autouse=True)
def _zera_bloqueios():
    saida.zerar_bloqueios()


class TestValorEmReais:
    @pytest.mark.parametrize(
        "texto",
        ["Fica R$ 200 por mês.", "Sai por R$150,00.", "São 200 reais por mês.", "Custa duzentos reais.",
         "Uns 1.200 reais.", "Por mil reais."],
    )
    def test_detecta(self, texto):
        assert tem_valor_em_reais(texto)

    @pytest.mark.parametrize(
        "texto", ["Os valores vão na mensagem de preço.", "Pagamos em reais, sem taxa.", "São 3 sessões."]
    )
    def test_nao_detecta_o_que_nao_e_valor(self, texto):
        assert not tem_valor_em_reais(texto)

    def test_primeira_vez_pede_para_refazer(self):
        assert preparar("Oi!\n\nFica R$ 200 por mês.") == Saida([], refazer=True)

    def test_segunda_vez_corta_so_a_frase_do_valor(self):
        r = preparar("Combinado. Fica R$ 200 por mês. Qualquer dúvida, me chama.", refeita=True)
        assert r == Saida(["Combinado. Qualquer dúvida, me chama."])

    def test_segunda_vez_com_bolha_so_de_valor_some_a_bolha(self):
        r = preparar("Certo!\n\nSão 200 reais.\n\nPosso ajudar em mais algo?", refeita=True)
        assert r.bolhas == ["Certo!", "Posso ajudar em mais algo?"]
        assert not r.refazer

    def test_texto_sem_valor_passa_direto(self):
        assert preparar("O valor vem na mensagem de preço.") == Saida(["O valor vem na mensagem de preço."])


class TestNomeDaEquipe:
    def test_frase_com_nome_da_equipe_e_cortada(self):
        r = preparar("Vou te passar para a Thainá. Ela responde em breve.", equipe=EQUIPE, refeita=True)
        assert r.bolhas == ["Ela responde em breve."]

    def test_corte_de_mais_da_metade_pede_para_refazer(self):
        r = preparar("Vou te passar para a Thainá. Ela responde em breve.", equipe=EQUIPE)
        assert r == Saida([], refazer=True)

    def test_nome_completo_em_qualquer_forma_e_primeiro_nome_so_com_maiuscula(self):
        assert preparar("A thaina   souza já viu.", equipe=EQUIPE, refeita=True).bolhas == []
        assert preparar("Quem cuida disso é o Victor.", equipe=EQUIPE, refeita=True).bolhas == []
        assert preparar("Quem cuida disso é o victor.", equipe=EQUIPE).bolhas == [
            "Quem cuida disso é o victor."
        ]
        assert preparar("Rosa é a minha cor.", equipe=["Rosa Lima"]).bolhas == ["Rosa é a minha cor."]

    def test_nome_que_a_pessoa_tambem_tem_nao_corta(self):
        r = preparar("Oi, Amanda! Tudo bem?", equipe=EQUIPE, nome_da_pessoa="Amanda Ribeiro")
        assert r.bolhas == ["Oi, Amanda! Tudo bem?"]

    def test_nao_corta_palavra_que_so_contem_o_nome(self):
        assert preparar("O Victorino chegou.", equipe=["Victor"]).bolhas == ["O Victorino chegou."]

    def test_terapeuta_da_pessoa_so_por_marcador(self):
        texto = "Sua sessão é com {{terapeuta}}."
        assert preparar(texto, equipe=EQUIPE, terapeuta="Marina Costa").bolhas == [
            "Sua sessão é com Marina Costa."
        ]

    def test_nome_do_terapeuta_escrito_direto_pelo_modelo_e_cortado(self):
        r = preparar("Sua sessão é com Marina Costa.", equipe=["Marina Costa"], terapeuta="Marina Costa")
        assert r.bolhas == []

    def test_marcador_do_terapeuta_sem_nome_nao_sai(self):
        r = preparar("Sua sessão é com {{terapeuta}}. Até lá!", equipe=EQUIPE)
        assert r.bolhas == ["Até lá!"]


class TestVocativo:
    def test_vocativo_com_nome_errado_e_cortado(self):
        r = preparar("Desculpa, Maria. Vamos seguir.", nome_da_pessoa="Joana Alves")
        assert r.bolhas == ["Desculpa. Vamos seguir."]

    def test_vocativo_final_errado_e_cortado(self):
        r = preparar("Obrigada por confirmar, Maria!", nome_da_pessoa="Joana")
        assert r.bolhas == ["Obrigada por confirmar!"]

    def test_vocativo_certo_fica(self):
        assert preparar("Oi, Joana! Tudo bem?", nome_da_pessoa="Joana Alves").bolhas == ["Oi, Joana! Tudo bem?"]

    def test_sem_nome_conhecido_nao_mexe(self):
        assert preparar("Oi, Maria! Tudo bem?").bolhas == ["Oi, Maria! Tudo bem?"]


class TestLixo:
    def test_json_some(self):
        r = preparar('Anotei.\n\n{"nome_completo": "Joana Alves", "cep": "30000000"}')
        assert r.bolhas == ["Anotei."]

    def test_marcador_interno_some(self):
        assert preparar("Tudo certo! [[CONFIRMAR_DADOS]]").bolhas == ["Tudo certo!"]

    def test_marcador_de_variavel_nao_preenchida_corta_a_frase(self):
        assert preparar("Oi {{nome}}, tudo bem? Vamos começar.").bolhas == ["Vamos começar."]

    def test_formatacao_de_documento_sai(self):
        r = preparar("## Resumo\n\nSão **três** passos e __um__ pedido.")
        assert r.bolhas == ["Resumo", "São três passos e um pedido."]

    def test_cerca_de_codigo_sai(self):
        assert preparar("```json\nOk, anotado.").bolhas == ["Ok, anotado."]

    def test_vazio_ou_nada_sobrando(self):
        assert preparar(None) == Saida([])
        assert preparar("   ") == Saida([])
        assert preparar('{"motivo": "x"}') == Saida([])


class TestBolhas:
    def test_divide_pela_linha_em_branco(self):
        assert preparar("Primeira.\n\nSegunda.\nainda a segunda.").bolhas == [
            "Primeira.",
            "Segunda.\nainda a segunda.",
        ]
