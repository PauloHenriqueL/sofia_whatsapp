"""Prompts e textos fixos da Sofia-2 editados no painel (/painel/prompts-sofia2).

Vale a versão mais recente do banco; sem versão, ou se a última é "voltar ao
arquivo", vale o arquivo de `prompt/sofia2/`. A tela mostra sempre qual das duas
está em uso, que é o que faltava na antiga `/painel/prompts` (ver
`services/config_prompt.py`).

Os carregadores de `textos.py` são síncronos e rodam no meio do turno, então as
versões do banco ficam num cache em memória (`textos.definir_editados`): lido na
subida do app (`main.lifespan`) e trocado a cada edição. Uma versão que deixou de
passar na validação (o arquivo mudou os botões, por exemplo) é ignorada e vale o
arquivo.
"""

import hashlib
import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.sofia2 import textos
from app.sofia2.modelos import PromptVersao
from app.sofia2.textos import Fonte, TextoInvalido

logger = logging.getLogger(__name__)


@dataclass
class Item:
    chave: str
    fonte: Fonte
    em_uso: str
    editado: bool
    versoes: list[PromptVersao]
    arquivo_mudou: bool
    modelo_meta: str | None


def _hash(conteudo: str) -> str:
    return hashlib.sha256(conteudo.encode()).hexdigest()


async def _ultimas(db: AsyncSession) -> dict[str, PromptVersao]:
    ids = select(func.max(PromptVersao.id)).group_by(PromptVersao.chave)
    versoes = await db.execute(select(PromptVersao).where(PromptVersao.id.in_(ids)))
    return {v.chave: v for v in versoes.scalars()}


def _editados(
    ultimas: dict[str, PromptVersao], fontes: dict[str, Fonte]
) -> dict[str, str]:
    editados = {}
    for chave, versao in ultimas.items():
        fonte = fontes.get(chave)
        if versao.conteudo is None or fonte is None:
            continue
        if fonte.tipo == "texto":
            try:
                textos.validar_edicao(chave, versao.conteudo, fonte.conteudo)
            except TextoInvalido as erro:
                logger.warning("Versão do painel ignorada, vale o arquivo: %s", erro)
                continue
        editados[chave] = versao.conteudo
    return editados


async def carregar_do_banco(db: AsyncSession) -> None:
    textos.definir_editados(_editados(await _ultimas(db), textos.fontes()))


async def salvar(
    db: AsyncSession, chave: str, conteudo: str | None, autor: str
) -> None:
    """`conteudo` None volta ao arquivo. Texto fixo fora das regras levanta `TextoInvalido`."""
    fonte = textos.fontes()[chave]
    if conteudo is not None:
        conteudo = conteudo.replace("\r\n", "\n").strip()
        if not conteudo:
            raise TextoInvalido(f"{chave}: o texto está vazio")
        if fonte.tipo == "texto":
            textos.validar_edicao(chave, conteudo, fonte.conteudo)
    db.add(
        PromptVersao(
            chave=chave,
            tipo=fonte.tipo,
            conteudo=conteudo,
            autor=autor,
            hash_arquivo=_hash(fonte.conteudo),
        )
    )
    await db.commit()
    await carregar_do_banco(db)


async def itens(db: AsyncSession) -> list[Item]:
    fontes = textos.fontes()
    todas = (
        (await db.execute(select(PromptVersao).order_by(PromptVersao.id.desc())))
        .scalars()
        .all()
    )
    versoes: dict[str, list[PromptVersao]] = {}
    for v in todas:
        versoes.setdefault(v.chave, []).append(v)
    editados = _editados({c: vs[0] for c, vs in versoes.items()}, fontes)
    return [
        Item(
            chave=chave,
            fonte=fonte,
            em_uso=editados.get(chave, fonte.conteudo),
            editado=chave in editados,
            versoes=versoes.get(chave, []),
            arquivo_mudou=chave in editados
            and versoes[chave][0].hash_arquivo != _hash(fonte.conteudo),
            modelo_meta=textos.montar_texto(chave, fonte.conteudo).modelo_meta
            if fonte.tipo == "texto"
            else None,
        )
        for chave, fonte in fontes.items()
    ]
