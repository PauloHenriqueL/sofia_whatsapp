"""Monta o roteiro novo (`prompt/catalogo/`) num texto só, para o laboratório.

O catálogo foi escrito para um motor que entrega a cada turno só as regras que
valem naquele momento (Parlant). O motor de hoje manda tudo, sempre. Este
arquivo junta os blocos na ordem dos nomes para que o laboratório consiga
comparar **o texto novo contra o texto atual no mesmo motor**: assim a diferença
medida é do roteiro, e não do motor.

O cabeçalho de cada bloco (o trecho em citação antes do primeiro `---`) é para
quem edita: guarda as referências e as decisões. Ele não vai para o modelo.
"""

from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "prompt" / "catalogo"


def _corpo(texto: str) -> str:
    """Tira o cabeçalho de trabalho e devolve o que o modelo deve ler."""
    cabeca, separador, corpo = texto.partition("\n---\n")
    if not separador:
        return texto.strip()
    titulo = [
        linha
        for linha in cabeca.splitlines()
        if linha.strip() and not linha.lstrip().startswith(">")
    ]
    return ("\n".join(titulo) + "\n\n" + corpo.strip()).strip()


def montar() -> str:
    blocos = [_corpo(p.read_text(encoding="utf-8")) for p in sorted(PASTA.glob("[0-9]*.md"))]
    if not blocos:
        raise SystemExit(f"Nenhum bloco em {PASTA}")
    return "\n\n---\n\n".join(blocos) + "\n"


if __name__ == "__main__":
    texto = montar()
    print(f"{len(texto)} caracteres em {len(list(PASTA.glob('[0-9]*.md')))} blocos")
