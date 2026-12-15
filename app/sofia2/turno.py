"""Um turno da Sofia-2: mensagem → etapa → modelo → ferramentas → falas.

Só para os celulares de `numeros_sofia2` (webhook). Ligadas: sem fluxo, a identificação; na
terapia, da descoberta ao "marcado". Fluxo que não é a terapia passa para a coordenadora.
As ferramentas gerais que ainda não têm implementação própria (`registrar_pedido_dados`,
`programar_retomada`, `mudar_caminho`) chamam a coordenadora com o pedido no resumo.

A identificação leva à descoberta e a ponte ao horário (atalhos de `identificacao_descoberta`):
aqui a identificação passa antes pelo aviso, e quem chega ao horário pela identificação ou
pela descoberta, sem ter pago, vai à apresentação.
"""

import logging
from functools import cache

from app.config import settings
from app.services import conversation, escalation, llm_client, tools
from app.sofia2 import (
    aviso_decisao,
    coordenadora,
    faixas,
    horario,
    identificacao_descoberta,
    neuro,
    objecoes,
    pagamento_dados,
    parceiros,
    relogio,
)
from app.sofia2 import estado as est
from app.sofia2.chamada import FERRAMENTAS_DA_VENDA, FERRAMENTAS_GERAIS, montar_system
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta
from app.sofia2.textos import carregar_fatos, carregar_prompts, textos

logger = logging.getLogger(__name__)

Falas = list[tuple[str, Botoes | None]]

OBJECOES = "terapia/objecoes"
PAGAMENTO_DADOS_HORARIO = "terapia/pagamento-dados-horario"
DA_TERAPIA = {
    "aviso": ("terapia/aviso", aviso_decisao.FERRAMENTAS_AVISO),
    "descoberta": ("terapia/descoberta", identificacao_descoberta.FERRAMENTAS_DESCOBERTA),
    "apresentacao": (OBJECOES, aviso_decisao.FERRAMENTAS_APRESENTACAO),
    "decisao": (OBJECOES, aviso_decisao.FERRAMENTAS_DECISAO),
    "objecoes": (OBJECOES, objecoes.FERRAMENTAS_OBJECOES),
    "faixas": ("terapia/faixas", faixas.FERRAMENTAS),
    "pagamento": (PAGAMENTO_DADOS_HORARIO, pagamento_dados.FERRAMENTAS_PAGAMENTO),
    "dados": (PAGAMENTO_DADOS_HORARIO, pagamento_dados.FERRAMENTAS_DADOS),
    "horario": (PAGAMENTO_DADOS_HORARIO, horario.FERRAMENTAS),
    "marcado": (PAGAMENTO_DADOS_HORARIO, {}),
}


def _prompts() -> dict[str, str]:
    return carregar_prompts(f"{settings.base_url}/privacidade")


@cache
def _fatos() -> str:
    return carregar_fatos()


async def _crise(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(
        falas=[(b, None) for b in textos()["crise.pessoa"].bolhas],
        chamar_coordenadora=("crise", str(argumentos.get("trecho") or "sem trecho")),
    )


async def _coordenadora(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(
        chamar_coordenadora=(
            str(argumentos.get("motivo")),
            str(argumentos.get("resumo") or ""),
        )
    )


async def _pedido_de_dados(ctx: Contexto, argumentos: dict) -> Efeito:
    resumo = (
        f"pedido sobre os dados ({argumentos.get('tipo')}): {argumentos.get('pedido')}"
    )
    return Efeito(chamar_coordenadora=("outro", resumo))


async def _retomada(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(
        chamar_coordenadora=(
            "outro",
            f"pediu para ser chamada: {argumentos.get('dia')}",
        )
    )


async def _mudar_caminho(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(
        chamar_coordenadora=("outro", f"mudou de caminho: {argumentos.get('caminho')}")
    )


def _registro(schemas, executores) -> dict[str, Ferramenta]:
    return {
        s["function"]["name"]: Ferramenta(s, executores[s["function"]["name"]])
        for s in schemas
    }


GERAIS = _registro(
    FERRAMENTAS_GERAIS,
    {
        "acionar_crise": _crise,
        "chamar_coordenadora": _coordenadora,
        "registrar_pedido_dados": _pedido_de_dados,
    },
)
DA_VENDA = _registro(
    FERRAMENTAS_DA_VENDA,
    {"programar_retomada": _retomada, "mudar_caminho": _mudar_caminho},
)


OUTROS_FLUXOS = {"neuro": neuro, "parceiros": parceiros}


def _etapa(estado) -> tuple[str, dict[str, Ferramenta]] | None:
    """O prompt e as ferramentas da etapa; None para etapa ainda não ligada."""
    if estado.fluxo is None:
        return (
            "nucleo/identificacao",
            identificacao_descoberta.FERRAMENTAS_IDENTIFICACAO,
        )
    if estado.fluxo in OUTROS_FLUXOS:
        return OUTROS_FLUXOS[estado.fluxo].ETAPAS.get(estado.etapa)
    if estado.fluxo != "terapia":
        return None
    return DA_TERAPIA.get(estado.etapa)


def _system(ctx: Contexto, prompt: str) -> str:
    argumentos = objecoes.argumentos_disponiveis(ctx.estado) if prompt == OBJECOES else None
    return montar_system(_prompts(), _fatos(), ctx.estado, prompt, argumentos)


def _disponiveis(ctx: Contexto, da_etapa: dict[str, Ferramenta]) -> dict[str, Ferramenta]:
    return {**GERAIS, **(DA_VENDA if ctx.estado.modo == "venda" else {}), **da_etapa}


async def _chamar(ctx: Contexto, motivo: str, resumo: str) -> None:
    """Escalada de hoje (painel e alerta da coordenadora) e a conversa passa para ela."""
    motivo_escalada = motivo if motivo in tools.MOTIVOS_ESCALADA else "outro"
    contexto = resumo if motivo == motivo_escalada else f"{motivo}: {resumo}"
    await escalation.registrar_escalada(
        ctx.session, ctx.conversa, motivo_escalada, contexto
    )
    await escalation.alertar_thaina(ctx.session, ctx.conversa, motivo_escalada)
    ctx.estado.na_coordenadora_desde = relogio.agora()


def _redirecionar(estado, efeito: Efeito) -> Efeito:
    """Os atalhos de `identificacao_descoberta`: a identificação passa pelo aviso (as falas
    dela, a nota geral da descoberta, saem depois do [Pode perguntar]), e o horário sem
    pagamento vira apresentação (a última fala, `horario.disponibilidade`, cai)."""
    destino = efeito.nova_etapa
    if estado.fluxo is None and destino == ("terapia", "descoberta"):
        return aviso_decisao.entrar_no_aviso(estado)
    alvo = destino[1] if isinstance(destino, tuple) else destino
    if alvo == "horario" and (
        estado.fluxo is None or (estado.fluxo, estado.etapa) == ("terapia", "descoberta")
    ):
        apresentacao = aviso_decisao.entrar_na_apresentacao()
        return Efeito(
            falas=[*efeito.falas[:-1], *apresentacao.falas],
            nova_etapa=("terapia", apresentacao.nova_etapa),
        )
    return efeito


async def _efeito(ctx: Contexto, efeito: Efeito, ferramenta: str) -> tuple[Falas, list[str], bool]:
    """(falas, notas ao modelo, chamou a coordenadora)."""
    destino = efeito.nova_etapa
    if isinstance(destino, tuple) and destino[0] in OUTROS_FLUXOS and destino[1] == "entrar":
        return await _efeito(ctx, await OUTROS_FLUXOS[destino[0]].entrar(ctx), ferramenta)
    if efeito.nova_etapa:
        efeito = _redirecionar(ctx.estado, efeito)
    falas = list(efeito.falas)
    notas = [efeito.nota_ao_modelo] if efeito.nota_ao_modelo else []
    if efeito.nova_etapa:
        fluxo, etapa = (
            efeito.nova_etapa
            if isinstance(efeito.nova_etapa, tuple)
            else (ctx.estado.fluxo, efeito.nova_etapa)
        )
        antes = (ctx.estado.fluxo, ctx.estado.etapa)
        if (fluxo, etapa) != antes:
            await est.mudar_etapa(
                ctx.session, ctx.estado, fluxo, etapa, "ferramenta", {"ferramenta": ferramenta}
            )
        if (fluxo, etapa) == ("terapia", "pagamento") != antes:
            entrada = await pagamento_dados.entrar_no_pagamento(ctx)
            mais, notas_entrada, chamou = await _efeito(ctx, entrada, "entrar_no_pagamento")
            falas += mais
            notas += notas_entrada
            if chamou:
                return falas, notas, True
    if efeito.chamar_coordenadora:
        await _chamar(ctx, *efeito.chamar_coordenadora)
        return falas, notas, True
    return falas, notas, False


async def aplicar_efeito(ctx: Contexto, efeito: Efeito, origem: str) -> Falas:
    """Efeito de fora de um turno (agendador): muda a etapa, entra nela e chama a coordenadora."""
    falas, _, chamou = await _efeito(ctx, efeito, origem)
    return falas or ([(escalation.aviso_passei(), None)] if chamou else [])


async def _etapa_nao_ligada(ctx: Contexto) -> Falas:
    etapa = f"{ctx.estado.fluxo}/{ctx.estado.etapa}"
    await _chamar(ctx, "outro", f"a Sofia-2 em teste ainda não atende a etapa {etapa}")
    return [(escalation.aviso_passei(), None)]


async def responder(ctx: Contexto, llm, crise: bool = False) -> Falas:
    """As falas deste turno, cada uma com os seus botões. Só `flush`: quem chama faz o commit.

    `crise`: o webhook achou sinal de crise na mensagem; o protocolo sai sem o modelo."""
    if crise:
        efeito = await _crise(ctx, {"trecho": "sinal de crise detectado na mensagem"})
        return await aplicar_efeito(ctx, efeito, "acionar_crise")
    falas: Falas = []
    if not coordenadora.pode_falar(ctx.estado):
        if ctx.conversa.modo == "humano":
            return []
        # A coordenadora devolveu a conversa no painel (modo bot de novo).
        falas += [
            (b, None)
            for b in await coordenadora.devolver_a_sofia(ctx.session, ctx.estado)
        ]
    etapa = _etapa(ctx.estado)
    if etapa is None:
        return [*falas, *await _etapa_nao_ligada(ctx)]
    prompt, da_etapa = etapa
    disponiveis = _disponiveis(ctx, da_etapa)
    historico = await conversation.carregar_historico(ctx.session, ctx.conversa)
    try:
        resp = await llm.gerar_resposta(
            historico,
            tools=[f.schema for f in disponiveis.values()],
            system_prompt=_system(ctx, prompt),
        )
        return [*falas, *await _aplicar(ctx, llm, historico, resp, disponiveis)]
    except llm_client.LLMError as exc:
        texto = await escalation.escalar_por_falha_ia(
            ctx.session, ctx.conversa, isinstance(exc, llm_client.LLMContaBloqueada)
        )
        ctx.estado.na_coordenadora_desde = relogio.agora()
        return [*falas, (texto, None)]


async def _aplicar(
    ctx: Contexto, llm, historico, resp, disponiveis, ultima: bool = False
) -> Falas:
    """`ultima`: resposta da segunda chamada; sem fala fixa, vale o texto dela."""
    if not resp.tool_calls:
        return [(resp.texto, None)] if resp.texto else []
    falas: Falas = []
    notas: list[str] = []
    etapa_antes = (ctx.estado.fluxo, ctx.estado.etapa)
    for chamada in resp.tool_calls:
        ferramenta = disponiveis.get(chamada.name)
        if ferramenta is None:
            logger.warning("Sofia-2: ferramenta fora da etapa: %s", chamada.name)
            continue
        try:
            efeito = await ferramenta.executar(ctx, chamada.arguments or {})
        except (KeyError, TypeError, ValueError):
            logger.exception("Sofia-2: argumentos fora do esperado em %s", chamada.name)
            efeito = Efeito(
                chamar_coordenadora=(
                    "outro",
                    f"a ferramenta {chamada.name} recebeu argumentos fora do esperado",
                )
            )
        mais, notas_efeito, chamou = await _efeito(ctx, efeito, chamada.name)
        falas += mais
        notas += notas_efeito
        if chamou:
            return falas or [(escalation.aviso_passei(), None)]
    if falas:
        if notas:
            return [*await _texto_do_modelo(ctx, historico, llm, notas), *falas]
        return falas
    mudou = (ctx.estado.fluxo, ctx.estado.etapa) != etapa_antes
    if ultima or (resp.texto and not (mudou or notas)):
        return [(resp.texto, None)] if resp.texto else []
    return await _segunda_chamada(ctx, llm, historico, notas)


def _com_notas(historico, notas: list[str]) -> list:
    return [*historico, *({"role": "system", "content": n} for n in notas)]


async def _texto_do_modelo(ctx: Contexto, historico, llm, notas: list[str]) -> Falas:
    """A frase do modelo que vem antes das falas fixas (ex.: o horário que foi ocupado)."""
    etapa = _etapa(ctx.estado)
    if etapa is None:
        return []
    resp = await llm.gerar_resposta(
        _com_notas(historico, notas), system_prompt=_system(ctx, etapa[0])
    )
    return [(resp.texto, None)] if resp.texto else []


async def _segunda_chamada(ctx: Contexto, llm, historico, notas: list[str]) -> Falas:
    """Depois das ferramentas, sem fala fixa: o modelo responde com o prompt e as
    ferramentas da etapa atual, uma vez só."""
    etapa = _etapa(ctx.estado)
    if etapa is None:
        return await _etapa_nao_ligada(ctx)
    prompt, da_etapa = etapa
    disponiveis = _disponiveis(ctx, da_etapa)
    mensagens = _com_notas(historico, notas)
    resp = await llm.gerar_resposta(
        mensagens,
        tools=[f.schema for f in disponiveis.values()],
        system_prompt=_system(ctx, prompt),
    )
    return await _aplicar(ctx, llm, mensagens, resp, disponiveis, ultima=True)
