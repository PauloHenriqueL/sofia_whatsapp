"""Garantias de saída: o que o código impede que o modelo mande ao paciente.

Valor em reais escrito pelo modelo (preço só sai por texto fixo), nome de gente da
equipe, vocativo com nome errado, JSON, marcadores e lixo de formatação. A
divisão em bolhas é a de sempre, pela linha em branco.

Cortar é cortar a frase inteira: tirar só o pedaço deixaria uma frase quebrada.
O que sai nunca é logado (LGPD).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.services import saida
from app.services.revisao import _VOCATIVO, _VOCATIVO_FINAL, _sem_acento
from app.services.whatsapp_client import dividir_em_bolhas

MARCADOR_TERAPEUTA = "{{terapeuta}}"

_NUMERO_POR_EXTENSO = (
    "um|uma|dois|duas|tr[eê]s|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|"
    "catorze|quinze|dezesseis|dezessete|dezoito|dezenove|vinte|trinta|quarenta|"
    "cinquenta|sessenta|setenta|oitenta|noventa|cem|cento|duzentos|trezentos|"
    "quatrocentos|quinhentos|seiscentos|setecentos|oitocentos|novecentos|mil"
)
_VALOR_EM_REAIS = re.compile(
    rf"R\$|\b(?:\d[\d.,]*|{_NUMERO_POR_EXTENSO})\s+reais\b", re.IGNORECASE
)
_FRASES = re.compile(r"(?<=[.!?])\s+")
_MARCADOR = re.compile(r"\{\{[^{}]*\}\}")
_FORMATACAO = (
    (re.compile(r"\*\*(.+?)\*\*|__(.+?)__"), lambda m: m.group(1) or m.group(2)),
    (re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE), lambda m: ""),
)


@dataclass(frozen=True)
class Saida:
    """`refazer`: o modelo deve escrever de novo, sem valor em reais; `bolhas` vem vazio."""

    bolhas: list[str]
    refazer: bool = False


def tem_valor_em_reais(texto: str) -> bool:
    return bool(_VALOR_EM_REAIS.search(texto))


def _cortar_frases(texto: str, corta) -> str:
    linhas = []
    for linha in texto.split("\n"):
        mantidas = [f for f in _FRASES.split(linha) if not corta(f)]
        linhas.append(" ".join(mantidas))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(linhas)).strip()


def _sem_formatacao(texto: str) -> str:
    for padrao, troca in _FORMATACAO:
        texto = padrao.sub(troca, texto)
    return texto


def _citacao_da_equipe(equipe: Iterable[str], nome_da_pessoa: str | None):
    """Casa a frase que cita alguém da equipe, pelo nome todo ou pelo primeiro.

    Nome que a própria pessoa também tem ("Amanda") não vale: cortaria o "Oi, Amanda".
    """
    dela = {_sem_acento(p) for p in re.findall(r"\w+", nome_da_pessoa or "")}
    nomes = set()
    for nome in equipe:
        completo = _sem_acento(nome).strip()
        primeiro = completo.split()[0] if completo else ""
        nomes.update(n for n in (completo, primeiro) if len(n) >= 3 and n not in dela)
    if not nomes:
        return lambda frase: False
    padrao = re.compile(r"\b(?:" + "|".join(map(re.escape, nomes)) + r")\b")
    return lambda frase: bool(padrao.search(_sem_acento(frase)))


def _sem_vocativo_errado(texto: str, nome: str | None) -> str:
    if not nome:
        return texto
    partes = {_sem_acento(p) for p in re.findall(r"\w+", nome)}

    def tirar(m: re.Match) -> str:
        if _sem_acento(m.group("nome")) in partes:
            return m.group(0)
        return f"{m.group('abertura')}{m.group('fim')}"

    return _VOCATIVO_FINAL.sub(tirar, _VOCATIVO.sub(tirar, texto))


def preparar(
    texto: str | None,
    *,
    equipe: Iterable[str] = (),
    nome_da_pessoa: str | None = None,
    terapeuta: str | None = None,
    refeita: bool = False,
) -> Saida:
    """Fala do modelo -> bolhas prontas para o paciente.

    `equipe`: nomes que não podem chegar ao paciente. `terapeuta`: o da própria
    pessoa, que só entra onde o modelo escreveu `{{terapeuta}}`. `refeita`: é a
    segunda tentativa; se o valor em reais insiste, a frase dele é cortada em vez
    de pedir de novo.
    """
    limpo = _sem_formatacao(saida.limpar(texto))
    if tem_valor_em_reais(limpo):
        if not refeita:
            return Saida([], refazer=True)
        limpo = _cortar_frases(limpo, tem_valor_em_reais)
    limpo = _cortar_frases(limpo, _citacao_da_equipe(equipe, nome_da_pessoa))
    limpo = _sem_vocativo_errado(limpo, nome_da_pessoa)
    if terapeuta:
        limpo = limpo.replace(MARCADOR_TERAPEUTA, terapeuta)
    limpo = _cortar_frases(limpo, _MARCADOR.search)
    return Saida(dividir_em_bolhas(limpo))
