"""Configuração da Sofia-2 no painel: núcleo, terapia e neuro (Sofia-2.md, Fase 7 e "Painel").

Os valores ficam em `config_negocio` (tabela `configuracao`) e valem na próxima mensagem.
"""

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db, requer_login_pagina, verificar_origem
from app.routers.painel import templates
from app.services import config_negocio
from app.sofia2 import objecoes

router = APIRouter(
    prefix="/painel/config-sofia2",
    tags=["painel"],
    dependencies=[Depends(requer_login_pagina), Depends(verificar_origem)],
)

_ID = re.compile(r"[a-z_]+")
# Teto pela unidade: número absurdo estouraria o `timedelta` de quem lê o prazo.
TETO = {"h": 720, "dias": 90}


def _pagina(request: Request, valores: dict, salvo: int = 0, erro: str = ""):
    return templates.TemplateResponse(
        "painel_config_sofia2.html",
        {
            "request": request,
            "grupos": config_negocio.GRUPOS_SOFIA2,
            "campos": config_negocio.TODOS,
            "teto": TETO,
            "valores": valores,
            "argumentos": objecoes.banco().values(),
            "salvo": salvo,
            "erro": erro,
            "aba_ativa": "config_sofia2",
        },
        status_code=400 if erro else 200,
    )


@router.get("")
async def pagina(request: Request, salvo: int = 0):
    return _pagina(request, config_negocio.valores(), salvo)


def _ler(form, chave: str, campo) -> object:
    if campo.tipo == "bool":
        return chave in form
    bruto = str(form.get(chave) or "").strip()
    if campo.tipo == "texto":
        return bruto
    n = int(bruto)
    if not 0 <= n <= TETO[campo.sufixo]:
        raise ValueError
    return n


def _erro(novos: dict) -> str:
    if not 0 <= novos["envio_abertura_hora"] < novos["envio_fechamento_hora"] <= 23:
        return "O horário de envio tem que começar antes de terminar, entre 0h e 23h."
    ids = _ID.findall(novos["ordem_argumentos"])
    if desconhecidos := [i for i in ids if i not in objecoes.banco()]:
        return f"Argumento que não existe no banco: {', '.join(desconhecidos)}."
    novos["ordem_argumentos"] = "\n".join(dict.fromkeys(ids))
    return ""


@router.post("")
async def salvar(request: Request, db: AsyncSession = Depends(get_db)):
    form = await request.form()
    novos: dict[str, object] = {}
    for *_, chaves in config_negocio.GRUPOS_SOFIA2:
        for chave in chaves:
            try:
                novos[chave] = _ler(form, chave, config_negocio.TODOS[chave])
            except ValueError:
                rotulo = config_negocio.TODOS[chave].rotulo
                return _pagina(
                    request,
                    {**config_negocio.valores(), **novos},
                    erro=f"{rotulo}: número inválido.",
                )
    if erro := _erro(novos):
        return _pagina(request, {**config_negocio.valores(), **novos}, erro=erro)
    await config_negocio.salvar(db, novos)
    return RedirectResponse("/painel/config-sofia2?salvo=1", status_code=303)
