"""Reconhecimento pelo Hamilton e decisão do modo da conversa (venda, paciente, equipe).

Roda uma vez por conversa, na primeira mensagem. Com o Hamilton fora do ar a conversa
segue como venda e `precisa_reconhecer` continua verdadeiro: o chamador tenta de novo na
mensagem seguinte. O que fica no estado é só o id da ficha, de quem é o número, o primeiro
nome e se há atendimento; nome completo, CPF, endereço e nascimento nunca saem do Hamilton.
"""

from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import hamilton_client
from app.services.reconhecimento import _telefones_para_buscar
from app.sofia2 import estado as est
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import TextoFixo, carregar_textos

ORIGEM = "reconhecimento"
# Marca de que o Hamilton respondeu. Sem ela, a próxima mensagem reconhece de novo.
CAMPO_RECONHECIDO = "_reconhecido"  # "_": controle do código, fora do resumo ao modelo
EM_ATENDIMENTO = frozenset({"ATIVO", "AGUARDANDO_INICIO", "PAUSADO"})
MAX_BOTOES = 3


@dataclass(frozen=True)
class Reconhecido:
    modo: str
    bolhas: tuple[str, ...] = ()
    # (rótulo, id da ficha; None = "Outro assunto"); só na pergunta sobre o atendimento.
    opcoes: tuple[tuple[str, int | None], ...] = ()

    @property
    def como_lista(self) -> bool:
        return len(self.opcoes) > MAX_BOTOES


@lru_cache(maxsize=1)
def _textos() -> dict[str, TextoFixo]:
    return carregar_textos()


def precisa_reconhecer(estado: EstadoConversa) -> bool:
    return CAMPO_RECONHECIDO not in estado.campos_fluxo


def _primeiro_nome(nome: str | None) -> str:
    partes = (nome or "").split()
    return partes[0].capitalize()[:20] if partes else ""


async def _fichas(cliente, telefone: str) -> list[dict]:
    achadas: dict[int, dict] = {}
    for forma in _telefones_para_buscar(telefone):
        for p in await cliente.buscar_paciente_por_telefone(forma):
            if isinstance(pid := p.get("pk_paciente"), int):
                achadas[pid] = {
                    "id": pid,
                    # O Hamilton só acha pelo telefone do próprio paciente.
                    "dono": "paciente",
                    "nome": _primeiro_nome(p.get("nome")),
                    "em_atendimento": p.get("status_atendimento") in EM_ATENDIMENTO,
                }
    return list(achadas.values())


def _cumprimento(nome: str) -> tuple[str, ...]:
    bolhas = _textos()["reconhecimento.retomada"].renderizar({"nome": nome})
    return tuple(b.replace("Oi, !", "Oi!") for b in bolhas)


async def reconhecer(db: AsyncSession, estado: EstadoConversa, telefone: str) -> Reconhecido:
    cliente = hamilton_client.get_hamilton_client()
    try:
        equipe = await cliente.terapeuta_por_telefone(telefone)
        fichas = [] if equipe else await _fichas(cliente, telefone)
    except hamilton_client.HamiltonError:
        await est.registrar_evento(
            db,
            estado.conversa_id,
            ORIGEM,
            estado.fluxo,
            estado.etapa,
            {"resultado": "hamilton_fora"},
        )
        return Reconhecido("venda")

    if equipe:
        modo = "equipe"
    elif any(f["em_atendimento"] for f in fichas):
        modo = "paciente"
    else:
        modo = "venda"
    estado.modo = modo
    estado.fichas = fichas
    est.registrar_campos(estado, **{CAMPO_RECONHECIDO: True})

    resposta = Reconhecido(modo)
    if len(fichas) == 1:
        estado.nome = estado.nome or fichas[0]["nome"] or None
        resposta = Reconhecido(modo, _cumprimento(fichas[0]["nome"]))
    elif len(fichas) > 1:
        pergunta = _textos()["reconhecimento.qual_atendimento"]
        opcoes = tuple((f["nome"] or "Atendimento", f["id"]) for f in fichas)
        resposta = Reconhecido(
            modo,
            pergunta.renderizar(),
            (*opcoes, *((rotulo, None) for rotulo in pergunta.botoes)),
        )
    await est.registrar_evento(
        db,
        estado.conversa_id,
        ORIGEM,
        estado.fluxo,
        estado.etapa,
        {"resultado": modo, "fichas": len(fichas)},
    )
    return resposta
