"""Carregador dos textos fixos, dos Fatos e dos prompts da Sofia nova.

A fonte é `prompt/sofia2/`, copiada do pacote `sofia-nova` por `scripts/copiar_textos_sofia2.py`.
Texto fora das regras é erro na carga, com o nome do texto, e não em tempo de conversa.
`textos()` e `carregar_prompts` usam a versão editada no painel quando há uma
(`definir_editados`, alimentado por `edicao.py`); `carregar_textos` e `fontes` leem só o arquivo.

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
from typing import NamedTuple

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


class Fonte(NamedTuple):
    """O texto como está no arquivo: `tipo` é "prompt" ou "texto"; `grupo`, a pasta (nucleo, terapia...)."""

    tipo: str
    grupo: str
    conteudo: str


def montar_texto(nome: str, conteudo: str) -> TextoFixo:
    linhas = conteudo.splitlines()
    return _montar(nome, linhas, _citacoes(linhas))


def _so_a_citacao(linhas: list[str], indice: int) -> str:
    """As linhas da seção sem as citações dos outros nomes do mesmo título."""
    ficam, bloco, dentro = [], -1, False
    for linha in linhas:
        citacao = linha.startswith(">")
        if citacao and not dentro:
            bloco += 1
        dentro = citacao
        if not citacao or bloco == indice:
            ficam.append(linha)
    return "\n".join(ficam)


def _limpo(conteudo: str) -> str:
    return re.sub(r"\n---\s*$", "", conteudo.strip()).strip()


def _textos_do_arquivo(arquivo: Path) -> list[tuple[str, str]]:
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
        if len(nomes) == 1:
            textos.append((nomes[0], _limpo("\n".join(linhas))))
        elif len(nomes) > 1:
            if (bolhas := len(_citacoes(linhas))) != len(nomes):
                raise TextoInvalido(
                    f"{' e '.join(nomes)}: {len(nomes)} nomes e {bolhas} textos"
                )
            textos += [(n, _limpo(_so_a_citacao(linhas, i))) for i, n in enumerate(nomes)]
    return textos


def arquivos_de_textos(raiz: Path = RAIZ_PACOTE) -> list[Path]:
    return sorted(
        [raiz / "nucleo" / "textos-fixos.md", *raiz.glob("fluxos/*/textos-fixos.md")]
    )


def _textos_do_pacote(raiz: Path) -> dict[str, Fonte]:
    fontes: dict[str, Fonte] = {}
    for arquivo in arquivos_de_textos(raiz):
        for nome, conteudo in _textos_do_arquivo(arquivo):
            if nome in fontes:
                raise TextoInvalido(f"{nome}: nome repetido ({arquivo.name})")
            fontes[nome] = Fonte("texto", arquivo.parent.name, conteudo)
    return fontes


def _prompts_do_pacote(raiz: Path) -> dict[str, Fonte]:
    fontes = {}
    arquivos = [*raiz.glob("nucleo/prompts/*.md"), *raiz.glob("fluxos/*/prompts/*.md")]
    for arquivo in sorted(arquivos):
        titulo, _, corpo = arquivo.read_text(encoding="utf-8").partition("\n")
        if not titulo.startswith("# "):
            raise TextoInvalido(f"{arquivo.name}: a primeira linha não é um título")
        pasta = arquivo.parent.parent.name
        fontes[f"{pasta}/{arquivo.stem}"] = Fonte("prompt", pasta, corpo.strip())
    return fontes


def fontes(raiz: Path = RAIZ_PACOTE) -> dict[str, Fonte]:
    return {**_prompts_do_pacote(raiz), **_textos_do_pacote(raiz)}


def carregar_textos(raiz: Path = RAIZ_PACOTE) -> dict[str, TextoFixo]:
    return {n: montar_texto(n, f.conteudo) for n, f in _textos_do_pacote(raiz).items()}


_editados: dict[str, str] = {}


def definir_editados(editados: dict[str, str]) -> None:
    """Troca as versões do painel em uso (chave -> conteúdo); o resto vem do arquivo."""
    _editados.clear()
    _editados.update(editados)
    textos.cache_clear()


def validar_edicao(nome: str, conteudo: str, original: str) -> None:
    """As regras do arquivo e mais o que o código espera do texto: os mesmos botões
    (o código compara o rótulo), o mesmo número de bolhas e nenhum marcador novo."""
    novo, antes = montar_texto(nome, conteudo), montar_texto(nome, original)
    if not novo.bolhas:
        raise TextoInvalido(f"{nome}: sem nenhuma citação (>), não há o que enviar")
    if novo.botoes != antes.botoes:
        raise TextoInvalido(
            f"{nome}: os botões têm que continuar {' '.join(f'[{b}]' for b in antes.botoes) or 'sem botões'}"
        )
    if len(novo.bolhas) != len(antes.bolhas):
        raise TextoInvalido(
            f"{nome}: {len(novo.bolhas)} citações; o código espera {len(antes.bolhas)}"
        )
    if desconhecidos := novo.marcadores - antes.marcadores:
        raise TextoInvalido(
            f"{nome}: marcador desconhecido {', '.join(f'{{{{{m}}}}}' for m in sorted(desconhecidos))}"
        )


@cache
def textos() -> dict[str, TextoFixo]:
    return {
        n: montar_texto(n, _editados.get(n, f.conteudo))
        for n, f in _textos_do_pacote(RAIZ_PACOTE).items()
    }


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
    return {
        chave: _editados.get(chave, f.conteudo).replace("{{link_detalhes}}", link_detalhes)
        for chave, f in _prompts_do_pacote(raiz).items()
    }
