"""Interface comum das ferramentas da Sofia-2.

Cada módulo de etapa expõe `FERRAMENTAS: dict[str, Ferramenta]`. O turno (`turno.py`) chama
`executar(ctx, argumentos)` e aplica o `Efeito`: manda as falas fixas, muda a etapa, passa
a nota ao modelo (que então escreve a fala) e chama a coordenadora.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.sofia2.modelos import EstadoConversa

Botoes = list[tuple[str, str]]  # (id, título até 20 caracteres)


@dataclass(frozen=True)
class Imagem:
    """Fala que é uma foto já hospedada na Meta (`whatsapp_client.subir_midia`)."""

    media_id: str


@dataclass
class Contexto:
    session: Any
    conversa: Any
    estado: EstadoConversa
    hamilton: Any  # HamiltonClient (ou falso nos testes)


@dataclass
class Efeito:
    falas: list[tuple[str | Imagem, Botoes | None]] = field(default_factory=list)
    # Etapa do fluxo, ou (fluxo, etapa); (None, None) volta a conversa ao começo (sem fluxo).
    nova_etapa: str | tuple[str | None, str | None] | None = None
    nota_ao_modelo: str | None = None  # o modelo escreve a fala a partir disto
    chamar_coordenadora: tuple[str, str] | None = None  # (motivo, resumo)


@dataclass(frozen=True)
class Ferramenta:
    schema: dict  # formato "function" da OpenAI
    executar: Callable[[Contexto, dict], Awaitable[Efeito]]


def schema(nome: str, descricao: str, propriedades: dict, obrigatorias=()) -> dict:
    return {
        "type": "function",
        "function": {
            "name": nome,
            "description": descricao,
            "parameters": {
                "type": "object",
                "properties": propriedades,
                "required": list(obrigatorias),
            },
        },
    }
