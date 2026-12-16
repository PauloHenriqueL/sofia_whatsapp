"""Tela de pagamentos do painel (Stripe) + páginas públicas de retorno.

Lista as assinaturas e faturas do Stripe que já existem e guarda o vínculo manual
da conversa. Link e assinatura novos no Stripe fecharam (A21): a mensalidade nova
sai do Hamilton/Asaas, no gerador de `/painel/pagamentos/mensalidade`.
A regra de negócio mora em `services/pagamentos.py`; aqui é só orquestração.

As páginas /pagamento-sucesso e /pagamento-cancelado são PÚBLICAS (o paciente
cai nelas ao voltar do checkout) e não confirmam pagamento — são cortesia
visual; a verdade é sempre a API do Stripe.
"""

import logging
import re
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db, requer_login_pagina, verificar_origem

# Reusa o ambiente Jinja do painel (filtros `data`, `desde` etc. já registrados).
from app.routers.painel import templates
from app.services import cobranca_hamilton, pagamentos, painel, stripe_client
from app.services.hamilton_client import HamiltonError, get_hamilton_client

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/painel/pagamentos",
    tags=["pagamentos"],
    dependencies=[Depends(requer_login_pagina), Depends(verificar_origem)],
)

# Páginas de retorno do checkout: públicas de propósito (o paciente não tem login).
publico = APIRouter(tags=["pagamentos"])

async def _contexto(request: Request, status: str, tipo: str) -> dict:
    ctx = {
        "request": request,
        "aba_ativa": "pagamentos",
        "configurado": stripe_client.configurado(),
        "status": status,
        "tipo": tipo,
        "erro": None,
        "assinaturas": None,
    }
    if ctx["configurado"]:
        try:
            ctx["assinaturas"] = await pagamentos.listar_assinaturas_painel(status, tipo)
        except pagamentos.StripeError:
            ctx["erro"] = "Não consegui falar com o Stripe agora. Tenta de novo daqui a pouco."
    return ctx


@router.get("/")
async def pagina_pagamentos(
    request: Request,
    aba: str = "assinaturas",
    status: str = "all",
    tipo: str = "all",
    conversa_id: int | None = None,
):
    """Gerar link e assinatura no Stripe fecharam para gente nova (A21): as abas antigas
    levam ao gerador da mensalidade no Hamilton. Aqui ficam as assinaturas existentes."""
    if aba in ("gerar", "terapia"):
        destino = "/painel/pagamentos/mensalidade"
        if conversa_id:
            destino += f"?conversa_id={conversa_id}"
        return RedirectResponse(destino, status_code=303)
    return templates.TemplateResponse(
        "painel_pagamentos.html", await _contexto(request, status, tipo)
    )


# ── Gerador manual da mensalidade (Hamilton/Asaas, no lugar do Stripe) ─────────

# "clinica_escola:200" -> ("clinica_escola", 200); a faixa cheia é "cheia".
_OPCOES_MENSALIDADE = {
    f"{clinica}:{faixa or 'cheia'}": (clinica, faixa)
    for clinica, faixa in cobranca_hamilton.VALORES
}


async def _pagina_mensalidade(request, db, form: dict, **extras):
    return templates.TemplateResponse(
        "painel_mensalidade.html",
        {
            "request": request,
            "aba_ativa": "pagamentos",
            "pacientes": await painel.opcoes_de_pacientes(db),
            "opcoes": {
                chave: f"{cobranca_hamilton.CLINICAS[clinica]}"
                f"{f' · faixa {faixa}' if faixa else ''} · R$ {cobranca_hamilton.VALORES[clinica, faixa]}/mês"
                for chave, (clinica, faixa) in _OPCOES_MENSALIDADE.items()
            },
            "formas": cobranca_hamilton.FORMAS,
            "form": form,
            "erro": None,
            "entrega": None,
            **extras,
        },
        status_code=400 if extras.get("erro") else 200,
    )


@router.get("/mensalidade")
async def pagina_mensalidade(
    request: Request, conversa_id: int | None = None, db: AsyncSession = Depends(get_db)
):
    return await _pagina_mensalidade(request, db, {"conversa_id": conversa_id})


@router.post("/mensalidade")
async def gerar_mensalidade(
    request: Request,
    conversa_id: int = Form(...),
    opcao: str = Form(...),
    forma: Literal[tuple(cobranca_hamilton.FORMAS.values())] = Form(...),
    nome: str = Form(...),
    cpf: str = Form(...),
    cep: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    """Abre (ou devolve a aberta igual) a mensalidade no Hamilton e mostra o link ou o Pix.
    O CPF vai só ao Hamilton (não volta para a tela)."""
    form = {
        "conversa_id": conversa_id,
        "opcao": opcao,
        "forma": forma,
        "nome": nome,
        "cep": cep,
    }
    conversa = await painel.obter_conversa(db, conversa_id)
    if conversa is None or opcao not in _OPCOES_MENSALIDADE:
        return await _pagina_mensalidade(
            request, db, form, erro="Escolha a conversa e o valor."
        )
    clinica, faixa = _OPCOES_MENSALIDADE[opcao]
    pagador = {
        "nome": nome.strip(),
        "cpf": re.sub(r"\D", "", cpf),
        "cep": re.sub(r"\D", "", cep),
    }
    try:
        entrega = await cobranca_hamilton.criar_mensalidade(
            get_hamilton_client(),
            str(conversa_id),
            pagador,
            forma,
            clinica,
            faixa,
            paciente=conversa.paciente_hamilton_id,
        )
    except cobranca_hamilton.DadosRecusados as erro:
        return await _pagina_mensalidade(
            request, db, form, erro=f"O Hamilton recusou: {', '.join(erro.campos)}."
        )
    except HamiltonError:
        return await _pagina_mensalidade(
            request, db, form, erro="Não consegui falar com o Hamilton. Tente de novo."
        )
    return await _pagina_mensalidade(request, db, form, entrega=entrega)


# ── Vínculo manual na página da conversa ──────────────────────────────────────


@router.post("/vincular/{conversa_id}")
async def vincular_conversa(
    conversa_id: int, ref: str = Form(""), db: AsyncSession = Depends(get_db)
):
    """Salva (ou limpa, se vazio) a referência Stripe colada pela Thainá."""
    conversa = await painel.obter_conversa(db, conversa_id)
    if conversa is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada")
    ref = ref.strip()
    if not ref:
        conversa.stripe_ref = None
        await db.commit()
        return RedirectResponse(f"/painel/conversas/{conversa_id}/", status_code=303)
    try:
        pagamentos.interpretar_referencia(ref)
    except pagamentos.ErroValidacao:
        return RedirectResponse(
            f"/painel/conversas/{conversa_id}/?pagamento=invalido", status_code=303
        )
    conversa.stripe_ref = ref
    await db.commit()
    return RedirectResponse(f"/painel/conversas/{conversa_id}/", status_code=303)


# ── Páginas públicas de retorno do checkout ───────────────────────────────────


@publico.get("/pagamento-sucesso", include_in_schema=False)
async def pagamento_sucesso(request: Request):
    return templates.TemplateResponse(
        "pagamento_retorno.html",
        {
            "request": request,
            "titulo": "Pagamento efetuado!",
            "mensagem": "Você vai receber a confirmação por e-mail em alguns minutos.",
            "ok": True,
        },
    )


@publico.get("/pagamento-cancelado", include_in_schema=False)
async def pagamento_cancelado(request: Request):
    return templates.TemplateResponse(
        "pagamento_retorno.html",
        {
            "request": request,
            "titulo": "Pagamento cancelado",
            "mensagem": "Nenhum valor foi cobrado. Se quiser tentar de novo, é só usar o mesmo link.",
            "ok": False,
        },
    )
