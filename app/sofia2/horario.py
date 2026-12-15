"""`registrar_disponibilidade` (terapia, etapa 11): cada chamada é uma busca de horários.

Lê horários livres e perfis no Hamilton, escolhe até 3 pela ordem da escolha e monta
`horario.lista`. Busca sem horário não manda lista (o modelo pede outros dias); as duas
contam como rodada, e depois da terceira sem escolha a coordenadora é chamada.
`como_botao` reserva no Hamilton o horário escolhido, manda `horario.reservado` e pede o
aviso de paciente novo ao terapeuta (`modo_equipe`); se o horário acabou de ser ocupado,
busca de novo com a mesma disponibilidade.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from app.services.hamilton_client import HamiltonError, telefone_do_whatsapp
from app.sofia2 import estado as est
from app.sofia2 import marcacao_hamilton
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.escolha import escolher_horarios
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import agora
from app.sofia2.textos import textos

RODADAS = 3
DIAS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
DIAS_EXTENSO = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
_LINHAS_DO_EXEMPLO = re.compile(r"(?:^\d+\. .*\n?)+", re.M)
_CONTRACAO = re.compile(r"\bde (as?|os?) ")  # "contato de a sua filha" → "da sua filha"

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
    anterior = campos.get("_terapeuta_anterior")  # troca: quem atendia fica fora
    perfis = [
        p for p in await cliente.perfis_terapeutas() if p["terapeuta_id"] != anterior
    ]
    opcoes = escolher_horarios(
        perfis,
        await cliente.horarios_livres(),
        clinica=campos.get("clinica", "clinica_escola"),
        faixa=campos.get("faixa"),
        obrigatorio=campos.get("obrigatorio"),
        preferencias=campos.get("preferencias"),
        disponibilidade={d["dia_semana"]: d["periodos"] for d in disponibilidade},
        a_partir_de=_primeiro_dia(campos),
    )
    rodada = campos.get("_rodadas_horario", 0) + 1
    sexo = {p["terapeuta_id"]: p.get("homem_mulher") for p in perfis}
    est.registrar_campos(
        estado,
        _rodadas_horario=rodada,
        _disponibilidade_horario=disponibilidade,
        _opcoes_horario=[
            {
                **o,
                "primeira_data": o["primeira_data"].isoformat(),
                "homem_mulher": sexo.get(o["terapeuta_id"]),
            }
            for o in opcoes
        ],
    )
    if not opcoes:
        return Busca([], (), (), chamar_coordenadora=rodada >= RODADAS)
    bolhas, botoes = _lista(opcoes)
    return Busca(opcoes, bolhas, botoes, chamar_coordenadora=False)


async def _buscar(ctx: Contexto, argumentos: dict) -> Efeito:
    try:
        busca = await registrar_disponibilidade(
            ctx.hamilton, ctx.estado, argumentos.get("disponibilidade") or []
        )
    except HamiltonError:
        return Efeito(
            chamar_coordenadora=("outro", "a busca de horários no Hamilton falhou")
        )
    if busca.chamar_coordenadora:
        return Efeito(
            falas=[(b, None) for b in textos()["horario.coordenadora"].bolhas],
            chamar_coordenadora=(
                "horario_tres_buscas",
                "não achou horário em três buscas",
            ),
        )
    if not busca.opcoes:
        return Efeito(
            nota_ao_modelo="Nenhum horário livre nesses dias e períodos: diga isso e peça outros."
        )
    botoes = [(f"hor_{i}", rotulo) for i, rotulo in enumerate(busca.botoes)]
    *antes, ultima = busca.bolhas
    return Efeito(falas=[*((b, None) for b in antes), (ultima, botoes)])


def _reservado(estado: EstadoConversa, marcacao: dict, sexo: str | None):
    nome = marcacao["primeiro_nome"]
    artigo, pronome, de = {
        "F": (f"a {nome}", "ela", "dela"),
        "M": (f"o {nome}", "ele", "dele"),
    }.get(sexo, (nome, nome, f"de {nome}"))
    primeira = date.fromisoformat(marcacao["dat_primeira_sessao"])
    dia = DIAS_EXTENSO[primeira.weekday()]
    valores = {
        "a Ana": artigo,
        "ela": pronome,
        "dela": de,
        "quarta-feira": dia,
        "15h": _rotulo(marcacao).split(", ")[1],
        "nesta quarta, dia 16": (
            f"{'no' if primeira.weekday() >= 5 else 'na'} "
            f"{dia.removesuffix('-feira')}, dia {primeira.day}"
        ),
    }
    campos = estado.campos_fluxo
    if estado.para_quem == "outra" and campos.get("quem_chama") == "paciente":
        nome_texto = "horario.reservado_outro_adulto"
        valores |= {"paciente": campos["paciente"], "os dois": "os dois"}
    else:
        nome_texto = "horario.reservado"
    return [
        (_CONTRACAO.sub(r"d\1 ", b), None)
        for b in textos()[nome_texto].renderizar(valores)
    ]


def _cadastro(ctx: Contexto) -> dict:
    """Quem faz a terapia; para outra pessoa, quem marcou vai como responsável."""
    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    numero = telefone_do_whatsapp(ctx.conversa.numero_whatsapp)
    dados = {
        "mensalidade": campos["_mensalidade"],
        "nome": campos.get("nome_completo") or estado.nome,
        "telefone": numero,
    }
    if estado.para_quem == "outra":
        dados |= {"responsavel_nome": estado.nome, "responsavel_telefone": numero}
        if campos.get("quem_chama") == "paciente":
            dados["telefone"] = campos["whatsapp_paciente"]
    return dados


async def _paciente_id(ctx: Contexto) -> int:
    if paciente_id := ctx.estado.campos_fluxo.get("paciente_hamilton_id"):
        return paciente_id
    paciente_id = await marcacao_hamilton.cadastrar(ctx.hamilton, _cadastro(ctx))
    est.registrar_campos(ctx.estado, paciente_hamilton_id=paciente_id)
    return paciente_id


async def _como_botao(ctx: Contexto, argumentos: dict) -> Efeito:
    rotulo = str(argumentos.get("botao") or "").strip()
    campos = ctx.estado.campos_fluxo
    opcao = next(
        (o for o in campos.get("_opcoes_horario") or [] if _rotulo(o) == rotulo), None
    )
    if opcao is None:
        return Efeito(
            nota_ao_modelo=f'"{rotulo}" não é um horário da lista: pergunte qual ela prefere.'
        )
    if not campos.get("_mensalidade"):
        return Efeito(
            chamar_coordenadora=(
                "outro",
                "horário escolhido sem mensalidade no Hamilton",
            )
        )
    try:
        marcacao = await marcacao_hamilton.marcar(
            ctx.hamilton, await _paciente_id(ctx), opcao
        )
    except marcacao_hamilton.HorarioOcupado:
        efeito = await _buscar(
            ctx, {"disponibilidade": campos.get("_disponibilidade_horario") or []}
        )
        efeito.nota_ao_modelo = (
            f"O horário {rotulo} acabou de ser ocupado: diga isso em uma frase. "
            f"{efeito.nota_ao_modelo or ''}"
        ).strip()
        return efeito
    except HamiltonError:
        return Efeito(
            chamar_coordenadora=("outro", "o cadastro ou a marcação no Hamilton falhou")
        )
    est.registrar_campos(ctx.estado, horario_escolhido=opcao, marcacao=marcacao)
    # modo_equipe importa este módulo: no topo, import circular
    from app.sofia2 import modo_equipe

    modo_equipe.marcar_aviso(ctx.estado, marcacao, opcao.get("homem_mulher"))
    await modo_equipe.avisar_paciente_novo(ctx, None, agora())
    return Efeito(
        falas=_reservado(ctx.estado, marcacao, opcao.get("homem_mulher")),
        nova_etapa="marcado",
    )


FERRAMENTAS = {
    "registrar_disponibilidade": Ferramenta(FERRAMENTA, _buscar),
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "A pessoa escolheu, tocando ou escrevendo, um dos horários da lista.",
            {"botao": {"type": "string", "description": "o horário, como no botão"}},
            ("botao",),
        ),
        _como_botao,
    ),
}
