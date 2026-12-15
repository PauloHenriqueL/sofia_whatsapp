"""Política de privacidade (LGPD). **Rota pública**: o link vai no aviso de IA da Sofia."""

from fastapi import APIRouter, Request

from app.routers.painel import templates

router = APIRouter(tags=["privacidade"])


@router.get("/privacidade", include_in_schema=False)
async def privacidade(request: Request):
    return templates.TemplateResponse("privacidade.html", {"request": request})
