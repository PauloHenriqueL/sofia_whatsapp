"""Carregador dos textos fixos, dos Fatos e dos prompts da Sofia nova.

A fonte é `prompt/sofia2/`, copiada do pacote `sofia-nova` por `scripts/copiar_textos_sofia2.py`.
Texto fora das regras é erro na carga, com o nome do texto, e não em tempo de conversa.

Formato de `textos-fixos.md` ("Como ler cada texto"): um título com o nome entre
crases (`### \\`grupo.nome\\``, de nível 2 a 4) abre o texto; título sem crase no
começo é só agrupamento. Dentro do texto: `**Botões:** [A] [B]` (até 3, cada um
até 20 caracteres), `**Lista:** [A] [B] ...` ou "lista de 1 a 10" (até 10 itens),
`**Modelo da Meta:** \\`nome\\`` e uma ou mais citações (`>`), cada uma uma mensagem
(bolha). Marcadores `{{...}}` nas citações vêm de um dicionário. Versões de um
texto têm nome próprio (`x` e `x_sem_frase`); quem chama escolhe pelo nome.
"""

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

RAIZ_REPOSITORIO = Path(__file__).resolve().parents[2]
RAIZ_PACOTE = RAIZ_REPOSITORIO / "prompt" / "sofia2"

MAX_BOTOES = 3
MAX_CARACTERES_BOTAO = 20
MAX_ITENS_LISTA = 10
MARCADORES_DE_PRECO = frozenset(
    {
        "mensalidade_clinica_allos",
        "sessao_clinica_allos",
        "mensalidade_clinica_escola",
        "sessao_clinica_escola",
        "valor_avaliacao_neuro",
    }
)
SUBSTITUTO_DE_PRECO = "o valor da mensagem de preço"

_TITULO = re.compile(r"^#{2,4}\s+(.*)$")
_NOMES = re.compile(r"^((?:`[^`]+`(?:\s+e\s+)?)+)")
_NOME_VALIDO = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
_BOTOES = re.compile(r"\*\*Bot(?:ões|ão):\*\*([^\n]*)")
_LISTA = re.compile(r"\*\*Lista:\*\*([^\n]*)")
_LISTA_NUMERICA = re.compile(r"lista de (\d+) a (\d+)")
_META = re.compile(r"\*\*Modelo da Meta:\*\*\s*`([^`]+)`")
_ITEM = re.compile(r"\[([^\]]+)\]")
_MARCADOR = re.compile(r"\{\{([^{}]+)\}\}")


class TextoInvalido(ValueError):
    """Texto fora das regras; a mensagem começa pelo nome do texto."""


@dataclass(frozen=True)
class TextoFixo:
    nome: str
    bolhas: tuple[str, ...]
    botoes: tuple[str, ...]
    itens_lista: int
    modelo_meta: str | None
    marcadores: frozenset[str]

    def renderizar(self, valores: dict[str, str] | None = None) -> tuple[str, ...]:
        """As bolhas com os marcadores trocados; marcador sem valor é erro."""
        valores = valores or {}
        faltam = self.marcadores - valores.keys()
        if faltam:
            raise KeyError(f"{self.nome}: faltam valores para {sorted(faltam)}")
        return tuple(
            _MARCADOR.sub(lambda m: str(valores[m[1].strip()]), bolha)
            for bolha in self.bolhas
        )


def _citacoes(linhas: list[str]) -> list[str]:
    blocos, atual = [], []
    for linha in [*linhas, ""]:
        if linha.startswith(">"):
            atual.append(linha[1:].removeprefix(" "))
        elif atual:
            blocos.append("\n".join(atual).strip())
            atual = []
    return blocos


def _montar(nome: str, linhas: list[str], bolhas: list[str]) -> TextoFixo:
    corpo = "\n".join(linha for linha in linhas if not linha.startswith(">"))
    botoes = tuple(i for m in _BOTOES.findall(corpo) for i in _ITEM.findall(m))
    if len(botoes) > MAX_BOTOES:
        raise TextoInvalido(f"{nome}: {len(botoes)} botões (máximo {MAX_BOTOES})")
    for botao in botoes:
        if len(botao) > MAX_CARACTERES_BOTAO:
            raise TextoInvalido(
                f"{nome}: botão '{botao}' tem {len(botao)} caracteres (máximo {MAX_CARACTERES_BOTAO})"
            )
    itens = sum(len(_ITEM.findall(m)) for m in _LISTA.findall(corpo))
    if numerica := _LISTA_NUMERICA.search(corpo):
        itens = max(itens, int(numerica[2]) - int(numerica[1]) + 1)
    if itens > MAX_ITENS_LISTA:
        raise TextoInvalido(
            f"{nome}: lista com {itens} itens (máximo {MAX_ITENS_LISTA})"
        )
    meta = _META.search(corpo)
    marcadores = frozenset(m.strip() for b in bolhas for m in _MARCADOR.findall(b))
    return TextoFixo(
        nome, tuple(bolhas), botoes, itens, meta[1] if meta else None, marcadores
    )


def _textos_do_arquivo(arquivo: Path) -> list[TextoFixo]:
    secoes: list[tuple[list[str], list[str]]] = []
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        if titulo := _TITULO.match(linha):
            achou = _NOMES.match(titulo[1])
            secoes.append((re.findall(r"`([^`]+)`", achou[1]) if achou else [], []))
        elif secoes:
            secoes[-1][1].append(linha)
    textos = []
    for nomes, linhas in secoes:
        for nome in nomes:
            if not _NOME_VALIDO.match(nome):
                raise TextoInvalido(
                    f"{nome}: nome fora do padrão grupo.nome ({arquivo.name})"
                )
        if not nomes:
            continue
        bolhas = _citacoes(linhas)
        if len(nomes) == 1:
            textos.append(_montar(nomes[0], linhas, bolhas))
        elif len(bolhas) == len(nomes):
            textos += [_montar(n, linhas, [b]) for n, b in zip(nomes, bolhas, strict=True)]
        else:
            raise TextoInvalido(
                f"{' e '.join(nomes)}: {len(nomes)} nomes e {len(bolhas)} textos"
            )
    return textos


def arquivos_de_textos(raiz: Path = RAIZ_PACOTE) -> list[Path]:
    return sorted(
        [raiz / "nucleo" / "textos-fixos.md", *raiz.glob("fluxos/*/textos-fixos.md")]
    )


def carregar_textos(raiz: Path = RAIZ_PACOTE) -> dict[str, TextoFixo]:
    textos: dict[str, TextoFixo] = {}
    for arquivo in arquivos_de_textos(raiz):
        for texto in _textos_do_arquivo(arquivo):
            if texto.nome in textos:
                raise TextoInvalido(f"{texto.nome}: nome repetido ({arquivo.name})")
            textos[texto.nome] = texto
    return textos


@cache
def textos() -> dict[str, TextoFixo]:
    return carregar_textos()


def carregar_fatos(raiz: Path = RAIZ_PACOTE) -> str:
    """Só a seção "Fatos", com o marcador de preço trocado pelo texto que o modelo lê."""
    texto = (raiz / "nucleo" / "fatos-da-allos.md").read_text(encoding="utf-8")
    inicio = re.search(r"^## Fatos\s*$", texto, re.M)
    if not inicio:
        raise TextoInvalido("fatos-da-allos.md: sem a seção '## Fatos'")
    resto = texto[inicio.end() :]
    fim = re.search(r"^## ", resto, re.M)
    fatos = (resto[: fim.start()] if fim else resto).strip().removesuffix("---").strip()

    def trocar(m: re.Match) -> str:
        if m[1].strip() not in MARCADORES_DE_PRECO:
            raise TextoInvalido(
                f"fatos-da-allos.md: marcador {m[0]} que não é de preço"
            )
        return SUBSTITUTO_DE_PRECO

    return _MARCADOR.sub(trocar, fatos)


def carregar_prompts(link_detalhes: str, raiz: Path = RAIZ_PACOTE) -> dict[str, str]:
    """Chave `fluxo/arquivo` (ou `nucleo/arquivo`); sem a linha do título."""
    prompts = {}
    arquivos = [*raiz.glob("nucleo/prompts/*.md"), *raiz.glob("fluxos/*/prompts/*.md")]
    for arquivo in sorted(arquivos):
        titulo, _, corpo = arquivo.read_text(encoding="utf-8").partition("\n")
        if not titulo.startswith("# "):
            raise TextoInvalido(f"{arquivo.name}: a primeira linha não é um título")
        pasta = arquivo.parent.parent.name
        prompts[f"{pasta}/{arquivo.stem}"] = corpo.strip().replace(
            "{{link_detalhes}}", link_detalhes
        )
    return prompts
