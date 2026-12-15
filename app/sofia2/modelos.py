"""Tabelas do núcleo da Sofia-2: estado da conversa, eventos do funil e avisos já tratados."""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models import JSONType


class EstadoConversa(Base):
    """Um registro por conversa. O que o código consulta é coluna; o que cada fluxo
    declara fica em `campos_fluxo`, porque cada fluxo novo traz os seus."""

    __tablename__ = "sofia2_estado"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversa_id: Mapped[int] = mapped_column(
        ForeignKey("conversa.id", ondelete="CASCADE"), unique=True
    )
    fluxo: Mapped[str | None] = mapped_column(String(30))
    etapa: Mapped[str | None] = mapped_column(String(60))
    modo: Mapped[str] = mapped_column(String(10), default="venda")
    nome: Mapped[str | None] = mapped_column(String(120))
    idade: Mapped[int | None] = mapped_column(Integer)
    para_quem: Mapped[str | None] = mapped_column(String(10))
    ultima_mensagem_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lembrete_etapa_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retomada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    na_coordenadora_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    aviso_na_coordenadora: Mapped[bool] = mapped_column(Boolean, default=False)
    nao_vai_seguir_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notas: Mapped[list] = mapped_column(JSONType, default=list)
    pendencias: Mapped[list] = mapped_column(JSONType, default=list)
    fichas: Mapped[list] = mapped_column(JSONType, default=list)
    campos_apagados: Mapped[list] = mapped_column(JSONType, default=list)
    campos_fluxo: Mapped[dict] = mapped_column(JSONType, default=dict)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class EventoFunil(Base):
    """Uma linha a cada mudança de etapa. Sem nome de pessoa; sobrevive à exclusão da
    conversa (a ligação vira NULL e o evento fica anônimo)."""

    __tablename__ = "sofia2_evento"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    conversa_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversa.id", ondelete="SET NULL"), index=True
    )
    origem: Mapped[str] = mapped_column(String(30))
    fluxo: Mapped[str | None] = mapped_column(String(30))
    etapa: Mapped[str | None] = mapped_column(String(60))
    dados: Mapped[dict] = mapped_column(JSONType, default=dict)


class AvisoTratado(Base):
    """Aviso (WhatsApp ou Asaas) já tratado: a restrição única barra o repetido."""

    __tablename__ = "sofia2_aviso_tratado"
    __table_args__ = (UniqueConstraint("origem", "aviso_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    origem: Mapped[str] = mapped_column(String(20))
    aviso_id: Mapped[str] = mapped_column(String(200))
    tratado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
