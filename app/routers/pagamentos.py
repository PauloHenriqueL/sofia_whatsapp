"""Tela de pagamentos do painel (Stripe) + páginas públicas de retorno.

Lista as assinaturas e faturas do Stripe que já existem e guarda o vínculo manual
da conversa. Link e assinatura novos no Stripe fecharam (A21): a mensalidade nova
sai do Hamilton/Asaas, em `/painel/sofia2/mensalidade`.
A regra de negócio mora em `services/pagamentos.py`; aqui é só orquestração.

As páginas /pagamento-sucesso e /pagamento-cancelado são PÚBLICAS (o paciente
cai nelas ao voltar do checkout) e não confirmam pagamento — são cortesia
visual; a verdade é sempre a API do Stripe.
"""

import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db, requer_login_pagina, verificar_origem

# Reusa o ambiente Jinja do painel (filtros `data`, `desde` etc. já registrados).
from app.routers.painel import templates
from app.services import pagamentos, painel, stripe_client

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
        destino = "/painel/sofia2/mensalidade"
        if conversa_id:
            destino += f"?conversa_id={conversa_id}"
        return RedirectResponse(destino, status_code=303)
    return templates.TemplateResponse(
        "painel_pagamentos.html", await _contexto(request, status, tipo)
    )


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
