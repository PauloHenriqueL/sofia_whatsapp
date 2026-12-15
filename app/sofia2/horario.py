"""`registrar_disponibilidade` (terapia, etapa 11): cada chamada é uma busca de horários.

Lê horários livres e perfis no Hamilton, escolhe até 3 pela ordem da escolha e monta
`horario.lista`. Busca sem horário não manda lista (o modelo pede outros dias); as duas
contam como rodada, e depois da terceira sem escolha a coordenadora é chamada.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from app.sofia2 import estado as est
from app.sofia2.escolha import escolher_horarios
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import agora
from app.sofia2.textos import textos

RODADAS = 3
DIAS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
_LINHAS_DO_EXEMPLO = re.compile(r"(?:^\d+\. .*\n?)+", re.M)

FERRAMENTA = {
    "type": "function",
    "function": {
        "name": "registrar_disponibilidade",
        "description": "Os dias e períodos em que a pessoa pode; cada chamada é uma busca de horários.",
        "parameters": {
            "type": "object",
            "properties": {
                "disponibilidade": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "dia_semana": {
                                "type": "integer",
                                "description": "0 = segunda ... 6 = domingo",
                            },
                            "periodos": {
                                "type": "array",
                                "items": {
                                    "type": "string",
                                    "enum": ["manha", "tarde", "noite"],
                                },
                            },
                        },
                        "required": ["dia_semana", "periodos"],
                    },
                }
            },
            "required": ["disponibilidade"],
        },
    },
}


@dataclass(frozen=True)
class Busca:
    opcoes: list[dict]
    bolhas: tuple[str, ...]
    botoes: tuple[str, ...]
    chamar_coordenadora: bool


def _rotulo(opcao: dict) -> str:
    hora, minuto = opcao["hora_inicio"].split(":")
    return (
        f"{DIAS[opcao['dia_semana']]}, {int(hora)}h{'' if minuto == '00' else minuto}"
    )


def _lista(opcoes: list[dict]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    botoes = tuple(_rotulo(o) for o in opcoes)
    linhas = "".join(
        f"{i}. {rotulo}, a partir de {o['primeira_data']:%d/%m}\n"
        for i, (rotulo, o) in enumerate(zip(botoes, opcoes, strict=True), 1)
    )
    bolhas = tuple(
        _LINHAS_DO_EXEMPLO.sub(linhas, b) for b in textos()["horario.lista"].bolhas
    )
    return bolhas, botoes


def _primeiro_dia(campos: dict) -> date:
    amanha = agora().date() + timedelta(days=1)
    comeca = campos.get("comeca_a_partir_de")
    return max(amanha, date.fromisoformat(comeca)) if comeca else amanha


async def registrar_disponibilidade(
    cliente, estado: EstadoConversa, disponibilidade: list[dict]
) -> Busca:
    campos = estado.campos_fluxo
    if campos.get("_rodadas_horario", 0) >= RODADAS:
        return Busca([], (), (), chamar_coordenadora=True)
    opcoes = escolher_horarios(
        await cliente.perfis_terapeutas(),
        await cliente.horarios_livres(),
        clinica=campos.get("clinica", "clinica_escola"),
        faixa=campos.get("faixa"),
        obrigatorio=campos.get("obrigatorio"),
        preferencias=campos.get("preferencias"),
        disponibilidade={d["dia_semana"]: d["periodos"] for d in disponibilidade},
        a_partir_de=_primeiro_dia(campos),
    )
    rodada = campos.get("_rodadas_horario", 0) + 1
    est.registrar_campos(
        estado,
        _rodadas_horario=rodada,
        _opcoes_horario=[
            {**o, "primeira_data": o["primeira_data"].isoformat()} for o in opcoes
        ],
    )
    if not opcoes:
        return Busca([], (), (), chamar_coordenadora=rodada >= RODADAS)
    bolhas, botoes = _lista(opcoes)
    return Busca(opcoes, bolhas, botoes, chamar_coordenadora=False)
