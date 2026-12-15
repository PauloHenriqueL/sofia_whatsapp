"""Sofia-2 (testes.md T8): nada do roteiro de hoje vaza para o que vai ao modelo ou à pessoa.

A mesma conferência roda nas transcrições do laboratório (`laboratorio/sofia2/conferencias.py`).
"""

import sys
from pathlib import Path

from app.sofia2.objecoes import banco
from app.sofia2.textos import carregar_fatos, carregar_prompts, textos

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "laboratorio" / "sofia2"))
from conferencias import VAZAMENTOS, vazamentos  # noqa: E402


def test_nada_do_roteiro_de_hoje_nos_textos_prompts_fatos_e_argumentos():
    tudo = [b for t in textos().values() for b in t.bolhas]
    tudo += carregar_prompts("https://exemplo.org/privacidade").values()
    tudo.append(carregar_fatos())
    tudo += [v for a in banco().values() for v in a.versoes]
    assert vazamentos(tudo) == []


def test_a_conferencia_pega_cada_frase_e_as_variantes():
    frases = [
        "Menos de 5% passam na primeira tentativa.",
        "ou seja, menos de R$50 por sessão",
        "O atendimento é 100 % online.",
        "E a primeira sessão é gratuita, sem compromisso.",
        "Nada é cobrado antes dela.",
    ]
    achados = vazamentos(frases)
    assert len(achados) == len(VAZAMENTOS) == len(frases)


def test_a_conferencia_nao_acusa_o_que_e_da_sofia_2():
    assert (
        vazamentos(
            [
                "Pra começar, é só pagar a primeira mensalidade, de R$ 250.",
                "A primeira sessão fica marcada pra segunda.",
                "A terapia é online, por chamada de vídeo.",
            ]
        )
        == []
    )
