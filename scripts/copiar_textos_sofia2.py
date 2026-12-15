"""Copia os textos da Sofia-2 de `atualizacao_alan/sofia-nova/` para `prompt/sofia2/`.

Copia só o que o carregador (`app/sofia2/textos.py`) lê, e apaga em `prompt/sofia2/` o que
não existe mais na origem. Rode à mão quando quem escreve os prompts terminar uma rodada:

    venv/bin/python scripts/copiar_textos_sofia2.py
"""

import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
ORIGEM = RAIZ / "atualizacao_alan" / "sofia-nova"
DESTINO = RAIZ / "prompt" / "sofia2"
PADROES = (
    "nucleo/textos-fixos.md",
    "nucleo/fatos-da-allos.md",
    "nucleo/prompts/*.md",
    "fluxos/*/textos-fixos.md",
    "fluxos/*/argumentos.md",
    "fluxos/*/prompts/*.md",
)


def arquivos_da_origem() -> set[Path]:
    return {
        a.relative_to(ORIGEM) for p in PADROES for a in ORIGEM.glob(p) if a.is_file()
    }


def arquivos_do_destino() -> set[Path]:
    return {a.relative_to(DESTINO) for a in DESTINO.rglob("*") if a.is_file()}


def main() -> None:
    origem = arquivos_da_origem()
    if not origem:
        sys.exit(f"nenhum texto em {ORIGEM}; nada foi copiado nem apagado")
    for sobra in arquivos_do_destino() - origem:
        (DESTINO / sobra).unlink()
    for relativo in sorted(origem):
        (DESTINO / relativo).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ORIGEM / relativo, DESTINO / relativo)
    for pasta in sorted(DESTINO.rglob("*"), reverse=True):
        if pasta.is_dir() and not any(pasta.iterdir()):
            pasta.rmdir()
    print(f"{len(origem)} arquivos copiados para {DESTINO.relative_to(RAIZ)}")


if __name__ == "__main__":
    main()
