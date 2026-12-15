"""Crise: aciona a coordenadora; a detecção é `webhook._contem_sinal_de_crise`."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.sofia2.coordenadora import Saida, chamar_coordenadora
from app.sofia2.modelos import EstadoConversa


async def acionar_crise(
    db: AsyncSession, estado: EstadoConversa, trecho: str | None = None
) -> Saida:
    """`crise.pessoa` para a pessoa; o chamado com o motivo `crise` sai a qualquer hora
    (`enviar_em` é agora) e a conversa passa para a coordenadora. O trecho é opcional para
    o modelo (contratos.md); sem ele, o chamado diz "sem trecho"."""
    return await chamar_coordenadora(db, estado, "crise", (trecho or "").strip() or "sem trecho")
