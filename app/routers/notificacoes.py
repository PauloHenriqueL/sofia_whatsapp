"""Inscrição do aparelho nas notificações do painel (Web Push)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import get_db, requer_login_api, verificar_origem
from app.services import push

def _usuario_id(request: Request) -> int:
    """Sessão aberta antes de o login guardar o id: pede para entrar de novo."""
    usuario_id = request.session.get("usuario_id")
    if usuario_id is None:
        raise HTTPException(status_code=401, detail="Entre de novo")
    return usuario_id


router = APIRouter(
    prefix="/painel/notificacoes",
    tags=["notificacoes"],
    dependencies=[Depends(requer_login_api), Depends(verificar_origem)],
)


class Chaves(BaseModel):
    p256dh: str
    auth: str


class Inscricao(BaseModel):
    endpoint: str
    keys: Chaves


class Endpoint(BaseModel):
    endpoint: str


@router.get("/chave")
async def chave_publica():
    if not push.ativo():
        raise HTTPException(status_code=404, detail="Notificações desligadas")
    return {"chave": settings.push_vapid_publica}


@router.post("/inscricao", status_code=204)
async def salvar(
    dados: Inscricao, usuario_id: int = Depends(_usuario_id), db: AsyncSession = Depends(get_db)
):
    await push.salvar_inscricao(db, usuario_id, dados.endpoint, dados.keys.p256dh, dados.keys.auth)


@router.delete("/inscricao", status_code=204)
async def apagar(
    dados: Endpoint, usuario_id: int = Depends(_usuario_id), db: AsyncSession = Depends(get_db)
):
    await push.apagar_inscricao(db, dados.endpoint, usuario_id)
