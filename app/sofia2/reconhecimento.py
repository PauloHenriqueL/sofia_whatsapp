"""Reconhecimento pelo Hamilton e decisão do modo da conversa (venda, paciente, equipe).

Roda uma vez por conversa, na primeira mensagem. Com o Hamilton fora do ar a conversa
segue como venda e `precisa_reconhecer` continua verdadeiro: o chamador tenta de novo na
mensagem seguinte. O que fica no estado é só o id da ficha, de quem é o número, o primeiro
nome e se há atendimento; nome completo, CPF, endereço e nascimento nunca saem do Hamilton.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import hamilton_client
from app.services.reconhecimento import _telefones_para_buscar
from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

ORIGEM = "reconhecimento"
# Marca de que o Hamilton respondeu. Sem ela, a próxima mensagem reconhece de novo.
CAMPO_RECONHECIDO = "_reconhecido"  # "_": controle do código, fora do resumo ao modelo
EM_ATENDIMENTO = frozenset({"ATIVO", "AGUARDANDO_INICIO", "PAUSADO"})
MAX_BOTOES = 3
# A pergunta "É sobre o atendimento de quem?" está aberta (`escolher_atendimento` responde).
QUAL_ATENDIMENTO = "_qual_atendimento"
OUTRO_ASSUNTO = "Outro assunto"


@dataclass(frozen=True)
class Reconhecido:
    modo: str
    bolhas: tuple[str, ...] = ()
    # (rótulo, id da ficha; None = "Outro assunto"); só na pergunta sobre o atendimento.
    opcoes: tuple[tuple[str, int | None], ...] = ()

    @property
    def como_lista(self) -> bool:
        return len(self.opcoes) > MAX_BOTOES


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
    bolhas = textos()["reconhecimento.retomada"].renderizar({"nome": nome})
    return tuple(b.replace("Oi, !", "Oi!") for b in bolhas)


async def reconhecer(
    db: AsyncSession, estado: EstadoConversa, telefone: str
) -> Reconhecido:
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
    # Com mais de uma ficha, a entrada espera a resposta à pergunta do atendimento.
    if modo == "paciente" and len(fichas) == 1:  # o evento abaixo já registra a entrada
        estado.fluxo, estado.etapa = "terapia", "paciente"

    resposta = Reconhecido(modo)
    if len(fichas) == 1:
        estado.nome = estado.nome or fichas[0]["nome"] or None
        resposta = Reconhecido(modo, _cumprimento(fichas[0]["nome"]))
    elif len(fichas) > 1:
        pergunta = textos()["reconhecimento.qual_atendimento"]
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


async def escolher_atendimento(ctx: Contexto, argumentos: dict) -> Efeito:
    """A resposta à pergunta do atendimento: a ficha escolhida fica sendo a da conversa;
    em atendimento, modo paciente; senão (ou "Outro assunto"), segue como venda."""
    estado = ctx.estado
    rotulo = str(argumentos.get("botao") or "").strip().casefold()
    ficha = next(
        (f for f in estado.fichas if (f["nome"] or "Atendimento").casefold() == rotulo),
        None,
    )
    if ficha is None and rotulo != OUTRO_ASSUNTO.casefold():
        return Efeito(
            nota_ao_modelo=f'"{rotulo}" não é um dos atendimentos: pergunte de novo de quem é.'
        )
    est.registrar_campos(estado, **{QUAL_ATENDIMENTO: None})
    estado.modo = "venda"
    if ficha is None:
        return Efeito(nota_ao_modelo="É outro assunto: siga como com uma pessoa nova.")
    estado.fichas = [ficha]
    estado.nome = ficha["nome"] or estado.nome
    if ficha["em_atendimento"]:
        return Efeito(nova_etapa=("terapia", "paciente"))
    return Efeito(
        nota_ao_modelo=f"É sobre {ficha['nome'] or 'esse atendimento'}, que não está em "
        "terapia agora: siga a identificação."
    )


ESCOLHA = Ferramenta(
    schema(
        "como_botao",
        "Ela respondeu por escrito de qual atendimento se trata: o nome, ou Outro assunto.",
        {"botao": {"type": "string", "description": "o nome, como no botão"}},
        ("botao",),
    ),
    escolher_atendimento,
)
