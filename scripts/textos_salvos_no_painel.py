"""Lista se sobrou algum texto salvo pela antiga tela `/painel/prompts`.

Só lê, e só mostra o NOME de cada texto e o tamanho, nunca o conteúdo.

A edição de textos pelo painel foi removida em 29/11/2026: os arquivos em
`prompt/` passaram a ser a única fonte. Se alguém tinha salvo uma versão pelo
painel (o roteiro, a base de conhecimento, um roteiro de pesquisa, a cobrança ou
o CONTRATO que o paciente assina), ela deixa de valer quando o código novo subir.
Rode isto contra a produção ANTES do deploy:

    $env:DATABASE_URL = "postgresql://..."   # a mesma do Render
    py -3.14 scripts/textos_salvos_no_painel.py

Saída vazia = nada salvo, pode subir. Se aparecer algum, copie o texto da tela
`/painel/prompts` (ainda no ar antes do deploy) para o arquivo correspondente.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select, text  # noqa: E402

from app.database import async_session, engine  # noqa: E402
from app.models import Configuracao  # noqa: E402
from app.services import config_prompt  # noqa: E402


async def main() -> None:
    async with async_session() as db:
        if engine.dialect.name == "postgresql":
            await db.execute(text("SET TRANSACTION READ ONLY"))
        linhas = (
            await db.execute(
                select(Configuracao).where(Configuracao.chave.in_(config_prompt.PROMPTS))
            )
        ).scalars().all()
    print(f"Banco: {engine.dialect.name}. Só leitura.")
    if not linhas:
        print("Nenhum texto salvo pelo painel. Pode subir.")
        return
    print("ATENÇÃO: estes textos foram salvos pelo painel e deixam de valer no deploy:")
    for r in linhas:
        campo = config_prompt.PROMPTS[r.chave]
        igual = (r.valor or "").replace("\r\n", "\n").strip() == config_prompt.padrao(r.chave)
        estado = "igual ao arquivo, sem risco" if igual else "DIFERENTE do arquivo"
        print(f"- {r.chave}: {campo.rotulo} ({len(r.valor or '')} caracteres, {estado})")


if __name__ == "__main__":
    asyncio.run(main())
